import os, django, time

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'domino.settings')
django.setup()

from django.core.management.base import BaseCommand
from django.utils.timezone import timedelta, now
from django.db import transaction as db_transaction
from dominoapp.models import Transaction, Status_Transaction


BATCH = 500


def _delete_transactions_in_batches(qs, batch=BATCH):
    """Borra transacciones en lotes, primero los status asociados, luego las transacciones."""
    total_tx = 0
    total_status = 0
    while True:
        ids = list(qs.values_list('id', flat=True)[:batch])
        if not ids:
            break
        with db_transaction.atomic():
            # 1. Borrar los status asociados a estas transacciones (M2M)
            status_ids = list(
                Status_Transaction.objects
                .filter(status_transaction__id__in=ids)
                .values_list('id', flat=True)
                .distinct()
            )
            if status_ids:
                deleted_status, _ = Status_Transaction.objects.filter(id__in=status_ids).delete()
                total_status += deleted_status
            # 2. Borrar las transacciones en bloque
            deleted_tx, _ = Transaction.objects.filter(id__in=ids).delete()
            total_tx += deleted_tx
        time.sleep(0.2)
    return total_tx, total_status


def _mark_transactions_as_cc(qs, batch=BATCH):
    """Crea un único Status_Transaction 'cc' y lo asocia en bloque a las transacciones del queryset."""
    pending_ids = list(qs.values_list('id', flat=True))
    if not pending_ids:
        return 0

    cc_status = Status_Transaction.objects.create(status='cc')

    ThroughModel = Transaction.status_list.through
    through_rows = [
        ThroughModel(transaction_id=tx_id, status_transaction_id=cc_status.id)
        for tx_id in pending_ids
    ]
    ThroughModel.objects.bulk_create(through_rows, batch_size=batch, ignore_conflicts=True)

    # Actualizar también el campo desnormalizado last_status
    Transaction.objects.filter(id__in=pending_ids).update(last_status='cc')

    return len(pending_ids)

def _delete_orphan_statuses(model, related_name, batch=BATCH):
    total = 0
    while True:
        ids = list(
            model.objects
            .filter(**{f"{related_name}__isnull": True})
            .values_list('id', flat=True)[:batch]
        )
        if not ids:
            break
        with db_transaction.atomic():
            deleted, _ = model.objects.filter(id__in=ids).delete()
            total += deleted
        time.sleep(0.2)
    return total

class Command(BaseCommand):
    help = """
        Delete game transactions with time created greater than 1 week.
        Delete transactions with time created greater than 3 month.
        """

    def handle(self, *args, **options):
        # ------------------------------------------------------------------
        # 1) Borrar transacciones de juego ('gm') con más de 3 dias
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(days=3)
        qs_gm = Transaction.objects.filter(type='gm', time__lt=expired_time)
        tx, st = _delete_transactions_in_batches(qs_gm)
        self.stdout.write(f"[gm] Transacciones borradas: {tx}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 2) Marcar como canceladas ('cc') las transacciones 'rl' y 'ex'
        #    con más de 24h y último status 'p'
        #    (optimizado usando el campo denormalizado last_status)
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(hours=24)
        qs_pending = Transaction.objects.filter(
            type__in=['rl', 'ex'],
            time__lt=expired_time,
            last_status='p',
        )
        marked = _mark_transactions_as_cc(qs_pending)
        if marked:
            self.stdout.write(f"[rl/ex] Transacciones marcadas como 'cc': {marked}")

        # ------------------------------------------------------------------
        # 2b) Marcar como canceladas ('cc') las transacciones 'ip'
        #     con más de 24h y último status 'ip'
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(hours=24)
        qs_ip = Transaction.objects.filter(
            type__in=['rl', 'ex'],
            time__lt=expired_time,
            last_status='ip',
        )
        marked = _mark_transactions_as_cc(qs_ip)
        if marked:
            self.stdout.write(f"[ip] Transacciones marcadas como 'cc': {marked}")

        # ------------------------------------------------------------------
        # 2c) Marcar como canceladas ('cc') las transacciones de 'rw'
        #     con status en ['p','ip'] con más de 1 semana
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(weeks=1)
        qs_rw = Transaction.objects.filter(
            type = 'rw',
            time__lt=expired_time,
            last_status__in= ['p', 'ip'],
        )
        marked = _mark_transactions_as_cc(qs_rw)
        if marked:
            self.stdout.write(f"[ip] Transacciones marcadas como 'cc': {marked}")
        # ------------------------------------------------------------------
        # 3) Borrar transacciones de status 'cc' con más de 48 horas
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(hours=48)
        qs_old = Transaction.objects.filter(
            time__lt=expired_time,
            last_status='cc',
            ).exclude(type='rw')
        tx, st = _delete_transactions_in_batches(qs_old)
        self.stdout.write(f"[old] Transacciones borradas: {tx}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 3) Borrar transacciones 'rw' de status 'cc' con más de 8 dias
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(weeks=1) - timedelta(days=1)
        qs_old = Transaction.objects.filter(
            type = 'rw',
            time__lt=expired_time,
            last_status='cc',
            )
        tx, st = _delete_transactions_in_batches(qs_old)
        self.stdout.write(f"[old] Transacciones borradas: {tx}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 3) Borrar transacciones 'pro_mov' con más de 45 dias
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(days=45)
        qs_old = Transaction.objects.filter(
            type = 'pro_mov',
            time__lt=expired_time,
            )
        tx, st = _delete_transactions_in_batches(qs_old)
        self.stdout.write(f"[old] Transacciones borradas: {tx}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 3) Borrar transacciones ['pro', 'pro_pair'] con más de 15 dias
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(days=15)
        qs_old = Transaction.objects.filter(
            type__in = ['pro', 'pro_pair'],
            time__lt=expired_time,
            )
        tx, st = _delete_transactions_in_batches(qs_old)
        self.stdout.write(f"[old] Transacciones borradas: {tx}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 3) Borrar transacciones con más de 12 semanas
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(weeks=12)
        qs_old = Transaction.objects.filter(time__lt=expired_time)
        tx, st = _delete_transactions_in_batches(qs_old)
        self.stdout.write(f"[old] Transacciones borradas: {tx}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 4) Borrar Status_Transaction huérfanos (sin transacción asociada)
        # ------------------------------------------------------------------
        st_tx = _delete_orphan_statuses(Status_Transaction, 'status_transaction')
        self.stdout.write(f"[orphan] Status_Transaction borrados: {st_tx}")

        return