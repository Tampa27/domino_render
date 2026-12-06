from rest_framework import status, serializers
from rest_framework.response import Response
from django.utils import timezone
from datetime import timedelta
from django.db.models import Q, Count, F, Case, Value, When,IntegerField
from django.db.models.functions import Coalesce
from django.db.utils import DatabaseError
from django.db import transaction
from dominoapp.models import Player, DominoGame, AppVersion, BlockPlayer, Round, Tournament
from dominoapp.serializers import ListGameSerializer, GameSerializer, PlayerGameSerializer, PlayerOnListGameSerializer, GameValidateCreateSerializer
from dominoapp.utils import game_tools
from dominoapp.utils.async_task_helper import safe_async_task
from dominoapp.tasks import async_update_player_presence
from dominoapp.utils.websocket_utils import send_ws_notification, send_ws_to_lobby, get_count_key, delete_count_key, get_count_and_up, get_count_lobby_and_up, \
    get_count_lobby_key, get_online_players
from dominoapp.utils.constants import WSActions
from dominoapp.utils.cache_tools import is_table_modification_locked
from dominoapp.utils.fcm_message import FCMNOTIFICATION
from dominoapp.utils.constants import ApiConstants
from dominoapp.utils.transactions import create_game_transactions
import logging, os
logger = logging.getLogger('django')


class GameService:

    @staticmethod
    def process_list(request, queryset):
    
        # 1. Usar select_related para traer al User de una vez si el Serializer lo necesita
        # NO usar select_for_update aquí.
        player = Player.objects.filter(user_id=request.user.id).first()
        
        if not player:
            return Response({'status': 'error', "message": "Jugador no encontrado."}, status=404)

        # 2. ACTUALIZACIÓN ASÍNCRONA O ATÓMICA SIN BLOQUEO
        # Solo actualizamos si ha pasado un tiempo prudencial (ej. 1 minuto) 
        # o usamos .update() directamente para evitar el overhead de .save()
        if player.lastTimeInSystem + timedelta(seconds = 10) < timezone.now():
            try:
                safe_async_task(
                    async_update_player_presence,
                    player_data = {
                        'id': player.id,
                        'inactive_player': False,
                        'send_delete_email': False,
                        'lastTimeInSystem': timezone.now().isoformat()
                    }
                )
            except Exception as e:
                logger.error(f"Error lanzando async task para actualizar presencia del jugador: {e}")

        # 3. Verificación de bloqueo más directa
        if BlockPlayer.objects.filter(player_blocked=player).exists():
            return Response({'status': 'error', "message": "Este usuario está bloqueado, contacte con soporte."}, status=status.HTTP_409_CONFLICT)
        
        player_data = PlayerOnListGameSerializer(player).data
        
        # 4. Manejo de versión de app (evitamos try/except genérico que es lento)
        app_version = request.query_params.get('app_version')
        app_version_obj = AppVersion.objects.filter(version=app_version).first()
        need_update = app_version_obj.need_update if app_version_obj else False

        ### Para cuando cambiemos la forma de comprobar que version actualizar
        # if app_version is not None:            
        #     app_version_new = AppVersion.objects.filter(need_update=False).order_by("-id").last()
        #     if app_version_new is not None:
        #         logger.error(f"app_version: {app_version} ({type(app_version)}), app_version_new: {app_version_new.version} ({type(app_version_new.version)}), need_update: {app_version<app_version_new.version}")
                
        if need_update:
            return Response({
                'status': 'success', 
                "games": [], 
                "player": player_data, 
                "game_id": -1, 
                "update": True
            }, status=status.HTTP_200_OK)

        # 5. Optimización de consulta de juegos
        # Filtramos los juegos activos del jugador
        active_games = DominoGame.objects.filter(
            Q(player1=player) | Q(player2=player) | Q(player3=player) | Q(player4=player)
        )
        
        # Usamos el queryset original si no hay juegos activos, o el filtrado por alias
        game_id = -1
        alias = request.query_params.get('alias')
        
        # Si el jugador ya está en juegos, priorizamos esos
        if active_games.exists():
            target_games = active_games
            game_id = target_games.first().id
        else:
            # Si no está en juegos, usamos el queryset base (posiblemente juegos disponibles)
            target_games = queryset
            if alias:
                target_games = target_games.filter(
                    Q(player1__alias=alias) | Q(player2__alias=alias) | 
                    Q(player3__alias=alias) | Q(player4__alias=alias)
                )
        
        target_games = target_games.select_related(
            'rules',
            'player1__user', 'player2__user', 'player3__user', 'player4__user',
            'tournament',
        ).annotate(
            num_players=Coalesce(
                Case(
                    When(player1__isnull=False, then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                Value(0),
            ) + Coalesce(
                Case(
                    When(player2__isnull=False, then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                Value(0),
            ) + Coalesce(
                Case(
                    When(player3__isnull=False, then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                Value(0),
            ) + Coalesce(
                Case(
                    When(player4__isnull=False, then=Value(1)),
                    default=Value(0),
                    output_field=IntegerField(),
                ),
                Value(0),
            )
        ).order_by(
            Case(
                When(num_players=1, then=Value(0)),
                When(num_players=2, then=Value(1)),
                When(num_players=3, then=Value(2)),
                When(num_players=4, then=Value(3)),
                When(num_players=0, then=Value(4)),
                default=Value(5),
                output_field=IntegerField(),
            ),
            '-start_time'  # orden secundario para consistencia
        )
        serializer = ListGameSerializer(target_games, many=True)
        
        ultimo_torneo = Tournament.objects.filter(status='tf').order_by('-end_at').first()
        winner_tournament = []
        if ultimo_torneo and ultimo_torneo.place_content_type.model == "pair":
            if ultimo_torneo.first_place:
                pair = ultimo_torneo.first_place
                winner_data = {
                    "name": pair.player1.name,
                    "url_photo": pair.player1.photo_url
                    }
                winner_tournament.append(winner_data)
                winner_data = {
                    "name": pair.player2.name,
                    "url_photo": pair.player2.photo_url
                    }
                winner_tournament.append(winner_data)
        elif ultimo_torneo and ultimo_torneo.place_content_type.model == "player":
            if ultimo_torneo.first_place:
                winner_player  = ultimo_torneo.first_place
                winner_data = {
                    "name": winner_player.name,
                    "url_photo": winner_player.photo_url
                    }
                winner_tournament.append(winner_data)

        active_tournament = Tournament.objects.filter(
                            active=True,
                            status='wt'  # 'wt' representa WAITING_PLAYERS según tus constantes
                        ).annotate(
                            total_registrados=Count('player_list')
                        ).filter(
                            total_registrados__lt=F('max_player')  # __lt significa "menor que" (< max_player)
                        ).count()

        return Response({
            'status': 'success',
            "games": serializer.data,
            "player": player_data,
            "game_id": game_id,
            "winner_tournament": winner_tournament,
            "active_tournament": active_tournament,
            "count_g": get_count_lobby_key(),
            "update": False
        }, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_retrieve(request, game_id):
        # 1. Traemos el juego y sus jugadores en una SOLA consulta usando select_related
        # Esto evita que al acceder a game.player1 se haga otra consulta a la DB.
        try:
            game = DominoGame.objects.select_related(
                'player1', 'player2', 'player3', 'player4'
            ).get(id=game_id)
        except DominoGame.DoesNotExist:
            return Response(
            
                {"status": "error", "message": "game not found"}, 
                status=status.HTTP_404_NOT_FOUND
            )

        # 2. Actualizar el timestamp del jugador de forma eficiente
        # Solo si el usuario está autenticado
        if request.user.is_authenticated:
            try:
                # Usamos select_for_update con nowait=True en un bloque atómico pequeño
                # para intentar "marcar" al jugador. Si está bloqueado, saltamos al except.
                player_request = Player.objects.get(
                        user_id=request.user.id
                    )
                if player_request.lastTimeInSystem + timedelta(seconds = 10) < timezone.now():
                    try:
                        safe_async_task(
                            async_update_player_presence,
                            player_data = {
                                'id': player_request.id,
                                'lastTimeInSystem': timezone.now().isoformat()
                            }
                        )
                    except Exception as e:
                        logger.error(f"Error lanzando async task para actualizar presencia del jugador: {e}")
            except DatabaseError:
                # Si el jugador está bloqueado (moviendo ficha), ignoramos la actualización
                # del timestamp para esta petición de "retrieve". 
                # No pasa nada, porque la transacción del movimiento actualizará el tiempo después.
                pass

        # 3. Serializar el juego
        game_data = GameSerializer(game).data

        # 4. Construir la lista de jugadores filtrando los None de forma elegante
        players = [p for p in [game.player1, game.player2, game.player3, game.player4] if p is not None]
        players_data = PlayerGameSerializer(players, many=True).data

        game_data["count_g"]= get_count_key(game_id)  # Obtenemos el contador actual de esta mesa]  

        online_ids = get_online_players(game_id, [p.id for p in players])
        for p_data in players_data:
            p_data["online"] = p_data["id"] in online_ids

        return Response({
            'status': 'success', 
            "game": game_data,
            "players": players_data
        }, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_create(request):
        
        player1 = Player.objects.get(user__id= request.user.id)
        check_others_game = DominoGame.objects.filter(
            Q(player1__id = player1.id)|
            Q(player2__id = player1.id)|
            Q(player3__id = player1.id)|
            Q(player4__id = player1.id)
        ).exists()

        if check_others_game:
            return Response({'status': 'error',"message":"the player is play other game"}, status=status.HTTP_409_CONFLICT)

        if player1.registered_in_tournament and player1.registered_in_tournament.start_at - timedelta(minutes=30) <= timezone.now():
            return Response({'status': 'error',"message":"El torneo comenzará en menos de 30 minutos."}, status=status.HTTP_409_CONFLICT)

        if player1.play_tournament:
            return Response({'status': 'error',"message":"Estas jugando en un torneo."}, status=status.HTTP_409_CONFLICT)

        max_coins = request.data.get("max_coins", 0)
        variant = request.data.get("variant", "d6")
        perpoint = request.data.get("perPoints", False)
        payPassValue = request.data.get("payPassValue", 0)
        payWinValue = request.data.get("payWinValue", 0)
        payMatchValue = request.data.get("payMatchValue", 0)

        min_coins = game_tools.min_coins(variant, perpoint, payMatchValue, payWinValue, payPassValue)

        if max_coins > 0 and payWinValue > 0 and max_coins < payWinValue:
            return Response({'status': 'error',"message":f"La apuesta mínima debe ser mayor o igual a {payWinValue} monedas."}, status=status.HTTP_409_CONFLICT)
        
        now = timezone.now()
        player1.tiles = ""
        player1.inactive_player = False
        player1.lastTimeInSystem = now
        player1.lastTimeInGame = now
        player1.save(update_fields=["tiles", "inactive_player", "lastTimeInSystem", "lastTimeInGame"])
        
        data = request.data.copy()
        data["lastTime1"] = now
        data["player1"] = player1.id
        
        game_serializer = GameValidateCreateSerializer(data = data)
        try:
            game_serializer.is_valid(raise_exception=True)
            game: DominoGame =  game_serializer.save()
            if not game_tools.ready_to_play(game,player1):
                players = game_tools.playersCount(game)
                game_tools.exitPlayer(game,player1,players,len(players))
    
                delete_count_key(game.id)
                return Response({"status": "error", "message": "No tienes suficientes monedas para crear esta mesa"}, status=status.HTTP_409_CONFLICT)
                        
        except serializers.ValidationError as e:
            return Response(
                {'status': 'error', 'message': 'Invalid data', 'errors': e.detail},
                status=400
            )
        except Exception as error:
            return Response({'status': 'error', "message":"Something is wrong at save game"}, status=409)

        game_tools.updateLastPlayerTime(game,player1.alias)

        try:
            count_key = get_count_lobby_and_up()
            transaction.on_commit(lambda ck=count_key: send_ws_to_lobby(
                payload={
                    "a": WSActions.NEW_GAME,
                    "cg": ck,
                    "d": {
                        "gn": game.table_no,
                        "st": game.status,
                        "gid": game.id,
                        "inPairs": game.inPairs,
                        "privated": game_serializer.data.get("is_privated", False),
                        "maxScore": game.maxScore,
                        "max_coins": game.max_coins,
                        "max_datas": game.max_datas,
                        "number_player": game_serializer.data.get("number_player", 0),
                        "password": game.password,
                        "payMatchValue": game.payMatchValue,
                        "payPassValue": game.payPassValue,
                        "payWinValue": game.payWinValue,
                        "perPoints": game.perPoints,
                        "variant": game.variant
                    } 
                }
            ))
        except Exception as error:
            logger.error(f"Error enviando el ws del lobby en el create game. Error: {error}")

        game_response = GameSerializer(game)
        return Response({'status': 'success', "game":game_response.data}, status=200)

    @staticmethod
    def process_create_v2(request):
        
        player1 = Player.objects.get(user__id= request.user.id)
        check_others_game = DominoGame.objects.filter(
            Q(player1__id = player1.id)|
            Q(player2__id = player1.id)|
            Q(player3__id = player1.id)|
            Q(player4__id = player1.id)
        ).exists()

        if check_others_game:
            return Response({'status': 'error',"message":"the player is play other game"}, status=status.HTTP_409_CONFLICT)

        if player1.registered_in_tournament and player1.registered_in_tournament.start_at - timedelta(minutes=30) <= timezone.now():
            return Response({'status': 'error',"message":"El torneo comenzará en menos de 30 minutos."}, status=status.HTTP_409_CONFLICT)

        if player1.play_tournament:
            return Response({'status': 'error',"message":"Estas jugando en un torneo."}, status=status.HTTP_409_CONFLICT)

        max_coins = request.data.get("max_coins", 0)
        variant = request.data.get("variant", "d6")
        perpoint = request.data.get("perPoints", False)
        payPassValue = request.data.get("payPassValue", 0)
        payWinValue = request.data.get("payWinValue", 0)
        payMatchValue = request.data.get("payMatchValue", 0)

        min_coins = game_tools.min_coins(variant, perpoint, payMatchValue, payWinValue, payPassValue)

        if max_coins > 0 and payWinValue > 0 and max_coins < payWinValue:
            return Response({'status': 'error',"message":f"La apuesta mínima debe ser mayor o igual a {payWinValue} monedas."}, status=status.HTTP_409_CONFLICT)

        try:
            coins_to_create_game = int(os.getenv("COINS_TO_CREATE_GAME", 0))
        except Exception as error:
            logger.error(f"No se configuro en las variables de entorno las monedas a cobrar para crear una mesa. Error: {error}")
            coins_to_create_game = 0

        if player1.total_coins < (min_coins + coins_to_create_game):
            return Response({"status": "error", "message": "No tienes suficientes monedas para crear esta mesa"}, status=status.HTTP_409_CONFLICT)
        
        now = timezone.now()
        player1.tiles = ""
        player1.inactive_player = False
        player1.lastTimeInSystem = now
        player1.lastTimeInGame = now
        player1.save(update_fields=["tiles", "inactive_player", "lastTimeInSystem", "lastTimeInGame"])
        
        data = request.data.copy()
        data["lastTime1"] = now
        data["player1"] = player1.id
        
        game_serializer = GameValidateCreateSerializer(data = data)
        try:
            with transaction.atomic():
                game_serializer.is_valid(raise_exception=True)
                game: DominoGame =  game_serializer.save()
                if not game_tools.ready_to_play(game,player1):
                    players = game_tools.playersCount(game)
                    game_tools.exitPlayer(game,player1,players,len(players))
        
                    delete_count_key(game.id)
                    return Response({"status": "error", "message": "No tienes suficientes monedas para crear esta mesa"}, status=status.HTTP_409_CONFLICT)

                player1.earned_coins -= coins_to_create_game                
                if player1.earned_coins<0:
                    player1.recharged_coins += player1.earned_coins
                    player1.earned_coins = 0
                player1.save(update_fields=['earned_coins', 'recharged_coins'])

                create_game_transactions(
                    amount=coins_to_create_game,
                    game=game,
                    from_user= player1,
                    status="cp",
                    descriptions=f"Por crear la mesa numero {game.table_no}, con id: {game.id}"
                    )

        except serializers.ValidationError as e:
            return Response(
                {'status': 'error', 'message': 'Invalid data', 'errors': e.detail},
                status=400
            )
        except Exception as error:
            return Response({'status': 'error', "message":"Something is wrong at save game"}, status=409)

        game_tools.updateLastPlayerTime(game,player1.alias)

        try:
            count_key = get_count_lobby_and_up()
            transaction.on_commit(lambda ck=count_key: send_ws_to_lobby(
                payload={
                    "a": WSActions.NEW_GAME,
                    "cg": ck,
                    "d": {
                        "gn": game.table_no,
                        "st": game.status,
                        "gid": game.id,
                        "inPairs": game.inPairs,
                        "privated": game_serializer.data.get("is_privated", False),
                        "maxScore": game.maxScore,
                        "max_coins": game.max_coins,
                        "max_datas": game.max_datas,
                        "number_player": game_serializer.data.get("number_player", 0),
                        "password": game.password,
                        "payMatchValue": game.payMatchValue,
                        "payPassValue": game.payPassValue,
                        "payWinValue": game.payWinValue,
                        "perPoints": game.perPoints,
                        "variant": game.variant
                    } 
                }
            ))
        except Exception as error:
            logger.error(f"Error enviando el ws del lobby en el create game. Error: {error}")

        game_response = GameSerializer(game)
        return Response({'status': 'success', "game":game_response.data}, status=200)
    
    
    @staticmethod
    def process_join(request, game_id):
        try:
            if is_table_modification_locked(game_id):
                return Response({
                    'status': 'error', 
                    'message': 'La mesa se está reiniciando. Inténtalo de nuevo en unos segundos.'
                }, status=status.HTTP_423_LOCKED)
            
            with transaction.atomic():
                # 1. Bloqueamos la mesa y traemos los datos de los jugadores en un JOIN
                # Usamos select_related para traerlos en una sola consulta y bloquearlos con 'of'
                try:
                    game = DominoGame.objects.select_related(
                        'player1', 'player2', 'player3', 'player4'
                    ).select_for_update(of=('self',), nowait=True).get(id=game_id)
                except DominoGame.DoesNotExist:
                    return Response({"status":'error',"message":"Mesa no encontrada."}, status=status.HTTP_404_NOT_FOUND)

                # 2. Bloqueamos al jugador que intenta unirse (el "peticionario")
                try:
                    player = Player.objects.select_for_update(nowait=True).get(user__id=request.user.id)
                except:
                    return Response({"status":'error',"message":"No se pudo actualizar el player."}, status=status.HTTP_404_NOT_FOUND)
                now = timezone.now()
                                
                # 3. Validaciones de negocio (Ahora son seguras porque nadie puede cambiar al player ni a la mesa)
                check_others_game = DominoGame.objects.filter(
                    Q(player1__id=player.id) |
                    Q(player2__id=player.id) |
                    Q(player3__id=player.id) |
                    Q(player4__id=player.id)
                ).exclude(id=game_id).exists()
                if check_others_game:
                    return Response({'status': 'error', "message": "Ya estas jugando en otra mesa."}, status=status.HTTP_409_CONFLICT)
        
                game_in_round = Round.objects.filter(game_list__id = game.id).exists()
                if not game_in_round and player.registered_in_tournament:
                    tournament = player.registered_in_tournament
                    if tournament.start_at - timedelta(minutes=15) <= timezone.now() and timezone.now() < tournament.start_at + timedelta(minutes=5):
                        return Response({'status': 'error',"message":"Estás participando en un torneo que comenzará en menos de 15 minutos."}, status=status.HTTP_409_CONFLICT)

                if player.play_tournament and not game_in_round:
                    return Response({'status': 'error',"message":"Estás participando en un torneo."}, status=status.HTTP_409_CONFLICT)
                        
                if not game_tools.ready_to_play(game, player):
                    return Response({"status":'error',"message":"Monedas insuficientes."},status=status.HTTP_409_CONFLICT)
        
                is_in_game,players_in_game = game_tools.checkPlayerJoined(player,game)
                
                slot_assigned = False
                if not is_in_game:
                    # Buscar el primer slot libre                    
                    for i in range(4):
                        attr = f'player{i+1}'
                        if getattr(game, attr) is None:
                            setattr(game, attr, player)
                            players_in_game.append(player)
                            slot_assigned = True
                            break
                
                    if not slot_assigned:
                        return Response({'status': 'error', "message": "Mesa llena."}, status=status.HTTP_409_CONFLICT)

                # 4. Actualización de Estado de la Mesa
                if slot_assigned:
                    num_players = len(players_in_game)
                    if game.inPairs:
                        game.status = "ready" if num_players == 4 and game.status == "wt" else "wt"
                    else:
                        if num_players >= 2 and game.status not in ["ru", "fi", "fg"]:
                            game.status = "ready"
                        elif num_players < 2:
                            game.status = "wt"
                    
                    game.save(update_fields=["status", "player1", "player2", "player3", "player4"])
                    
                    try:
                        count_key = get_count_and_up(game.id)
                        transaction.on_commit(lambda ck=count_key: send_ws_notification(
                            game_id= game.id,
                            payload={
                                "a": WSActions.PLAYER_JOINED,
                                "cg": ck,
                                "d": {
                                    "st": game.status,
                                    "p": player.id,
                                    "pn": player.name,
                                    "pa": player.alias,
                                    "pc": player.total_coins,
                                    "pp": player.photo_url,
                                    "pi": player.isPlaying
                                }
                            }
                        ))
                    except Exception as error:
                        logger.error(f"Error al enviar el WS en el join. Error: {error}")

                    if game.rules is None and game.tournament is None:
                        try:
                            count_key = get_count_lobby_and_up()
                            transaction.on_commit(lambda ck=count_key: send_ws_to_lobby(
                                payload={
                                    "a": WSActions.GAME_UPDATE,
                                    "cg": ck,
                                    "d": {
                                        "gid": game.id,
                                        "st": game.status,
                                        "number_player": game.count_players
                                    } 
                                }
                            ))
                        except Exception as error:
                            logger.error(f"Error enviando el ws del lobby en el join. Error: {error}")

                    if game.status=='ready':
                        try:
                            if game.player1:
                                message = "Tienes un rival esperando por jugar. Entra y dale comenzar a la partida."
                                if game.inPairs:
                                    message = "La mesa está completa. Entra y dale comenzar a la partida."
                                FCMNOTIFICATION.send_fcm_message(
                                    user=game.player1.user,
                                    title= "¡A jugar dominó!",
                                    body=message,
                                    data={
                                        "game_id": str(game.id),
                                        "type": ApiConstants.FCMType.JOINED.value[0]
                                    }
                                    )
                        except Exception as error:
                            logging.error(f"Error enviando el FCM de notificacion de inicio de juego. Error: {error}")

                player.inactive_player = False
                player.send_delete_email = False
                player.lastTimeInSystem = now
                player.lastTimeInGame = now
                if game.status in ["wt", "ready"]:
                    player.tiles = "" # Limpiar fichas si el juego no ha empezado
                
                player.save(update_fields=["inactive_player", "send_delete_email", "lastTimeInSystem", "lastTimeInGame", "tiles"])                
                
                serializerGame = GameSerializer(game)
                playerSerializer = PlayerGameSerializer(players_in_game,many=True)
                return Response({'status': 'success', "game":serializerGame.data,"players":playerSerializer.data}, status=200)
                
        except DatabaseError as error:
            # Si alguien más tiene el candado y usamos nowait=True (opcional) 
            # o hay un error de colisión de DB.
            return Response({'status': 'error', "message": "La mesa está ocupada en este momento."}, status=status.HTTP_409_CONFLICT)
        except Exception as e:
            return Response({'status': 'error', "message": "Algo salio mal, vuelva a intentar."}, status=status.HTTP_409_CONFLICT)
        
    @staticmethod
    def process_start(game_id):
        try:
            with transaction.atomic():
                # 2. Bloqueamos la mesa y traemos los datos de los jugadores en un JOIN
                try:
                    game = DominoGame.objects.select_related(
                        'player1', 'player2', 'player3', 'player4'
                    ).select_for_update(of=('self',), nowait=True).get(id=game_id)
                except DominoGame.DoesNotExist:
                    return Response({"status":'error',"message":"Mesa no encontrada."}, status=status.HTTP_404_NOT_FOUND)

                if game.in_tournament:
                    return Response({"status":'error',"message":"No está permitida realizar esta operación."}, status=status.HTTP_409_CONFLICT)
                
                # 3. Bloqueamos a los jugadores que YA están sentados de forma independiente
                # Esto evita el error de PostgreSQL
                player_ids = [pid for pid in [game.player1_id, game.player2_id, game.player3_id, game.player4_id] if pid]
                if player_ids:
                    # Al hacer list() forzamos la ejecución del select_for_update en la DB
                    locked_players  = list(Player.objects.select_for_update(nowait=True).filter(id__in=player_ids))
                    if len(locked_players) < len(player_ids):
                        # Alguien más está tocando a un jugador, mejor salir y reintentar en 7 seg
                        return Response(data={"status":"error","message":"No se pudieron bloquear a todos los jugadores"}, status=status.HTTP_409_CONFLICT)

                # IMPORTANTE: Según tu lógica, el juego solo arranca si NO está en "wt" (waiting)
                if game.status in ['ready', 'fg', 'fi']:
                    # 3. Obtenemos los jugadores bloqueados directamente desde la instancia 'game'
                    players = game_tools.playersCount(game)
                    
                    # 4. Verificación de "Ready to Play" y limpieza
                    # Como los jugadores están bloqueados, nadie puede "gastar sus monedas" 
                    # en otra mesa mientras hacemos este bucle.
                    change_players_list = False
                    for player in players:
                        if not game_tools.ready_to_play(game, player):
                            # Esta función debe actualizar game.playerX = None
                            change_players_list = game_tools.exitPlayer(game, player, players, len(players))
                    
                    # 5. Re-validamos la cantidad de jugadores después de las posibles salidas
                    if change_players_list:
                        players = game_tools.playersCount(game)
                        if len(players) == 0:
                            delete_count_key(game.id)
                    
                    if (game.inPairs and len(players) < 4) or len(players) < 2:
                        return Response({"status": 'error', "message": "No hay players suficientes para jugar esta partida."}, status=status.HTTP_409_CONFLICT)
                    
                    # 6. Comenzar el juego (repartir fichas, cambiar status a 'ru')
                    # startGame1 ahora es seguro porque tiene el candado de los 4 players y la mesa
                    game_tools.startGame1(game, players)
                    try:
                        count_key = get_count_and_up(game.id)
                        transaction.on_commit(lambda ck=count_key: send_ws_notification(
                            game_id= game.id,
                            payload={
                                "a": WSActions.GAME_STARTED,
                                "cg": ck,
                                "d": {
                                    "st": game.status,
                                    "r" : game.rounds,
                                    "np": game.next_player,
                                    "w": game.winner,
                                    "str": game.starter,
                                    "ps": [{"pi": p.isPlaying, "ts": p.tiles} for p in players]
                                } 
                            }
                        ))
                    except Exception as error:
                        logger.error(f"Error enviando el ws en el Start. Error: {error}")

                    # Serialización
                    serializerGame = GameSerializer(game)
                    playerSerializer = PlayerGameSerializer(players, many=True)

                    
                    return Response({'status': 'success', "game":serializerGame.data,"players":playerSerializer.data}, status=200)
            # Si el status no es correcto significa que aún no cumple requisitos para iniciar
            return Response ({'status': 'error', "message": "Ya el juego ha comenzado."},status=status.HTTP_409_CONFLICT)
        except DatabaseError as error:
            # Si alguien más está intentando iniciar el juego o uniéndose justo ahora
            return Response({'status': 'error', "message": "La mesa está ocupada procesando otra acción."}, status=status.HTTP_409_CONFLICT)
        except Exception as e:
            return Response ({'status': 'error', "message": "Algo anda mal, vuelva a intentar."},status=status.HTTP_409_CONFLICT)
        
    @staticmethod
    def process_move(request, game_id):
        tile = request.data.get("tile")
        user_id = request.user.id

        # 1. Validación rápida de existencia de jugador (usa caché si es posible)
        try:
            player = Player.objects.get(user__id=user_id)
        except Player.DoesNotExist:
            return Response({'status': 'error', 'message': "Debe autenticarse para realizar esta acción"}, status=status.HTTP_401_UNAUTHORIZED)

        # 2. Intentar el movimiento directamente
        # move1 debe encapsular la lógica de: ¿es mi turno? y ¿estoy en la mesa?
        error = game_tools.move1(game_id, player, tile)

        if error is None:
            return Response({'status': 'success'}, status=status.HTTP_200_OK)
        
        return Response({'status': 'error', 'message': error}, status=status.HTTP_400_BAD_REQUEST)

    @staticmethod
    def process_exitGame(request, game_id):

        error = game_tools.exit_game(game_id, request.user.id)
        if error is None:
            return Response({'status': 'success'}, status=status.HTTP_200_OK)
        
        return Response({'status': 'error', 'message': error}, status=status.HTTP_409_CONFLICT)
    
    @staticmethod
    def process_setwinner(request, game_id):

        check_game = DominoGame.objects.filter(id = game_id).exists()
        if not check_game:
            return Response({"status":'error',"message":"game not found"},status=status.HTTP_404_NOT_FOUND)    
        
        with transaction.atomic():
            game = DominoGame.objects.select_for_update().get(id=game_id)

            game_tools.setWinner1(game,request.data["winner"])
            game.save()
        return Response({'status': 'success'}, status=200)
    
    @staticmethod
    def process_setstarter(request, game_id):
        check_game = DominoGame.objects.filter(id = game_id).exists()
        if not check_game:
            return Response({"status":'error',"message":"game not found"},status=status.HTTP_404_NOT_FOUND)    
        
        with transaction.atomic():
            game = DominoGame.objects.select_for_update().get(id=game_id)
            game.starter = request.data["starter"]
            game.save()
        
        return Response({'status': 'success'}, status=200)

    @staticmethod
    def process_setWinnerStarter(request, game_id):
        check_game = DominoGame.objects.filter(id = game_id).exists()
        if not check_game:
            return Response({"status":'error',"message":"game not found"},status=status.HTTP_404_NOT_FOUND)    
        
        with transaction.atomic():
            game = DominoGame.objects.select_for_update().get(id=game_id)
            game.starter = request.data["starter"]
            game.winner = request.data["winner"]
            game.save()
        return Response({'status': 'success'}, status=200)
    
    @staticmethod
    def process_setWinnerStarterNext(request, game_id):
        check_game = DominoGame.objects.filter(id = game_id).exists()
        if not check_game:
            return Response({"status":'error',"message":"game not found"},status=status.HTTP_404_NOT_FOUND)    
        
        with transaction.atomic():
            try:
                game = DominoGame.objects.select_for_update(nowait=True).get(id=game_id)
            except:
                return Response({'status': 'error', 'message': 'No se pudo seleccionar la mesa'}, status=status.HTTP_409_CONFLICT)
            select_starter = (game.inPairs and game.startWinner)
            if not select_starter:
                return Response(data ={
                    "status":'error',
                    "message": "En este juego no se permite seleccionar al salidor."
                }, status = status.HTTP_401_UNAUTHORIZED)
            if game.winner < DominoGame.Tie_Game:
                return Response(data ={
                    "status":'error',
                    "message": "Ya se ha seleccionado un salidor."
                }, status = status.HTTP_401_UNAUTHORIZED)
            
            game_tools.setWinnerStarterNext1(game,request.data["winner"],request.data["starter"],request.data["next_player"])
            game.save(update_fields= ["starter", "winner", "next_player", "start_time"])
            try:
                count_key = get_count_and_up(game.id)
                transaction.on_commit(lambda ck=count_key: send_ws_notification(
                    game_id= game.id,
                    payload={
                        "a": WSActions.STARTER_CHANGE,
                        "cg": ck,
                        "d": {
                            "st": game.status,
                            "str": game.starter,
                            "w": game.winner,
                            "np": game.next_player
                        } 
                    }
                ))
            except Exception as error:
                logger.error(f"Error enviando el WS en el SetStarter. Error: {error}")
        return Response({'status': 'success'}, status=200)

    @staticmethod
    def process_setPatner(request, game_id):

        check_game = DominoGame.objects.filter(id = game_id).exists()
        if not check_game:
            return Response({"status":'error',"message":"game not found"},status=status.HTTP_404_NOT_FOUND)    
        try:
            with transaction.atomic():
                try:
                    game = DominoGame.objects.select_for_update(nowait=True).get(id=game_id)
                except:
                    return Response({'status': 'error', 'message': 'No se pudo seleccionar la mesa'}, status=status.HTTP_409_CONFLICT)

                game_in_round = Round.objects.filter(game_list__id = game.id).exists()
                if game_in_round:
                    return Response({'status': 'error', "message":"No se pueden cambiar las parejas en un torneo."}, status=status.HTTP_409_CONFLICT)
                
                if game.player1.alias != request.data["alias"] and game.player2.alias != request.data["alias"] and game.player3.alias != request.data["alias"] and game.player4.alias != request.data["alias"]:
                    return Response({"status":'error',"message":"The Player no juega en esta mesa."},status=status.HTTP_409_CONFLICT)    
                
                players = game_tools.playersCount(game)
                # if game.inPairs and (game.payMatchValue > 0 or game.payWinValue > 0):
                #     return Response({'status': 'success'}, status=200)  
                # else:    
                for player in players:
                    if player.alias == request.data["alias"]:
                        patner = player
                        break
                aux = game.player3
                if game.player2.alias == request.data["alias"]:
                    game.player2 = aux
                    game.player3 = patner
                elif game.player4.alias == request.data["alias"]:
                    game.player4 = aux
                    game.player3 = patner
                game.save(update_fields= ["player2", "player3", "player4"])

                new_players_orders = game_tools.playersCount(game)
                try:
                    count_key = get_count_and_up(game.id)
                    transaction.on_commit(lambda ck=count_key: send_ws_notification(
                        game_id= game.id,
                        payload={
                            "a": WSActions.UPDATE_PATNER,
                            "cg": ck,
                            "d": {
                                "st": game.status,
                                "pids": [p.id for p in new_players_orders]
                            } 
                        }
                    ))
                except Exception as error:
                    logger.error(f"Error al enviar el WS en SetPatner. Error: {error}")

            return Response({'status': 'success'}, status=200)
        except:
            return Response({'status': 'error', 'message': 'Algo fayo al seleccionar a la pareja.'}, status=status.HTTP_409_CONFLICT)

    @staticmethod
    def process_invitation(request, game_id):
        """
        Enviar notificaciones de invitación para jugar en una mesa.
        """
        user_id = request.user.id        
        # 1. Validación rápida de existencia de jugador (usa caché si es posible)
        try:
            player_send = Player.objects.get(user__id=user_id)
        except Player.DoesNotExist:
            return Response({'status': 'error', 'message': "Debe autenticarse para realizar esta acción"}, status=status.HTTP_401_UNAUTHORIZED)

        invited_id = request.data.get("player_id", None)            
        try:
            player_invited = Player.objects.get(id = invited_id)
        except:
            return Response(
                {"status":'error',
                "message": "El player no se encuentra."}, 
                status=status.HTTP_404_NOT_FOUND
            )
        if player_invited.is_block:
            return Response(
                {"status":'error',
                "message": "El player se encuentra bloqueado."}, 
                status=status.HTTP_403_FORBIDDEN
            )

        try: 
            game = DominoGame.objects.get(id = game_id)
        except:
            return Response(
                    {"status":'error',
                    "message": "La mesa no se encuentra."}, 
                    status=status.HTTP_404_NOT_FOUND
                )
        title= "🏆 ¡Te retan en Dominó Club!"
        text= f"{player_send.name} te invita a unirte a la mesa {game.table_no} para jugar unas partidas de dominó. ¡Ven y diviértete! 😄🁫"
        if game.in_rule and game.rules.inPairs:
            text= f"Te invitan a unirte a la mesa {game.table_no} para jugar en parejas unas partidas de dominó. ¡Ven y diviértete! 😄🁫"

        try:     
            FCMNOTIFICATION.send_fcm_message(
                user = player_invited.user,
                title = title,
                body = text,
                data={
                    "game_id": str(game.id),
                    "type": ApiConstants.FCMType.INVITATION.value[0]
                }
            )
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Exception as error:
            logger.error(f"Error send FCM notification, Error->: {str(error)}")
            return Response(
                    {"status":'error',
                        "message": f"Halgo no ha salido bien. Vuelva a intentar."},
                    status=status.HTTP_409_CONFLICT
                )