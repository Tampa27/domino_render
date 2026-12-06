from rest_framework import status
from dominoapp.connectors.supabase_storage import ALLOWED_AUDIO_TYPES, get_max_audio_bytes
from dominoapp.utils.api_http import RequestValidator


class MediaRequest:

    VALID_SCOPES = ("chat", "game", "lobby")
    ALLOWED_CODECS = (1, 2)                 # 1=Opus, 2=AAC
    MIN_AUDIO_DURATION_MS = 300             # <300 ms es click/ruido
    MAX_AUDIO_DURATION_MS = 15_000          # 15 s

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

        broadcast = MediaRequest._as_bool(request.data.get("broadcast"), default=True)
        scope_id = request.data.get("scope_id")

        if scope == "chat":
            if not scope_id or not RequestValidator.validate_uuid(str(scope_id)):
                message = "Este Chat ID no es correcto."
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response

            text = request.data.get("message") or ""
            if not RequestValidator.validate_text(text):
                message = "El mensaje tiene caracteres que no están permitidos."
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response

            reply_to = request.data.get("reply_to")
            if reply_to and not RequestValidator.validate_uuid(str(reply_to)):
                message = "El mensaje que intenta responder no es correcto."
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response

        elif scope == "game":
            if not scope_id or not RequestValidator.validate_numeric(scope_id):
                message = "El 'scope_id' de la mesa no es válido."
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response

        # Para difundir directo al socket hacen falta codec y duración.
        # Con `broadcast=false` solo se sube el archivo y se devuelve la URL.
        if broadcast and scope in ("game", "lobby"):
            is_valid, message, status_response = MediaRequest._validate_audio_meta(request)
            if not is_valid:
                return is_valid, message, status_response

        return True, message, status_response

    @staticmethod
    def _validate_audio_meta(request):
        """Valida codec (`c`/`codec`) y duración (`du`/`duration_ms`)."""
        raw_codec = request.data.get("codec")
        if raw_codec in (None, ""):
            raw_codec = request.data.get("c")
        try:
            codec = int(raw_codec)
        except (TypeError, ValueError):
            return (
                False,
                "Debes enviar el codec del audio ('codec' o 'c'): 1=Opus, 2=AAC.",
                status.HTTP_400_BAD_REQUEST,
            )
        if codec not in MediaRequest.ALLOWED_CODECS:
            return (
                False,
                "Formato de audio no soportado. Usa 1 (Opus) o 2 (AAC).",
                status.HTTP_400_BAD_REQUEST,
            )

        raw_duration = request.data.get("duration_ms")
        if raw_duration in (None, ""):
            raw_duration = request.data.get("du")
        try:
            duration_ms = int(raw_duration)
        except (TypeError, ValueError):
            return (
                False,
                "Debes enviar la duración del audio en milisegundos ('duration_ms' o 'du').",
                status.HTTP_400_BAD_REQUEST,
            )
        if not (
            MediaRequest.MIN_AUDIO_DURATION_MS
            <= duration_ms
            <= MediaRequest.MAX_AUDIO_DURATION_MS
        ):
            return (
                False,
                "Duración de audio inválida (0.3–15 s).",
                status.HTTP_400_BAD_REQUEST,
            )

        return True, None, None

    @staticmethod
    def _as_bool(value, default=True):
        if value is None:
            return default
        return str(value).strip().lower() in ("1", "true", "yes", "si", "sí", "on")
