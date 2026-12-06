import os
from celery import Celery

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'domino.settings')

app = Celery('domino')

# 1) Configuración de rendimiento y memoria
app.conf.update(
    timezone='UTC',
    enable_utc=True,

    # Worker config
    # 100 tareas/reinicio provocaba un reinicio del hijo cada ~20 s en producción
    # (y con él reconexiones a Redis). 1000 mantiene el control de memoria sin
    # ese churn constante.
    worker_max_tasks_per_child=1000,
    worker_max_memory_per_child=200000,
    worker_concurrency=1,
    worker_prefetch_multiplier=1,

    # Task config
    task_acks_late=False,
    task_reject_on_worker_lost=True,
    task_time_limit=30,
    task_soft_time_limit=25,
    # Ninguna tarea usa su resultado: no escribir estados en Redis.
    task_track_started=False,
    task_ignore_result=True,
    worker_send_task_events=False,
    task_send_sent_event=False,
    task_always_eager=False,

    # Beat config
    beat_max_loop_interval=5,

    # Broker
    broker_pool_limit=5,
    broker_connection_retry_on_startup=True,

    # Serialization
    task_serializer='json',
    accept_content=['json'],
)

# 2) Cargar settings de Django (por si hay más configuración CELERY_*)
app.config_from_object('django.conf:settings', namespace='CELERY')

# 3) FORZAR broker desde la variable de entorno (prioridad sobre todo lo anterior)
_broker = os.environ.get('REDISCLOUD_URL') or os.environ.get('REDIS_URL')
if _broker:
    app.conf.broker_url = _broker
    # Sin result_backend: todas las tareas son ignore_result=True y nadie llama
    # a .get() sobre un AsyncResult. Tenerlo apuntando al mismo Redis solo
    # añadía conexiones/consultas innecesarias.
    app.conf.result_backend = None
    if _broker.startswith('rediss://'):
        app.conf.broker_use_ssl = {
            'ssl_cert_reqs': None,
            'ssl_check_hostname': False,
        }

app.autodiscover_tasks()