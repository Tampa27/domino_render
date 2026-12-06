import json, logging
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from datetime import datetime
from django.db import transaction
from django.db.models import Q
from dominoapp.models import Player, DominoGame
from dominoapp.utils import game_tools
from dominoapp.utils.constants import WSActions
from dominoapp.utils.api_http import RequestValidator
from dominoapp.utils.websocket_utils import send_ws_notification, get_count_key, get_count_and_up, mark_player_online, mark_player_offline, refresh_player_online, check_audio_rate_limit
from dominoapp.connectors.supabase_storage import is_audio_url_from_bucket

logger = logging.getLogger('django')

# ✅ AUDIO: por el socket solo viaja la URL; el archivo se sube por HTTP.
ALLOWED_CODECS = {1, 2}               # 1=Opus, 2=AAC
MAX_AUDIO_DURATION_MS = 15_000        # 15 s
MIN_AUDIO_DURATION_MS = 300           # <300 ms es click/ruido


class GameConsumer(AsyncWebsocketConsumer):
    connected_players = {}  # Mapeo game_id -> { presence_key: num_conexiones } (solo local al worker)

    def get_redis_key(self):
        return f"count_g_{self.game_id}"

    def _presence_key(self):
        """
        Clave de presencia para este socket:
        - Autenticado: 'u:<user_id>' (estable entre reconexiones del mismo user)
        - Anónimo:     'c:<channel_name>' (única por conexión)
        """
        user = getattr(self, "user", None)
        if user is not None and not user.is_anonymous:
            return f"u:{user.id}"
        return f"c:{self.channel_name}"

    async def connect(self):
        self.game_id = int(self.scope['url_route']['kwargs']['game_id'])
        self.room_group_name = f'g_{self.game_id}'

        # ---- 1. Validaciones (sin efectos secundarios) ----
        subprotocols = self.scope.get("subprotocols", [])
        accepted_protocol = "access_token" if "access_token" in subprotocols else None

        try:
            await self.accept(subprotocol=accepted_protocol)
        except Exception as error:
            logger.error(f"Error al aceptar el WS del game {self.game_id}. Error: {error}")
            return

        self.user = self.scope.get("user")

        # ---- 2. Mutar presencia recién ahora ----
        # Estructura: game_id -> { presence_key: num_conexiones }
        self.presence_key = self._presence_key()
        self.connected_players.setdefault(self.game_id, {})
        previous_count = self.connected_players[self.game_id].get(self.presence_key, 0)
        self.connected_players[self.game_id][self.presence_key] = previous_count + 1


        # Unirse al grupo de la mesa
        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )

        # ✅ Primera conexión de este user en esta mesa → marcar online y notificar
        if previous_count == 0 and self.user and not self.user.is_anonymous:
            await self._set_presence(is_online=True)

    async def disconnect(self, close_code):
        room_players = self.connected_players.get(self.game_id)
        key = getattr(self, "presence_key", None)
        is_last_connection = False

        if room_players and key is not None:
            current = room_players.get(key, 0)
            if current <= 1:
                room_players.pop(key, None)
                is_last_connection = True
            else:
                room_players[key] = current - 1

            if not room_players:
                self.connected_players.pop(self.game_id, None)

        await self.channel_layer.group_discard(
            self.room_group_name,
            self.channel_name
        )

        # ✅ Última conexión → borrar de Redis y notificar offline
        if is_last_connection and self.user and not self.user.is_anonymous:
            await self._set_presence(is_online=False)

    async def receive(self, text_data=None, bytes_data=None):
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

            if message_type == WSActions.TILE_MOVED:
                await self.handle_move(data)
            elif message_type == WSActions.CHAT_MESSAGE:
                await self.send_message(data)
            elif message_type == WSActions.AUDIO_MESSAGE:
                await self.handle_audio_url(data)
            elif message_type == WSActions.PLAYER_LEFT:
                await self.exit_game()
            elif message_type == WSActions.PING:
                await self.handle_ping()
            else:
                await self.send_error(f"Tipo de mensaje no soportado: {message_type}")

        except json.JSONDecodeError:
            await self.send_error("Formato JSON inválido")
        except Exception as e:
            logger.error(f"Error en receive del juego. Error: {e}")
            await self.send_error(f"Error interno: {str(e)}")

    async def handle_move(self, data):
        """Maneja un movimiento de ficha"""
        try:
            game_id = self.scope['url_route']['kwargs']['game_id']
            move_tile = data.get('tile')

            if self.user.is_anonymous:
                await self.send_error("El player no está autenticado")
                return

            # ✅ El humano interactuó → renovar presencia (TTL) y notificar si cambió
            await self._set_presence(is_online=True)

            error = await self.perform_move(game_id, self.user.id, move_tile)
            if error:
                await self.send_error(error)
                return

        except Exception as e:
            logger.error(f"No se puede hacer el movimiento, error: {str(e)}")
            await self.send_error(f"Error al procesar movimiento: {str(e)}")

    async def exit_game(self):
        """Saca a un player de una mesa"""
        try:
            game_id = self.scope['url_route']['kwargs']['game_id']

            if self.user.is_anonymous:
                await self.send_error("El player no está autenticado")
                return

            error = await self.perform_exit_game(game_id, self.user.id)
            if error:
                await self.send_error(error)

        except Exception as e:
            logger.error(f"No se puede sacar el player de la mesa, error: {str(e)}")
            await self.send_error(f"Error al sacar al player de la mesa: {str(e)}")

    async def send_message(self, data):
        """Maneja el envio de mensajes a un chat"""
        try:
            if self.user.is_anonymous:
                await self.send_error("El player no está autenticado")
                return

            game_id = self.scope['url_route']['kwargs']['game_id']
            message = data.get('message')

            # ✅ El humano interactuó → renovar presencia (TTL) y notificar si cambió
            await self._set_presence(is_online=True)

            is_valid = RequestValidator.validate_text(message)
            if not is_valid:
                await self.send_error("El mensaje tiene caracteres que no están permitidos.")
                return

            error = await self.perform_send(game_id, self.user.id, message)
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

            player_id = await self._get_player_id()
            if player_id is None:
                await self.send_error("Debe autenticarse para realizar esta acción")
                return
            if not await self._player_in_game(self.game_id, player_id):
                await self.send_error("No tienes permitido enviar audios en esta mesa")
                return

            await self._set_presence(is_online=True)

            if not await database_sync_to_async(check_audio_rate_limit)(str(self.game_id), player_id):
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
                audio_url, folder="tables", scope_id=self.game_id
            ):
                await self.send_error("La URL del audio no es válida")
                return

            count_key = await self._get_count_and_up(self.game_id)
            payload = {
                "a": WSActions.NEW_AUDIO_MESSAGE,   # "NAM"
                "cg": count_key,
                "d": {
                    "p": player_id,
                    "c": codec,
                    "du": duration_ms,
                    "ts": datetime.now().isoformat(),
                    "au": audio_url,
                },
            }

            await database_sync_to_async(send_ws_notification)(
                game_id=self.game_id,
                payload=payload,
            )
        except Exception as e:
            logger.error(f"Error en audio URL mesa {self.game_id}: {e}")
            await self.send_error("No se pudo enviar el audio")

    @database_sync_to_async
    def perform_send(self, game_id, user_id, message):
        try:
            player = Player.objects.get(user__id=user_id)
        except Player.DoesNotExist:
            return "Debe autenticarse para realizar esta acción"

        check_in_game = DominoGame.objects.filter(id=game_id).filter(
            Q(player1__id=player.id) | Q(player2__id=player.id) |
            Q(player3__id=player.id) | Q(player4__id=player.id)
        ).exists()
        if not check_in_game:
            return "No tienes permitido enviar mensajes en esta mesa"
        
        ws_data = {                
            "p": player.id,
            "mg": message
        }

        try:
            count_key = get_count_and_up(game_id)
            transaction.on_commit(lambda ck=count_key: send_ws_notification(
                game_id= game_id,
                payload= {
                    "a": WSActions.NEW_MESSAGE,
                    "cg": ck, # Contador actualizado para sincronización
                    "d": ws_data
                }
            ))
        except Exception as error:
            logger.error(f"Error al enviar el WS en el chat de la mesa {game_id}. Error: {error}")
            return "No se pudo enviar el mensaje, vuelva a intentarlo"

        return None

    @database_sync_to_async
    def perform_move(self, game_id, user_id, move_tile):
        try:
            player = Player.objects.get(user__id=user_id)
        except Player.DoesNotExist:
            return "Debe autenticarse para realizar esta acción"

        return game_tools.move1(game_id, player, move_tile)

    @database_sync_to_async
    def perform_exit_game(self, game_id, user_id):
        try:
            Player.objects.get(user__id=user_id)
        except Player.DoesNotExist:
            return "Debe autenticarse para realizar esta acción"

        return game_tools.exit_game(game_id, user_id)

    async def handle_ping(self):
        """Maneja ping para mantener la conexión viva y renovar TTL de presencia"""
        # ✅ Renovar TTL de presencia (silencioso, sin notificar al grupo)
        if self.user and not self.user.is_anonymous:
            try:
                player_id = await self._get_player_id()
                if player_id:
                    await database_sync_to_async(refresh_player_online)(
                        self.game_id, player_id
                    )
            except Exception as e:
                logger.error(f"Error renovando presencia en ping: {e}")

        await self.send(text_data=json.dumps({
            "a": WSActions.PING,
            "d": {"lt": str(datetime.now())}
        }))

    async def send_error(self, error_message):
        """Envía un mensaje de error al cliente"""
        await self.send(text_data=json.dumps({
            "a": WSActions.ERROR,
            "d": {"mg": error_message}
        }))

    async def game_update(self, event):
        """Envía la actualización al WS (solo JSON)."""
        await self.send(text_data=json.dumps(event['payload']))

    @classmethod
    def get_players_in_games(cls):
        """
        Número total de jugadores ÚNICOS conectados a alguna mesa
        (en este worker). Solo para métricas locales.
        """
        unique_users = set()
        for game_map in cls.connected_players.values():
            unique_users.update(game_map.keys())
        return len(unique_users)

    @classmethod
    def get_game_players_count(cls, game_id=None):
        """
        Número de jugadores ÚNICOS en una mesa específica,
        o en todas las mesas (únicos globales) si game_id es None.
        Solo para métricas locales del worker.
        """
        if game_id is not None:
            return len(cls.connected_players.get(game_id, {}))

        unique_users = set()
        for game_map in cls.connected_players.values():
            unique_users.update(game_map.keys())
        return len(unique_users)

    @database_sync_to_async
    def _get_player_id(self):
        """Obtiene el player.id a partir del user autenticado."""
        try:
            return Player.objects.get(user__id=self.user.id).id
        except Player.DoesNotExist:
            return None

    @database_sync_to_async
    def _player_in_game(self, game_id, player_id):
        """¿El player pertenece a esta mesa? (para validar envío de audio/chat)."""
        if player_id is None:
            return False
        return DominoGame.objects.filter(id=game_id).filter(
            Q(player1__id=player_id) | Q(player2__id=player_id) |
            Q(player3__id=player_id) | Q(player4__id=player_id)
        ).exists()

    @database_sync_to_async
    def _get_count_and_up(self, game_id):
        return get_count_and_up(game_id)

    @database_sync_to_async
    def _apply_presence_redis(self, player_id, is_online):
        """
        Aplica la presencia en Redis y devuelve (changed, count_key).
        - changed: True si hubo transición de estado (offline→online o online→offline).
        """
        if is_online:
            changed = mark_player_online(self.game_id, player_id)  # True si NO existía
        else:
            mark_player_offline(self.game_id, player_id)
            changed = True  # al borrar, siempre notificamos
        
        if changed:
            count_key = get_count_and_up(self.game_id)
        else:
            count_key = get_count_key(self.game_id)
        return changed, count_key

    async def _set_presence(self, is_online: bool):
        """
        Actualiza Redis (con TTL) y notifica al grupo SOLO si hubo cambio.
        """
        try:
            player_id = await self._get_player_id()
            if player_id is None:
                return

            changed, count_key = await self._apply_presence_redis(player_id, is_online)
            if not changed:
                # Ya estaba en ese estado: solo se renovó el TTL, no spameamos al grupo
                return

            payload = {
                "a": WSActions.PLAYER_ONLINE,
                "cg": count_key,
                "d": {
                    "p": player_id,          # id del player
                    "online": is_online,         # booleano de estado
                }
            }

            await self.channel_layer.group_send(
                self.room_group_name,
                {"type": "game_update", "payload": payload}
            )
        except Exception as error:
            logger.error(f"Error al notificar presencia en mesa {self.game_id}. Error: {error}")