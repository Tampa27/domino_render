from django.contrib import admin
from django import forms
from django.urls import reverse
from django.utils.html import format_html
from django.db.models import Subquery, OuterRef, Prefetch
from django_admin_listfilter_dropdown.filters import SimpleListFilter
from datetime import datetime, timedelta
from django.utils import timezone
from dateutil.relativedelta import relativedelta
from dominoapp.models import Player, Bank, RulesGame, DominoGame, Tournament, Transaction, Marketing, BlockPlayer, \
        MoveRegister, AppVersion, Payment, ReferralPlayers, CurrencyRate, Match_Game, Round, Pair, \
    BankAccount,ChatMessage, ChatRoom, PackageCoins, SummaryPlayer, PlayerReward, Status_Transaction, \
    Notification, Manager, Send_Notification, Status_Payment
from dominoapp.utils.admin_helpers import AdminHelpers
from dominoapp.utils.players_tools import get_reward_type_choices
from dominoapp.utils.constants import TransactionStatus

admin.site.site_title = "DOMINO site admin (DEV)"
admin.site.site_header = "DOMINO administration"
admin.site.index_title = "Site administration"


class RulesAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "variant",
        "maxScore",
        "inPairs",
        "perPoints",
        "payPassValue",
        "payWinValue",
        "payMatchValue",
        "max_coins",
        "max_datas"        
    ]

class DominoAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "table_no",
        "variant",
        "status",
        "player1",
        "player2",
        "player3",
        "player4",
        "start_time"
    ]

class TournamentPlayers(admin.TabularInline):
    model = Tournament.player_list.through
    inline_actions = []
    fields=['alias', 'name', 'email']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

      
    def alias(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.player.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.player.alias}</a>')
    
    def name(self, instance):
        return instance.player.name
    
    def email(self, instance):
        return instance.player.email

class TournamentAdmin(admin.ModelAdmin):
    class TournamentForm(forms.ModelForm):
        class Meta:
            model = Tournament
            exclude = []

    list_display = [
        "id",
        "tournament_no",
        "variant",
        "status",
        "deadline",
        "start_at",
        "active",
        "count_players"
    ]
    form = TournamentForm
    inlines = [TournamentPlayers]
    readonly_fields = ["place_content_type", "first_place_object_id", "second_place_object_id", "third_place_object_id", "end_at", "tournament_no", "created_time"]
    
    def count_players(self, obj:Tournament):
        return obj.player_list.all().count()

class PairAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "player1",
        "player2"
    ]

class MatchPlayers(admin.TabularInline):
    model = Match_Game.player_list.through
    inline_actions = []
    fields=['alias', 'name', 'email']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

      
    def alias(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.player.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.player.alias}</a>')
    
    def name(self, instance):
        return instance.player.name
    
    def email(self, instance):
        return instance.player.email

class MatchPairs(admin.TabularInline):
    model = Match_Game.pair_list.through
    inline_actions = []
    fields=['ids','player1', 'player2']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

    def ids(self, instance):
        return instance.pair.id
      
    def player1(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.pair.player1.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.pair.player1.alias}</a>')
    
    def player2(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.pair.player2.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.pair.player2.alias}</a>')

class Match_GameAdmin(admin.ModelAdmin):
    class MatchForm(forms.ModelForm):
        class Meta:
            model = Match_Game
            exclude = ["player_list", "pair_list"]
    
    list_display=[
        "id",
        "game",
        "count_players",
        "count_pairs",
        "count_game",
        "games_win_team_1",
        "games_win_team_2",
        "start_at",
        "end_at"
    ]
    
    form = MatchForm
    inlines = [MatchPlayers, MatchPairs]
    
    def count_players(self, obj:Match_Game):
        return obj.player_list.all().count()
    
    def count_pairs(self, obj:Match_Game):
        return obj.pair_list.all().count()

class RoundPlayers(admin.TabularInline):
    model = Round.player_list.through
    inline_actions = []
    fields=['alias', 'name', 'email']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

      
    def alias(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.player.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.player.alias}</a>')
    
    def name(self, instance):
        return instance.player.name
    
    def email(self, instance):
        return instance.player.email

class RoundPairs(admin.TabularInline):
    model = Round.pair_list.through
    inline_actions = []
    fields=['player1', 'player2']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

      
    def player1(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.pair.player1.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.pair.player1.alias}</a>')
    
    def player2(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.pair.player2.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.pair.player2.alias}</a>')

class RoundGames(admin.TabularInline):
    model = Round.game_list.through
    inline_actions = []
    fields=['ID', 'table_no']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

    def ID(self, instance):
        url = reverse("admin:dominoapp_dominogame_change", args=[instance.dominogame.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.dominogame.id}</a>')
    
    def table_no(self, instance):
        return instance.dominogame.table_no

class RoundAdmin(admin.ModelAdmin):
    class RoundForm(forms.ModelForm):
        class Meta:
            model = Round
            exclude = ["player_list", "pair_list", "game_list"]
    
    list_display = [
        "id",
        "tournament",
        "count_players",
        "count_pairs",
        "round_no",
        "start_at",
        "end_at"
    ]
    
    form = RoundForm
    inlines = [RoundPlayers, RoundPairs, RoundGames]
    
    def count_players(self, obj:Round):
        return obj.player_list.all().count()
    
    def count_pairs(self, obj:Round):
        return obj.pair_list.all().count()

class PlayerAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "alias",
        "name",
        "email",
        "phone",
        "earned_coins",
        "recharged_coins",
        "elo",
        "isPlaying",
        "lastTimeInSystem"
    ]
    search_fields = ["alias", "email", "name"]

class PlayerBlockAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "player_blocked",
        "player_blocker",
        "created_at"
    ]
    list_filter = []
    
    search_fields = [
        "player_blocked__name",
        "player_blocked__email",
        "player_blocked__alias",
        "player_blocker__name",
        "player_blocker__email",
        "player_blocker__alias"
        ]

class StatusTransactionInline(admin.TabularInline):
    model = Transaction.status_list.through
    inline_actions = []
    fields=['status', 'created_at']
    readonly_fields = ('status', 'created_at')
    can_delete = False
    extra = 0
    max_num = 0

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related('status_transaction')
            .order_by('-status_transaction__created_at')
        )

    def status(self, instance):
        return instance.status_transaction.status

    def created_at(self, instance):
        return instance.status_transaction.created_at

class AdminFilter(SimpleListFilter):
    title = "admin"
    parameter_name = "admin"

    def lookups(self, request, model_admin):
        return list(Player.objects.filter(user__is_staff=True).values_list("id", "alias"))

    def queryset(self, request, queryset):
        admin = self.value()
        if admin:
            return queryset.filter(admin__id=admin)
        return queryset
    
class StatusFilter(SimpleListFilter):
    title = "status"
    parameter_name = "status"

    def lookups(self, request, model_admin):        
        return TransactionStatus.transaction_choices

    def queryset(self, request, queryset):
        status = self.value()
        if status:
            return queryset.annotate(
                latest_status_name=Subquery(
                    Status_Transaction.objects.filter(status_transaction=OuterRef('pk')
            ).order_by('-created_at').values('status')[:1])
            ).filter(latest_status_name=status)
        return queryset

class FromTimeFilter(SimpleListFilter):
    title = "from_date"
    parameter_name = "from_date"

    def lookups(self, request, model_admin):
        now = timezone.now()
        today = now.date().strftime("%d/%m/%Y")
        past_seven = (now - timedelta(days=7)).date().strftime("%d/%m/%Y")
        this_month = (now.replace(day=1)).date().strftime("%d/%m/%Y")
        past_month = (now + relativedelta(months=-1)).replace(day=1).date().strftime("%d/%m/%Y")
        this_year = (now.replace(day=1, month=1)).date().strftime("%d/%m/%Y")
        
        lookups_list = [
            (f'{today}', 'Today'),
            (f'{past_seven}', 'Past 7 days'),
            (f'{this_month}', 'This month'),
            (f'{past_month}', 'Past month'),
            (f'{this_year}', 'This year')
        ]
        
        # Agregar los últimos 15 días
        lookups_list[2:2] = [  # Insertar después del segundo elemento
            (f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}', 
            f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}') 
            for i in range(8,16)
        ]
        
        # Agregar los últimos 6 días
        lookups_list[1:1] = [  # Insertar después del primer elemento
            (f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}', 
            f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}') 
            for i in range(1, 7)
        ]
        
        return lookups_list

    def queryset(self, request, queryset):
        value = self.value()        
        if not value:
            return queryset
        date = datetime.strptime(value, "%d/%m/%Y")
        result = queryset.filter(time__date__gte=date)
        return result
 
class ToTimeFilter(SimpleListFilter):
    title = "to_date"
    parameter_name = "to_date"

    def lookups(self, request, model_admin):
        now = timezone.now()
        today = now.date().strftime("%d/%m/%Y")
        past_seven = (now - timedelta(days=7)).date().strftime("%d/%m/%Y")
        this_month = (now.replace(day=1)).date().strftime("%d/%m/%Y")
        
        lookups_list = [
            (f'{today}', 'Today'),
            (f'{past_seven}', 'Past 7 days'),
            (f'{this_month}', 'This month')
        ]
        
        # Agregar los últimos 15 días
        lookups_list[2:2] = [  # Insertar después del segundo elemento
            (f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}', 
            f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}') 
            for i in range(8,16)
        ]
        
        # Agregar los últimos 6 días
        lookups_list[1:1] = [  # Insertar después del primer elemento
            (f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}', 
            f'{(now - timedelta(days=i)).date().strftime("%d/%m/%Y")}') 
            for i in range(1, 7)
        ]
        
        return lookups_list

    def queryset(self, request, queryset):
        value = self.value()        
        if not value:
            return queryset
        date = datetime.strptime(value, "%d/%m/%Y")
        return queryset.filter(time__date__lt=date)

class TransactionAdmin(admin.ModelAdmin):
    class TransactionForm(forms.ModelForm):

        class Meta:
            model = Transaction
            fields = ['from_user', 'to_user', 'amount', 'type', 'game', 'admin', 'paymentmethod', 'descriptions', 'external_id', 'bank_account', 'whatsapp_url', 'reward']

    list_display = [
        "id",
        "status",
        "from_user",
        "to_user",
        "amount",
        "time",
        "type",
        "game",
        "descriptions"
    ]
    inlines = [StatusTransactionInline]
    list_filter = [
        "game",
        "type",
        AdminFilter,
        StatusFilter,
        FromTimeFilter,
        ToTimeFilter
    ]
    form = TransactionForm
    ordering = ["-time"]
    search_fields = ["from_user__alias", "to_user__alias"]
    actions = [AdminHelpers.get_pdf_resume_transaction]
    show_full_result_count = False

    # No renderizar <select> con todos los Player/DominoGame/BankAccount/PlayerReward.
    raw_id_fields = ['from_user', 'to_user', 'game', 'admin', 'bank_account', 'reward']

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related('from_user', 'to_user', 'game', 'admin', 'bank_account', 'reward')
            .prefetch_related(
                Prefetch('status_list', queryset=Status_Transaction.objects.order_by('-created_at'))
            )
        )

    def status(self, obj):
        statuses = obj.status_list.all()
        if not statuses:
            return "----"
        return statuses[0].status

class PaymentAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "user",
        "amount",
        "external_id",
        "status",
        "created_at",
        "paid_time",
        "transaction"
    ]
    inlines = []
    list_filter = [
        "created_at",
        "paid_time"
    ]
    ordering = ["-paid_time", "-created_at"]
    search_fields = ["user__alias", "user__email", "external_id", "transaction__id"]
    actions = []
    show_full_result_count = False

    list_select_related = ["user", "transaction", "package_coins"]

    # No renderizar <select multiple>/<select> con todo Status_Payment/Transaction/Player/PackageCoins.
    raw_id_fields = ["user", "transaction", "package_coins"]

    # El historial de estados no se edita aquí; se muestra status read-only.
    exclude = ["status_list"]
    readonly_fields = ["id", "created_at", "paid_time", "status"]
    fields = [
        "id",
        "external_id",
        "user",
        "amount",
        "package_coins",
        "transaction",
        "currency",
        "created_at",
        "paid_time",
        "status",
    ]

    def get_queryset(self, request):
        return (
            super().get_queryset(request)
            .select_related("user", "transaction", "package_coins")
            .prefetch_related(
                Prefetch("status_list", queryset=Status_Payment.objects.order_by("-created_at"))
            )
        )

    def status(self, obj):
        statuses = obj.status_list.all()
        if not statuses:
            return None
        return statuses[0].status


class MarketingAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "user",
        "image",
        "approved",
        "created_at",
        "updated_at"
    ]
    list_filter = [
        "created_at",
        "updated_at",
        "approved"
    ]
    list_editable = ["approved"]
    search_fields = [
        "user__name",
        "user__email"
        ]

class TransactionInline(admin.TabularInline):
    model = MoveRegister.transactions_list.through
    inline_actions = []
    fields=['get_id', 'from_user', 'to_user', 'amount', 'type', 'descriptions']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

    def get_id(self, instance):
        url = reverse("admin:dominoapp_transaction_change", args=[instance.transaction.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.transaction.id}</a>')
    get_id.short_description = 'ID'
    
    def from_user(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.transaction.from_user.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.transaction.from_user.alias}</a>')
    
    def to_user(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.transaction.to_user.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.transaction.to_user.alias}</a>')
    
    def amount(self, instance):
        return instance.transaction.amount
    
    def type(self, instance):
        return instance.transaction.type
    
    def descriptions(self, instance):
        return instance.transaction.descriptions

class PlayersInline(admin.TabularInline):
    model = MoveRegister.players_in_game.through
    inline_actions = []
    fields=['alias', 'name', 'email']
    readonly_fields = fields
    can_delete = False
    extra = 0
    max_num = 0

      
    def alias(self, instance):
        url = reverse("admin:dominoapp_player_change", args=[instance.player.id])
        return format_html(f'<a href="{url}" target="_blank">{instance.player.alias}</a>')
    
    def name(self, instance):
        return instance.player.name
    
    def email(self, instance):
        return instance.player.email

class MoveRegisterAdmin(admin.ModelAdmin):
    class MoveRegisterForm(forms.ModelForm):

        class Meta:
            model = MoveRegister
            fields = "__all__"
            exclude = ["players_in_game", "transactions_list"]

    list_display = [
        "game_number",
        "player_alias",
        "tile_move",
        "board_left",
        "board_right",
        "play_automatic",
        "time"
    ]
    list_filter = [
        "time",
        "player_alias",
        "game_number"
    ]
    list_editable = []
    search_fields = [
        "player_move__name",
        "player_move__alias",
        "player_alias",
        "game_number",
        "game__id"
        ]
    inlines = [TransactionInline, PlayersInline]
    form = MoveRegisterForm
    show_full_result_count = False

class ReferralAdmin(admin.ModelAdmin):
    list_display = [
        "referrer",
        "referral_code",
        "code_date",
        "referred_user",
        "referral_date",
        "reward_granted"
    ]
    list_filter = [
        "referrer",
        "reward_granted"
    ]
    list_editable = []
    search_fields = [
        "referrer__alias",
        "referral_code",
        "referred_user__alias"
        ]

class AppVersionAdmin(admin.ModelAdmin):
    list_display = [
        "version",
        "store_link",
        "description",
        "need_update",
        "created_at"
    ]
    list_filter = [
        "version",
        "need_update",
        "store_link",
        "created_at"
    ]
    list_editable = ["need_update"]
    search_fields = [
        "version"
        ]

class BankAdmin(admin.ModelAdmin):
    list_display = [
        "time_created",
        "buy_coins",
        "extracted_coins",
        "balance",
        "game_coins",
        "data_played",
        "data_completed",
        "game_played",
        "game_completed"
    ]
    list_filter = [
        'time_created'
    ]
    list_editable = []
    search_fields = [
        ]

class ReferralPlayersAdmin(admin.ModelAdmin):
    list_display = [
        "referrer_player",
        "referral_code",
        "created_at"
    ]
    list_filter = [
        "created_at"
    ]
    search_fields = [
        "referrer_player__alias",
        "referral_code"
    ]

class CurrencyRateAdmin(admin.ModelAdmin):
    list_display = [
        "code",
        "rate_exchange",
        "inverce_rate_exchange"
    ]  

class SummaryPlayerAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "player",
        "match_wins",
        "data_wins",
        "pass_player",
        "created_at"
    ]
    list_filter=[
        "created_at"
    ]
    search_fields = [
            "player__alias"
        ]

class PlayerRewardAdmin(admin.ModelAdmin):
    class RewardForm(forms.ModelForm):
        reward_type = forms.ChoiceField(choices=get_reward_type_choices())
        date_of_week = forms.IntegerField(
            required=False,
            min_value=0,
            max_value=6,
            widget=forms.Select(choices=[(None, "----")] + [
                (0, 'MONDAY'),
                (1, 'TUESDAY'),
                (2, 'WEDNESDAY'),
                (3, 'THURSDAY'),
                (4, 'FRIDAY'),
                (5, 'SATURDAY'),
                (6, 'SUNDAY')
            ])
        )
        date_of_month = forms.IntegerField(
            required=False,
            min_value=1,
            max_value=31,
            widget=forms.Select(choices=[(None, "----")] + [(i, str(i)) for i in range(1, 32)])
        )

        class Meta:
            model = PlayerReward
            fields = "__all__"
            exclude = []

    list_display = [
        "id",
        "reward_type",
        "date_week",
        "date_of_month",
        "amount",
        "place",
        "created_at"
    ]
    form = RewardForm

    def date_week(self, obj: PlayerReward):
        if obj.date_of_week is None:
            return "----"
        days = ['MONDAY', 'TUESDAY', 'WEDNESDAY', 'THURSDAY', 'FRIDAY', 'SATURDAY', 'SUNDAY']
        return days[obj.date_of_week]

class NotificationAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "player",
        "title",
        "message",
        "created_at",
        "seen"
    ]
    list_filter = [
        "created_at",
        "seen"
    ]
    search_fields = [
        "player__alias",
        "title",
        "message"
    ]    

class SendNotificationAdmin(admin.ModelAdmin):
    list_display = [
        "id",
        "title",
        "message",
        "created_at",
        "send",
        "sent_at"
    ]
    list_filter = [
        "created_at",
        "send"
    ]
    search_fields = [
        "title",
        "message"
    ]

    list_editable = ["send"]



# Register your models here.
admin.site.register(Player, PlayerAdmin)
admin.site.register(Pair, PairAdmin)
admin.site.register(RulesGame, RulesAdmin)
admin.site.register(DominoGame, DominoAdmin)
admin.site.register(Tournament, TournamentAdmin)
admin.site.register(Match_Game, Match_GameAdmin)
admin.site.register(Round, RoundAdmin)
admin.site.register(Bank, BankAdmin)
admin.site.register(Transaction, TransactionAdmin)
admin.site.register(Payment, PaymentAdmin)
admin.site.register(Marketing, MarketingAdmin)
admin.site.register(BlockPlayer, PlayerBlockAdmin)
admin.site.register(MoveRegister, MoveRegisterAdmin)
admin.site.register(AppVersion, AppVersionAdmin)
admin.site.register(ReferralPlayers, ReferralPlayersAdmin)
admin.site.register(CurrencyRate, CurrencyRateAdmin)
admin.site.register(BankAccount)
admin.site.register(PackageCoins)
admin.site.register(SummaryPlayer, SummaryPlayerAdmin)
admin.site.register(ChatRoom)
admin.site.register(ChatMessage)
admin.site.register(PlayerReward, PlayerRewardAdmin)
admin.site.register(Notification, NotificationAdmin)
admin.site.register(Send_Notification, SendNotificationAdmin)
admin.site.register(Manager)