from rest_framework import status
from dominoapp.connectors.supabase_storage import ALLOWED_AUDIO_TYPES, get_max_audio_bytes
from dominoapp.utils.api_http import RequestValidator


class MediaRequest:

    VALID_SCOPES = ("chat", "game", "lobby")

    @staticmethod
    def validate_upload(request):
        is_valid = False
        message = None
        status_response = None

        upload = request.FILES.get("file") or request.FILES.get("audio")
        if upload is None:
            message = "Debes enviar el archivo en el campo 'file'."
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        if upload.size <= 0:
            message = "El audio está vacío."
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        max_bytes = get_max_audio_bytes()
        if upload.size > max_bytes:
            message = f"El audio supera el límite de {max_bytes // (1024 * 1024)} MB."
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        content_type = (upload.content_type or "").split(";")[0].strip().lower()
        if content_type not in ALLOWED_AUDIO_TYPES:
            message = "Formato de audio no permitido. Usa m4a, aac, mp3, ogg, opus, webm, wav, 3gp o amr."
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        scope = (request.data.get("scope") or "lobby").strip().lower()
        if scope not in MediaRequest.VALID_SCOPES:
            message = "El parámetro 'scope' debe ser chat, game o lobby."
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        scope_id = request.data.get("scope_id")

        if scope == "chat":
            if not scope_id or not RequestValidator.validate_uuid(str(scope_id)):
                message = "Este Chat ID no es correcto."
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response
        elif scope == "game":
            if not scope_id or not RequestValidator.validate_numeric(scope_id):
                message = "El 'scope_id' de la mesa no es válido."
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response

        return True, message, status_response
