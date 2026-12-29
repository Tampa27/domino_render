import shortuuid
import hashlib
import os
import logging
from rest_framework import status
from rest_framework.response import Response
from django.db.models import Q, Sum
from django.http import HttpResponse
from django.shortcuts import redirect
from datetime import datetime, timedelta
from dominoapp.models import Player, Bank, Transaction, Payment, Status_Payment, Status_Transaction, BankAccount, CurrencyRate, BlockPlayer, PackageCoins, Manager
from dominoapp.serializers import PackageCoinsSerializer
from dominoapp.utils.transactions import create_reload_transactions, create_extracted_transactions, create_promotion_transactions, create_transfer_transactions, create_transactions
from dominoapp.utils.constants import ApiConstants
from dominoapp.utils.pdf_helpers import create_resume_game_pdf
from dominoapp.utils.fcm_message import FCMNOTIFICATION
from dominoapp.utils.payment_utils import validate_tranfer, validate_promotion_movie, get_coins_by_country
from dominoapp.utils.whatsapp_help import get_admin_phone, get_whatsapp_extraction_text, get_whatsapp_reload_text
from dominoapp.connectors.discord_connector import DiscordConnector
from dominoapp.connectors.paypal_connector import PayPalConnector
from dominoapp.connectors.pusher_connector import PushNotificationConnector
logger = logging.getLogger('django')


class PaymentService:

    @staticmethod
    def process_recharge(request):

        check_player = Player.objects.filter(alias=request.data["alias"]).exists()
        if not check_player:
            return Response(data={'status': 'error', "message":'Player not found'}, status=status.HTTP_404_NOT_FOUND)

        recharged_coins = int(request.data["coins"])
        currency_rate = CurrencyRate.objects.filter(code=request.data.get('paymentmethod', 'transferencia'))
        if currency_rate:
            recharged_coins = int(recharged_coins*currency_rate.first().rate_exchange)
        
        player = Player.objects.get(alias=request.data["alias"])
        
        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        transaction = Transaction.objects.filter(
            to_user__alias=request.data["alias"], type='rl', last_status='p'
        ).order_by('-time').first()

        try:
            admin = Player.objects.get(user__id = request.user.id)
        except:
            admin = None
        
        if admin and admin.user.is_superuser:
            player.recharged_coins+= recharged_coins
            player.save(update_fields=["recharged_coins"])

            bank.buy_coins+=int(request.data["coins"])
            bank.save(update_fields=['buy_coins'])

            if transaction:
                transaction.amount = recharged_coins
                transaction.admin = admin
                transaction.paymentmethod=request.data.get('paymentmethod', None)
                transaction.save(update_fields=['amount', 'admin', 'paymentmethod'])
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)
            else:
                transaction = create_reload_transactions(
                    to_user=player, amount=int(recharged_coins), status="cp", 
                    admin=admin,
                    external_id=request.data.get('external_id', None),
                    paymentmethod=request.data.get('paymentmethod', None)
                    )

            payment = Payment.objects.create(
                external_id = transaction.external_id,
                transaction = transaction,
                user = player,
                amount = request.data["coins"],
                paid_time = datetime.now(),
                currency = "USD" if request.data.get('paymentmethod', None) == "zelle" else "CUP"
            )
            payment_status = Status_Payment.objects.create(status = 'paid')
            payment.status_list.add(payment_status)

            DiscordConnector.send_event(
                ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_RELOAD.key,
                {
                    'player': request.data["alias"],
                    "amount": recharged_coins,
                    "pay": request.data["coins"],
                    "paymentmethod": request.data.get('paymentmethod', None),
                    'admin': admin.alias
                }
            )
        else:            
            if admin.total_coins< recharged_coins:
                return Response(data={'status': 'error', "message":"No tienes suficientes monedas."}, status=status.HTTP_409_CONFLICT)
            
            PaymentService.make_transfer(admin, player, recharged_coins, recharged_coins)
            
            if transaction:
                transaction.amount = recharged_coins
                transaction.admin = admin
                transaction.paymentmethod=request.data.get('paymentmethod', None)
                transaction.descriptions= f"El manager {admin.alias} le ha realizado una transferencia de {recharged_coins} monedas."
                transaction.save(update_fields=['amount', 'admin', 'paymentmethod', 'descriptions'])
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)
            else:                
                transaction = create_reload_transactions(
                    to_user=player, amount=int(recharged_coins), status="cp", 
                    admin=admin,
                    external_id=request.data.get('external_id', None),
                    paymentmethod=request.data.get('paymentmethod', None),
                    descriptions= f"El manager {admin.alias} le ha realizado una transferencia de {recharged_coins} monedas."
                    )
                
            create_transfer_transactions(
                amount= recharged_coins,
                from_user=admin, status="cp",
                descriptions= f"Le ha realizado una transferencia de {recharged_coins} monedas al player {player.alias}."
                )
        
            FCMNOTIFICATION.send_fcm_message(
                user = admin.user,
                title = "Transferencia realizada en Domino Club",
                body = f"Ha realizado una transferencia de {recharged_coins} monedas al player {player.name}."
                )
        
        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Nueva Recarga en Domino Club",
            body = f"{player.name} usted ha recargado su cuenta en Domino Club con {recharged_coins} monedas."
            )
        
        if player.parent is not None and not player.reward_granted and player.parent.provider != ApiConstants.Provider.GOOGLE.value[0]:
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
                        "referred_user": str(player.alias)
                    }
                )   
            except Exception as error:
                logger.error(f"Error at pay promotion by referred user, exception={error}")

        return Response({'status': 'success', 
                         "message":'Balance recharged',
                         "data":{
                            'player': request.data["alias"],
                            "amount": str(recharged_coins),
                            "pay": request.data["coins"],
                            "paymentmethod": request.data.get('paymentmethod', " "),  
                         }
                         }, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_recharge_pay(request):
        payment_method = request.data.get('paymentmethod', '')
        has_active_admin = Player.objects.filter(
            user__is_staff=True,
            admin_active=True,
        ).exists()

        by_admin = has_active_admin or payment_method == 'saldo'
        if by_admin:
            return PaymentService.process_request_recharge(request)
        else:
            from dominoapp.services.transfermovil_service import TransfermovilService
            request.data["valid_time"] = 60
            request.data["amount"] = request.data.get('coins', 0)
            response = TransfermovilService.create_payment(request)

            if 200 <= response.status_code < 300:
                return Response(
                    data= {
                        'status': 'success',
                        'transaction_id': response.data["reference"],
                        'tm_data': response.data["payment"]
                    },
                    status=status.HTTP_200_OK,
                )
            
            return PaymentService.process_request_recharge(request)
        
    @staticmethod
    def process_request_recharge(request):
        try:
            player = Player.objects.get(user__id=request.user.id)
        except:
            return Response(data={'status': 'error', "message":"User not authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        
        if player.is_block:
            return Response(data={'status': 'error', "message":'El usuario esta bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT)
        
        check_player_phone = Player.objects.filter(phone = request.data["phone"]).exclude(id = player.id)
        if check_player_phone.exists():
            return Response(data={'status': 'error', "message":"Este teléfono ya esta asociado a otro player."}, status=status.HTTP_409_CONFLICT)
        
        min_20 = datetime.now() - timedelta(minutes=20)
        
        transactions = Transaction.objects.filter(
            to_user__id=player.id, type='rl', last_status__in=['p', 'ip'], time__gte=min_20
        ).order_by("-time")
        
        transactions_exist = transactions.exists()    
        
        send_request = False
        if not transactions_exist:
                
            player.phone = request.data["phone"]
            player.save(update_fields=["phone"])
            
            transaction_id= shortuuid.random(length=6)
            
            whatsapp_url = get_whatsapp_reload_text(
                player= player,
                amount= int(request.data["coins"]),
                transaction_id= transaction_id,
                player_phone= player.phone,
                paymentmethod= request.data.get('paymentmethod', None)
            )

            manager = Manager.objects.filter(users_list=player.user)

            admin = None
            if manager.exists():
                admin = Player.objects.get(user__id=manager.first().user.id)
            
            new_transaction = create_reload_transactions(
                to_user=player, amount=int(request.data["coins"]), status="p", external_id=transaction_id,
                whatsapp_url=whatsapp_url,
                paymentmethod=request.data.get('paymentmethod', None),
                admin=admin
                )

            id_trans = ""
            if new_transaction:
                send_request = DiscordConnector.send_transaction_request(
                    ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_RELOAD.key,
                    {   
                        'player_name': player.name,
                        'player_alias': player.alias,
                        'amount': request.data["coins"],
                        'player_phone': request.data["phone"],
                        'transaction_id': transaction_id,
                        'whatsapp_url': whatsapp_url
                    }
                )

                id_trans = str(new_transaction.id)

            if new_transaction and new_transaction.paymentmethod in ['zelle', 'saldo']:
                admins_id = Player.objects.filter(user__is_superuser=True).values_list('user__id', flat=True)
            elif admin:
                admins_id = [admin.user.id]
            else:
                admins_id = Player.objects.filter(user__is_staff=True).values_list('user__id', flat=True)

            FCMNOTIFICATION.send_fcm_message_by_users_list(
                users = admins_id,
                title = "🚨Solicitud de Recarga🚨",
                body = f"👤 {player.alias} solicita recargar {request.data['coins']} monedas 💰.",
                data={
                        "type": ApiConstants.FCMType.RELOAD.value[0],
                        "transaction_id": id_trans
                    }
                )
        
        if send_request or transactions_exist:
            admin_phone = get_admin_phone()
            return Response(
                {
                    'status': 'success', 
                    "transaction_id": transaction_id if send_request else transactions.first().external_id,
                    "whatsapp_url": f"https://wa.me/{admin_phone}/?text="
                }, 
                status=status.HTTP_200_OK)

        return Response({'status': 'error', "message":'Your request could not be processed. Please try again.'}, status=status.HTTP_409_CONFLICT)
        
    @staticmethod
    def process_promotions(request):

        check_player = Player.objects.filter(alias=request.data["alias"]).exists()
        if not check_player:
            return Response(data={'status': 'error', "message":'Player not found'}, status=status.HTTP_404_NOT_FOUND)

        player = Player.objects.get(alias=request.data["alias"])
        player.recharged_coins+= int(request.data["coins"])
        player.save(update_fields=["recharged_coins"])

        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        bank.promotion_coins+=int(request.data["coins"])
        bank.save(update_fields=['promotion_coins'])  

        try:
            admin = Player.objects.get(user__id = request.user.id)
        except:
            admin = None
        
        create_promotion_transactions(
            amount= int(request.data["coins"]),
            to_user= player,
            status="cp",
            admin=admin
        )
        
        DiscordConnector.send_event(
            "Promoción",
            {
                'player': request.data["alias"],
                "amount": request.data["coins"]
            }
        )
        
        return Response({'status': 'success', "message":'Balance recharged'}, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_extract(request):

        check_player = Player.objects.filter(alias=request.data["alias"]).exists()
        if not check_player:
            return Response(data={'status': 'error', "message":'No se encontró al jugador'}, status=status.HTTP_404_NOT_FOUND)

        player = Player.objects.get(alias=request.data["alias"])

        try:
            admin = Player.objects.get(user__id = request.user.id)
        except:
            admin = None
        
        if player.total_coins < int(request.data["coins"]):
            return Response(data={'status': 'error', "message":"No tienes suficientes monedas"}, status=status.HTTP_409_CONFLICT)
                
        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()
                
        transaction = Transaction.objects.filter(
            from_user__alias=request.data["alias"], type='ex',
            amount=int(request.data["coins"]), last_status='p'
        ).order_by('-time').first()
        
        if admin is None or admin.user.is_superuser:
            player.earned_coins -= int(request.data["coins"])
            if player.earned_coins<0:
                player.recharged_coins += player.earned_coins
                player.earned_coins = 0

            player.save(update_fields=['earned_coins', 'recharged_coins'])
            
            bank.extracted_coins+=int(request.data["coins"])
            bank.save(update_fields=['extracted_coins'])
        
            if transaction:
                transaction.admin = admin
                transaction.paymentmethod=request.data.get('paymentmethod', None)
                transaction.save(update_fields=['amount', 'admin', 'paymentmethod'])
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)
            else:
                transaction = create_extracted_transactions(
                    from_user=player, amount=int(request.data["coins"]), status="cp",
                    admin=admin,
                    external_id=request.data.get('external_id', None),
                    paymentmethod=request.data.get('paymentmethod', None)
                    )

            payment = Payment.objects.create(
                external_id = transaction.external_id,
                transaction = transaction,
                user = admin,
                amount = request.data["coins"],
                paid_time = datetime.now()
            )
            payment_status = Status_Payment.objects.create(status = 'paid')
            payment.status_list.add(payment_status)

            DiscordConnector.send_event(
                ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_EXTRACTION.key,
                {
                    'player': request.data["alias"],
                    "amount": request.data["coins"],
                    'admin': admin.alias
                }
            )
        else:
            coins_to_extract = int(request.data["coins"])
            PaymentService.make_transfer(player, admin, coins_to_extract, coins_to_extract)

            if transaction:
                transaction.admin = admin
                transaction.paymentmethod=request.data.get('paymentmethod', None)
                transaction.descriptions= f"Le ha realizado una transferencia de {coins_to_extract} monedas al manager {admin.alias}."
                transaction.save(update_fields=['amount', 'admin', 'paymentmethod', 'descriptions'])
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)
            else:
                transaction = create_extracted_transactions(
                    from_user=player, amount=int(request.data["coins"]), status="cp",
                    admin=admin,
                    external_id=request.data.get('external_id', None),
                    paymentmethod=request.data.get('paymentmethod', None),
                    descriptions= f"Le ha realizado una transferencia de {coins_to_extract} monedas al manager {admin.alias}."
                    )

            create_transfer_transactions(
                amount= coins_to_extract,
                to_user=admin, status="cp",
                descriptions= f"Ha recibido una transferencia de {coins_to_extract} monedas del player {player.alias}."
                )
            
            FCMNOTIFICATION.send_fcm_message(
                user = admin.user,
                title = "Transferencia realizada en Domino Club",
                body = f"El player {player.name} le ha realizado una transferencia de {coins_to_extract} monedas."
                )

        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Nueva Extracción en Domino Club",
            body = f"Felicidades {player.name} 🎉, usted ha extraido {request.data['coins']} monedas de su cuenta en Domino Club."
            )
        
        return Response({'status': 'success', "message":'Balance recharged'}, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_request_extraction(request):
        try:
            player = Player.objects.get(user__id=request.user.id)
        except:
            return Response(data={'status': 'error', "message":"User not authenticated"}, status=status.HTTP_401_UNAUTHORIZED)
        
        if player.is_block:
            return Response(data={'status': 'error', "message":'El usuario esta bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT)
        
        if not player.earned_game:
            return Response(data={'status': 'error', "message":'Solo puedes extraer monedas ganadas en los juegos, contacta a los administradores.'}, status=status.HTTP_403_FORBIDDEN)
                
        min_extraction = int(os.environ.get('MIN_EXTRACTION',800))
        
        if player.total_coins < min_extraction:
            return Response(data={'status': 'error', "message":"You don't have enough amount"}, status=status.HTTP_409_CONFLICT)
        
        if player.total_coins < int(request.data["coins"]):
            return Response(data={'status': 'error', "message":"You don't have enough amount"}, status=status.HTTP_409_CONFLICT)
        
        player_ids = BankAccount.objects.filter(Q(account_number=request.data["card_number"])|Q(phone = request.data["phone"])).values_list('player__id', flat=True)
        check_block_player = BlockPlayer.objects.filter(player_blocked__id__in = player_ids).exists()
        if check_block_player:
           return Response(data={'status': 'error', "message":'Esta cuenta esta asociada a un player bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT) 
                
        new_bank = True
        try:
            new_bank = False
            bankaccount = BankAccount.objects.get(player__id = player.id, account_number=request.data["card_number"])
            if bankaccount and str(bankaccount.phone) != (request.data["phone"]):
                bankaccount.phone = request.data["phone"]
                bankaccount.save(update_fields=['phone'])
                new_bank = True
        except:
            bankaccount = BankAccount.objects.create(
                player = player, 
                account_number=request.data["card_number"],
                phone = request.data["phone"]
                )
            new_bank = True
        
        min_20 = datetime.now() - timedelta(minutes=20)
        transactions = Transaction.objects.filter(
            from_user__id=player.id, type='ex',
            amount=int(request.data["coins"]), last_status__in=['p', 'ip'], time__gte=min_20
        ).order_by('-time')
        
        transactions_exist = transactions.exists()
        send_request = False
        
        if not transactions_exist:
            transaction_id= shortuuid.random(length=6)               
            
            whatsapp_url = get_whatsapp_extraction_text(
                player= player,
                amount= int(request.data["coins"]),
                transaction_id= transaction_id,
                player_phone= request.data["phone"]
            )
            
            new_transaction = create_extracted_transactions(
                from_user=player, amount=int(request.data["coins"]), status="p",
                bankaccount=bankaccount, external_id=transaction_id,
                whatsapp_url=whatsapp_url
                )
            
            if new_transaction:
                send_request = DiscordConnector.send_transaction_request(
                    ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_EXTRACTION.key,
                    {   
                        'player_name': player.name,
                        'player_alias': player.alias,
                        'amount': request.data["coins"],
                        'coins':request.data["coins"],
                        'card_number': request.data["card_number"],
                        'player_phone': request.data["phone"],
                        'transaction_id': transaction_id,
                        'whatsapp_url': whatsapp_url
                    }
                )
            
            admins_list = Player.objects.filter(user__is_staff=True).values_list('user__id', flat=True)
            
            FCMNOTIFICATION.send_fcm_message_by_users_list(
                users = admins_list,
                title = "🚨Solicitud de Extracción🚨",
                body = f"👤 {player.alias} solicita retirar {request.data['coins']} monedas 💰."
                )
        
        if send_request or transactions_exist:            
            return Response({'status': 'success', "transaction_id": transaction_id if send_request else transactions.first().external_id
                }, status=status.HTTP_200_OK)
        
        return Response({'status': 'error', "message":'Your request could not be processed. Please try again.'}, status=status.HTTP_409_CONFLICT)
    
    @staticmethod
    def process_transfer(request):

        try:
            from_user = Player.objects.get(user__id = request.user.id)
        except:
            return Response(data={'status': 'error', "message":'You are not authorized.'}, status=status.HTTP_401_UNAUTHORIZED)

        transfer_coins = int(request.data["amount"])
        try:
            to_user = Player.objects.get(id=request.data["to_user"])
        except:
            return Response(data={'status': 'error', "message":'User not found.'}, status=status.HTTP_404_NOT_FOUND)
        
        if from_user.is_block or to_user.is_block:
            return Response(data={'status': 'error', "message":'El usuario esta bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT)
        
        # if not to_user.have_recharge:
        #     return Response(data={'status': 'error', "message":'El usuario debe recargar su cuenta primero, contacta a los administradores.'}, status=status.HTTP_403_FORBIDDEN)
        
        check, message = validate_tranfer(from_user, to_user, transfer_coins)
        if not check:
            return Response(data={'status': 'error', "message":message}, status=status.HTTP_409_CONFLICT)
        
        TRANSFER_PERCENT = os.getenv("TRANSFER_PERCENT")
        bank_amount = int(transfer_coins*int(TRANSFER_PERCENT)/100)
        transfer_amount = transfer_coins + bank_amount
        if from_user.total_coins< transfer_amount:
            return Response(data={'status': 'error', "message":"You don't have enough amount."}, status=status.HTTP_409_CONFLICT)
        
        PaymentService.make_transfer(from_user, to_user, transfer_coins, transfer_amount)

        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        bank.transfer_coins += bank_amount
        bank.save(update_fields=["transfer_coins"]) 
        
        create_transfer_transactions(
            amount= transfer_coins,
            to_user=to_user, status="cp",
            descriptions= f"El player {from_user.alias} le ha realizado una transferencia de {transfer_coins} monedas."
            )
           
        FCMNOTIFICATION.send_fcm_message(
            user = to_user.user,
            title = "Transferencia realizada en Domino Club",
            body = f"{to_user.name} usted ha recibido en su cuenta de Domino Club una transferencia de {transfer_coins} monedas."
            )

        create_transfer_transactions(
            amount= transfer_amount,
            from_user=from_user, status="cp",
            descriptions= f"Le ha realizado una transferencia de {transfer_coins} monedas al player {to_user.alias}."
            )
    
        FCMNOTIFICATION.send_fcm_message(
            user = from_user.user,
            title = "Transferencia realizada en Domino Club",
            body = f"{from_user.name} usted ha realizado de su cuenta de Domino Club una transferencia de {transfer_coins} monedas al player {to_user.name}. Se le descontó de su saldo {transfer_amount} monedas."
            )
                
        return Response({'status': 'success', "message":'Balance recharged'}, status=status.HTTP_200_OK)
    
    @staticmethod
    def make_transfer(from_user: Player, to_user: Player, coins_to_transfer: int, transfer_amount: int):
        
        to_user.recharged_coins+= coins_to_transfer
        to_user.save(update_fields=["recharged_coins"])
        
        from_user.earned_coins -= transfer_amount
        if from_user.earned_coins<0:
            from_user.recharged_coins += from_user.earned_coins
            from_user.earned_coins = 0

        from_user.save(update_fields=['earned_coins', 'recharged_coins'])
                
        return

    @staticmethod
    def process_select(request, transactions_id):
        try:
            transaction = Transaction.objects.get(id = transactions_id)
        except:
            return Response({'status': 'error', 'message': "Solicitud no encontrada"}, status=status.HTTP_404_NOT_FOUND) 
    
        if transaction.last_status != "p" or transaction.type in ["gm","pro","tr"]:
            return Response({'status': 'error', 'message': "Esta solicitud no esta disponible."}, status=status.HTTP_409_CONFLICT)
        
        if transaction.from_user and int(transaction.amount) > int(transaction.from_user.total_coins):
            return Response(data={'status': 'error', "message":"Este player no tiene suficientes monedas"}, status=status.HTTP_409_CONFLICT)
        
        try:
            admin = Player.objects.get(user__id = request.user.id, user__is_staff=True)
        except:
            return Response({'status': 'error', 'message': "No tienes permisos de administrador"}, status=status.HTTP_401_UNAUTHORIZED) 
        
        if transaction.type == 'rw' and not admin.user.is_superuser:
            return Response({'status': 'error', 'message': "No tienes permisos suficientes, contacta algun administrador."}, status=status.HTTP_409_CONFLICT)

        if transaction.admin is not None and not admin.user.is_superuser and transaction.admin.id != admin.id:
            return Response({'status': 'error', 'message': "Esta transacción ya fue seleccionada por otro administrador."}, status=status.HTTP_409_CONFLICT)
       

        transaction.admin = admin
        transaction.save(update_fields=['admin'])
        
        new_status = Status_Transaction.objects.create(status = 'ip')
        transaction.status_list.add(new_status)
              
        return Response(status=status.HTTP_204_NO_CONTENT)
    
    @staticmethod
    def reload_coins(transaction: Transaction, package_coins:int=None):
        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()
        
        player = transaction.to_user
        if not package_coins:
            recharged_coins = int(transaction.amount)
            code = transaction.paymentmethod
            if player.user.is_staff and transaction.paymentmethod == "transferencia":
                code = f"{transaction.paymentmethod}_admin"
            currency_rate = CurrencyRate.objects.filter(code=code)
            if currency_rate:
                recharged_coins = int(recharged_coins*currency_rate.first().rate_exchange)
        else:
            recharged_coins = package_coins

        player.recharged_coins+= recharged_coins
        player.save(update_fields=["recharged_coins"])
                
        if player.parent is not None and not player.reward_granted and player.parent.provider != ApiConstants.Provider.GOOGLE.value[0]:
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
                        "referred_user": str(player.alias)
                    }
                )   
            except Exception as error:
                logger.error(f"Error at pay promotion by referred user, exception={error}")
                
        bank.buy_coins+=transaction.amount
        bank.save(update_fields=['buy_coins'])

        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Nueva Recarga en Domino Club",
            body = f"{player.name} usted ha recargado su cuenta en Domino Club con {recharged_coins} monedas."
            )
        DiscordConnector.send_event(
            ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_RELOAD.key,
            {
                'player': player.alias,
                "amount": recharged_coins,
                "pay": transaction.amount,
                "paymentmethod": transaction.paymentmethod,
                'admin': transaction.admin.alias if transaction.admin else None
            }
        )
        return recharged_coins
    
    @staticmethod
    def extractions_coins(transaction: Transaction):
        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        bank.extracted_coins+=transaction.amount
        bank.save(update_fields=['extracted_coins'])
        
        player = transaction.from_user
        
        player.earned_coins -= transaction.amount
        if player.earned_coins<0:
            player.recharged_coins += player.earned_coins
            player.earned_coins = 0

        player.save(update_fields=['earned_coins', 'recharged_coins'])
        
        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Nueva Extracción en Domino Club",
            body = f"Felicidades {player.name} 🎉, usted ha extraido {transaction.amount} monedas de su cuenta en Domino Club."
            )

        DiscordConnector.send_event(
            ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_EXTRACTION.key,
            {
                'player': player.alias,
                "amount": transaction.amount,
                'admin': transaction.admin.alias if transaction.admin else None
            }
        )
    
    @staticmethod
    def process_confirm(request, transactions_id):
        try:
            transaction = Transaction.objects.get(id = transactions_id)
        except:
            return Response({'status': 'error', 'message': "Solicitud no encontrada"}, status=status.HTTP_404_NOT_FOUND) 
    
        if transaction.last_status != "ip" or transaction.type in ["gm","pro","tr"]:
            return Response({'status': 'error', 'message': "Esta solicitud no esta disponible."}, status=status.HTTP_409_CONFLICT)
        
        if transaction.from_user and int(transaction.amount) > int(transaction.from_user.total_coins):
            return Response(data={'status': 'error', "message":"Este player no tiene suficientes monedas"}, status=status.HTTP_409_CONFLICT)
        
        try:
            admin = Player.objects.get(user__id = request.user.id, user__is_staff=True)
        except:
            return Response({'status': 'error', 'message': "No tienes permisos de administrador"}, status=status.HTTP_401_UNAUTHORIZED) 
                
        if transaction.type == 'rl':
            if admin.user.is_superuser:
                transaction.admin = admin
                transaction.save(update_fields=['admin'])
                
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)

                recharged_coins = PaymentService.reload_coins(transaction)
            
                payment = Payment.objects.create(
                    external_id = transaction.external_id,
                    transaction = transaction,
                    user = transaction.to_user,
                    amount = transaction.amount,
                    paid_time = datetime.now(),
                    currency = "USD" if transaction.paymentmethod == "zelle" else "CUP"
                )
                payment_status = Status_Payment.objects.create(status = 'paid')
                payment.status_list.add(payment_status)

                transaction.amount = recharged_coins
                transaction.save(update_fields=["amount"])

                return Response({
                    'status': 'success',
                    "message":'Reload confirm',
                    "data":{
                        'player': transaction.to_user.alias,
                        "amount": str(transaction.amount),
                        "pay": str(payment.amount),
                        "paymentmethod": transaction.paymentmethod,
                            }                             
                                }, status=status.HTTP_200_OK)
            else:
                recharged_coins = int(transaction.amount)
                code = transaction.paymentmethod
                if admin.user.is_staff and transaction.paymentmethod == "transferencia":
                    code = f"{transaction.paymentmethod}_user"
                currency_rate = CurrencyRate.objects.filter(code=code)
                if currency_rate:
                    recharged_coins = int(recharged_coins*currency_rate.first().rate_exchange)

                if admin.total_coins< recharged_coins:
                    return Response(data={'status': 'error', "message":"No tienes suficientes monedas."}, status=status.HTTP_409_CONFLICT)

                player = transaction.to_user                
                
                PaymentService.make_transfer(admin, player, recharged_coins, recharged_coins)

                if admin.user.is_staff:
                    try:
                        manager = Manager.objects.get(user__id = admin.user.id)
                    except:
                        manager = None
        
                    if manager and not manager.users_list.filter(id = player.user.id).exists():
                        manager.users_list.add(player.user)

                transaction.admin = admin
                transaction.amount = recharged_coins
                transaction.descriptions= f"El manager {admin.alias} le ha realizado una transferencia de {recharged_coins} monedas."
                transaction.save(update_fields=['admin', 'descriptions', 'amount'])
                
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)

                if player.parent is not None and not player.reward_granted and player.parent.provider != ApiConstants.Provider.GOOGLE.value[0]:
                    try:
                        try:
                            bank = Bank.objects.all().first()
                        except:
                            bank = Bank.objects.create()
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
                                "referred_user": str(player.alias)
                            }
                        )   
                    except Exception as error:
                        logger.error(f"Error at pay promotion by referred user, exception={error}")

                FCMNOTIFICATION.send_fcm_message(
                    user = player.user,
                    title = "Nueva Recarga en Domino Club",
                    body = f"{player.name} usted ha recargado su cuenta en Domino Club con {recharged_coins} monedas."
                    )
                
                create_transfer_transactions(
                    amount= recharged_coins,
                    from_user=admin, status="cp",
                    descriptions= f"Le ha realizado una transferencia de {recharged_coins} monedas al player {player.alias}."
                    )
        
                FCMNOTIFICATION.send_fcm_message(
                    user = admin.user,
                    title = "Transferencia realizada en Domino Club",
                    body = f"Ha realizado una transferencia de {recharged_coins} monedas al player {player.name}."
                    )
                
                return Response({
                    'status': 'success',
                    "message":'Reload confirm',
                    "data":{
                        'player': transaction.to_user.alias,
                        "amount": str(transaction.amount),
                        "paymentmethod": transaction.paymentmethod,
                            }                             
                                }, status=status.HTTP_200_OK)

        elif transaction.type == 'ex':
            if admin.user.is_superuser:
                transaction.admin = admin
                transaction.save(update_fields=['admin'])
                
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)

                PaymentService.extractions_coins(transaction)

                payment = Payment.objects.create(
                    external_id = transaction.external_id,
                    transaction = transaction,
                    user = admin,
                    amount = transaction.amount,
                    paid_time = datetime.now()
                )
                payment_status = Status_Payment.objects.create(status = 'paid')
                payment.status_list.add(payment_status)
            else:
                coins_to_extract = transaction.amount
                player = transaction.from_user
                PaymentService.make_transfer(player, admin, coins_to_extract, coins_to_extract)

                transaction.admin = admin
                transaction.descriptions= f"Le ha realizado una transferencia de {coins_to_extract} monedas al manager {admin.alias}."
                transaction.save(update_fields=['admin', 'descriptions'])
                
                new_status = Status_Transaction.objects.create(status = 'cp')
                transaction.status_list.add(new_status)

                create_transfer_transactions(
                    amount= coins_to_extract,
                    to_user=admin, status="cp",
                    descriptions= f"Ha recibido una transferencia de {coins_to_extract} monedas del player {player.alias}."
                    )
                
                FCMNOTIFICATION.send_fcm_message(
                    user = admin.user,
                    title = "Transferencia realizada en Domino Club",
                    body = f"El player {player.name} le ha realizado una transferencia de {coins_to_extract} monedas."
                    )
                
                FCMNOTIFICATION.send_fcm_message(
                    user = player.user,
                    title = "Nueva Extracción en Domino Club",
                    body = f"Felicidades {player.name} 🎉, usted ha extraido {coins_to_extract} monedas de su cuenta en Domino Club."
                    )

            return Response({'status': 'success', "message":'Extraction confirm'}, status=status.HTTP_200_OK)
        elif transaction.type == 'rw' and admin.user.is_superuser:
            
            transaction.admin = admin
            transaction.save(update_fields=['admin'])
            
            new_status = Status_Transaction.objects.create(status = 'cp')
            transaction.status_list.add(new_status)

            if transaction.amount and transaction.amount>0:
                payment = Payment.objects.create(
                    external_id = transaction.external_id,
                    transaction = transaction,
                    user = admin,
                    amount = transaction.amount,
                    paid_time = datetime.now()
                )
                payment_status = Status_Payment.objects.create(status = 'paid')
                payment.status_list.add(payment_status)

                if transaction.reward.reward_type == "earned_coins":
                    player = transaction.to_user
                    if player.total_coins >= transaction.amount: 
                        player.earned_coins -= transaction.amount
                        if player.earned_coins<0:
                            player.recharged_coins += player.earned_coins
                            player.earned_coins = 0
                        player.save(update_fields=['earned_coins', 'recharged_coins'])

                        FCMNOTIFICATION.send_fcm_message(
                            user = player.user,
                            title = "Nueva Extracción en Domino Club",
                            body = f"Felicidades {player.name} 🎉, usted ha extraido {transaction.amount} monedas de su cuenta en Domino Club."
                        )
                        
                        DiscordConnector.send_event(
                            ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_EXTRACTION.key,
                            {
                                'player': player.alias,
                                "amount": transaction.amount,
                                'admin': transaction.admin.alias if transaction.admin else None
                            }
                        )

            return Response({'status': 'success', "message":'Premio entregado'}, status=status.HTTP_200_OK)
        else:
            return Response({'status': 'error', "message":'No esta disponible. Contacta algun administrador.'}, status=status.HTTP_409_CONFLICT)
        
    @staticmethod
    def process_cancel(request, transactions_id):
        try:
            transaction = Transaction.objects.get(id = transactions_id)
        except:
            return Response({'status': 'error', 'message': "Solicitud no encontrada"}, status=status.HTTP_404_NOT_FOUND) 
    
        if transaction.last_status in ["cc", "cp"] or transaction.type in ["gm","pro","tr"] or (not request.user.is_staff and transaction.last_status == "ip"):
            return Response({'status': 'error', 'message': "Esta solicitud no esta disponible."}, status=status.HTTP_409_CONFLICT)
        
        try:
            cancel_by = Player.objects.get(user__id = request.user.id)
        except:
            return Response({'status': 'error', 'message': "Fayó la autenticacion, vuelva a intentarlo."}, status=status.HTTP_401_UNAUTHORIZED) 
        
        transaction.admin = cancel_by
        transaction.save(update_fields=['admin'])
        
        new_status = Status_Transaction.objects.create(status = 'cc')
        transaction.status_list.add(new_status)
                
        return Response(status=status.HTTP_204_NO_CONTENT)
        
    @staticmethod
    def process_resume_game(request):
        alias = request.query_params.get('alias', None)
        game_id = request.query_params.get('game_id', None)
        from_at_str = request.query_params.get('from_at', None)
        to_at_str = request.query_params.get('to_at', None)
        traceback = request.query_params.get('traceback', False)

        if not alias:
            return Response(data={
                'status': 'success',
                "message": "Nothing to summarize"
            }, status=status.HTTP_200_OK)
        
        try:
            player = Player.objects.get(alias = alias)
        except:
            return Response(data={
                    'status': 'success',
                    "message": "Nothing to summarize"
                }, status=status.HTTP_200_OK)

        requets_filters = (Q(from_user__alias = alias) | Q(to_user__alias = alias))
        if game_id:
            requets_filters &= Q(game__id = game_id)
        
        formats = [
            "%d-%m-%Y %H:%M:%S",  # 12-06-2025 11:47:10
            "%d-%m-%Y %H:%M",       # 12-06-2025 11:47
            "%d-%m-%Y %H",          # 12-06-2025 11
            "%d-%m-%Y",             # 12-06-2025
        ]        
        if from_at_str:
            for fmt in formats:
                try:
                    from_at = datetime.strptime(from_at_str, fmt)
                except:
                    continue
            requets_filters &= Q(time__gte = from_at)
        if to_at_str:
            for fmt in formats:
                try:
                    to_at = datetime.strptime(to_at_str, fmt)
                except:
                    continue
            requets_filters &= Q(time__lte = to_at)
                
        queryset = Transaction.objects.filter(type='gm').filter(requets_filters).order_by("game")

        list_games = queryset.values("game").distinct("game")

        queryset = queryset.order_by("time")
        
        total_amount_win = 0
        total_amount_loss = 0
        totals_list_games = []
        for game_element in list_games:
            game_transactions = queryset.filter(game__id = game_element["game"])
            amount_win = game_transactions.exclude(to_user__isnull=True).aggregate(total=Sum('amount'))['total'] or 0
            amount_loss = game_transactions.exclude(from_user__isnull=True).aggregate(total=Sum('amount'))['total'] or 0
            total_amount_win += amount_win
            total_amount_loss += amount_loss
            dict_resume = {
                "game_id" : game_element["game"],
                "totals_games": 0,
                "amount_win": amount_win,
                "amount_loss": amount_loss,
                "balance": amount_win - amount_loss
            }
            for trans in game_transactions:
                if trans.descriptions:
                    description_list = trans.descriptions.split(" ")
                    if ("gane" in description_list) or ("perdi" in description_list) or ("salir" in description_list):
                        dict_resume["totals_games"] += 1 
                else:
                    pass
            
            totals_list_games.append(dict_resume)
        
        transaction_data = {
                "player_name": player.name if player else " ",
                "player_alias": player.alias if player else " ",
                "player_coins": (player.recharged_coins + player.earned_coins) if player else 0,
                "from_day": (queryset.first().time - timedelta(hours=4)).strftime('%d/%m/%Y  %H:%M:%S'),
                "to_day": (queryset.last().time - timedelta(hours=4)).strftime('%d/%m/%Y  %H:%M:%S'),
                "total_amount_win": str(total_amount_win),
                "total_amount_loss": str(total_amount_loss),
                "total_balance": str(total_amount_win - total_amount_loss),
                "list_games": totals_list_games,
                "traceback": queryset if traceback else None
            }


        pdf_out = create_resume_game_pdf(transaction_data)

        response = HttpResponse(pdf_out, content_type='application/pdf')
        response['Content-Disposition'] = 'attachment; filename="'+ 'model_'+str(player.alias)+'.pdf"'
        return response
    
    @staticmethod
    def process_payment(request):
        try:
            user = Player.objects.get(user__id = request.user.id)
        except:
            return Response(data={'status': 'error', "message":'Player not found'}, status=status.HTTP_404_NOT_FOUND)
        
        amount = 0
        package = None
        if not "package_id" in request.data:
            if int(request.data['amount']) < int(1):
                return Response(data={'status': 'error', "message":'El valor debe ser mayor que 0.'}, status=status.HTTP_409_CONFLICT)
            amount = request.data['amount']
        else:
            try:
                package = PackageCoins.objects.get(id = request.data["package_id"])
            except Exception as error:
                return Response(
                    data={'status': 'error', "message":'Paquete no disponible'}, status=status.HTTP_404_NOT_FOUND
                )
            amount = package.amount
        
        response, error = PayPalConnector.create_payment(amount = amount, user_email= user.email)

        if error:
            return error
        
        if response["status"] == "success":
            new_transaction = create_reload_transactions(
                to_user=user, amount=int(amount), status="p", external_id=response["external_id"],
                paymentmethod= "paypal"
                )
            payment = Payment.objects.create(
                external_id = response["external_id"],
                transaction = new_transaction,
                user = user,
                amount = amount,
                package_coins = package if package else None
            )
            status_payment = Status_Payment.objects.create(
                status = "pending"
            )
            payment.status_list.add(status_payment)
            return Response(data = response, status=status.HTTP_200_OK)
        else:
            return Response(data = response, status=status.HTTP_400_BAD_REQUEST)
    
    @staticmethod
    def process_paypal_capture(request):
        # check_payment = Payment.objects.filter(
        #     external_id=request.data["external_id"], last_status='pending'
        # ).exists()
        # if not check_payment:
        #     return Response(data = {
        #         "status": "error",
        #         "message": "Solicitud de pago no encontrado."
        #     }, status=status.HTTP_404_NOT_FOUND)

        response = PayPalConnector.capture_payment(external_id=request.data["external_id"])

        ### Quitar despues que se terminen las pruebas
        DiscordConnector.send_error(f"Pago de paypal Completado: {response}.\n External_id: {request.data["external_id"]},\n Package: {request.data["package_id"]},\n User: {request.user.id}")
        ######
        
        if response:
            package = PackageCoins.objects.get(id = request.data["package_id"])
            payment, create = Payment.objects.get_or_create(
                    external_id= request.data["external_id"],
                    package_coins = package,
                    user = Player.objects.get(user__id = request.user.id),
                    paid_time = datetime.now(),
                    amount = package.amount
                )
            payment_status = Status_Payment.objects.create(status = "paid")            
            payment.status_list.add(payment_status)
            
            transaction = Transaction.objects.create(
                to_user= payment.user,
                amount= package.amount,
                type='rl',
                external_id= request.data["external_id"],
                paymentmethod='paypal'
                )            
            payment.transaction = transaction
            payment.save(update_fields=['transaction'])

            new_status = Status_Transaction.objects.create(status = 'cp')            
            transaction.status_list.add(new_status)

            PaymentService.reload_coins(payment.transaction, package_coins= payment.package_coins.coin_amount)

            return Response(data = {
                "status": "success",
                "message": "Payment captured successfully"
            }, status=status.HTTP_200_OK)
        else:
            return Response(data = {
                "status": "error",
                "message": "Fallo al completar el pago"
            }, status=status.HTTP_400_BAD_REQUEST)

    @staticmethod
    def process_list_package_coins(request):
        queryset = PackageCoins.objects.all()
        serializer = PackageCoinsSerializer(queryset, many=True)
        return Response(data= serializer.data, status=status.HTTP_200_OK)

    @staticmethod
    def process_marketin_promotion(request):

        try:
            player = Player.objects.get(user__id = request.user.id)
        except Player.DoesNotExist:
            return Response(data={'status': 'error', "message":'Debe iniciar seción y vuelva a intentar'}, status=status.HTTP_401_UNAUTHORIZED)

        if player.id != request.data["player_id"]:
            return Response(data={'status': 'error', "message":'No tienes permitido realizar esta operación.'}, status=status.HTTP_401_UNAUTHORIZED)
        
        if player.is_block:
            return Response(data={'status': 'error', "message":'El usuario esta bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT)

        ## Validar cuantas veces al dia
        valid, error = validate_promotion_movie(player)
        if not valid:
            return Response(
                data={'status': 'error', "message":error},
                status=status.HTTP_409_CONFLICT
            )

        ## validar que el token es correcto
        secret_apk_key = os.getenv("SECRET_APK_KEY", "domino_club_2025")
        text_encode = f"{player.id}_{secret_apk_key}"
        token_hash_sha256 = hashlib.sha256(text_encode.encode()).hexdigest()
        
        token = request.data.get("token", None)
        
        if not token or token != token_hash_sha256:
            return Response(data={'status': 'error', "message":'Token no valido'}, status=status.HTTP_403_FORBIDDEN)        

        promotions_coins = get_coins_by_country(player)

        player.recharged_coins+= int(promotions_coins)
        player.save(update_fields=["recharged_coins"])

        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        bank.promotion_coins+=int(promotions_coins)
        bank.save(update_fields=['promotion_coins'])  
        
        create_transactions(
            amount= int(promotions_coins),
            to_user= player,
            status="cp",
            type="pro_mov",
            descriptions=f"El player {player.alias} ha ganado {promotions_coins} por la promoción de videos."
        )
        
        DiscordConnector.send_event(
            "Promoción",
            {
                'player': player.alias,
                "amount": promotions_coins,
                "type": "Marketing Promotion"
            }
        )

        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Promoción en Domino Club",
            body = f"{player.name} usted ha recibido una promoción en su cuenta de Domino Club con {promotions_coins} monedas."
            )
        
        return Response({'status': 'success', "coins":promotions_coins}, status=status.HTTP_200_OK)

    @staticmethod
    def process_payment_google(request):

        try:
            player = Player.objects.get(user__id = request.user.id)
        except Player.DoesNotExist:
            return Response(data={'status': 'error', "message":'Debe iniciar seción y vuelva a intentar'}, status=status.HTTP_401_UNAUTHORIZED)

        if player.id != request.data["player_id"]:
            return Response(data={'status': 'error', "message":'No tienes permitido realizar esta operación.'}, status=status.HTTP_401_UNAUTHORIZED)
        
        if player.is_block:
            return Response(data={'status': 'error', "message":'El usuario esta bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT)

        ## validar que el token es correcto
        secret_apk_key = os.getenv("SECRET_APK_KEY", "domino_club_2025")
        text_encode = f"{player.id}_{request.data['coins']}_{secret_apk_key}"
        token_hash_sha256 = hashlib.sha256(text_encode.encode()).hexdigest()
        
        token = request.data.get("token", None)
        
        if not token or token != token_hash_sha256:
            logger.critical(f"Error en el token para realizar el pago desde Google de {request.data["coins"]} monedas.\n player: {player.alias}")
            return Response(data={'status': 'error', "message":'Token no valido. Vuelva a intentar.'}, status=status.HTTP_403_FORBIDDEN)        

        player.recharged_coins+= int(request.data["coins"])
        player.save(update_fields=["recharged_coins"])

        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        bank.buy_coins+=int(request.data["coins"])
        bank.save(update_fields=['buy_coins'])
        
        new_transaction = create_reload_transactions(
            amount= int(request.data["coins"]),
            to_user= player,
            status="cp",
            paymentmethod="google",
            descriptions=f"El player {player.alias} ha comprado {request.data['coins']} monedas desde google."
        )

        pay_amount = request.data.get('pay', 0)
        ###########################################
        if pay_amount == 50 or pay_amount == "50":
            # Se hace esto pq para la apk es mejor trabajar con enteros que con decimales
            pay_amount = 0.50
        ###########################################
        
        payment = Payment.objects.create(
            transaction = new_transaction,
            user = player,
            amount = pay_amount,
            paid_time = datetime.now(),
            currency = "USD"
        )
        status_payment = Status_Payment.objects.create(
            status = "paid"
        )
        payment.status_list.add(status_payment)
        
        DiscordConnector.send_event(
            ApiConstants.AdminNotifyEvents.ADMIN_EVENT_NEW_RELOAD.key,
            {
                'player': player.alias,
                "amount": request.data['coins'],
                "pay": pay_amount,
                "paymentmethod": "google",
                'admin': None
            }
        )

        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Nueva Recarga en Domino Club",
            body = f"{player.name} usted ha recargado su cuenta en Domino Club con {request.data['coins']} monedas."
        )
        
        return Response({'status': 'success', "message":'Balance recharged'}, status=status.HTTP_200_OK)
    
    @staticmethod
    def process_google_review(request):

        try:
            player = Player.objects.get(user__id = request.user.id)
        except Player.DoesNotExist:
            return Response(data={'status': 'error', "message":'Debe iniciar seción y vuelva a intentar'}, status=status.HTTP_401_UNAUTHORIZED)

        if player.id != request.data["player_id"]:
            return Response(data={'status': 'error', "message":'No tienes permitido realizar esta operación.'}, status=status.HTTP_401_UNAUTHORIZED)
        
        if player.is_block:
            return Response(data={'status': 'error', "message":'El usuario esta bloqueado, contacta a los administradores.'}, status=status.HTTP_409_CONFLICT)

        if player.google_review:
            return Response(data={'status': 'error', "message":"Ya has realizado una reseña en Google."}, status=status.HTTP_409_CONFLICT
            )

        ## validar que el token es correcto
        secret_apk_key = os.getenv("SECRET_APK_KEY", "domino_club_2025")
        text_encode = f"{player.id}_{secret_apk_key}"
        token_hash_sha256 = hashlib.sha256(text_encode.encode()).hexdigest()
        
        token = request.data.get("token", None)
        
        if not token or token != token_hash_sha256:
            return Response(data={'status': 'error', "message":'Token no valido'}, status=status.HTTP_403_FORBIDDEN)        

        try:
            promotions_coins = int(os.getenv("COINS_BY_GOOGLE_REVIEW", 0))
        except Exception as error:
            logger.error(f"Error en la configuracion del COINS_BY_GOOGLE_REVIEW. Error: {error}")
            return Response(data={'status': 'error', "message":'Error en la configuración del sistema, contacte a los administradores.'}, status=status.HTTP_409_CONFLICT)

        player.recharged_coins+= promotions_coins
        player.google_review = True
        player.save(update_fields=["recharged_coins", "google_review"])

        try:
            bank = Bank.objects.all().first()
        except:
            bank = Bank.objects.create()

        bank.promotion_coins+= promotions_coins
        bank.save(update_fields=['promotion_coins'])  
        
        create_transactions(
            amount= promotions_coins,
            to_user= player,
            status="cp",
            type="pro",
            descriptions=f"El player {player.alias} ha ganado {promotions_coins} por comentar en Google."
        )
        
        DiscordConnector.send_event(
            "Promoción",
            {
                'player': player.alias,
                "amount": promotions_coins,
                "type": "Google Review"
            }
        )

        FCMNOTIFICATION.send_fcm_message(
            user = player.user,
            title = "Promoción en Domino Club",
            body = f"{player.name} usted ha recibido una promoción en su cuenta de Domino Club con {promotions_coins} monedas."
            )
        
        return Response({'status': 'success', "coins":promotions_coins}, status=status.HTTP_200_OK)

    