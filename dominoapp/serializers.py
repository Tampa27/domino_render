import os
from rest_framework import serializers
from datetime import datetime, timedelta
from decimal import Decimal
from django.db.models import Sum, Q, Value, IntegerField, Exists, OuterRef
from django.db.models.functions import Coalesce
from dominoapp.models import Player, RulesGame, DominoGame, Tournament, Bank, Marketing, MoveRegister, Transaction, CurrencyRate, \
    Round, Match_Game, Pair, BankAccount, PackageCoins, SummaryPlayer, ChatRoom, ChatMessage, Notification, ContentType
from geopy.distance import geodesic
import pytz

CUBA_TIMEZONE = "America/Havana"
CUBA_HOUR_OFFSET_PATCH = timedelta(hours=1)  # Quitar cuando se restablezca

def format_datetime(dt, timezone=CUBA_TIMEZONE):
    """
    Formatea un datetime para el front.
    - Aplica +1h SOLO si la timezone resuelta es America/Havana (parche temporal Cuba).
    - Para otras zonas, devuelve el datetime sin ajuste.
    - Mantiene el formato '%Y-%m-%dT%H:%M:%SZ' que ya consume el front.
    """
    if not dt:
        return None
    try:
        tz = pytz.timezone(timezone) if timezone else pytz.timezone(CUBA_TIMEZONE)
    except pytz.UnknownTimeZoneError:
        tz = pytz.timezone(CUBA_TIMEZONE)

    adjusted = dt.astimezone(tz)
    if tz.zone == CUBA_TIMEZONE:
        adjusted = adjusted + CUBA_HOUR_OFFSET_PATCH

    return adjusted

class PlayerSerializer(serializers.ModelSerializer):
    alias = serializers.CharField(max_length=32,required=True)
    tiles = serializers.CharField(max_length=32)
    earned_coins = serializers.IntegerField()
    recharged_coins = serializers.IntegerField()
    points = serializers.IntegerField()
    lastTimeInSystem = serializers.DateTimeField()
    email = serializers.CharField()
    photo_url = serializers.CharField()
    name = serializers.CharField()
    isPlaying = serializers.BooleanField()
    coins = serializers.SerializerMethodField(read_only = True)
    lat = serializers.DecimalField(max_digits=9, decimal_places=7)
    lng = serializers.DecimalField(max_digits=10, decimal_places=7)
    timezone = serializers.CharField()
    send_game_notifications = serializers.BooleanField()
    send_in_pair_notifications = serializers.BooleanField()
    send_invitation_notifications = serializers.BooleanField()
    unread_notification = serializers.SerializerMethodField(read_only = True)
    admin_active = serializers.BooleanField()
    
    def get_coins(self, obj: Player) -> int:
        return obj.recharged_coins + obj.earned_coins

    def get_unread_notification(self, obj: Player) -> int:
        return Notification.objects.filter(player__id = obj.id, seen=False).count()

    class Meta:
        model = Player
        fields = ('__all__')

    def create(self, validated_data):  
        """ 
        Create and return a new `Player` instance, given the validated data. 
        """  
        return Player.objects.create(**validated_data)  
    def update(self, instance:Player, validated_data):  
        """ 
        
        """  
        instance.alias = validated_data.get('alias', instance.alias)
        instance.tiles = validated_data.get('tiles', instance.tiles)        
        instance.points = validated_data.get('points', instance.points)
        instance.lastTimeInSystem = validated_data.get('lastTimeInSystem',instance.lastTimeInSystem)
        instance.email = validated_data.get('email', instance.email)
        instance.photo_url = validated_data.get('photo_url', instance.photo_url)
        instance.name = validated_data.get('name', instance.name)
        instance.lat = validated_data.get('lat', instance.lat)
        instance.lng = validated_data.get('lng', instance.lng)
        instance.timezone = validated_data.get('timezone', instance.timezone)
        instance.send_game_notifications = validated_data.get('send_game_notifications', instance.send_game_notifications)
        instance.send_in_pair_notifications = validated_data.get('send_in_pair_notifications', instance.send_in_pair_notifications)
        instance.send_invitation_notifications = validated_data.get('send_invitation_notifications', instance.send_invitation_notifications)
        instance.admin_active = validated_data.get('admin_active', instance.admin_active)
        instance.save()
        return instance     

class TournamentWinSerializer(serializers.ModelSerializer):
    place_in_tournament = serializers.SerializerMethodField()
    
    def get_player_request(self)-> Player:
        """Helper method to get the player who made the request from context"""
        player_request = self.context.get('player_request')
        
        if player_request and isinstance(player_request, Player):
            return player_request
        return None

    def get_place_in_tournament(self, tournament: Tournament) -> str:
        player = self.get_player_request()
        if not player:
            return None
        if tournament.place_content_type.model == "player":
            if tournament.first_place and tournament.first_place.id == player.id:
                return "1er lugar"
            elif tournament.second_place and tournament.second_place.id == player.id:
                return "2do lugar"
            elif tournament.third_place and tournament.third_place.id == player.id:
                return "3er lugar"
        elif tournament.place_content_type.model == "pair":
            if (tournament.first_place and 
                (tournament.first_place.player1.id == player.id or 
                 tournament.first_place.player2.id == player.id)):
                return "1er lugar"
            elif (tournament.second_place and 
                  (tournament.second_place.player1.id == player.id or 
                   tournament.second_place.player2.id == player.id)):
                return "2do lugar"
            elif (tournament.third_place and 
                  (tournament.third_place.player1.id == player.id or 
                   tournament.third_place.player2.id == player.id)):
                return "3er lugar"
        return None

    class Meta:
        model = Tournament
        fields = [
            "id",
            "name",
            "place_in_tournament"
        ]

class PlayerWinnerTournament(serializers.ModelSerializer):
    class Meta:
        model = Player
        fields = [
            "id",
            "name",
            "photo_url"
        ]

class PlayerRetrieveSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField(read_only = True)
    unread_notification = serializers.SerializerMethodField(read_only = True)
    tournaments_wins = serializers.SerializerMethodField()
    is_manager = serializers.SerializerMethodField()
    is_admin = serializers.SerializerMethodField()
        
    def get_is_manager(self, obj:Player) -> bool:
        return True if (obj.user.is_staff or obj.user.is_superuser) else False
    
    def get_is_admin(self, obj:Player) -> bool:
        return True if (obj.user.is_superuser) else False

    def get_coins(self, obj: Player) -> int:
        return obj.recharged_coins + obj.earned_coins

    def get_unread_notification(self, obj: Player) -> int:
        return Notification.objects.filter(player__id = obj.id, seen=False).count()
    
    def get_tournaments_wins(self, obj: Player) -> list[dict]:
        # Subconsulta para victorias individuales
        player_content_type = ContentType.objects.get_for_model(Player)
        individual_wins = Q(
            place_content_type=player_content_type,
            first_place_object_id=obj.id
        ) | Q(
            place_content_type=player_content_type,
            second_place_object_id=obj.id
        ) | Q(
            place_content_type=player_content_type,
            third_place_object_id=obj.id
        )
        
        # Subconsulta para victorias en pareja usando Exists
        pair_content_type = ContentType.objects.get_for_model(Pair)
        pair_wins = Q(
            place_content_type=pair_content_type
        ) & (
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('first_place_object_id')
                    )
                )
            ) |
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('second_place_object_id')
                    )
                )
            ) |
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('third_place_object_id')
                    )
                )
            )
        )
        
        tournaments_wins = Tournament.objects.filter(
            individual_wins | pair_wins
        ).distinct()        
        
        serializer = TournamentWinSerializer(tournaments_wins, many=True)
        serializer.context['player_request'] = obj
        return serializer.data

    class Meta:
        model = Player
        # fields = ('__all__')
        exclude = ["admin_active"]

class AdminRetrieveSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField(read_only = True)
    unread_notification = serializers.SerializerMethodField(read_only = True)
    tournaments_wins = serializers.SerializerMethodField()
    is_manager = serializers.SerializerMethodField()
    is_admin = serializers.SerializerMethodField()
        
    def get_is_manager(self, obj:Player) -> bool:
        return True if (obj.user.is_staff or obj.user.is_superuser) else False
    
    def get_is_admin(self, obj:Player) -> bool:
        return True if (obj.user.is_superuser) else False

    def get_coins(self, obj: Player) -> int:
        return obj.recharged_coins + obj.earned_coins

    def get_unread_notification(self, obj: Player) -> int:
        return Notification.objects.filter(player__id = obj.id, seen=False).count()
    
    def get_tournaments_wins(self, obj: Player) -> list[dict]:
        # Subconsulta para victorias individuales
        player_content_type = ContentType.objects.get_for_model(Player)
        individual_wins = Q(
            place_content_type=player_content_type,
            first_place_object_id=obj.id
        ) | Q(
            place_content_type=player_content_type,
            second_place_object_id=obj.id
        ) | Q(
            place_content_type=player_content_type,
            third_place_object_id=obj.id
        )
        
        # Subconsulta para victorias en pareja usando Exists
        pair_content_type = ContentType.objects.get_for_model(Pair)
        pair_wins = Q(
            place_content_type=pair_content_type
        ) & (
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('first_place_object_id')
                    )
                )
            ) |
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('second_place_object_id')
                    )
                )
            ) |
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('third_place_object_id')
                    )
                )
            )
        )
        
        tournaments_wins = Tournament.objects.filter(
            individual_wins | pair_wins
        ).distinct()        
        
        serializer = TournamentWinSerializer(tournaments_wins, many=True)
        serializer.context['player_request'] = obj
        return serializer.data

    class Meta:
        model = Player
        fields = ('__all__')

class PlayerConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = Player
        fields = ["id", "send_game_notifications", "send_in_pair_notifications", "send_invitation_notifications"]

class AdminConfigSerializer(serializers.ModelSerializer):
    class Meta:
        model = Player
        fields = ["id", "send_game_notifications", "send_in_pair_notifications", "send_invitation_notifications", "admin_active"]

class PlayerRankinSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField()
    balance_coins = serializers.SerializerMethodField()
    dataWins = serializers.SerializerMethodField()
    dataLoss = serializers.SerializerMethodField()
    matchWins = serializers.SerializerMethodField()
    matchLoss = serializers.SerializerMethodField()
    data_win_percent = serializers.SerializerMethodField()
    match_win_percent = serializers.SerializerMethodField()
    pass_player = serializers.SerializerMethodField()
    country = serializers.SerializerMethodField()

    def get_date_filter(self):
        """Helper method to get date filter from context"""
        start_date = self.context.get('start_date')
        end_date = self.context.get('end_date')
        
        date_filter = Q()
        if start_date and end_date:
            try:
                start = datetime.strptime(start_date, '%d-%m-%Y').date()
                end = datetime.strptime(end_date, '%d-%m-%Y').date()
                date_filter = Q(created_at__date__gte=start) & Q(created_at__date__lte=end)
            except:
                pass            
        return date_filter

    def get_coins(self, obj: Player) -> int:
        return obj.earned_coins + obj.recharged_coins
    
    def get_balance_coins(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
    
        return SummaryPlayer.objects.filter(
                    player__id=obj.id
                ).filter(date_filter).aggregate(
                    balance=Coalesce(
                        Sum('earned_coins') - Sum('loss_coins'), 
                        Value(0),
                        output_field=IntegerField()
                    )
                )['balance']

    def get_data_win_percent(self, obj: Player) -> str:
        data_wins =  SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('data_wins'))['total'] or 0 
        other_data = SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('data_loss') + Sum('data_tie'))['total'] or 0
        if data_wins + other_data == 0:
            return "0.00"
        else:
           win_percent = Decimal((data_wins * 100)/(data_wins + other_data))
           return str(round(win_percent, 2))
    
    def get_match_win_percent(self, obj: Player) -> str:
        match_wins =  SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('match_wins'))['total'] or 0 
        other_match = SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('match_loss'))['total'] or 0
        
        if match_wins + other_match == 0:
            return "0.00"
        else:
           win_percent = Decimal((match_wins * 100)/(match_wins + other_match))
           return str(round(win_percent, 2))
    
    def get_dataWins(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('data_wins'))['total'] or 0 

    def get_dataLoss(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('data_loss'))['total'] or 0 

    def get_matchWins(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('match_wins'))['total'] or 0 
        
    def get_matchLoss(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('match_loss'))['total'] or 0 
    
    def get_pass_player(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('pass_player'))['total'] or 0 

    def get_country(self, obj: Player)-> str:
        return obj.country.upper() if obj.country else ""

    class Meta:
        model = Player
        fields = ["id", "name", "alias", "photo_url", "coins", "earned_coins", "recharged_coins", "balance_coins", "elo", "dataWins", "dataLoss", "data_win_percent", "matchWins", "matchLoss", "match_win_percent", "pass_player", "country"]

class PlayerPersonalRankinSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField()
    balance_coins = serializers.SerializerMethodField()
    dataWins = serializers.SerializerMethodField()
    dataLoss = serializers.SerializerMethodField()
    matchWins = serializers.SerializerMethodField()
    matchLoss = serializers.SerializerMethodField()
    data_win_percent = serializers.SerializerMethodField()
    match_win_percent = serializers.SerializerMethodField()
    pass_player = serializers.SerializerMethodField()
    owner_pass = serializers.SerializerMethodField()
    tournaments_wins = serializers.SerializerMethodField()
    
    def get_date_filter(self):
        """Helper method to get date filter from context"""
        start_date = self.context.get('start_date')
        end_date = self.context.get('end_date')
        
        date_filter = Q()
        if start_date and end_date:
            try:
                start = datetime.strptime(start_date, '%d-%m-%Y').date()
                end = datetime.strptime(end_date, '%d-%m-%Y').date()
                date_filter = Q(created_at__date__gte=start) & Q(created_at__date__lte=end)
            except:
                pass            
        return date_filter

    def get_coins(self, obj: Player) -> int:
        return obj.earned_coins + obj.recharged_coins
    
    def get_balance_coins(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
    
        return SummaryPlayer.objects.filter(
                    player__id=obj.id
                ).filter(date_filter).aggregate(
                    balance=Coalesce(
                        Sum('earned_coins') - Sum('loss_coins'), 
                        Value(0),
                        output_field=IntegerField()
                    )
                )['balance']

    def get_data_win_percent(self, obj: Player) -> str:
        data_wins =  SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('data_wins'))['total'] or 0 
        other_data = SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('data_loss') + Sum('data_tie'))['total'] or 0
        if data_wins + other_data == 0:
            return "0.00"
        else:
           win_percent = Decimal((data_wins * 100)/(data_wins + other_data))
           return str(round(win_percent, 2))
    
    def get_match_win_percent(self, obj: Player) -> str:
        match_wins =  SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('match_wins'))['total'] or 0 
        other_match = SummaryPlayer.objects.filter(player__id=obj.id).aggregate(total=Sum('match_loss'))['total'] or 0
        
        if match_wins + other_match == 0:
            return "0.00"
        else:
           win_percent = Decimal((match_wins * 100)/(match_wins + other_match))
           return str(round(win_percent, 2))
    
    def get_dataWins(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('data_wins'))['total'] or 0 

    def get_dataLoss(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('data_loss'))['total'] or 0 

    def get_matchWins(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('match_wins'))['total'] or 0 
        
    def get_matchLoss(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('match_loss'))['total'] or 0 
    
    def get_pass_player(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('pass_player'))['total'] or 0 
    
    def get_owner_pass(self, obj: Player) -> int:
        date_filter = self.get_date_filter()
        return SummaryPlayer.objects.filter(player__id=obj.id).filter(date_filter).aggregate(total=Sum('owner_pass'))['total'] or 0

    def get_tournaments_wins(self, obj: Player) -> list[dict]:
        # Subconsulta para victorias individuales
        player_content_type = ContentType.objects.get_for_model(Player)
        individual_wins = Q(
            place_content_type=player_content_type,
            first_place_object_id=obj.id
        ) | Q(
            place_content_type=player_content_type,
            second_place_object_id=obj.id
        ) | Q(
            place_content_type=player_content_type,
            third_place_object_id=obj.id
        )
        
        # Subconsulta para victorias en pareja usando Exists
        pair_content_type = ContentType.objects.get_for_model(Pair)
        pair_wins = Q(
            place_content_type=pair_content_type
        ) & (
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('first_place_object_id')
                    )
                )
            ) |
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('second_place_object_id')
                    )
                )
            ) |
            Q(
                Exists(
                    Pair.objects.filter(
                        Q(player1__id=obj.id) | Q(player2__id=obj.id),
                        id=OuterRef('third_place_object_id')
                    )
                )
            )
        )
        
        tournaments_wins = Tournament.objects.filter(
            individual_wins | pair_wins
        ).distinct()        
        
        serializer = TournamentWinSerializer(tournaments_wins, many=True)
        serializer.context['player_request'] = obj
        return serializer.data

    class Meta:
        model = Player
        fields = ["id", "name", "alias", "photo_url", "coins", "earned_coins", "recharged_coins", "balance_coins", "elo", "dataWins", "dataLoss", "data_win_percent", "matchWins", "matchLoss", "match_win_percent", "pass_player", "owner_pass", "tournaments_wins"]

class PlayerNotificationSerializer(serializers.ModelSerializer):
    created_at = serializers.SerializerMethodField()
    
    def get_time_zone(self):
        """Helper method to get timezone from player_request in context"""
        player_request = self.context.get('player_request')
        
        if player_request and player_request.timezone:
            return player_request.timezone       
        return "America/Havana"

    def get_created_at(self, obj: Notification):
        timezone = self.get_time_zone()
        return format_datetime(obj.created_at, timezone)

    class Meta:
        model = Notification
        fields = ["id", "title", "message","seen", "created_at", "whatsapp_url"]

class PlayerGameSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField()
    country = serializers.SerializerMethodField()

    def get_coins(self, obj: Player) -> int:
        return obj.earned_coins + obj.recharged_coins

    def get_country(self, obj: Player) -> str:
        if obj.country:
            return obj.country.upper()

        return ""
    
    class Meta:
        model = Player
        fields = ["id", "name", "alias", "lastTimeInSystem", "email", "photo_url", "coins", "tiles", "isPlaying", "points", "elo", "country"]

class PlayerLoginSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField()
    url = serializers.SerializerMethodField()
    unread_notification = serializers.SerializerMethodField(read_only = True)
    is_manager = serializers.SerializerMethodField()
    is_admin = serializers.SerializerMethodField()

    def get_is_manager(self, obj:Player) -> bool:
        return True if (obj.user.is_staff or obj.user.is_superuser) else False

    def get_is_admin(self, obj:Player) -> bool:
        return True if (obj.user.is_superuser) else False

    def get_coins(self, obj: Player) -> int:
        return obj.earned_coins + obj.recharged_coins
    
    def get_url(self, obj: Player) -> str:
        BACKEND_URL = os.getenv("BACKEND_URL", "localhost:8000/v2/api")
        return f"{BACKEND_URL}/refer/?refer_code={obj.referral_code}"
    
    def get_unread_notification(self, obj: Player) -> int:
        return Notification.objects.filter(player__id = obj.id, seen=False).count()

    class Meta:
        model = Player
        fields = ["id", "name", "alias", "lastTimeInSystem", "email", "photo_url", "coins", "earned_coins", "recharged_coins", "referral_code", "url", "lat", "lng", "unread_notification", "is_manager", "is_admin"]

class PlayerOnListGameSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField()
    unread_notification = serializers.SerializerMethodField(read_only = True)
    url = serializers.SerializerMethodField()
    country = serializers.SerializerMethodField()

    def get_coins(self, obj: Player) -> int:
        return obj.earned_coins + obj.recharged_coins
    
    def get_unread_notification(self, obj: Player) -> int:
        return Notification.objects.filter(player__id = obj.id, seen=False).count()
    
    def get_url(self, obj: Player) -> str:
        BACKEND_URL = os.getenv("BACKEND_URL", "localhost:8000/v2/api")
        return f"{BACKEND_URL}/refer/?refer_code={obj.referral_code}"

    def get_country(self, obj: Player) -> str:
        if obj.country:
            return obj.country.upper()

        return ""

    class Meta:
        model = Player
        fields = ["id", "name", "alias", "email", "photo_url", "coins", "unread_notification", "lastTimeInSystem", "url", "country"]

class BankAccountSerializer(serializers.ModelSerializer):
    class Meta:
        model = BankAccount
        fields = ["id", "account_number", "phone", "created_at"]

class PlayerPaymentSerializer(serializers.ModelSerializer):
    coins = serializers.SerializerMethodField()
    account_number = serializers.SerializerMethodField()
    phone = serializers.SerializerMethodField()
    
    def get_coins(self, obj: Player) -> int:
        return obj.earned_coins + obj.recharged_coins
    
    def get_account_number(self, obj: Player):
        transactions = Transaction.objects.filter(
            from_user__id=obj.id, type='ex', bank_account__isnull = False).order_by('-time')
        if transactions.exists():
            return transactions.first().bank_account.account_number if transactions.first().bank_account else None
        else:
            bankaccount = BankAccount.objects.filter(player__id = obj.id).order_by("-created_at")
            if bankaccount.exists():
                return bankaccount.first().account_number 
        return None
    
    def get_phone(self, obj: Player):
        bankaccount = BankAccount.objects.filter(player__id = obj.id).order_by("-created_at")
        if bankaccount.exists() and obj.phone != bankaccount.first().phone:
            return bankaccount.first().phone
        return obj.phone
    
    class Meta:
        model = Player
        fields = ["id", "name", "alias", "lastTimeInSystem", "email", "photo_url", "coins", "account_number", "phone", "lat", "lng"]

class PlayerListSerializer(serializers.ModelSerializer):
    class Meta:
        model = Player
        fields = ["id", "name", "alias", "photo_url", "elo"]

class GameCreateSerializer(serializers.ModelSerializer):

    class Meta:
        model = DominoGame
        fields = ["variant", "maxScore", "inPairs", "perPoints", "startWinner", "lostStartInTie", "payPassValue", "max_datas", "max_coins", "payWinValue", "payMatchValue", "startAuto", "sumAllPoints", "capicua", "moveTime", "password"]

class GameValidateCreateSerializer(serializers.ModelSerializer):

    class Meta:
        model = DominoGame
        fields = ["variant", "maxScore", "inPairs", "perPoints", "startWinner", "lostStartInTie", "payPassValue", "max_datas", "max_coins", "payWinValue", "payMatchValue", "startAuto", "sumAllPoints", "capicua", "moveTime", "password","lastTime1","player1"]

class GameSerializer(serializers.ModelSerializer):

    # players_close = serializers.SerializerMethodField() ## No se esta usando por el momento
    in_tournament = serializers.SerializerMethodField()
    in_rule = serializers.SerializerMethodField()

    # def get_players_close(self, obj: DominoGame) -> bool:
    #     # Recopilar IDs de jugadores (igual que antes)
    #     players_ids = []
    #     if obj.player1:
    #         players_ids.append(obj.player1.id)
    #     if obj.player2:
    #         players_ids.append(obj.player2.id)
    #     if obj.player3:
    #         players_ids.append(obj.player3.id)
    #     if obj.player4:
    #         players_ids.append(obj.player4.id)
        
    #     if len(players_ids) < 2:
    #         return False
        
    #     players = Player.objects.filter(
    #         id__in=players_ids,
    #         lat__isnull=False,
    #         lng__isnull=False
    #         ).only('id', 'lat', 'lng')
    #     players_list = list(players)
        
    #     for i in range(len(players_list)):
    #         for j in range(i + 1, len(players_list)):
                
    #             punto1 = (players_list[i].lat, players_list[i].lng)
    #             punto2 = (players_list[j].lat, players_list[j].lng)
                
    #             dist = geodesic(punto1, punto2).meters

    #             if dist < 20:  # 20 metros exactos
    #                 return True
        
    #     return False
    
    def get_in_tournament(self, obj: DominoGame) -> bool:
        return obj.in_tournament

    def get_in_rule(self, obj: DominoGame) -> bool:
            return obj.in_rule

    class Meta:
        model = DominoGame
        fields = [
            "id",
            "table_no", 
            "status", 
            "variant", 
            "inPairs", 
            "perPoints", 
            "payPassValue", 
            "payWinValue", 
            "payMatchValue",
            "max_coins",
            "max_datas",
            "maxScore",
            "password",
            "next_player",
            "board",
            "winner",
            "scoreTeam1",
            "scoreTeam2",
            "startWinner",
            "lostStartInTie",
            "leftValue",
            "rightValue",            
            "sumAllPoints",
            "capicua",
            "rounds",
            "moveTime",
            "starter",
            "in_tournament",
            "in_rule"
            
            #### Revisar estos parametros####
            # "players_close",
            ]

class ListGameSerializer(serializers.ModelSerializer):
    is_privated = serializers.SerializerMethodField()
    number_player = serializers.SerializerMethodField()
    # players_close = serializers.SerializerMethodField()
    
    def get_is_privated(self, obj: DominoGame)-> bool:
        return True if obj.password != "" else False
    
    def get_number_player(self, obj: DominoGame) -> int:
        total_player = 0
        if obj.player1:
            total_player += 1
        if obj.player2:
            total_player += 1
        if obj.player3:
            total_player += 1
        if obj.player4:
            total_player += 1
        return total_player

    # def get_players_close(self, obj: DominoGame) -> bool:
    #     # Recopilar IDs de jugadores (igual que antes)
    #     players_ids = []
    #     if obj.player1:
    #         players_ids.append(obj.player1.id)
    #     if obj.player2:
    #         players_ids.append(obj.player2.id)
    #     if obj.player3:
    #         players_ids.append(obj.player3.id)
    #     if obj.player4:
    #         players_ids.append(obj.player4.id)
        
    #     if len(players_ids) < 2:
    #         return False
        
    #     players = Player.objects.filter(
    #         id__in=players_ids,
    #         lat__isnull=False,
    #         lng__isnull=False
    #         ).only('id', 'lat', 'lng')
    #     players_list = list(players)
        
    #     for i in range(len(players_list)):
    #         for j in range(i + 1, len(players_list)):
                
    #             punto1 = (players_list[i].lat, players_list[i].lng)
    #             punto2 = (players_list[j].lat, players_list[j].lng)
                
    #             dist = geodesic(punto1, punto2).meters
                
    #             if dist < 20:  # 20 metros exactos
    #                 return True
        
    #     return False

    class Meta:
        model = DominoGame
        fields = [
            "id",
            "table_no", "status", 
            "variant", "inPairs", "perPoints", "payPassValue", "payWinValue", "payMatchValue", "maxScore", "is_privated", "password", 
            "number_player", "max_datas","max_coins", "sumAllPoints", "capicua","moveTime"
                #   , "players_close"
                  ]

class PairSerializaer(serializers.ModelSerializer):
    player1 = serializers.SerializerMethodField()
    player2 = serializers.SerializerMethodField()
    
    def get_player1(self, pair: Pair)-> str:
        if pair.player1:
            return pair.player1.name
        return "Desconocido"
    
    def get_player2(self, pair: Pair)-> str:
        if pair.player2:
            return pair.player2.name
        return "Desconocido"
    
    class Meta:
        model = Pair
        fields = [
            "id",
            "player1",
            "player2"
        ]

class GameMatchSerializer(serializers.ModelSerializer):
    
    class Meta:
        model = DominoGame
        fields = ["id", "status", "table_no", "scoreTeam1", "scoreTeam2"]

class ListMatchGameSerializer(serializers.ModelSerializer):
    pair_list = PairSerializaer(many=True)
    game = GameMatchSerializer()
    start_at = serializers.SerializerMethodField()
    end_at = serializers.SerializerMethodField()

    def get_start_at(self, obj: Match_Game):
        timezone = "America/Havana"
        if obj.start_at:
            dj = format_datetime(obj.start_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None

    def get_end_at(self, obj: Match_Game):
        timezone = "America/Havana"
        if obj.end_at:
            dj = format_datetime(obj.end_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None


    class Meta:
        model = Match_Game
        fields = [
            "count_game",
            "pair_list",
            "games_win_team_1",
            "games_win_team_2",
            "start_at",
            "end_at",
            "game"
        ]
        depth = 1

class ListRoundSerializer(serializers.ModelSerializer):
    winner_pair_list = PairSerializaer(many=True)
    match_list = ListMatchGameSerializer(many=True, source="match_round")
    start_at = serializers.SerializerMethodField()
    end_at = serializers.SerializerMethodField()

    def get_start_at(self, obj: Round):
        timezone = "America/Havana"
        if obj.start_at:
            dj = format_datetime(obj.start_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None

    def get_end_at(self, obj: Round):
        timezone = "America/Havana"
        if obj.end_at:
            dj = format_datetime(obj.end_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None    

    class Meta:
        model = Round
        fields = ["id","round_no", "winner_pair_list", "start_at", "end_at", "match_list"]

class TournamentSerializer(serializers.ModelSerializer):

    class Meta:
        model = Tournament
        fields = ('__all__')

class TournamentDetailsSerializer(serializers.ModelSerializer):
    
    player_list = PlayerListSerializer(many=True)
    round_list = ListRoundSerializer(many=True, source = "round_in_tournament")
    number_player = serializers.SerializerMethodField()
    first_place = serializers.SerializerMethodField()
    second_place = serializers.SerializerMethodField()
    third_place = serializers.SerializerMethodField()
    start_at = serializers.SerializerMethodField()
    end_at = serializers.SerializerMethodField()
    deadline = serializers.SerializerMethodField()
    
    def get_number_player(self, obj:Tournament)-> int:
        return obj.player_list.all().count()
        
    def get_first_place(self, tournament: Tournament)-> str:
        if tournament.place_content_type.model == "pair":
            if tournament.first_place:
                pair = tournament.first_place
                return f"{pair.player1.name} y {pair.player2.name}"
        if tournament.place_content_type.model == "player":
            if tournament.first_place:
                player = tournament.first_place
                return f"{player.name}"            
        return None
    
    def get_second_place(self, tournament: Tournament)-> str:
        if tournament.place_content_type.model == "pair":
            if tournament.second_place:
                pair = tournament.second_place
                return f"{pair.player1.name} y {pair.player2.name}"
        if tournament.place_content_type.model == "player":
            if tournament.second_place:
                player = tournament.second_place
                return f"{player.name}"            
        return None
    
    def get_third_place(self, tournament: Tournament)-> str:
        if tournament.place_content_type.model == "pair":
            if tournament.third_place:
                pair = tournament.third_place
                return f"{pair.player1.name} y {pair.player2.name}"
        if tournament.place_content_type.model == "player":
            if tournament.third_place:
                player = tournament.third_place
                return f"{player.name}"            
        return None

    def get_start_at(self, obj: Tournament):
        timezone = "America/Havana"
        if obj.start_at:
            dj = format_datetime(obj.start_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None

    def get_end_at(self, obj: Tournament):
        timezone = "America/Havana"
        if obj.end_at:
            dj = format_datetime(obj.end_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None
    
    def get_deadline(self, obj: Tournament):
        timezone = "America/Havana"
        if obj.deadline:
            dj = format_datetime(obj.deadline, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None
    
    class Meta:
        model = Tournament
        exclude = [
            "notification_1",
            "notification_30",
            "notification_5",
            "place_content_type",
            "first_place_object_id",
            "second_place_object_id",
            "third_place_object_id",
        ]

class TournamentListSerializer(serializers.ModelSerializer):
    player_list = PlayerListSerializer(many=True)
    number_player = serializers.SerializerMethodField()
    start_at = serializers.SerializerMethodField()
    deadline = serializers.SerializerMethodField()
    winners = serializers.SerializerMethodField(help_text="Lista de Players ganadores del Torneo")
    
    def get_number_player(self, obj:Tournament):
        return obj.player_list.all().count()
    
    def get_start_at(self, obj: Tournament):
        timezone = "America/Havana"
        if obj.start_at:
            dj = format_datetime(obj.start_at, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None
    
    def get_deadline(self, obj: Tournament):
        timezone = "America/Havana"
        if obj.deadline:
            dj = format_datetime(obj.deadline, timezone)
            return dj.strftime('%Y-%m-%dT%H:%M:%SZ')
        return None

    def get_winners(self, obj: Tournament)-> PlayerWinnerTournament:
        winners = []
        if obj.place_content_type.model == "pair":
            if obj.first_place:
                pair = obj.first_place
                winners.append(
                    {
                        "name": pair.player1.name,
                        "photo_url": pair.player1.photo_url
                    }
                )
                winners.append(
                    {
                        "name": pair.player2.name,
                        "photo_url": pair.player2.photo_url
                    }
                )
        if obj.place_content_type.model == "player":
            if obj.first_place:
                player = obj.first_place
                winners.append(
                    {
                        "name": player.name,
                        "photo_url": player.photo_url
                    }
                )          
        return winners

    class Meta:
        model = Tournament
        fields = [
            "id",
            "name",
            "winner_payout",
            "second_payout",
            "third_payout",
            "registration_fee",
            "deadline",
            "start_at",
            "status",
            "tournament_no",
            "variant",
            "maxScore",
            "inPairs",
            "min_player",
            "max_player",
            "number_match_win",
            "number_player",
            "player_list",
            "winners"
        ]

class TournamentCreateSerializer(serializers.ModelSerializer):

    class Meta:
        model = Tournament
        fields = ["name", "variant", "maxScore", "inPairs", "startWinner", "sumAllPoints", "moveTime", "min_player", "max_player", "active", "registration_fee", "deadline", "start_at", "winner_payout", "second_payout", "third_payout", "number_match_win"]

class MyPlayerSerializer(serializers.ModelSerializer):

    class Meta:
        model = Player
        fields = ('__all__')

class BankSerializer(serializers.ModelSerializer):

    class Meta:
        model = Bank
        fields = ('__all__')

class MarketingSerializer(serializers.ModelSerializer):
    class Meta:
        model = Marketing
        fields = ["image", "text", "url"]
        depth = 1

class CreateMoveRegister(serializers.ModelSerializer):

    class Meta:
        model = MoveRegister
        fields = ["game", "player_move", "tile_move", "players_in_game", "play_automatic", "game_session_id"]

    def create(self, validated_data):
        return self.__perform_creadit__(validated_data)

    def __perform_creadit__(self, validated_data, instance=None):

        game: DominoGame = validated_data.get("game", None)
        if not game:
            raise("game is requirement")
        player_move: Player = validated_data.get("player_move", None)
        if not player_move:
            raise("player_move is requirement")

        validated_data["game_number"] = game.id
        validated_data["table_no"] = game.table_no
        validated_data["game_session_id"] = validated_data.get("game_session_id") or game.game_session_id
        validated_data["board_in_game"] = game.board if game.board != "" else None
        validated_data["board_left"] = game.leftValue if game.leftValue != -1 else None
        validated_data["board_right"] = game.rightValue if game.rightValue != -1 else None
        if game.perPoints:
            if game.inPairs:
                validated_data["score_team1"] = game.scoreTeam1
                validated_data["score_team2"] = game.scoreTeam2
            else:
                validated_data["player_points"] = player_move.points
        validated_data["player_alias"] = player_move.alias
        validated_data["player_tiles"] = player_move.tiles

        return super().create(validated_data)

class ListTransactionsSerializer(serializers.ModelSerializer):
    status = serializers.SerializerMethodField()
    user = serializers.SerializerMethodField()
    coins = serializers.SerializerMethodField()
    time = serializers.SerializerMethodField()
    admin = PlayerListSerializer()
    
    def get_status(self, obj: Transaction) -> str:
        return obj.last_status
    
    def get_user(self, obj: Transaction) -> dict:
        if obj.from_user is not None:
            serializers = PlayerListSerializer(obj.from_user)
            return serializers.data
        elif obj.to_user is not None:
            serializers = PlayerListSerializer(obj.to_user)
            return serializers.data
        return None
    
    def get_coins(self, obj: Transaction) -> int:
        recharged_coins = int(obj.amount)
        paymentmethod = obj.paymentmethod if obj.paymentmethod is not None else 'transferencia' 
        currency_rate = CurrencyRate.objects.filter(code=paymentmethod)
        if currency_rate:
            recharged_coins = int(recharged_coins*currency_rate.first().rate_exchange)
        return recharged_coins
    
    def get_time(self, obj: Transaction):
        timezone = "America/Havana"
        if obj.from_user:
            timezone = obj.from_user.timezone
        elif obj.to_user:
            timezone = obj.to_user.timezone
        return format_datetime(obj.time, timezone)
    
    class Meta:
        model = Transaction
        fields = ['id', 'user', 'amount', 'coins','type', 'status', 'time', 'descriptions', 'admin', 'paymentmethod', 'whatsapp_url']

class ListTransactionsAdminSerializer(serializers.ModelSerializer):
    status = serializers.SerializerMethodField()
    user = serializers.SerializerMethodField()
    coins = serializers.SerializerMethodField()
    time = serializers.SerializerMethodField()
    admin = PlayerListSerializer()
    account_number = serializers.SerializerMethodField()
    phone = serializers.SerializerMethodField()
    
    def get_status(self, obj: Transaction) -> str:
        return obj.last_status
    
    def get_user(self, obj: Transaction) -> dict:
        if obj.from_user is not None:
            serializers = PlayerPaymentSerializer(obj.from_user)
            return serializers.data
        elif obj.to_user is not None:
            serializers = PlayerPaymentSerializer(obj.to_user)
            return serializers.data
        return None
    
    def get_coins(self, obj: Transaction) -> int:
        recharged_coins = int(obj.amount)
        paymentmethod = obj.paymentmethod if obj.paymentmethod is not None else 'transferencia' 
        currency_rate = CurrencyRate.objects.filter(code=paymentmethod)
        if currency_rate:
            recharged_coins = int(recharged_coins*currency_rate.first().rate_exchange)
        return recharged_coins
    
    def get_time(self, obj: Transaction):
        timezone = "America/Havana"
        dj = format_datetime(obj.time, timezone)
        return dj.strftime('%Y-%m-%dT%H:%M:%S.%f')
    
    def get_account_number(self, obj: Transaction):
        if obj.bank_account:
            return obj.bank_account.account_number
        return None
    
    def get_phone(self, obj: Transaction):
        if obj.bank_account:
            return obj.bank_account.phone
        elif obj.from_user:
            return obj.from_user.phone
        elif obj.to_user:
            return obj.to_user.phone
        return None
    
    class Meta:
        model = Transaction
        fields = ['id', 'user', 'amount', 'coins','type', 'status', 'time', 'descriptions', 'admin', 'paymentmethod', 'account_number', 'phone', 'whatsapp_url']

class PackageCoinsSerializer(serializers.ModelSerializer):

    class Meta:
        model = PackageCoins
        fields = ["id", "amount", "coin_amount"]
        
class ChatMessageSerializer(serializers.ModelSerializer):
    user = PlayerListSerializer()
    read_by = PlayerListSerializer(many=True)
    is_readed = serializers.SerializerMethodField()
    created_at = serializers.SerializerMethodField()
    
    def get_time_zone(self):
        """Helper method to get timezone from player_request in context"""
        player_request = self.context.get('player_request')
        
        if player_request and player_request.timezone:
            return player_request.timezone       
        return "America/Havana"

    def get_created_at(self, obj: ChatRoom):
        timezone = self.get_time_zone()
        return format_datetime(obj.created_at, timezone)
    
    def get_is_readed(self, message: ChatMessage)-> bool:
        return message.read()
    
    class Meta:
        model = ChatMessage
        exclude = ["chat_room"]

class ChatMessageCreateSerializer(serializers.ModelSerializer):
    
    class Meta:
        model = ChatMessage
        fields = ["message", "message_type", "audio_url", "user", "reply_to", "chat_room"]
        extra_kwargs = {
            "message": {"required": False, "allow_blank": True},
            "message_type": {"required": False},
            "audio_url": {"required": False, "allow_null": True},
        }

class ChatMessageRetrieveSerializer(serializers.ModelSerializer):
    is_readed = serializers.SerializerMethodField()
    created_at = serializers.SerializerMethodField()
    
    def get_time_zone(self):
        """Helper method to get timezone from player_request in context"""
        player_request = self.context.get('player_request')
        
        if player_request and player_request.timezone:
            return player_request.timezone       
        return "America/Havana"

    def get_created_at(self, obj: ChatRoom):
        timezone = self.get_time_zone()
        return format_datetime(obj.created_at, timezone)
    
    def get_is_readed(self, message: ChatMessage)-> bool:
        return message.read()
    
    class Meta:
        model = ChatMessage
        fields = ["id","message", "message_type", "audio_url", "user","reply_to", "chat_room", "read_by", "is_readed", "created_at", "updated_at"] 

class ChatRoomSerializer(serializers.ModelSerializer):
    last_message = serializers.SerializerMethodField()
    count_users = serializers.SerializerMethodField()
    created_at = serializers.SerializerMethodField()
    
    def get_time_zone(self):
        """Helper method to get timezone from player_request in context"""
        player_request = self.context.get('player_request')
        
        if player_request and player_request.timezone:
            return player_request.timezone       
        return "America/Havana"

    def get_created_at(self, obj: ChatRoom):
        timezone = self.get_time_zone()
        return format_datetime(obj.created_at, timezone)
    
    def get_count_users(self, chatroom: ChatRoom)-> int:
        return chatroom.users_list.all().count()
    
    def get_last_message(self, chatroom: ChatRoom):
        last_message = chatroom.messages.first()  # Obtiene el último mensaje
        if last_message:
            return ChatMessageSerializer(last_message).data
        return ""

    class Meta:
        model = ChatRoom
        fields = [
            "id",
            "title",
            "created_at",
            "in_game",
            "room_type",
            "count_users",
            "last_message"            
            ]

class ChatRoomRetrieveSerializer(serializers.ModelSerializer):
    messages = ChatMessageSerializer(many=True, read_only=True)
    users_list = PlayerListSerializer(many=True)
    created_at = serializers.SerializerMethodField()
    
    def get_time_zone(self):
        """Helper method to get timezone from player_request in context"""
        player_request = self.context.get('player_request')
        
        if player_request and player_request.timezone:
            return player_request.timezone       
        return "America/Havana"

    def get_created_at(self, obj: ChatRoom):
        timezone = self.get_time_zone()
        return format_datetime(obj.created_at, timezone)
    
    class Meta:
        model = ChatRoom
        fields = [
            "id",
            "title",
            "created_at",
            "in_game",
            "room_type",
            "users_list",
            "messages"
            ]
        
class ChatRoomCreateSerializer(serializers.ModelSerializer):
    created_at = serializers.SerializerMethodField()
    
    def get_time_zone(self):
        """Helper method to get timezone from player_request in context"""
        player_request = self.context.get('player_request')
        
        if player_request and player_request.timezone:
            return player_request.timezone       
        return "America/Havana"

    def get_created_at(self, obj: ChatRoom):
        timezone = self.get_time_zone()
        return format_datetime(obj.created_at, timezone)

    class Meta:
        model = ChatRoom
        fields = [
            "id",
            "title",
            "created_at",
            "in_game",
            "room_type",
            "users_list",       
            ]

########## Rules Serializer ############################

class Create_Rules_Serializer(serializers.ModelSerializer):

    class Meta:
        model = RulesGame
        fields = ["variant", "maxScore", "inPairs", "perPoints", "startWinner", "lostStartInTie", "payPassValue", "max_datas", "max_coins", "payWinValue", "payMatchValue", "startAuto", "sumAllPoints", "capicua", "moveTime", "password"]

class List_Rules_Game_Serializer(serializers.ModelSerializer):
    is_privated = serializers.SerializerMethodField()
    number_player = serializers.SerializerMethodField()
        
    def get_is_privated(self, obj: RulesGame)-> bool:
        return True if obj.password != "" else False

    def get_number_player(self, obj: RulesGame)-> int:
        games = DominoGame.objects.filter(rules__id = obj.id)
        count_player = 0
        for game in games:
            count_player += game.count_players
        return count_player
    
    class Meta:
        model = RulesGame
        fields = [
            "id", "variant", "inPairs", "perPoints", 
            "payPassValue", "payWinValue", "payMatchValue", 
            "maxScore", "sumAllPoints", "capicua","moveTime", 
            "is_privated", "password", 
            "max_datas","max_coins", "number_player"
            ]
