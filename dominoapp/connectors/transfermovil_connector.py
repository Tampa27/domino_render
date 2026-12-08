import hashlib
import hmac
import json
import logging
import os
import time

import requests
from rest_framework import status
from rest_framework.response import Response

logger = logging.getLogger('django')


class TransfermovilConnector:
    """
    Cliente firmado contra el relay PHP desplegado en el hosting .cu.

    Variables de entorno:
      TRANSFERMOVIL_RELAY_URL      https://doble9.nat.cu
      TRANSFERMOVIL_RELAY_SECRET   secreto compartido con tm/config.local.php
      TRANSFERMOVIL_RELAY_TIMEOUT  segundos (25 por defecto)
      TRANSFERMOVIL_RELAY_VERIFY   True por defecto; no desactivar en produccion
    """

    @staticmethod
    def _settings():
        base_url = os.environ.get('TRANSFERMOVIL_RELAY_URL', '').rstrip('/')
        secret = os.environ.get('TRANSFERMOVIL_RELAY_SECRET', '')
        try:
            timeout = int(os.environ.get('TRANSFERMOVIL_RELAY_TIMEOUT', '25'))
        except (TypeError, ValueError):
            timeout = 25
        verify = os.environ.get('TRANSFERMOVIL_RELAY_VERIFY', 'True').lower() not in (
            '0', 'false', 'no', 'off'
        )
        return base_url, secret, timeout, verify

    @staticmethod
    def _signature(timestamp, body, secret):
        message = f"{timestamp}\n{body}".encode('utf-8')
        return hmac.new(secret.encode('utf-8'), message, hashlib.sha256).hexdigest()

    @staticmethod
    def _error(message, http_status=status.HTTP_502_BAD_GATEWAY):
        return Response(
            data={'status': 'error', 'message': message},
            status=http_status,
        )

    @staticmethod
    def _post(path, payload):
        base_url, secret, timeout, verify = TransfermovilConnector._settings()

        if not base_url or not secret:
            logger.critical('Transfermovil relay no configurado (URL o secreto vacios).')
            return None, TransfermovilConnector._error(
                'Transfermovil no esta configurado.',
                status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        body = json.dumps(payload, separators=(',', ':'), ensure_ascii=False)
        timestamp = str(int(time.time()))
        headers = {
            'Content-Type': 'application/json',
            'Accept': 'application/json',
            'X-TM-Timestamp': timestamp,
            'X-TM-Signature': TransfermovilConnector._signature(timestamp, body, secret),
        }

        try:
            response = requests.post(
                f"{base_url}{path}",
                data=body.encode('utf-8'),
                headers=headers,
                timeout=timeout,
                verify=verify,
            )
        except requests.RequestException as error:
            logger.error(f"Error contactando el relay de Transfermovil: {error}")
            return None, TransfermovilConnector._error(
                'No se pudo contactar el relay de Transfermovil.',
            )

        try:
            data = response.json()
        except ValueError:
            data = None

        if response.status_code >= 400:
            message = 'El relay de Transfermovil devolvio un error.'
            if isinstance(data, dict):
                message = str(data.get('message') or data.get('code') or message)
            logger.error(
                f"Relay Transfermovil respondio {response.status_code}: {message}"
            )
            return None, TransfermovilConnector._error(message)

        if not isinstance(data, dict):
            return None, TransfermovilConnector._error(
                'Respuesta invalida del relay de Transfermovil.',
            )

        return data, None

    @staticmethod
    def create_payment(reference, amount, currency='CUP', phone=None, description=None):
        payload = {
            'reference': str(reference),
            'amount': str(amount),
            'currency': str(currency),
            'phone': phone or '',
            'description': description or '',
        }
        return TransfermovilConnector._post('/tm/pay.php', payload)

    @staticmethod
    def get_status(reference):
        return TransfermovilConnector._post(
            '/tm/status.php',
            {'reference': str(reference)},
        )
