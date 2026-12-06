from drf_spectacular.types import OpenApiTypes
from drf_spectacular.utils import extend_schema, extend_schema_field, inline_serializer
from rest_framework.parsers import FormParser, MultiPartParser
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.serializers import CharField, FileField, IntegerField, URLField
from rest_framework.views import APIView

from dominoapp.services.media_service import MediaService
from dominoapp.views.request.media_request import MediaRequest


@extend_schema_field(OpenApiTypes.BINARY)
class AudioFileField(FileField):
    """Archivo de audio documentado como binario en OpenAPI."""


class AudioUploadView(APIView):
    """
    Sube un audio a Supabase Storage y devuelve su URL.

    La APK debe subir el archivo por HTTP (multipart/form-data), nunca por el
    WebSocket. Después envía la URL devuelta por el socket (`au`), de modo que
    Redis solo transporta un JSON pequeño.
    """

    permission_classes = [IsAuthenticated]
    parser_classes = [MultiPartParser, FormParser]

    @extend_schema(
        operation_id="media_upload_audio",
        summary="Subir un audio y obtener su URL",
        description=(
            "Sube un archivo de audio a Supabase Storage y devuelve la URL pública. "
            "El audio se envía por HTTP (multipart/form-data); por el WebSocket solo "
            "debe enviarse la URL devuelta. `scope` indica el destino: `lobby` "
            "(por defecto), `game` (requiere `scope_id` numérico) o `chat` "
            "(requiere `scope_id` con el UUID del chat)."
        ),
        request={
            "multipart/form-data": inline_serializer(
                name="Media Audio Upload Request",
                fields={
                    "file": AudioFileField(
                        required=True,
                        help_text="Archivo de audio. También se acepta el campo 'audio'.",
                    ),
                    "scope": CharField(
                        required=False,
                        help_text="Destino del audio: lobby, game o chat. Por defecto lobby.",
                    ),
                    "scope_id": CharField(
                        required=False,
                        help_text="ID de la mesa (game) o UUID del chat (chat).",
                    ),
                },
            )
        },
        responses={
            200: inline_serializer(
                name="Media Audio Upload Response",
                fields={
                    "status": CharField(default="success"),
                    "data": inline_serializer(
                        name="Media Audio Upload Data",
                        fields={
                            "url": URLField(),
                            "content_type": CharField(),
                            "size": IntegerField(),
                        },
                    ),
                },
            ),
            400: inline_serializer(
                name="Media Audio Upload Bad Request",
                fields={
                    "status": CharField(default="error"),
                    "message": CharField(),
                },
            ),
            401: inline_serializer(
                name="Media Audio Upload Unauthorized",
                fields={
                    "status": CharField(default="error"),
                    "message": CharField(),
                },
            ),
            403: inline_serializer(
                name="Media Audio Upload Forbidden",
                fields={
                    "status": CharField(default="error"),
                    "message": CharField(),
                },
            ),
            404: inline_serializer(
                name="Media Audio Upload Not Found",
                fields={
                    "status": CharField(default="error"),
                    "message": CharField(),
                },
            ),
            409: inline_serializer(
                name="Media Audio Upload Conflict",
                fields={
                    "status": CharField(default="error"),
                    "message": CharField(),
                },
            ),
        },
    )
    def post(self, request):
        is_valid, message, status_response = MediaRequest.validate_upload(request)

        if not is_valid:
            return Response(data={
                "status": 'error',
                "message": message
            }, status=status_response)

        return MediaService.process_upload_audio(request)
