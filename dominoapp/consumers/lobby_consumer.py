import json, logging, time
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from datetime import datetime
from django.db import transaction
from dominoapp.utils.websocket_utils import async_get_count_lobby_up, get_count_lobby_and_up, send_ws_to_lobby, check_audio_rate_limit
from dominoapp.utils.constants import WSActions
from dominoapp.utils.api_http import RequestValidator
from dominoapp.consumers.games_consumer import GameConsumer
from dominoapp.models import Player
from dominoapp.connectors.supabase_storage import is_audio_url_from_bucket

logger = logging.getLogger('django')

# ✅ AUDIO: por el socket solo viaja la URL; el archivo se sube por HTTP.
ALLOWED_CODECS = {1, 2}               # 1=Opus, 2=AAC
MAX_AUDIO_DURATION_MS = 15_000        # 15 s
MIN_AUDIO_DURATION_MS = 300           # <300 ms es click/ruido

class LobbyConsumer(AsyncWebsocketConsumer):
    connected_players = {}  # Mapeo lobby -> set de usuarios conectados

    # Anti fan-out: cada connect/disconnect reenviaba el conteo a TODOS los
    # sockets del lobby (~141), y un `group_send` a ese grupo cuesta un ZRANGE
    # de N canales + N ZADD/EXPIRE/ZCOUNT dentro del script Lua. Con
    # reconexiones móviles eso se multiplica. Solo transmitimos si el total
    # cambió y como máximo cada NOTIFY_MIN_INTERVAL_SECONDS.
    NOTIFY_MIN_INTERVAL_SECONDS = 5.0
    _last_notified_total = None
    _last_notify_ts = 0.0

    def get_redis_key(self):
        return f"count_lobby"
    
    async def connect(self):

        self.room_group_name = f'lobby_group'

        # 1. Identificar si el cliente envió subprotocolos
        subprotocols = self.scope.get("subprotocols", [])
        if "access_token" not in subprotocols:
            await self.close(code=4003, reason="El parámetro 'access_token' es obligatorio")
            return
    
        self.user = self.scope.get("user")
        if self.user is None or self.user.is_anonymous:
            await self.close(code=4003, reason="Debe autenticarse")
            return

        # ---- 2. Aceptar handshake ----
        try:
            await self.accept(subprotocol="access_token")
        except Exception as error:
            logger.error(f"Error al aceptar el WS del lobby, Error->: {error}")
            return

         # ---- 3. Recién aquí mutamos presencia ----
        self.connected_players.setdefault("lobby", {})
        self.connected_players["lobby"][self.user.id] = (
            self.connected_players["lobby"].get(self.user.id, 0) + 1
        )

        # Unirse al grupo del lobby
        await self.channel_layer.group_add(self.room_group_name, self.channel_name)

        # ---- 5. Notificar ----
        try:
            await self.notify_connected_players_count(send_to_self=True)
        except Exception as error:
            logger.error(f"Error al notificar numero de players en el lobby.\n Error: {error}")
    
    async def disconnect(self, close_code):
        room_players = self.connected_players.get("lobby")
        user = getattr(self, "user", None)

        if room_players and user is not None and not user.is_anonymous:
            current = room_players.get(user.id, 0)
            if current <= 1:
                room_players.pop(user.id, None)   # era su última conexión
            else:
                room_players[user.id] = current - 1

            # Si ya no queda nadie en el lobby de este worker, limpiamos la llave
            if not room_players:
                self.connected_players.pop("lobby", None)
        
        await self.channel_layer.group_discard(
            self.room_group_name,
            self.channel_name
        )

        try:
            await self.notify_connected_players_count()
        except Exception as error:
            logger.error(f"Error al notificar numero de players en el lobby.\n Error: {error}")

    async def receive(self, text_data = None, bytes_data=None):
        """Maneja solo mensajes JSON: el audio va por HTTP y aquí solo llega la URL."""
        try:
            if bytes_data is not None:
                await self.send_error(
                    "El audio debe subirse por HTTP; por el socket solo se envía la URL."
                )
                return

            if text_data is None:
                await self.send_error("Mensaje vacío")
                return
            
            data = json.loads(text_data)
            message_type = data.get('type')
            
            # Manejar diferentes tipos de mensajes
            if message_type == WSActions.CHAT_MESSAGE:
                await self.send_message(data)
            elif message_type == WSActions.AUDIO_MESSAGE:
                await self.handle_audio_url(data)
            elif message_type == WSActions.PING:
                await self.handle_ping()
            else:
                await self.send_error(f"Tipo de mensaje no soportado: {message_type}")
                
        except json.JSONDecodeError:
            await self.send_error("Formato JSON inválido")
        except Exception as e:
            logger.error(f"Error en receive del lobby, Error: {e}")
            await self.send_error(f"Error interno: {str(e)}")

    async def handle_ping(self):
        """Maneja ping para mantener la conexión viva"""
        await self.send(text_data=json.dumps({
            "a": WSActions.PING,
            "d" : {"lt": str(datetime.now())}
        }))
    
    async def send_message(self, data):
        """Maneja el envio de mensajes a un chat"""
        try:
            if self.user.is_anonymous:
                await self.send_error("El player no está autenticado")
                return

            message = data.get('message')

            is_valid = RequestValidator.validate_text(message)
            if not is_valid:
                await self.send_error("El mensaje tiene caracteres que no están permitidos.")
                return

            error = await self.perform_send(self.user.id, message)
            if error:
                await self.send_error(error)
                return

        except Exception as e:
            logger.error(f"No se puede enviar el mensaje, error: {str(e)}")
            await self.send_error(f"Error al enviar mensaje: {str(e)}")

    async def handle_audio_url(self, data):
        """
        Compatibilidad: difunde un audio ya subido por HTTP.

        El flujo recomendado es POST /media/audio/ con `broadcast=true`: el
        endpoint sube el archivo y difunde el `NAM` directamente. Este handler
        queda para clientes antiguos que aún envían
        {type: "AM", au: "<url>", c: codec, du: duracion_ms}. No uses ambos
        caminos o el audio se difundirá dos veces.
        """
        try:
            if self.user is None or self.user.is_anonymous:
                await self.send_error("El player no está autenticado")
                return

            player_name, player_id = await self._get_player_name_and_id()
            if player_id is None:
                await self.send_error("Debe autenticarse para realizar esta acción")
                return

            if not await database_sync_to_async(check_audio_rate_limit)("lobby", player_id):
                await self.send_error("Espera unos segundos antes de enviar otro audio")
                return

            try:
                codec = int(data.get("c"))
                duration_ms = int(data.get("du"))
            except (TypeError, ValueError):
                await self.send_error("Datos de audio inválidos")
                return

            if codec not in ALLOWED_CODECS:
                await self.send_error("Formato de audio no soportado")
                return
            if not (MIN_AUDIO_DURATION_MS <= duration_ms <= MAX_AUDIO_DURATION_MS):
                await self.send_error("Duración de audio inválida (0.3–15 s)")
                return

            audio_url = data.get("au") or data.get("audio_url")
            if not is_audio_url_from_bucket(
                audio_url, folder="lobby"
            ):
                await self.send_error("La URL del audio no es válida")
                return

            count_key = await database_sync_to_async(get_count_lobby_and_up)()

            payload = {
                "a": WSActions.NEW_AUDIO_MESSAGE,   # "NAM"
                "cg": count_key,
                "d": {
                    "pn": player_name,
                    "c": codec,
                    "du": duration_ms,
                    "ts": datetime.now().isoformat(),
                    "au": audio_url,
                },
            }

            await database_sync_to_async(send_ws_to_lobby)(payload=payload)
        except Exception as e:
            logger.error(f"Error en audio URL lobby: {e}")
            await self.send_error("No se pudo enviar el audio")

    @database_sync_to_async
    def _get_player_name_and_id(self):
        """Obtiene el nombre y ID del jugador a partir del user autenticado."""
        try:
            player = Player.objects.get(user__id=self.user.id)
            return player.name, player.id
        except Player.DoesNotExist:
            return None, None

    @database_sync_to_async
    def perform_send(self, user_id, message):
        try:
            player = Player.objects.get(user__id=user_id)
        except Player.DoesNotExist:
            return "Debe autenticarse para realizar esta acción"

        if player.is_block:
            return "Su cuenta esta suspendida. Contacta con los administradores."
        
        ws_data = {
            "pn": player.name,
            "mg": message
        }

        try:
            count_key = get_count_lobby_and_up()
            transaction.on_commit(lambda ck=count_key: send_ws_to_lobby(
                payload= {
                    "a": WSActions.NEW_MESSAGE,
                    "cg": ck, # Contador actualizado para sincronización
                    "d": ws_data
                }
            ))
        except Exception as error:
            logger.error(f"Error al enviar el WS en el chat del lobby. Error: {error}")
            return "No se pudo enviar el mensaje, vuelva a intentarlo"

        return None

    async def send_error(self, error_message):
        """Envía un mensaje de error al cliente"""
        await self.send(text_data=json.dumps({
            "a": WSActions.ERROR,
            "d": {"mg": error_message}
        }))

    def _connected_players_total(self):
        lobby_count = len(self.connected_players.get("lobby", {}))
        # ✅ Obtener jugadores de todas las mesas
        games_count = GameConsumer.get_players_in_games()
        return lobby_count + games_count

    async def _connected_players_payload(self, total_players):
        return {
            "a": WSActions.CONNECTED_PLAYERS,
            "cg": await async_get_count_lobby_up(),
            "d": {
                "connected_players": total_players,
            }
        }

    async def notify_connected_players_count(self, send_to_self=False):
        """
        Envía el conteo de jugadores al grupo.

        `send_to_self=True` (usado en connect): si el broadcast se omite por el
        throttle, el socket recién conectado recibe igualmente el conteo actual,
        para que el cliente no se quede sin el dato.
        """
        total_players = self._connected_players_total()
        cls = type(self)
        now = time.monotonic()

        if (
            total_players == cls._last_notified_total
            or (now - cls._last_notify_ts) < cls.NOTIFY_MIN_INTERVAL_SECONDS
        ):
            if send_to_self:
                payload = await self._connected_players_payload(total_players)
                await self.send(text_data=json.dumps(payload))
            return

        cls._last_notified_total = total_players
        cls._last_notify_ts = now
        payload = await self._connected_players_payload(total_players)

        await self.channel_layer.group_send(
            self.room_group_name,
            {
                "type": "lobby_update",
                "payload": payload
            }
        )

    async def lobby_update(self, event):
        """Envía la actualización al WS (solo JSON)."""
        await self.send(text_data=json.dumps(event['payload']))
