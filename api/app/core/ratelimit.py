"""Rate limiting con sliding window en Redis.

Es la segunda capa: la primera es el WAF/ALB. Ésta protege la base de datos de
un consumidor interno que se descontrola, y aplica límites distintos a lectura
y escritura porque el costo por request es muy distinto.

Si Redis no está disponible, dejamos pasar (fail-open). A 10k RPS un fail-closed
convertiría una caída de cache en una caída total de la API.
"""
from __future__ import annotations

import logging
import time

from fastapi import Request

from app.core.cache import cache
from app.core.config import settings
from app.core.errors import RateLimitError

logger = logging.getLogger(__name__)

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def _identity(request: Request) -> str:
    principal = getattr(request.state, "principal", None)
    if principal is not None:
        return f"key:{principal.key_id}"
    forwarded = request.headers.get("X-Forwarded-For", "")
    client_ip = forwarded.split(",")[0].strip() if forwarded else (
        request.client.host if request.client else "unknown"
    )
    return f"ip:{client_ip}"


async def enforce_rate_limit(request: Request) -> None:
    if not settings.rate_limit_enabled:
        return
    if request.url.path.startswith(("/health", "/metrics")):
        return

    is_write = request.method in WRITE_METHODS
    limit = (
        settings.rate_limit_write_per_minute
        if is_write
        else settings.rate_limit_read_per_minute
    )

    window = int(time.time() // 60)
    key = f"rl:{_identity(request)}:{'w' if is_write else 'r'}:{window}"

    redis = cache._redis  # noqa: SLF001 - acceso interno deliberado
    if redis is None:
        return  # fail-open

    try:
        pipe = redis.pipeline()
        pipe.incr(key)
        pipe.expire(key, 120)
        current, _ = await pipe.execute()
    except Exception as exc:
        logger.warning("ratelimit_unavailable", extra={"error": str(exc)})
        return  # fail-open

    if int(current) > limit:
        retry_after = 60 - int(time.time() % 60)
        raise RateLimitError(
            f"Superaste el límite de {limit} requests por minuto.",
            extra={"limit": limit, "retry_after": retry_after},
        )
