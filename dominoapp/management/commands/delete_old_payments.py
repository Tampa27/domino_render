import os, django, time

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'domino.settings')
django.setup()

from django.core.management.base import BaseCommand
from django.utils.timezone import timedelta, now
from django.db import transaction as db_transaction
from dominoapp.models import Payment, Status_Payment


BATCH = 500


def _delete_payments_in_batches(qs, batch=BATCH):
    """Borra pagos en lotes: primero sus Status_Payment asociados, luego los pagos."""
    total_pay = 0
    total_status = 0
    while True:
        ids = list(qs.values_list('id', flat=True)[:batch])
        if not ids:
            break
        with db_transaction.atomic():
            # 1. Borrar los status asociados a estos pagos (M2M)
            status_ids = list(
                Status_Payment.objects
                .filter(status_payment__id__in=ids)
                .values_list('id', flat=True)
                .distinct()
            )
            if status_ids:
                deleted_status, _ = Status_Payment.objects.filter(id__in=status_ids).delete()
                total_status += deleted_status
            # 2. Borrar los pagos en bloque
            deleted_pay, _ = Payment.objects.filter(id__in=ids).delete()
            total_pay += deleted_pay
        time.sleep(0.2)
    return total_pay, total_status


def _mark_payments_as_canceled(qs, batch=BATCH):
    """
    Crea un único Status_Payment 'canceled' y lo asocia en bloque a los pagos del queryset.

    Nota: se usa bulk_create sobre la tabla intermedia, lo que NO dispara la señal
    m2m_changed (update_payment_last_status). Por eso actualizamos last_status aquí.
    """
    pending_ids = list(qs.values_list('id', flat=True))
    if not pending_ids:
        return 0

    canceled_status = Status_Payment.objects.create(status='canceled')

    ThroughModel = Payment.status_list.through
    through_rows = [
        ThroughModel(payment_id=pay_id, status_payment_id=canceled_status.id)
        for pay_id in pending_ids
    ]
    ThroughModel.objects.bulk_create(through_rows, batch_size=batch, ignore_conflicts=True)

    # Necesario porque bulk_create sobre el through no dispara m2m_changed
    Payment.objects.filter(id__in=pending_ids).update(last_status='canceled')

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
        Marca como 'canceled' los pagos 'pending' con más de 24 horas.
        Borra los pagos 'canceled' con más de 48 horas.
        Borra los pagos 'paid' con más de 10 semanas desde paid_time.
        """

    def handle(self, *args, **options):
        # ------------------------------------------------------------------
        # 1) Pagos 'pending' con más de 24h -> 'canceled'
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(hours=24)
        qs_pending = Payment.objects.filter(
            last_status='pending',
            created_at__lt=expired_time,
        )
        marked = _mark_payments_as_canceled(qs_pending)
        if marked:
            self.stdout.write(f"[pending] Pagos marcados como 'canceled': {marked}")

        # ------------------------------------------------------------------
        # 2) Pagos 'canceled' con más de 48h -> borrar
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(hours=48)
        qs_canceled = Payment.objects.filter(
            last_status='canceled',
            created_at__lt=expired_time,
        )
        pay, st = _delete_payments_in_batches(qs_canceled)
        self.stdout.write(f"[canceled] Pagos borrados: {pay}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 3) Pagos 'paid' con más de 10 semanas desde paid_time -> borrar
        # ------------------------------------------------------------------
        expired_time = now() - timedelta(weeks=10)
        qs_paid = Payment.objects.filter(
            last_status='paid',
            paid_time__lt=expired_time,
            paid_time__isnull=False,
        )
        pay, st = _delete_payments_in_batches(qs_paid)
        self.stdout.write(f"[paid] Pagos borrados: {pay}, status borrados: {st}")

        # ------------------------------------------------------------------
        # 4) Borrar Status_Payment huérfanos (sin pago asociado)
        # ------------------------------------------------------------------
        st_pay = _delete_orphan_statuses(Status_Payment, 'status_payment')
        self.stdout.write(f"[orphan] Status_Payment borrados: {st_pay}")

        return