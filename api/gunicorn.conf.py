"""Configuración de Gunicorn con workers uvicorn.

IMPORTANTE: requiere PROMETHEUS_MULTIPROC_DIR seteado y el directorio vacío al
arrancar, o las métricas de /metrics reflejarán sólo un worker. Ver el
entrypoint del Dockerfile.

Un worker por vCPU. Con FastAPI async el paralelismo real viene del event loop
(el trabajo es I/O contra Postgres y Redis), así que más workers que vCPUs sólo
agregaría context switching.

Cada worker abre su propio pool de conexiones: workers x pool_size no puede
superar max_connections de RDS. Con 2 workers y pool 10 son 20 conexiones por
task; el cálculo completo está en docs/CAPACITY.md.
"""
import multiprocessing
import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"
workers = int(os.getenv("WEB_CONCURRENCY", max(2, multiprocessing.cpu_count())))
worker_class = "uvicorn.workers.UvicornWorker"

# Un poco mayor al idle timeout del ALB (60s) para que sea el ALB quien corta.
keepalive = 65
timeout = 60
graceful_timeout = 30

# Reciclado de workers: mitiga fugas de memoria lentas sin downtime.
max_requests = 10000
max_requests_jitter = 1000

accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info").lower()
# El access log estructurado lo emite nuestro middleware; acá desactivamos
# el formato por defecto para no duplicar.
access_log_format = ""

preload_app = False


def child_exit(server, worker):
    """Hook de gunicorn: limpia los archivos de métricas del worker que murió.

    Sin esto, con max_requests=10000 reciclando workers, los archivos mmap de
    procesos muertos se acumularían y sus contadores seguirían sumando al total
    para siempre.
    """
    try:
        from app.core.observability import cleanup_worker_metrics

        cleanup_worker_metrics(worker.pid)
    except Exception:  # nunca romper el ciclo de vida del worker por esto
        pass
