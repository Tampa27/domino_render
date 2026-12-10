import os
from urllib import request
from datetime import datetime
from rest_framework_simplejwt.tokens import RefreshToken
from rest_framework import status
from rest_framework.response import Response
from rest_framework.pagination import PageNumberPagination
from django.db import transaction
from django.db.models import Q, F, ExpressionWrapper, FloatField, Case, When, Value, Exists, OuterRef, Sum, IntegerField, Subquery
from django.db.models.functions import Coalesce
from django.contrib.auth.models import User
from django.utils import timezone
from django.shortcuts import redirect
from datetime import datetime
from fcm_django.models import FCMDevice
from dominoapp.models import Player, DominoGame, BlockPlayer, AppVersion, ReferralPlayers, SummaryPlayer, Notification, Manager, MoveRegister
from dominoapp.serializers import PlayerSerializer, PlayerLoginSerializer, PlayerRankinSerializer, PlayerNotificationSerializer, \
        PlayerRetrieveSerializer, AdminConfigSerializer, PlayerConfigSerializer, PlayerPersonalRankinSerializer, PlayerListSerializer, \
        Notification, Bank, AdminRetrieveSerializer
from dominoapp.connectors.google_verifier import GoogleTokenVerifier
from dominoapp.connectors.huawei_verifier import HuaweiTokenVerifier
from dominoapp.views.request.players_request import parse_filter_datetime
from dominoapp.connectors.discord_connector import DiscordConnector
from dominoapp.utils.constants import ApiConstants
from dominoapp.utils.players_tools import get_device_hash
from dominoapp.utils.move_register_utils import split_move_registers_by_game
from dominoapp.utils.transactions import create_promotion_transactions
from dominoapp.utils.fcm_message import FCMNOTIFICATION
import logging
logger = logging.getLogger('django')

class PlayerService:

    @staticmethod
    def process_retrieve(request):
        try:
            player = Player.objects.get(user__id = request.user.id)
            if player.is_block:
                return Response({"status":'error',"message":"Este player esta bloqueado. Contacta a los administradores."},status=status.HTTP_401_UNAUTHORIZED)
        except:
            return Response({"status":'error',"message":"Este player no se encuentra. Vuelva a actualizar."},status=status.HTTP_404_NOT_FOUND)    
        
        serializer = PlayerRetrieveSerializer(player)
        if player.user.is_superuser:
            serializer = AdminRetrieveSerializer(player)

        game = DominoGame.objects.filter(
                Q(player1__alias = player.alias)|
                Q(player2__alias = player.alias)|
                Q(player3__alias = player.alias)|
                Q(player4__alias = player.alias)
                )
        game_id = None
        if game.exists():
            game_id = game.first().id
    
        return Response({'status': 'success', "player":serializer.data,"game_id":game_id}, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_conf(request):
        try:
            player = Player.objects.get(user__id = request.user.id)
            if player.is_block:
                return Response({"status":'error',"message":"Este player esta bloqueado. Contacta a los administradores."},status=status.HTTP_401_UNAUTHORIZED)
        except:
            return Response({"status":'error',"message":"Este player no se encuentra. Vuelva a actualizar."},status=status.HTTP_404_NOT_FOUND)    

        serializer = PlayerConfigSerializer(player)
        if player.user.is_superuser:
            serializer = AdminConfigSerializer(player)
    
        return Response(serializer.data, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_last_game(request):
        try:
            player = Player.objects.get(user__id=request.user.id)
        except Player.DoesNotExist:
            return Response({"status":'error',"message":"Este player no se encuentra. Vuelva a actualizar."},status=status.HTTP_404_NOT_FOUND)
        
        table_no = request.query_params.get("table_no")
        from_time = request.query_params.get("from_time")
        to_time = request.query_params.get("to_time")
        table_no = int(table_no) if table_no is not None else None

        from_dt = parse_filter_datetime(from_time) if from_time else None
        to_dt = parse_filter_datetime(to_time, end_of_day=True) if to_time else None

        if from_dt and timezone.is_naive(from_dt):
            from_dt = timezone.make_aware(from_dt, timezone.get_current_timezone())
        if to_dt and timezone.is_naive(to_dt):
            to_dt = timezone.make_aware(to_dt, timezone.get_current_timezone())

        # Buscamos las jugadas del jugador en esa mesa y rango de fechas.
        player_moves = MoveRegister.objects.filter(
            players_in_game__id=player.id,
            game__table_no=table_no
        )

        if from_dt and to_dt:
            player_moves = player_moves.filter(time__gte=from_dt, time__lte=to_dt)

        game_numbers = list(player_moves.values_list("game_number", flat=True).distinct())

        if not game_numbers:
            return Response({
                "status":'error',
                "message": "No se encontraron jugadas para este jugador en esa mesa en el rango indicado."
            }, status=status.HTTP_404_NOT_FOUND)

        # Traemos todos los movimientos de esos DominoGame para separar
        # reinicios internos de la misma mesa.
        moves = list(
            MoveRegister.objects.filter(game_number__in=game_numbers)
            .select_related("game", "player_move")
            .prefetch_related("players_in_game")
            .order_by("time", "id")
        )

        all_games = split_move_registers_by_game(moves)

        games_data = []
        for game in all_games:
            game_moves_in_range = [move for move in game if from_dt <= move.time <= to_dt] if from_dt and to_dt else game
            if not game_moves_in_range:
                continue

            # Solo devolvemos juegos donde el jugador realmente participo dentro del rango.
            player_participated = any(player.id in {p.id for p in move.players_in_game.all()} for move in game_moves_in_range)
            if not player_participated:
                continue

            first_move = game[0]
            last_move = game[-1]
            players_in_game = sorted(last_move.players_in_game.all(), key=lambda p: p.id)

            games_data.append({
                "game_id": last_move.game_number,
                "game_session_id": str(last_move.game_session_id) if last_move.game_session_id else None,
                "table_no": last_move.game.table_no if last_move.game_id else table_no,
                "first_move_time": first_move.time,
                "last_move_time": last_move.time,
                "moves_count": len(game),
                "board_in_game": last_move.board_in_game,
                "players_in_game": PlayerListSerializer(players_in_game, many=True).data,
                "first_move_player": PlayerListSerializer(first_move.player_move).data if first_move.player_move else None
            })

        if not games_data:
            return Response({
                "status":'error',
                "message": "No se encontraron jugadas para este jugador en esa mesa en el rango indicado."
            }, status=status.HTTP_404_NOT_FOUND)

        # Mas reciente primero.
        games_data = games_data[::-1]

        return Response({
            "status": "success",
            "table_no": table_no,
            "from_time": from_dt,
            "to_time": to_dt,
            "count": len(games_data),
            "games": games_data,
        }, status=status.HTTP_200_OK)
 
    @staticmethod
    def process_create(request):
        serializer = PlayerSerializer(data=request.data)  
        if serializer.is_valid():  
            serializer.save()  
            return Response({"status": "success", "data": serializer.data}, status=status.HTTP_200_OK)  
        else:  
            return Response({"status": "error", "message": serializer.errors}, status=status.HTTP_400_BAD_REQUEST)
        
    @staticmethod
    def process_update(request, is_partial):
        check_player = Player.objects.filter(user__id = request.user.id).exists()
        if not check_player:
            return Response({"status":'error',"message":"player not found"},status=status.HTTP_404_NOT_FOUND)    
        
        result = Player.objects.get(user__id = request.user.id)  
        serializer = PlayerSerializer(result, data = request.data, partial=is_partial)
        if serializer.is_valid():  
            serializer.save()  
            return Response({"status": "success", "data": serializer.data})  
        else:  
            return Response({"status": "error", "data": serializer.errors}, status= status.HTTP_400_BAD_REQUEST)  
    
    @staticmethod
    def process_delete(request, player_id):
        check_player = Player.objects.filter(id = player_id, user__id = request.user.id).exists()
        if not check_player:
            return Response({"status":'error',"message":"player not found"},status=status.HTTP_404_NOT_FOUND)    
        
        result = Player.objects.get(id=player_id)  
        result.delete()  
        return Response({"status": "success", "message": "Record Deleted"})    
    
    @staticmethod
    def process_login(request):
        token = request.data.get('token')
        source = request.data.get('source', None)
        if source == 'huawei':
            try:
                user_login_data = HuaweiTokenVerifier.verify(token)
            except Exception as e:
                return Response(
                    {"status":'error',
                    "message": str(e)}, 
                    status=status.HTTP_401_UNAUTHORIZED
                )
        else:
            try:
                user_login_data, error = GoogleTokenVerifier.verify(token)
                
                if error:
                    return Response(
                            {"status":'error',
                            "message": str(error)}, 
                            status=status.HTTP_401_UNAUTHORIZED
                        )
            except Exception as e:
                return Response(
                    {"status":'error',
                    "message": str(e)}, 
                    status=status.HTTP_401_UNAUTHORIZED
                )
        
        try:
            with transaction.atomic():
                is_block = BlockPlayer.objects.filter(player_blocked__email=user_login_data['email']).exists()
                if is_block:
                    return Response({'status': 'error', "message":"These user is block, contact suport"}, status=status.HTTP_409_CONFLICT)
                
                exist = Player.objects.filter(email=user_login_data['email']).exists()
                
                if not exist:
                    # Busca o crea el usuario
                    user, created = User.objects.get_or_create(
                            email=user_login_data['email'],
                            defaults={
                                'username': user_login_data['email'].split('@')[0],
                                'is_active': True
                            }
                        )

                    player = Player.objects.create(
                        email=user_login_data['email'],                    
                        alias= user_login_data['email'].split('@')[0],
                        user= user
                    )

                    if "refer_code" in request.data:
                        try:
                            referral_model = Player.objects.get(referral_code = request.data["refer_code"], inactive_player=False)
                        except:
                            referral_model = None
                        if referral_model:
                            player.parent = referral_model
                            player.save(update_fields=['parent'])
                        
                            if user_login_data["client"] == "google_pay" and referral_model.provider == ApiConstants.Provider.GOOGLE.value[0] and not player.reward_granted:
                                try:
                                    player.parent.earned_coins += int(ApiConstants.REFER_REWARD)
                                    player.parent.save(update_fields=["earned_coins"])
                    
                                    player.reward_granted = True
                                    player.save(update_fields=["reward_granted"])
                    
                                    create_promotion_transactions(
                                        amount= int(ApiConstants.REFER_REWARD),
                                        from_user=player,
                                        to_user= player.parent,
                                        status="cp",
                                        descriptions=f"El player {player.parent.alias} ha ganado {ApiConstants.REFER_REWARD} por el referido {player.alias}."
                                    )

                                    try:
                                        bank = Bank.objects.all().first()
                                    except:
                                        bank = Bank.objects.create()
                                    bank.promotion_coins+=int(ApiConstants.REFER_REWARD)
                                    bank.save(update_fields=['promotion_coins'])
                                    
                                    FCMNOTIFICATION.send_fcm_message(
                                        user = player.parent.user,
                                        title = "Nueva Recarga en Domino Club",
                                        body = f"{player.parent.name} usted ha recibido una recarga en su cuenta de Domino Club con {ApiConstants.REFER_REWARD} monedas, por haber referenciado al player {player.name}."
                                    )
                                    DiscordConnector.send_event(
                                        "Promoción",
                                        {
                                            'player': str(player.parent.alias),
                                            "amount": ApiConstants.REFER_REWARD,
                                            "referred_user": str(player.alias),
                                            "type": "REFER"
                                        }
                                    )   
                                except Exception as error:
                                    logger.error(f"Error at pay promotion by referred user, exception={error}")

                    else:
                        hash_sha256 = get_device_hash(request)
                        print(f"SHA-256: {hash_sha256}")
                        
                        try:
                            referral_model = ReferralPlayers.objects.get(referral_code=hash_sha256)
                        except:
                            referral_model = None
                        if referral_model:
                            player.parent = referral_model.referrer_player
                            player.save(update_fields=['parent'])

                            if user_login_data["client"] == "google_pay" and referral_model.referrer_player.provider == ApiConstants.Provider.GOOGLE.value[0] and not player.reward_granted:
                                try:
                                    player.parent.earned_coins += int(ApiConstants.REFER_REWARD)
                                    player.parent.save(update_fields=["earned_coins"])
                    
                                    player.reward_granted = True
                                    player.save(update_fields=["reward_granted"])
                    
                                    create_promotion_transactions(
                                        amount= int(ApiConstants.REFER_REWARD),
                                        from_user=player,
                                        to_user= player.parent,
                                        status="cp",
                                        descriptions=f"El player {player.parent.alias} ha ganado {ApiConstants.REFER_REWARD} por el referido {player.alias}."
                                    )

                                    try:
                                        bank = Bank.objects.all().first()
                                    except:
                                        bank = Bank.objects.create()
                                    bank.promotion_coins+=int(ApiConstants.REFER_REWARD)
                                    bank.save(update_fields=['promotion_coins'])
                                    
                                    FCMNOTIFICATION.send_fcm_message(
                                        user = player.parent.user,
                                        title = "Nueva Recarga en Domino Club",
                                        body = f"{player.parent.name} usted ha recibido una recarga en su cuenta de Domino Club con {ApiConstants.REFER_REWARD} monedas, por haber referenciado al player {player.name}."
                                    )
                                    DiscordConnector.send_event(
                                        "Promoción",
                                        {
                                            'player': str(player.parent.alias),
                                            "amount": ApiConstants.REFER_REWARD,
                                            "referred_user": str(player.alias),
                                            "type": "REFER"
                                        }
                                    )   
                                except Exception as error:
                                    logger.error(f"Error at pay promotion by referred user, exception={error}")

                            referral_model.delete()  # Elimina el modelo de referencia una vez usado

                    DiscordConnector.send_event(
                        ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_USER.key,
                        {
                            "email": user_login_data['email'],
                            "name" : user_login_data['name']
                        }
                    )

                    if user_login_data["client"] == "google_pay":
                        Notification.objects.create(
                            player=player,
                            title="🎉 ¡Bienvenido a Domino Club!",
                            message=f"""
 ¡Qué bueno tenerte con nosotros! Has recibido 10 monedas para que juegues tus primeras partidas.
¿Quieres seguir sumando monedas sin costo? Visita la tienda y mira los videos de marketing que tenemos para ti. 
¡Cada video te da más monedas para seguir jugando y ganando!🔥
"""
                        )

                        ## Se le ponen 10 monedas de promocion por entrar desde google play
                        player.recharged_coins += 10
                        player.save(update_fields=['recharged_coins'])

                        create_promotion_transactions(
                            amount=10, to_user=player, status='cp',
                            descriptions= "Has recibido 10 monedas de promoción por acceder desde Google Play."
                        )
                else:
                    player = Player.objects.get(email=user_login_data['email'])

                photo_profile = user_login_data.get('picture', None)
                if not photo_profile:
                    photo_profile = os.getenv('URL_PROFILE_PHOTO')
                
                player.name = user_login_data['name']
                player.photo_url = photo_profile
                player.lastTimeInSystem = timezone.now()
                player.inactive_player = False
                player.send_delete_email = False
                player.provider = ApiConstants.Provider.GOOGLE.value[0] if user_login_data["client"] == "google_pay" else ApiConstants.Provider.WEB.value[0]
                player.save(update_fields=['name', 'photo_url','lastTimeInSystem','inactive_player', 'send_delete_email', 'provider'])

                # Para registrar un dispositivo
                fcm_token = request.data.get("fcm_token")
                if fcm_token:
                    FCMDevice.objects.update_or_create(
                        registration_id = fcm_token,
                        defaults={
                            "user": player.user,  # asociar a un usuario
                            "type": "android",  # o "ios", "web"
                        }
                    )

                # Genera tokens JWT usando simplejwt
                refresh = RefreshToken.for_user(player.user)

                player_data = PlayerLoginSerializer(player).data            
                player_data["is_new"] = (not exist)

                return Response({
                    'refresh': str(refresh),
                    'access': str(refresh.access_token),
                    'user': player_data
                })
        except Exception as e:
            logger.critical(f"No se completo la creación del player {user_login_data['email']}. Error => {str(e)}")
            
            return Response(
                {"status":'error',
                 "message": str(e)}, 
                status=status.HTTP_409_CONFLICT
            )  
        
    @staticmethod
    def process_fcm_register(request):
        try:            
            # Para registrar un dispositivo
            fcm_token = request.data.get("fcm_token")
            if str(fcm_token).strip() == "":
                return Response(
                    {"status":'error',
                     "message": "fcm_token is required"}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            FCMDevice.objects.update_or_create(
                registration_id = fcm_token,
                defaults={
                    "user": request.user,  # asociar a un usuario
                    "type": "android",  # o "ios", "web"
                }
            )
        except Exception as error:
            logger.error(f"Error creating FCM Device for user {request.user.username}, Error->: {str(error)}")

        try:
            ## Para registrar un pais
            country = str(request.data.get("country", "")).lower()
            if (country or country.strip() != "") and len(country) >= 2 and len(country) < 4:
                Player.objects.filter(user__id = request.user.id).update(country = country)            
            
        except Exception as error:
            logger.error(f"Error updated country for user {request.user.username}, Error->: {str(error)}")

        return Response(status=status.HTTP_204_NO_CONTENT)
    
    @staticmethod
    def process_send_notification(request):
        """
        Enviar notificaciones globales o a un player en particular.
        """
        try:
            text = request.data.get("text")
            if len(str(text).strip()) < 4:
                return Response(
                    {"status":'error',
                     "message": "El texto es obligatorio."}, 
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            title = request.data.get("title")
            if len(str(title).strip()) < 4:
                return Response(
                    {"status":'error',
                     "message": "El título es obligatorio."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            if len(str(title).strip()) > 40:
                return Response(
                    {"status":'error',
                     "message": "El título no debe exceder los 40 caracteres."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            player_id = request.data.get("player_id", None)            
            if player_id:
                try:
                    player = Player.objects.get(id = player_id)
                except:
                    return Response(
                        {"status":'error',
                        "message": "El player no se encuentra."}, 
                        status=status.HTTP_404_NOT_FOUND
                    )
            
                FCMNOTIFICATION.send_fcm_message(
                    user = player.user,
                    title = title,
                    body = text
                )
                return Response(status=status.HTTP_204_NO_CONTENT)
            
            FCMNOTIFICATION.send_fcm_global_message(
                title= title,
                body= text
            )
            
            return Response(status=status.HTTP_204_NO_CONTENT)
        except Exception as error:
            logger.error(f"Error send FCM notification for user {player_id}, Error->: {str(error)}")
            return Response(
                    {"status":'error',
                     "message": f"Halgo no ha salido bien. Error: {str(error)}"},
                    status=status.HTTP_409_CONFLICT
                )
        
    @staticmethod
    def process_refer_code(request):
        try:
            referrer_player = Player.objects.get(user__id = request.user.id)
        except:
            return Response("Player not found", status= status.HTTP_404_NOT_FOUND)

        BACKEND_URL = os.getenv("BACKEND_URL", "localhost:8000/v2/api")
        
        return Response(data={
            "refer_code" : referrer_player.referral_code,
            "url": f"{BACKEND_URL}/refer/?refer_code={referrer_player.referral_code}"
        }, status= status.HTTP_200_OK)
        
    @staticmethod
    def process_refer_register(request):
        referrer_player = None
        try:
            refer_code = request.query_params.get('refer_code', None)
            referrer_player = Player.objects.get(referral_code = refer_code, inactive_player=False)
        except:
            pass
        
        if referrer_player:
            hash_sha256 = get_device_hash(request)
            print(f"SHA-256: {hash_sha256}")
            
            try:
                ReferralPlayers.objects.update_or_create(
                    referral_code=hash_sha256,
                    defaults={
                        "referrer_player": referrer_player
                    }
                )
            except Exception as error:
                logger.error(f"Error creating referral player: {str(error)}")
                pass

            if referrer_player.provider == ApiConstants.Provider.GOOGLE.value[0]:
                url_google = os.getenv("PLAY_STORE_URL", None)
                if url_google:
                    return redirect(url_google)
        
        app = AppVersion.objects.first()
        if app and app.store_link:
            return redirect(app.store_link)
        
        return redirect('https://dominoclub.online/')
    
    @staticmethod
    def process_rankin(request, queryset):
        paginator = PageNumberPagination()
        
        page_size = request.query_params.get("page_size", 100)
        order_by = request.query_params.get("ordering", None)
        start_date = request.query_params.get('start_date')
        end_date = request.query_params.get('end_date')
        date_filter = Q()
        create_at_filter = Q()
        if start_date and end_date:
            start = datetime.strptime(start_date, '%d-%m-%Y').date()
            end = datetime.strptime(end_date, '%d-%m-%Y').date()
            date_filter = Q(summary_player__created_at__range=[start, end])
            create_at_filter = Q(created_at__range=[start, end])

        paginator.page_size = page_size  # Items por página
        
        queryset = queryset.exclude(
            Exists(BlockPlayer.objects.filter(
                    player_blocked__id = OuterRef('id')
                )
            )
        )

        subquery = SummaryPlayer.objects.filter(
            player__id=OuterRef('pk')
        ).filter(create_at_filter)
        
        if order_by in ['elo', '-elo']:
            queryset = queryset.exclude(elo=1500).order_by(order_by)
        elif order_by in ['data_percent', '-data_percent']:
            queryset = queryset.annotate(
                total_wins=Sum('summary_player__data_wins'),
                total_loss=Sum('summary_player__data_loss'),
                total_tie=Sum('summary_player__data_tie')
            ).annotate(
                total_games=Case(
                    When(total_wins__isnull=True, then=Value(0)),
                    When(total_loss__isnull=True, then=Value(0)),
                    When(total_tie__isnull=True, then=Value(0)),
                    default=F('total_wins') + F('total_loss') + F('total_tie'),
                    output_field=FloatField()
                ),
                data_percent=Case(
                    When(
                        total_games=0, 
                        then=Value(0.0)
                    ),
                    When(
                        total_wins__isnull=True, 
                        then=Value(0.0)
                    ),
                    default=ExpressionWrapper(
                        F('total_wins') * 100.0 / F('total_games'),
                        output_field=FloatField()
                    ),
                    output_field=FloatField()
                )
            ).filter(total_games__gte=100).order_by(order_by)
        elif order_by in ['match_percent', '-match_percent']:
            queryset = queryset.annotate(
                total_wins=Sum('summary_player__match_wins'),
                total_loss=Sum('summary_player__match_loss')
            ).annotate(
                total_games=Case(
                    When(total_wins__isnull=True, then=Value(0)),
                    When(total_loss__isnull=True, then=Value(0)),
                    default=F('total_wins') + F('total_loss'),
                    output_field=FloatField()
                ),
                match_percent=Case(
                    When(
                        total_games=0, 
                        then=Value(0.0)
                    ),
                    When(
                        total_wins__isnull=True, 
                        then=Value(0.0)
                    ),
                    default=ExpressionWrapper(
                        F('total_wins') * 100.0 / F('total_games'),
                        output_field=FloatField()
                    ),
                    output_field=FloatField()
                )
            ).filter(total_games__gte=20).order_by(order_by)
        elif order_by in ['coins', '-coins']:
            user_request = request.user
            if user_request.is_staff:
                try:
                    manager = Manager.objects.get(user__id = user_request.id)
                    users_ids = manager.users_list.all().values_list('id', flat=True)
                except:
                    manager = None
                if manager:
                    queryset = queryset.filter(Q(user__id__in = users_ids)|Q(user__id = user_request.id))
            queryset = queryset.annotate(
                coins=F('earned_coins') + F('recharged_coins')
            ).order_by(order_by)
        elif order_by in ['data_wins', '-data_wins']:
            queryset = queryset.exclude(user__is_staff=True).annotate(
                data_wins=Coalesce(
                    Subquery(
                        subquery.values('player')
                        .annotate(total=Sum('data_wins'))
                        .values('total')[:1]
                    ),
                    Value(0, output_field=IntegerField())
                )
            ).order_by(order_by)
        elif order_by in ['match_wins', '-match_wins']:
            queryset = queryset.exclude(user__is_staff=True).annotate(
                match_wins=Coalesce(
                    Subquery(
                        subquery.values('player')
                        .annotate(total=Sum('match_wins'))
                        .values('total')[:1]
                    ),
                    Value(0, output_field=IntegerField())
                )
            ).order_by(order_by)        
        elif order_by in ['balance_coins', '-balance_coins']:
            earned_subquery = SummaryPlayer.objects.filter(
                player__id=OuterRef('pk')
            )
            if start_date and end_date:
                earned_subquery = earned_subquery.filter(created_at__range=[start, end])

            loss_subquery = SummaryPlayer.objects.filter(
                player__id=OuterRef('pk')
            )
            if start_date and end_date:
                loss_subquery = loss_subquery.filter(created_at__range=[start, end])
            
            queryset = queryset.exclude(user__is_staff=True).annotate(
                win_coins=Coalesce(
                    Subquery(
                        earned_subquery.values('player')
                        .annotate(total=Sum('earned_coins'))
                        .values('total')[:1]
                    ),
                    Value(0, output_field=IntegerField())
                ),
                loss_coins=Coalesce(
                    Subquery(
                        loss_subquery.values('player')
                        .annotate(total=Sum('loss_coins'))
                        .values('total')[:1]
                    ),
                    Value(0, output_field=IntegerField())
                )
            ).annotate(
                balance_coins=F('win_coins') - F('loss_coins')
            ).order_by(order_by)
        elif order_by in ['pass_player', '-pass_player']:
            queryset = queryset.exclude(user__is_staff=True).annotate(
                pass_player=Coalesce(
                    Subquery(
                        subquery.values('player')
                        .annotate(total=Sum('pass_player'))
                        .values('total')[:1]
                    ),
                    Value(0, output_field=IntegerField())
                )
            ).order_by(order_by)
            
        result_page = paginator.paginate_queryset(queryset, request)
        serializer = PlayerRankinSerializer(result_page, many=True)
        serializer.context['start_date'] = start_date
        serializer.context['end_date'] = end_date
        return paginator.get_paginated_response(serializer.data)
    
    @staticmethod
    def process_personal_rankin(request):
        
        start_date = request.query_params.get('start_date')
        end_date = request.query_params.get('end_date')
        
        try:
            player = Player.objects.get(user__id = request.user.id)
            if player.is_block:
                return Response({"status":'error',"message":"Este player esta bloqueado. Contacta a los administradores."},status=status.HTTP_401_UNAUTHORIZED)
        except:
            return Response({"status":'error',"message":"Player no encontrado."}, status= status.HTTP_404_NOT_FOUND)
        
        serializer = PlayerPersonalRankinSerializer(player)
        serializer.context['start_date'] = start_date
        serializer.context['end_date'] = end_date
        return Response(serializer.data, status=status.HTTP_200_OK)
    
    def process_list_notification(request):
        paginator = PageNumberPagination()
        page_size = request.query_params.get("page_size", 100)
        paginator.page_size = page_size  # Items por página

        try:
            player = Player.objects.get(user__id = request.user.id)
        except:
            return Response({"status":'error',"message":"Este jugador no existe"},status=status.HTTP_404_NOT_FOUND)
        
        queryset =  Notification.objects.filter(player__id= player.id).order_by('-created_at')

        queryset.update(seen = True)

        result_page = paginator.paginate_queryset(queryset, request)
        serializer = PlayerNotificationSerializer(result_page, many=True)
        serializer.context['player_request'] = player
        return paginator.get_paginated_response(serializer.data)