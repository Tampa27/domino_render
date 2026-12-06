import logging

from django.db.models import Q
from rest_framework import status
from rest_framework.response import Response

from dominoapp.connectors.supabase_storage import AudioUploadError, upload_audio
from dominoapp.models import ChatRoom, DominoGame, Player

logger = logging.getLogger('django')

# scope recibido -> carpeta usada dentro del bucket.
SCOPE_FOLDERS = {
    "chat": "chats",
    "game": "tables",
    "lobby": "lobby",
}


class MediaService:

    @staticmethod
    def process_upload_audio(request):
        try:
            player = Player.objects.get(user__id=request.user.id)
        except Player.DoesNotExist:
            return Response(
                {"status": "error", "message": "Debes autenticarte"},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        if player.is_block:
            return Response(
                {
                    "status": "error",
                    "message": "Este player esta bloqueado, contacta con los administradores",
                },
                status=status.HTTP_409_CONFLICT,
            )

        upload = request.FILES.get("file") or request.FILES.get("audio")
        content_type = (upload.content_type or "").split(";")[0].strip().lower()
        scope = (request.data.get("scope") or "lobby").strip().lower()
        scope_id = request.data.get("scope_id")

        effective_scope, error_response = MediaService._resolve_scope(player, scope, scope_id)
        if error_response is not None:
            return error_response

        try:
            audio_url = upload_audio(
                upload.read(),
                content_type,
                effective_scope,
                player.id,
                folder=SCOPE_FOLDERS[scope],
            )
        except AudioUploadError as error:
            return Response(
                {"status": "error", "message": str(error)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        except Exception as error:
            logger.error(f"Error inesperado subiendo audio: {error}", exc_info=True)
            return Response(
                {
                    "status": "error",
                    "message": "Algo salió mal al subir el audio, vuelve a intentar.",
                },
                status=status.HTTP_409_CONFLICT,
            )

        return Response(
            {
                "status": "success",
                "data": {
                    "url": audio_url,
                    "content_type": content_type,
                    "size": upload.size,
                },
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _resolve_scope(player, scope, scope_id):
        """Valida que el player pueda subir audio en el chat/mesa indicada."""
        if scope == "lobby":
            return None, None

        if scope == "chat":
            try:
                chatroom = ChatRoom.objects.get(id=scope_id)
            except ChatRoom.DoesNotExist:
                return None, Response(
                    {"status": "error", "message": "Este chat no existe."},
                    status=status.HTTP_404_NOT_FOUND,
                )
            if not chatroom.users_list.filter(player__id=player.id).exists():
                return None, Response(
                    {
                        "status": "error",
                        "message": "No tienes permitido enviar audios en este chat.",
                    },
                    status=status.HTTP_403_FORBIDDEN,
                )
            return chatroom.id, None

        # scope == "game"
        game_id = int(scope_id)
        in_game = DominoGame.objects.filter(id=game_id).filter(
            Q(player1__id=player.id)
            | Q(player2__id=player.id)
            | Q(player3__id=player.id)
            | Q(player4__id=player.id)
        ).exists()
        if not in_game:
            return None, Response(
                {
                    "status": "error",
                    "message": "No tienes permitido enviar audios en esta mesa.",
                },
                status=status.HTTP_403_FORBIDDEN,
            )
        return game_id, None
