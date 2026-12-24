"""
ASGI config for domino project.

It exposes the ASGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/5.0/howto/deployment/asgi/
"""

import os, gc, ctypes, threading, time, django, logging, sys
from django.core.asgi import get_asgi_application

# PRIMERO configuramos el entorno
os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'domino.settings')
# SEGUNDO inicializamos Django
django.setup()

# TERCERO obtenemos la app HTTP (esto debe ir antes de importar routing o middleware)
django_asgi_app = get_asgi_application()

# CUARTO: Ahora sí, importaciones que dependen de Django/Apps
from channels.routing import ProtocolTypeRouter, URLRouter
from dominoapp.custom_middleware import JwtAuthMiddleware
import dominoapp.routing

logger = logging.getLogger("memory_monitor")

application = ProtocolTypeRouter({
    "http": django_asgi_app,
    "websocket": JwtAuthMiddleware(
        URLRouter(dominoapp.routing.websocket_urlpatterns)
    ),
})


def _get_rss_mb():
    try:
        with open('/proc/self/statm') as f:
            pages = int(f.read().split()[1])
        
        page_size = os.sysconf('SC_PAGE_SIZE')
        return pages * page_size / (1024 * 1024)
    except Exception:
        logger.exception("Error reading process RSS")
        return 0.0


def _memory_reaper():
    if not sys.platform.startswith('linux'):
        logger.info("memory_reaper disabled on %s", sys.platform)
        return
    
    try:
        libc = ctypes.CDLL("libc.so.6")

        malloc_trim = libc.malloc_trim
        malloc_trim.argtypes = [ctypes.c_size_t]
        malloc_trim.restype = ctypes.c_int
    except Exception:
        malloc_trim = None
        logger.warning("malloc_trim is not available")

    THRESHOLD_MB = 240
    CHECK_INTERVAL = 60
    COOLDOWN = 150

    last_cleanup = 0

    while True:
        time.sleep(CHECK_INTERVAL)
        try:
            current_rss = _get_rss_mb()
            now = time.monotonic()

            if (
                current_rss > THRESHOLD_MB
                and now - last_cleanup >= COOLDOWN
            ):  # umbral en MB; ajusta según tu dyno (512MB)
                before = current_rss
                collected = gc.collect()
                if malloc_trim:
                    malloc_trim(0)

                after = _get_rss_mb()

                last_cleanup = now

                logger.info(
                    "Memory cleanup | "
                    "Before: %.2f MB | "
                    "After: %.2f MB | "
                    "Recovered: %.2f MB | "
                    "Objects collected: %d",
                    before,
                    after,
                    before - after,
                    collected
                )
        except Exception:
            logger.exception("Memory reaper error")


threading.Thread(
    target=_memory_reaper, 
    daemon=True, 
    name="memory-reaper"
    ).start()