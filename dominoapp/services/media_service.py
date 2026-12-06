import logging
from datetime import datetime

from django.db.models import Q
from rest_framework import status
from rest_framework.response import Response

from dominoapp.connectors.supabase_storage import AudioUploadError, upload_audio
from dominoapp.models import ChatRoom, DominoGame, Player
from dominoapp.services.chatroom_service import ChatRoomService
from dominoapp.utils.constants import WSActions
from dominoapp.utils.websocket_utils import (
    check_audio_rate_limit,
    get_count_and_up,
    get_count_lobby_and_up,
    mark_player_online,
    send_ws_notification,
    send_ws_to_lobby,
)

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
        broadcast = MediaService._as_bool(request.data.get("broadcast"), default=True)

        effective_scope, error_response = MediaService._resolve_scope(player, scope, scope_id)
        if error_response is not None:
            return error_response

        # El límite se aplica antes de subir para no gastar Storage.
        if broadcast and scope in ("game", "lobby"):
            scope_key = str(effective_scope) if scope == "game" else "lobby"
            if not check_audio_rate_limit(scope_key, player.id):
                return Response(
                    {
                        "status": "error",
                        "message": "Espera unos segundos antes de enviar otro audio",
                    },
                    status=status.HTTP_429_TOO_MANY_REQUESTS,
                )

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

        broadcast_ok = True
        if broadcast:
            broadcast_ok, broadcast_error = MediaService._broadcast_audio(
                request, player, scope, effective_scope, audio_url
            )
            if not broadcast_ok:
                # El archivo ya está subido: devolvemos la URL para que el
                # cliente pueda reintentar el mensaje sin volver a subirlo.
                return Response(
                    {
                        "status": "error",
                        "message": broadcast_error,
                        "data": {"url": audio_url, "content_type": content_type},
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
                    "scope": scope,
                    "broadcast": broadcast and broadcast_ok,
                },
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def _broadcast_audio(request, player, scope, scope_id, audio_url):
        """
        Difunde el audio por el grupo del WebSocket sin que la APK vuelva a
        enviar la URL. Devuelve (ok, error_message).
        """
        try:
            if scope == "lobby":
                payload = {
                    "a": WSActions.NEW_AUDIO_MESSAGE,   # "NAM"
                    "cg": get_count_lobby_and_up(),
                    "d": {
                        "pn": player.name,
                        "c": MediaService._get_int(request, "codec", "c"),
                        "du": MediaService._get_int(request, "duration_ms", "du"),
                        "ts": datetime.now().isoformat(),
                        "au": audio_url,
                    },
                }
                send_ws_to_lobby(payload=payload)
                return True, None

            if scope == "game":
                # Mantiene viva la presencia del jugador aunque el audio
                # llegue por HTTP y no por el WebSocket.
                mark_player_online(scope_id, player.id)
                payload = {
                    "a": WSActions.NEW_AUDIO_MESSAGE,   # "NAM"
                    "cg": get_count_and_up(scope_id),
                    "d": {
                        "p": player.id,
                        "c": MediaService._get_int(request, "codec", "c"),
                        "du": MediaService._get_int(request, "duration_ms", "du"),
                        "ts": datetime.now().isoformat(),
                        "au": audio_url,
                    },
                }
                send_ws_notification(game_id=scope_id, payload=payload)
                return True, None

            # scope == "chat": se crea el mensaje y ChatRoomService difunde "NM".
            chat_data = {"audio_url": audio_url}
            message = (request.data.get("message") or "").strip()
            if message:
                chat_data["message"] = message
            reply_to = request.data.get("reply_to")
            if reply_to:
                chat_data["reply_to"] = reply_to

            _, error, _ = ChatRoomService.perfom_send_message(
                player, scope_id, chat_data
            )
            if error:
                return False, error
            return True, None
        except Exception as error:
            logger.error(
                f"Error difundiendo audio ({scope} {scope_id}): {error}", exc_info=True
            )
            return False, "No se pudo enviar el audio al chat."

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

    @staticmethod
    def _as_bool(value, default=True):
        if value is None:
            return default
        return str(value).strip().lower() in ("1", "true", "yes", "si", "sí", "on")

    @staticmethod
    def _get_int(request, *names):
        for name in names:
            value = request.data.get(name)
            if value not in (None, ""):
                try:
                    return int(value)
                except (TypeError, ValueError):
                    continue
        return None
