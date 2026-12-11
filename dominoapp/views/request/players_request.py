from rest_framework import status
import datetime
from dominoapp.utils.api_http import RequestValidator
from dominoapp.utils.constants import ApiConstants

def parse_filter_datetime(value: str, end_of_day: bool = False) -> datetime.datetime:
    formats = [
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
        "%d-%m-%Y %H",
        "%d-%m-%Y",
    ]
    for fmt in formats:
        try:
            parsed = datetime.datetime.strptime(value, fmt)
            # Para filtros por fecha sin hora, usamos rango completo del dia.
            if fmt == "%d-%m-%Y" and end_of_day:
                return parsed.replace(hour=23, minute=59, second=59, microsecond=999999)
            return parsed
        except ValueError:
            continue
    raise ValueError("Invalid datetime format")

class PlayerRequest:

    @staticmethod
    def validate_retrieve(player_id):
        is_valid = False
        message = None
        status_response = None

        is_valid = RequestValidator.validate_numeric(player_id)

        if not is_valid:
            message = "Player ID have wrong value"
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_create(request):
        is_valid = False
        message = None
        status_response = None

        required_keys = [
            "email",
            "alias"
        ]

        is_valid, message = RequestValidator.validate_required_key(request, required_keys)
        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        validators = {
            "email": RequestValidator.validate_email,
            "alias": RequestValidator.validate_string,
            "phone": RequestValidator.validate_phone_number,
            "photo_url": RequestValidator.validate_url,
            "name": RequestValidator.validate_string,
            "lat": RequestValidator.validate_decimal,
            "lng": RequestValidator.validate_decimal,
            "timezone": RequestValidator.validate_text,
            "send_game_notifications": RequestValidator.validate_boolean
        }
        
        is_valid, message = RequestValidator.validate_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_update(request, is_partial):
        is_valid = False
        message = None
        status_response = None

        if not is_partial:
            required_keys = [
                "email",
                "alias"
            ]

            is_valid, message = RequestValidator.validate_required_key(request, required_keys)
            if not is_valid:
                message = message
                status_response = status.HTTP_400_BAD_REQUEST
                return is_valid, message, status_response

        validators = {
            "email": RequestValidator.validate_email,
            "phone": RequestValidator.validate_phone_number,
            "alias": RequestValidator.validate_string,
            "photo_url": RequestValidator.validate_url,
            "name": RequestValidator.validate_string,
            "lat": RequestValidator.validate_decimal,
            "lng": RequestValidator.validate_decimal,
            "timezone": RequestValidator.validate_text,
            "send_game_notifications": RequestValidator.validate_boolean,
            "send_in_pair_notifications": RequestValidator.validate_boolean,
            "send_invitation_notifications": RequestValidator.validate_boolean,
            "admin_active": RequestValidator.validate_boolean
        }
        
        is_valid, message = RequestValidator.validate_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_login(request):
        is_valid = False
        message = None
        status_response = None
        
        required_keys = [
            "token"
        ]

        is_valid, message = RequestValidator.validate_required_key(request, required_keys)
        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        validators = {
            "token": RequestValidator.validate_string,
            "source": RequestValidator.validate_string,
            "refer_code": RequestValidator.validate_short_uuid,
            "fcm_token": RequestValidator.validate_text
        }
        
        is_valid, message = RequestValidator.validate_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_fcm_register(request):
        is_valid = False
        message = None
        status_response = None
        
        required_keys = [
            "fcm_token"
        ]

        is_valid, message = RequestValidator.validate_required_key(request, required_keys)
        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        validators = {
            "fcm_token": RequestValidator.validate_text,
            "country": RequestValidator.validate_string_or_empty,
        }
        
        is_valid, message = RequestValidator.validate_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_send_notification(request):
        is_valid = False
        message = None
        status_response = None
        
        required_keys = [
            "text",
            "title"
        ]

        is_valid, message = RequestValidator.validate_required_key(request, required_keys)
        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        validators = {
            "player_id": RequestValidator.validate_numeric,
            "text": RequestValidator.validate_text,
            "title": RequestValidator.validate_text
        }
        
        is_valid, message = RequestValidator.validate_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    
    @staticmethod
    def validate_rankin(request):
        is_valid = False
        message = None
        status_response = None
        
        validators = {
            "ordering": RequestValidator.validate_string,
            "search": RequestValidator.validate_string,
            "page": RequestValidator.validate_numeric,
            "page_size": RequestValidator.validate_numeric,
            "start_date": RequestValidator.validate_timestamp,
            "end_date": RequestValidator.validate_timestamp,
        }
        
        is_valid, message = RequestValidator.validate_query_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_personal_rankin(request):
        is_valid = False
        message = None
        status_response = None
        
        validators = {
            "start_date": RequestValidator.validate_timestamp,
            "end_date": RequestValidator.validate_timestamp
        }
        
        is_valid, message = RequestValidator.validate_query_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response
    
    @staticmethod
    def validate_last_game(request):
        is_valid = False
        message = None
        status_response = None

        required_keys = [
            "table_no"
        ]

        is_valid, message = RequestValidator.validate_required_params(request, required_keys)
        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        validators = {
            "table_no": RequestValidator.validate_numeric,
            "from_time": RequestValidator.validate_timestamp,
            "to_time": RequestValidator.validate_timestamp
        }

        is_valid, message = RequestValidator.validate_query_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response

        from_time = request.query_params.get("from_time")
        to_time = request.query_params.get("to_time")

        if bool(from_time) != bool(to_time):
            return False, "Los filtros from_time y to_time deben enviarse juntos.", status.HTTP_400_BAD_REQUEST

        if from_time and to_time:
            try:
                from_dt = parse_filter_datetime(from_time)
                to_dt = parse_filter_datetime(to_time)
            except ValueError:
                return False, "Formato de fecha invalido.", status.HTTP_400_BAD_REQUEST

            if from_dt > to_dt:
                return False, "from_time no puede ser mayor que to_time.", status.HTTP_400_BAD_REQUEST

        return True, message, status_response

    @staticmethod
    def validate_list_notifications(request):
        is_valid = False
        message = None
        status_response = None
        
        validators = {
            "ordering": RequestValidator.validate_string,
            "page": RequestValidator.validate_numeric,
            "page_size": RequestValidator.validate_numeric,
            "seen": RequestValidator.validate_boolean
        }
        
        is_valid, message = RequestValidator.validate_query_params(request, validators)

        if not is_valid:
            message = message
            status_response = status.HTTP_400_BAD_REQUEST
            return is_valid, message, status_response       

        return True, message, status_response