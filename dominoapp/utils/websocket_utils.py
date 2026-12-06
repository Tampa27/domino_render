from channels.layers import get_channel_layer
from asgiref.sync import async_to_sync
from django.conf import settings
from dominoapp.utils.constants import WSActions
import logging, redis

logger = logging.getLogger('django')

# TTL del contador de actualizaciones del lobby (`count_lobby`):
# si en 30 min no se vuelve a actualizar (INCR), Redis lo borra.
COUNT_LOBBY_TTL_SECONDS = 1800  # 30 minutos

def send_ws_notification(game_id, payload, audio=None):
    """
    Envía una notificación `game_update` a la mesa `g_<game_id>`.

    `payload`  -> JSON (json.dumps en `game_update`).
    `audio`    -> bytes de audio OPCIONALES, enviados como frame binario CONSECUTIVO
                  a la `data`, dentro del MISMO evento `game_update`.
                  NO va dentro de `payload` (json.dumps no serializa bytes).

    Backward-compatible: `send_ws_notification(game_id, payload)` → `audio=None`
    → `game_update` solo manda texto, como antes. Si no se envía audio, no cambia nada.
    """
    try:
        channel_layer = get_channel_layer()
                        
        async_to_sync(channel_layer.group_send)(
            f'g_{game_id}',
            {
                "type": "game_update",
                "payload": payload,
                "audio": audio,
            }
        )
    except Exception as e:
        logger.error(f"Error en send_ws_notification: {e}")

def send_ws_to_lobby(payload, audio=None):
    """
    Envía una notificación `lobby_update` al grupo `lobby_group`.

    `payload` -> JSON. `audio` -> bytes opcionales, enviados como frame binario
    CONSECUTIVO a la `data`, en el MISMO evento. Backward-compatible:
    `send_ws_to_lobby(payload)` -> `audio=None` -> solo texto.
    """
    try:
        channel_layer = get_channel_layer()
                        
        async_to_sync(channel_layer.group_send)(
            f'lobby_group',
            {
                "type": "lobby_update",
                "payload": payload,
                "audio": audio
            }
        )
    except Exception as e:
        logger.error(f"Error en send_ws_to_lobby: {e}")

def send_ws_chat_message(chat_id, payload):
    try:
        channel_layer = get_channel_layer()
                        
        async_to_sync(channel_layer.group_send)(
            f'chat_{chat_id}',
            {
                "type": "chat_update",
                "payload": payload
            }
        )
    except Exception as e:
        logger.error(f"Error en send_ws_chat_message: {e}")

def get_count_and_up(game_id:int):
    """
    Obtiene el conteo de actualizaciones y lo incrementa en una mesa de forma síncrona.
    """
    async def _get_count_up():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_g_{game_id}"

            # 1. Obtener la conexión a Redis directamente
            # Usamos la conexión de la capa de canales o una directa para el incremento     
            async with channel_layer.connection(0) as conn:
                # Incrementa una sola vez para toda la sala
                current_count = await conn.incr(redis_key)

                # Configurar expiración de 10 minutos (600 segundos)
                # Cada vez que hay un mensaje, el cronómetro de 10 min se reinicia
                await conn.expire(redis_key, 600)

                return current_count
        except Exception as e:
            logger.error(f"Error en get_count_and_up para mesa {game_id}: {e}", exc_info=True)
            return 0
            
    return async_to_sync(_get_count_up)()

def get_count_key(game_id:int):
    """
    Obtiene el conteo de actualizaciones en una mesa de forma síncrona.
    """
    async def _get_count():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_g_{game_id}"
            
            # 1. Obtener la conexión a Redis directamente
            # Usamos la conexión de la capa de canales
            async with channel_layer.connection(0) as conn:
                redis_key = f"count_g_{game_id}"
                
                # 1. Obtener el valor actual
                val = await conn.get(redis_key)
                
                # 2. Si no existe, devolvemos 0. Si existe, lo convertimos a entero.
                current_count = int(val) if val is not None else 0

                # 3. Refrescar la expiración de 10 minutos
                if val is not None:
                    await conn.expire(redis_key, 600)
                    
                return current_count
        except Exception as e:
            logger.error(f"Error en get_count_key para mesa {game_id}: {e}", exc_info=True)
            return 0
    
    # Ejecutamos la función asíncrona en un entorno síncrono y devolvemos el resultado
    return async_to_sync(_get_count)()

def delete_count_key(game_id):
    """Elimina el contador de la cache."""

    async def _delete_count():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_g_{game_id}"
            
            # 3. Borrar el contador de Redis
            async with channel_layer.connection(0) as conn:
                await conn.delete(redis_key)
                    
                return True
        except Exception as e:
            logger.error(f"Error en delete_key para mesa {game_id}: {e}", exc_info=True)
            return False
    
    # Ejecutamos la función asíncrona en un entorno síncrono y devolvemos el resultado
    return async_to_sync(_delete_count)()

async def async_get_count_lobby_up():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_lobby"

            # 1. Obtener la conexión a Redis directamente
            # Usamos la conexión de la capa de canales o una directa para el incremento     
            async with channel_layer.connection(0) as conn:
                # Incrementa una sola vez para toda la sala
                current_count = await conn.incr(redis_key)

                # Configurar expiración de 30 minutos (1800 segundos)
                # Cada vez que hay una actualización, el cronómetro de 30 min se reinicia.
                # Si en 30 min no se actualiza, Redis borra la llave.
                await conn.expire(redis_key, COUNT_LOBBY_TTL_SECONDS)

                return current_count
        except Exception as e:
            logger.error(f"Error en get_count_lobby_and_up: {e}", exc_info=True)
            return 0

def get_count_lobby_and_up():
    """
    Obtiene el conteo de actualizaciones en el lobby y lo incrementa de forma síncrona.
    """
            
    return async_to_sync(async_get_count_lobby_up)()

def get_count_lobby_key():
    """
    Obtiene el conteo de actualizaciones en una mesa de forma síncrona.
    """
    async def _get_count():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_lobby"
            
            # 1. Obtener la conexión a Redis directamente
            # Usamos la conexión de la capa de canales
            async with channel_layer.connection(0) as conn:                
                # 1. Obtener el valor actual
                val = await conn.get(redis_key)
                
                # 2. Si no existe, devolvemos 0. Si existe, lo convertimos a entero.
                current_count = int(val) if val is not None else 0

                # 3. NO refrescamos el TTL al leer: la expiración de 30 min
                #    cuenta desde la última ACTUALIZACIÓN (INCR), no desde la última lectura.
                    
                return current_count
        except Exception as e:
            logger.error(f"Error en get_count_lobby_key: {e}", exc_info=True)
            return 0
    
    # Ejecutamos la función asíncrona en un entorno síncrono y devolvemos el resultado
    return async_to_sync(_get_count)()

def get_count_and_up_chat_key(chat_id:str):
    """
    Obtiene el conteo de actualizaciones y lo incrementa en un chat de forma síncrona.
    """
    async def _get_count_up():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_chat_{chat_id}"

            # 1. Obtener la conexión a Redis directamente
            # Usamos la conexión de la capa de canales o una directa para el incremento     
            async with channel_layer.connection(0) as conn:
                # Incrementa una sola vez para toda la sala
                current_count = await conn.incr(redis_key)

                # Configurar expiración de 10 minutos (600 segundos)
                # Cada vez que hay un mensaje, el cronómetro de 10 min se reinicia
                await conn.expire(redis_key, 600)

                return current_count
        except Exception as e:
            logger.error(f"Error en get_count_and_up para mesa {chat_id}: {e}", exc_info=True)
            return 0
            
    return async_to_sync(_get_count_up)()

def get_count_chat_key(chat_id:str):
    """
    Obtiene el conteo de actualizaciones en un chat de forma síncrona.
    """
    async def _get_count():
        try:
            channel_layer = get_channel_layer()
            redis_key = f"count_chat_{chat_id}"
            
            # 1. Obtener la conexión a Redis directamente
            # Usamos la conexión de la capa de canales
            async with channel_layer.connection(0) as conn:
                redis_key = f"count_chat_{chat_id}"
                
                # 1. Obtener el valor actual
                val = await conn.get(redis_key)
                
                # 2. Si no existe, devolvemos 0. Si existe, lo convertimos a entero.
                current_count = int(val) if val is not None else 0

                # 3. Refrescar la expiración de 10 minutos
                if val is not None:
                    await conn.expire(redis_key, 600)
                    
                return current_count
        except Exception as e:
            logger.error(f"Error en get_count_chat_key para chat {chat_id}: {e}", exc_info=True)
            return 0
    
    # Ejecutamos la función asíncrona en un entorno síncrono y devolvemos el resultado
    return async_to_sync(_get_count)()

PRESENCE_TTL = 40  # segundos (debe ser > intervalo de ping del cliente)

_redis_client = None

def _get_redis():
    global _redis_client
    if _redis_client is None:
        _redis_client = redis.from_url(settings.CELERY_BROKER_URL, decode_responses=True)
    return _redis_client

AUDIO_RATE_LIMIT_SECONDS = 3  # 1 audio cada 3 s por jugador

def check_audio_rate_limit(scope_key: str, player_id: int, seconds: int = AUDIO_RATE_LIMIT_SECONDS) -> bool:
    """
    1 audio cada `seconds` por jugador (Redis SET NX EX).

    `scope_key` separa el límite por sala: clave `audio_rl:<scope_key>:<player_id>`.
    En una mesa pasar el game_id (p. ej. str(game_id)); en el lobby un valor fijo
    como 'lobby'.

    Devuelve True si se permite el audio, False si hay que esperar.
    Fail-open: devuelve True si Redis falla (no bloquear audio).

    Función síncrona; desde código async usar `database_sync_to_async`.
    """
    try:
        r = _get_redis()
        key = f"audio_rl:{scope_key}:{player_id}"
        return bool(r.set(key, "1", ex=seconds, nx=True))
    except Exception as e:
        logger.error(f"check_audio_rate_limit error: {e}")
        return True  # fail-open: no bloquear audio si Redis falla

def _online_key(game_id: int, player_id: int) -> str:
    return f"game:{int(game_id)}:online:p{int(player_id)}"

def mark_player_online(game_id: int, player_id: int) -> bool:
    """
    Renueva la presencia con TTL.
    Devuelve True si la key NO existía (transición offline→online).

    En el caso normal (jugador ya online) solo se envía un EXPIRE.
    El SET se ejecuta únicamente cuando la key no existe.
    """
    try:
        r = _get_redis()
        key = _online_key(game_id, player_id)

        # Camino rápido: ya estaba online, solo renovamos el TTL.
        if r.expire(key, PRESENCE_TTL):
            return False

        # Primera conexión (o key expirada): crear con SET NX para evitar
        # que dos workers notifiquen la misma transición a la vez.
        return bool(r.set(key, "1", ex=PRESENCE_TTL, nx=True))
    except Exception as e:
        logger.error(f"mark_player_online error: {e}")
        return False

def refresh_player_online(game_id: int, player_id: int):
    """Solo renueva el TTL (para ping)."""
    try:
        _get_redis().expire(_online_key(game_id, player_id), PRESENCE_TTL)
    except Exception as e:
        logger.error(f"refresh_player_online error: {e}")

def mark_player_offline(game_id: int, player_id: int):
    try:
        _get_redis().delete(_online_key(game_id, player_id))
    except Exception as e:
        logger.error(f"mark_player_offline error: {e}")

def is_player_online(game_id: int, player_id: int) -> bool:
    try:
        return bool(_get_redis().exists(_online_key(game_id, player_id)))
    except Exception as e:
        logger.error(f"is_player_online error: {e}")
        return False

def get_online_players(game_id: int, player_ids) -> set:
    """
    Devuelve el subconjunto de `player_ids` que está online en la mesa.

    Usa un pipeline de EXISTS (O(1) por jugador) en lugar de recorrer todo
    el keyspace con SCAN. El coste depende solo de los jugadores consultados,
    no del número total de claves de Redis.
    """
    player_ids = list(player_ids)
    if not player_ids:
        return set()

    try:
        r = _get_redis()
        pipe = r.pipeline(transaction=False)
        for player_id in player_ids:
            pipe.exists(_online_key(game_id, player_id))
        results = pipe.execute()
        return {
            int(player_id)
            for player_id, online in zip(player_ids, results)
            if online
        }
    except Exception as e:
        logger.error(f"get_online_players error: {e}")
        return set()

def notify_player_presence(game_id: int, player_id: int, is_online: bool) -> bool:
    """
    Actualiza la presencia del jugador en Redis (con TTL) y notifica al grupo
    de la mesa SOLO si hubo transición de estado.

    - is_online=True  : offline → online
    - is_online=False : online  → offline

    Devuelve True si se notificó al grupo, False si no hubo cambio.

    Replica la lógica de GameConsumer._set_presence() pero desde código síncrono.
    Seguro en multi-worker porque usa Redis como fuente de verdad.
    """
    try:
        if is_online:
            # mark_player_online devuelve True si la key NO existía (offline→online)
            changed = mark_player_online(game_id, player_id)
        else:
            # offline: solo notificamos si realmente estaba online
            # was_online = is_player_online(game_id, player_id)  ## Vamos a notificar siempre para evitar perdida de informacion
            mark_player_offline(game_id, player_id)
            # changed = was_online    ## Vamos a notificar siempre para evitar perdida de informacion
        
        # count_key = get_count_and_up(game_id) if changed else get_count_key(game_id)   ## Vamos a notificar siempre para evitar perdida de informacion
        count_key = get_count_and_up(game_id)

        # if not changed:
        #     return False

        payload = {
            "a": WSActions.PLAYER_ONLINE,
            "cg": count_key,
            "d": {
                "p": player_id,
                "online": is_online,
            }
        }

        send_ws_notification(game_id=game_id, payload=payload)
        return True

    except Exception as error:
        logger.error(
            f"Error en notify_player_presence mesa {game_id}, player {player_id}, "
            f"online={is_online}: {error}"
        )
        return False