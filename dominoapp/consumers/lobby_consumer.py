import json, struct, logging, time
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from datetime import datetime
from django.db import transaction
from dominoapp.utils.websocket_utils import async_get_count_lobby_up, get_count_lobby_and_up, send_ws_to_lobby, check_audio_rate_limit
from dominoapp.utils.constants import WSActions
from dominoapp.utils.api_http import RequestValidator
from dominoapp.consumers.games_consumer import GameConsumer
from dominoapp.models import Player

logger = logging.getLogger('django')

# ✅ AUDIO: cabecera binaria [version(1B)][codec(1B)][reserved(2B)][duration_ms(4B)]
AUDIO_HEADER = struct.Struct(">BBHI")
AUDIO_VERSION = 1
CODEC_OPUS = 1
CODEC_AAC = 2
ALLOWED_CODECS = {CODEC_OPUS, CODEC_AAC}

MAX_AUDIO_BYTES = 200 * 1024          # 200 KB (cabe en 256 KB de Daphne con margen)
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
        """Maneja los mensajes recibidos desde la APK (texto JSON o binario de audio)"""
        try:
            # --- AUDIO BINARIO: frame binario puro (sin JSON), cabecera >BBHI + audio ---
            # En WebSocket un frame es o texto o binario, nunca ambos; no se puede exigir
            # text_data y bytes_data en la misma llamada. Antes se hacía json.loads(None).
            if bytes_data is not None and text_data is None:
                await self.handle_audio_binary(bytes_data)
                return

            if text_data is None:
                await self.send_error("Mensaje vacío")
                return
            
            data = json.loads(text_data)
            message_type = data.get('type')
            
            # Manejar diferentes tipos de mensajes
            if message_type == WSActions.CHAT_MESSAGE:
                await self.send_message(data)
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

    # ✅ AUDIO: handler para frame binario
    async def handle_audio_binary(self, raw: bytes):
        """Valida y reenvía un audio efímero a todos los jugadores en el lobby."""
        try:
            # --- auth ---
            if self.user is None or self.user.is_anonymous:
                await self.send_error("El player no está autenticado")
                return

            # --- tamaño y cabecera ---
            if len(raw) < AUDIO_HEADER.size or len(raw) > MAX_AUDIO_BYTES:
                await self.send_error("Audio inválido o demasiado grande")
                return

            version, codec, _res, duration_ms = AUDIO_HEADER.unpack_from(raw, 0)
            if version != AUDIO_VERSION or codec not in ALLOWED_CODECS:
                await self.send_error("Formato de audio no soportado")
                return
            if not (MIN_AUDIO_DURATION_MS <= duration_ms <= MAX_AUDIO_DURATION_MS):
                await self.send_error("Duración de audio inválida (0.3–15 s)")
                return

            audio_bytes = raw[AUDIO_HEADER.size:]
            if len(audio_bytes) > MAX_AUDIO_BYTES:
                await self.send_error("Audio demasiado grande")
                return

            # --- rate limit (en el lobby no hay pertenencia a mesa) ---
            player_name, player_id = await self._get_player_name_and_id()
            if player_id is None:
                await self.send_error("Debe autenticarse para realizar esta acción")
                return

            if not await database_sync_to_async(check_audio_rate_limit)("lobby", player_id):
                await self.send_error("Espera unos segundos antes de enviar otro audio")
                return

            # --- broadcast a todos los del lobby ---
            # `cg` (contador actualizado para sincronización), igual que el resto de mensajes del lobby.
            count_key = await database_sync_to_async(get_count_lobby_and_up)()

            payload = {
                "a": WSActions.NEW_AUDIO_MESSAGE,   # "NAM"
                "cg": count_key,
                "d": {
                    "pn": player_name,
                    "c": codec,                     # 1=Opus, 2=AAC
                    "du": duration_ms,
                    "ts": datetime.now().isoformat(),
                },
            }

            # ✅ Un único evento `lobby_update` mediante send_ws_to_lobby:
            #    notificación `data` + `audio` consecutivo, en el MISMO evento.
            #    `send_ws_to_lobby` es SYNC y usa async_to_sync por dentro
            #    → ejecutar en hilo con database_sync_to_async dentro de async.
            await database_sync_to_async(send_ws_to_lobby)(
                payload=payload,
                audio=audio_bytes,
            )
        except Exception as e:
            logger.error(f"Error en audio binario lobby: {e}")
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
        """
        Envia el mensaje de actualizacion al WS.
        `event['payload']` -> JSON. `event.get('audio')` -> bytes opcionales.
        Si no hay `audio`, solo manda texto. Con `audio`, envía un frame binario
        CONSECUTIVO a la `data`, en el MISMO evento (awaited; dispatch secuencial).
        """
        await self.send(text_data=json.dumps(event['payload']))
        if event.get("audio") is not None:
            await self.send(bytes_data=event["audio"])
