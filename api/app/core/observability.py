"""Métricas Prometheus + middleware de tracing y logging de requests.

MODO MULTIPROCESO
-----------------
Gunicorn corre varios workers, cada uno un proceso independiente. Sin
configuración especial, cada worker mantiene su propio CollectorRegistry en
memoria y `GET /metrics` devuelve SOLO los contadores del worker que atendió esa
request — un valor aleatorio entre N workers, no el total del servicio.

En producción, con 21 tasks x 2 workers = 42 procesos, las métricas serían
inutilizables: cada scrape vería 1/42 de la actividad real.

prometheus_client resuelve esto con `MultiProcessCollector`: los workers
escriben a archivos mmap en un directorio compartido y el endpoint agrega todo
al momento del scrape. Se activa definiendo PROMETHEUS_MULTIPROC_DIR.

Si la variable no está seteada (tests, `uvicorn --reload`), se usa el registro
en memoria normal.
"""
from __future__ import annotations

import logging
import os
import random
import time
import uuid
from pathlib import Path

from fastapi import Request
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response

from app.core.config import settings

logger = logging.getLogger(__name__)

MULTIPROC_DIR = os.getenv("PROMETHEUS_MULTIPROC_DIR")
MULTIPROC_ENABLED = bool(MULTIPROC_DIR)

if MULTIPROC_ENABLED:
    Path(MULTIPROC_DIR).mkdir(parents=True, exist_ok=True)

# Las métricas se DEFINEN siempre sobre un registro propio; en modo
# multiproceso los valores se persisten en los archivos mmap y el registro
# de lectura se arma aparte, en render_metrics().
REGISTRY = CollectorRegistry()

http_requests_total = Counter(
    "http_requests_total",
    "Total de requests HTTP",
    ["method", "endpoint", "status_code"],
    registry=REGISTRY,
)

http_request_duration_seconds = Histogram(
    "http_request_duration_seconds",
    "Latencia de requests HTTP",
    ["method", "endpoint"],
    # Buckets elegidos alrededor del SLO de latencia (p99 < 300ms).
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.2, 0.3, 0.5, 1.0, 2.5, 5.0),
    registry=REGISTRY,
)

cache_operations_total = Counter(
    "cache_operations_total",
    "Operaciones de cache por resultado",
    ["operation", "result"],
    registry=REGISTRY,
)

availability_computations_total = Counter(
    "availability_computations_total",
    "Cálculos de disponibilidad por fuente de datos",
    ["source"],
    registry=REGISTRY,
)

# En modo multiproceso hay que declarar CÓMO se agregan los gauges entre
# workers; sin multiprocess_mode, prometheus_client falla al arrancar.
#
# "livesum": suma los valores de los procesos vivos. Es lo correcto acá porque
# cada worker tiene su propio pool y lo que importa es el total de conexiones
# abiertas contra RDS — el número que se compara con max_connections.
db_pool_in_use = Gauge(
    "db_pool_connections_in_use",
    "Conexiones del pool en uso, sumadas sobre todos los workers",
    ["engine"],
    registry=REGISTRY,
    multiprocess_mode="livesum",
)

precompute_job_duration_seconds = Histogram(
    "precompute_job_duration_seconds",
    "Duración del job de precómputo de ventanas",
    buckets=(1, 5, 10, 30, 60, 120, 300),
    registry=REGISTRY,
)

# "max": el job corre en una task aparte, pero si varios procesos reportaran,
# lo que interesa es la corrida MÁS RECIENTE, no la suma ni un promedio.
precompute_job_last_success_timestamp = Gauge(
    "precompute_job_last_success_timestamp",
    "Unix timestamp de la última corrida exitosa del job de precómputo",
    registry=REGISTRY,
    multiprocess_mode="max",
)


def render_metrics() -> Response:
    """Renderiza las métricas, agregando todos los workers si corresponde."""
    if MULTIPROC_ENABLED:
        # Registro efímero que lee los archivos de TODOS los procesos vivos.
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        registry = REGISTRY

    return Response(content=generate_latest(registry), media_type=CONTENT_TYPE_LATEST)


def cleanup_worker_metrics(pid: int) -> None:
    """Borra los archivos de un worker que terminó.

    Sin esto, gunicorn reciclando workers (max_requests=10000) dejaría archivos
    huérfanos acumulándose, y los contadores de procesos muertos seguirían
    sumando indefinidamente.
    """
    if MULTIPROC_ENABLED:
        multiprocess.mark_process_dead(pid, MULTIPROC_DIR)


# Umbral por encima del cual una request siempre se loguea, sin importar
# el sampling: una request lenta que devolvió 200 es justamente el caso que
# cuesta reproducir después.
SLOW_REQUEST_THRESHOLD_SECONDS = 1.0


def _should_log(status_code: int, elapsed: float) -> bool:
    """Decide si esta request entra al log de acceso.

    Siempre se loguea si falló o si fue lenta. El resto pasa por sampling
    con la tasa de settings.access_log_sample_rate.
    """
    if status_code >= 400:
        return True
    if elapsed >= SLOW_REQUEST_THRESHOLD_SECONDS:
        return True
    rate = settings.access_log_sample_rate
    if rate >= 1.0:
        return True
    if rate <= 0.0:
        return False
    return random.random() < rate


class ObservabilityMiddleware(BaseHTTPMiddleware):
    """Asigna trace_id, mide latencia y emite un log estructurado por request."""

    async def dispatch(self, request: Request, call_next):
        # Respetamos el trace del ALB/upstream si viene; si no, generamos uno.
        trace_id = (
            request.headers.get("X-Amzn-Trace-Id")
            or request.headers.get("X-Request-Id")
            or uuid.uuid4().hex
        )
        request.state.trace_id = trace_id
        start = time.perf_counter()

        try:
            response = await call_next(request)
            status_code = response.status_code
        except Exception:
            elapsed = time.perf_counter() - start
            logger.exception(
                "request_failed",
                extra={
                    "trace_id": trace_id,
                    "method": request.method,
                    "path": request.url.path,
                    "duration_ms": round(elapsed * 1000, 2),
                },
            )
            raise

        elapsed = time.perf_counter() - start
        # Usamos el template de ruta ("/services/{id}") y no la URL concreta:
        # de lo contrario cada id genera una serie temporal nueva (cardinalidad).
        route = request.scope.get("route")
        endpoint = getattr(route, "path", request.url.path)

        if settings.metrics_enabled and not endpoint.startswith("/metrics"):
            http_requests_total.labels(request.method, endpoint, str(status_code)).inc()
            http_request_duration_seconds.labels(request.method, endpoint).observe(elapsed)

        response.headers["X-Trace-Id"] = trace_id
        response.headers["X-Response-Time-Ms"] = f"{elapsed * 1000:.2f}"

        # Sampling de access logs. Ver docs/COST.md: a 10k RPS, loguear cada
        # request cuesta ~$6.500/mes en ingesta de CloudWatch. Sampleamos los
        # éxitos y conservamos el 100% de errores y requests lentas, que son
        # las que sirven para diagnosticar.
        if _should_log(status_code, elapsed):
            principal = getattr(request.state, "principal", None)
            logger.info(
                "request_completed",
                extra={
                    "trace_id": trace_id,
                    "method": request.method,
                    "path": request.url.path,
                    "endpoint": endpoint,
                    "status_code": status_code,
                    "duration_ms": round(elapsed * 1000, 2),
                    "principal": getattr(principal, "key_id", None),
                    "role": getattr(principal, "role", None),
                    "sampled": True,
                },
            )
        return response
