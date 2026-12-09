import logging
from decimal import Decimal, InvalidOperation

import shortuuid
from django.db import transaction as db_transaction
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response

from dominoapp.connectors.transfermovil_connector import TransfermovilConnector
from dominoapp.models import (
    PackageCoins,
    Payment,
    Player,
    Status_Payment,
    Status_Transaction,
    Transaction,
)
from dominoapp.services.payments_service import PaymentService
from dominoapp.utils.transactions import create_reload_transactions

logger = logging.getLogger('django')


class TransfermovilService:

    @staticmethod
    def create_payment(request):
        try:
            player = Player.objects.get(user__id=request.user.id)
        except Player.DoesNotExist:
            return Response(
                data={'status': 'error', 'message': 'Player not found'},
                status=status.HTTP_404_NOT_FOUND,
            )

        package = None
        if 'package_id' in request.data:
            try:
                package = PackageCoins.objects.get(id=request.data['package_id'])
            except PackageCoins.DoesNotExist:
                return Response(
                    data={'status': 'error', 'message': 'Paquete no disponible'},
                    status=status.HTTP_404_NOT_FOUND,
                )

            # Transfermovil opera en CUP. Los paquetes en USD (PayPal/Zelle)
            # no se pueden cobrar por esta via.
            if str(package.currency or '').upper() != 'CUP':
                return Response(
                    data={
                        'status': 'error',
                        'message': 'Los paquetes para Transfermovil deben estar en CUP.',
                    },
                    status=status.HTTP_409_CONFLICT,
                )

            amount = package.amount
        else:
            try:
                amount = Decimal(str(request.data.get('amount', 0)))
            except (InvalidOperation, TypeError, ValueError):
                amount = Decimal('0')

            if amount < 1:
                return Response(
                    data={
                        'status': 'error',
                        'message': 'El valor debe ser mayor que 0.',
                    },
                    status=status.HTTP_409_CONFLICT,
                )

        amount = amount.quantize(Decimal('0.01'))
        currency = 'CUP'

        reference = shortuuid.uuid()
        transaction_obj = create_reload_transactions(
            to_user=player,
            amount=int(amount),
            status='p',
            external_id=reference,
            paymentmethod='transfermovil',
        )

        if transaction_obj is None:
            return Response(
                data={'status': 'error', 'message': 'No se pudo crear la transaccion.'},
                status=status.HTTP_409_CONFLICT,
            )

        payment = Payment.objects.create(
            external_id=reference,
            transaction=transaction_obj,
            user=player,
            amount=amount,
            package_coins=package,
            currency=currency,
        )
        payment.status_list.add(Status_Payment.objects.create(status='pending'))

        relay_data, error = TransfermovilConnector.create_payment(
            reference=reference,
            amount=amount,
            currency=currency,
            phone=player.phone,
            description=f'Domino Club - Recarga {amount} {currency}',
        )

        if error:
            payment.status_list.add(Status_Payment.objects.create(status='canceled'))
            transaction_obj.status_list.add(
                Status_Transaction.objects.create(status='cc')
            )
            return error

        return Response(
            data={
                'status': 'success',
                'reference': reference,
                'payment': relay_data.get('payment', relay_data),
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def get_status(request, reference):
        """
        Estado local del pago para que la app pueda consultar sin esperar
        al webhook. Si sigue pendiente, se le pregunta al relay una vez.
        """
        reference = str(reference or '').strip()
        if not reference:
            return Response(
                data={'status': 'error', 'message': 'reference requerida.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        try:
            player = Player.objects.get(user__id=request.user.id)
        except Player.DoesNotExist:
            return Response(
                data={'status': 'error', 'message': 'Player not found'},
                status=status.HTTP_404_NOT_FOUND,
            )

        payment = Payment.objects.filter(
            external_id=reference,
            user=player,
        ).first()

        if payment is None:
            return Response(
                data={'status': 'error', 'message': 'Pago no encontrado.'},
                status=status.HTTP_404_NOT_FOUND,
            )

        payment_status = payment.last_status

        if payment_status == 'pending':
            relay_data, error = TransfermovilConnector.get_status(reference)
            if not error and relay_data:
                remote_status = str(relay_data.get('payment_status') or '').lower()
                if remote_status in ('paid', 'canceled'):
                    TransfermovilService.confirm_webhook({
                        'reference': reference,
                        'status': remote_status,
                    })
                    payment.refresh_from_db()
                    payment_status = payment.last_status

        return Response(
            data={
                'status': 'success',
                'reference': reference,
                'payment_status': payment_status,
                'amount': str(payment.amount),
                'currency': payment.currency,
            },
            status=status.HTTP_200_OK,
        )

    @staticmethod
    def confirm_webhook(payload):
        reference = str(payload.get('reference') or '').strip()
        payment_status = str(payload.get('status') or '').strip().lower()

        if not reference or payment_status not in ('paid', 'canceled', 'pending'):
            return Response(
                data={'status': 'error', 'message': 'Payload invalido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        with db_transaction.atomic():
            payment = (
                Payment.objects.select_for_update()
                .filter(external_id=reference)
                .first()
            )

            if payment is None:
                logger.error(
                    f"Webhook Transfermovil con reference desconocida: {reference}"
                )
                return Response(
                    data={'status': 'error', 'message': 'Pago no encontrado.'},
                    status=status.HTTP_404_NOT_FOUND,
                )

            current_status = payment.last_status

            if current_status == 'paid':
                return Response(
                    data={
                        'status': 'success',
                        'message': 'Pago ya procesado.',
                        'reference': reference,
                    },
                    status=status.HTTP_200_OK,
                )

            if payment_status == 'pending':
                return Response(
                    data={'status': 'success', 'message': 'Pago pendiente.'},
                    status=status.HTTP_200_OK,
                )

            if payment_status == 'canceled':
                if current_status != 'canceled':
                    payment.status_list.add(
                        Status_Payment.objects.create(status='canceled')
                    )
                return Response(
                    data={'status': 'success', 'message': 'Pago cancelado.'},
                    status=status.HTTP_200_OK,
                )

            # payment_status == 'paid'
            payment.paid_time = timezone.now()
            payment.save(update_fields=['paid_time'])
            payment.status_list.add(Status_Payment.objects.create(status='paid'))

            transaction_obj = payment.transaction
            if transaction_obj is None:
                transaction_obj = Transaction.objects.create(
                    to_user=payment.user,
                    amount=payment.amount,
                    type='rl',
                    external_id=reference,
                    paymentmethod='transfermovil',
                )
                payment.transaction = transaction_obj
                payment.save(update_fields=['transaction'])

            if transaction_obj.last_status != 'cp':
                transaction_obj.status_list.add(
                    Status_Transaction.objects.create(status='cp')
                )
                package_coins = (
                    payment.package_coins.coin_amount
                    if payment.package_coins
                    else None
                )
                PaymentService.reload_coins(
                    transaction_obj,
                    package_coins=package_coins,
                )

            logger.info(f"Pago Transfermovil confirmado: {reference}")

        return Response(
            data={
                'status': 'success',
                'message': 'Pago confirmado.',
                'reference': reference,
            },
            status=status.HTTP_200_OK,
        )
