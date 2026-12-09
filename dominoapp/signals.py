from django.db.models.signals import post_delete, post_save, m2m_changed
from django.dispatch import receiver
from django.core.files.storage import default_storage
from dominoapp.models import Transaction, Payment, Status_Transaction, Status_Payment


@receiver([post_delete], sender="dominoapp.Marketing")
def eliminar_archivos_al_borrar(sender, instance, **kwargs):
    """
    Elimina los archivos asociados cuando se borra una instancia del modelo
    """
    if hasattr(instance, 'image') and instance.image:
        default_storage.delete(instance.image.name)

@receiver([post_save], sender="dominoapp.Marketing")
def eliminar_archivos_antiguos_al_actualizar(sender, instance, **kwargs):
    """
    Elimina los archivos antiguos cuando se actualiza una instancia del modelo
    """
    if not instance.pk:
        return False
        
    try:
        old_instance = sender.objects.get(pk=instance.pk)
    except sender.DoesNotExist:
        return False
        
    # Para el campo imagen
    if hasattr(instance, 'image'):
        old_file = old_instance.image
        new_file = instance.image
        if old_file and old_file != new_file:
            default_storage.delete(old_file.name)


@receiver(m2m_changed, sender=Transaction.status_list.through)
def update_transaction_last_status(sender, instance, action, pk_set, **kwargs):
    """
    Se dispara cuando se agrega/quita un Status_Transaction a Transaction.status_list.
    Recalcula y guarda last_status.
    """
    if action not in ("post_add", "post_remove", "post_clear"):
        return

    latest = (
        instance.status_list
        .order_by('-created_at')
        .values_list('status', flat=True)
        .first()
    )
    new_status = latest or "p"

    if instance.last_status != new_status:
        # update() evita disparar save() y señales en cascada
        Transaction.objects.filter(pk=instance.pk).update(last_status=new_status)
        instance.last_status = new_status


@receiver(m2m_changed, sender=Payment.status_list.through)
def update_payment_last_status(sender, instance, action, pk_set, **kwargs):
    if action not in ("post_add", "post_remove", "post_clear"):
        return

    latest = (
        instance.status_list
        .order_by('-created_at')
        .values_list('status', flat=True)
        .first()
    )
    new_status = latest or "pending"

    if instance.last_status != new_status:
        Payment.objects.filter(pk=instance.pk).update(last_status=new_status)
        instance.last_status = new_status