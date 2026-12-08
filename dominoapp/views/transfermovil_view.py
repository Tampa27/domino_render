import hashlib
import hmac
import json
import logging
import os
import time

from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from dominoapp.services.transfermovil_service import TransfermovilService

logger = logging.getLogger('django')


class TransfermovilWebhookView(APIView):
    """
    Recibe la confirmacion que el relay PHP reenvia desde el hosting .cu.

    Se autentica con HMAC (no con JWT): el relay firma el cuerpo con
    TRANSFERMOVIL_WEBHOOK_SECRET.
    """

    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        secret = os.environ.get('TRANSFERMOVIL_WEBHOOK_SECRET', '')
        if not secret:
            logger.critical(
                'TRANSFERMOVIL_WEBHOOK_SECRET no configurado; webhook rechazado.'
            )
            return Response(
                data={'status': 'error', 'message': 'Webhook no configurado.'},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        timestamp = request.headers.get('X-TM-Timestamp', '')
        signature = request.headers.get('X-TM-Signature', '')
        raw_body = request.body or b''

        if not timestamp.isdigit() or not signature:
            return Response(
                data={'status': 'error', 'message': 'Firma faltante.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            skew = int(os.environ.get('TRANSFERMOVIL_WEBHOOK_SKEW', '300'))
        except (TypeError, ValueError):
            skew = 300

        if abs(time.time() - int(timestamp)) > skew:
            return Response(
                data={'status': 'error', 'message': 'Timestamp fuera de rango.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        message = f"{timestamp}\n".encode('utf-8') + raw_body
        expected = hmac.new(
            secret.encode('utf-8'),
            message,
            hashlib.sha256,
        ).hexdigest()

        if not hmac.compare_digest(expected, signature.lower()):
            logger.warning('Webhook Transfermovil con firma invalida.')
            return Response(
                data={'status': 'error', 'message': 'Firma invalida.'},
                status=status.HTTP_401_UNAUTHORIZED,
            )

        try:
            payload = json.loads(raw_body.decode('utf-8') or '{}')
        except (ValueError, UnicodeDecodeError):
            return Response(
                data={'status': 'error', 'message': 'JSON invalido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not isinstance(payload, dict):
            return Response(
                data={'status': 'error', 'message': 'Payload invalido.'},
                status=status.HTTP_400_BAD_REQUEST,
            )

        event_id = request.headers.get('X-TM-Event-Id', '')
        if event_id:
            payload.setdefault('event_id', event_id)

        return TransfermovilService.confirm_webhook(payload)
