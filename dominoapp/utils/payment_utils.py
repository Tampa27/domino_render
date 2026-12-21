import os, logging, math
from datetime import datetime, time
from dominoapp.models import Player, Transaction
from django.utils import timezone
from zoneinfo import ZoneInfo
logger = logging.getLogger('django')

def validate_tranfer(from_user: Player, to_user: Player, amount:int):
    """Verificar si se puede hacer la transferencia o no. Requisitos:\n
    1- El maximo a transferir es de 500 monedas.\n
    2- El minimo a transferir es de 20 monedas.\n
    3- to_user no puede tener mas de 100 monedas.\n
    4- El Maximo de transferencias en un dia es 2.
    
    
    Args:
        from_user (Player): PLayer que envia el dinero
        to_user (Player): PLayer que recive el dinero
        amount (int): Cantidad de monedas a transferir

    Returns:
        _type_: Tuple[bool, str]
    """
    MIN_TRANSFER = os.getenv("MIN_TRANSFER")
    MAX_TRANSFER = os.getenv("MAX_TRANSFER")
    TRANSFER_PER_DAY = os.getenv("TRANSFER_PER_DAY")
    TO_USER_COINS_TRANSFER = os.getenv("TO_USER_COINS_TRANSFER")
    
    # Quitamos restriccion de que el usuario deba tener menos de una cantidad de monedas
    # if to_user.total_coins > int(TO_USER_COINS_TRANSFER):
    #     return False, f"Al usuario que intentas transferir tinene más de {TO_USER_COINS_TRANSFER} monedas."
    
    if amount< int(MIN_TRANSFER):
        return False, f"La transferencia debe ser superior a {MIN_TRANSFER} monedas."
    
    if amount> int(MAX_TRANSFER):
        return False, f"La transferencia no puede exceder las {MAX_TRANSFER} monedas."
    
    to_day = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)
    total_transaction = Transaction.objects.filter(from_user__id = from_user.id, type="tr", time__gte = to_day).count()
    
    if total_transaction >= int(TRANSFER_PER_DAY):
        return False, f"Haz excedido el máximo de {TRANSFER_PER_DAY} transferencias por día."
    
    return True, None

def validate_promotion_movie(player: Player):
    now_utc = timezone.now()  # UTC aware

    # Zona horaria del jugador (con fallback seguro)
    tz_name = getattr(player, "timezone", None) or "UTC"
    try:
        player_tz = ZoneInfo(tz_name)
    except Exception as error:
        logger.error(f"Zona horaria inválida para player {player.id}: {tz_name}. Error: {error}")
        player_tz = ZoneInfo("UTC")

    # 1) Ahora en la zona del jugador
    now_local = now_utc.astimezone(player_tz)

    # 2) Medianoche local del jugador (00:00:00 de hoy en su tz)
    midnight_local = datetime.combine(now_local.date(), time.min, tzinfo=player_tz)

    # 3) Convertir a UTC para comparar con la BD (que guarda UTC)
    midnight_utc = midnight_local.astimezone(ZoneInfo("UTC"))

    transactions_number = Transaction.objects.filter(
        to_user__id=player.id,
        type="pro_mov", 
        time__gte=midnight_utc
        ).count()

    try:
        MAX_PROMOTION_BY_DAY = int(os.getenv("MAX_PROMOTION_BY_DAY", 1))
    except Exception as error:
        logger.error(f"Error en la configuracion del MAXIMO DE PROMOCIONES POR DIA. Error: {error}")
        MAX_PROMOTION_BY_DAY = 1

    if transactions_number >= MAX_PROMOTION_BY_DAY:
        return False, "Supero el número de Promociones permitidas en un día."

    last_transaction = Transaction.objects.filter(
        to_user__id=player.id, type="pro_mov"
    ).order_by("-time").first()

    if last_transaction:
        last_time = last_transaction.time  # UTC aware (auto_now_add => aware)
        try:
            TIME_BETWEEN_PROMOTIONS = int(os.getenv("TIME_BETWEEN_PROMOTIONS", 10))
        except Exception as error:
            logger.error(f"Error en la configuracion del TIEMPO entre PROMOCIONES. Error: {error}")
            TIME_BETWEEN_PROMOTIONS = 10

        # (now - last_time) funciona bien porque ambos son aware (UTC)
        if (now_utc - last_time).total_seconds() < 60 * TIME_BETWEEN_PROMOTIONS:
            return False, f"Debes esperar {TIME_BETWEEN_PROMOTIONS} minutos para recibir otra promoción."

    return True, None

def get_coins_by_country(player: Player)-> int:
    coins = os.getenv("COINS_BY_MARKETIN", 0)
    countries_1 = (os.getenv("COUNTRIES_1", '')).split(",")
    countries_2 = (os.getenv("COUNTRIES_2", '')).split(",")

    if player.country.upper() in countries_1:
        coins = os.getenv("COINS_BY_MARKETIN_COUNTRIES_1", 0)
    elif player.country.upper() in countries_2:
        coins = os.getenv("COINS_BY_MARKETIN_COUNTRIES_2", 0)
    elif player.country.upper() == 'CU':
        coins = os.getenv("COINS_BY_MARKETIN_CUBA", 0)        
    return int(coins)

def custom_round(number):
    """
    Rounds based on the first decimal digit:
    - If the decimal is >= 7 -> rounds up to the next integer
    - If the decimal is < 7  -> rounds down to the previous integer
    """
    integer_part = int(math.floor(number))
    decimal_part = number - integer_part

    if decimal_part >= 0.7:
        return int(math.ceil(number))
    else:
        return integer_part