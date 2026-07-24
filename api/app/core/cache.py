"""Cache con Redis y fallback in-memory.

Si Redis no está disponible la app sigue funcionando (degradación, no caída).
El fallback in-memory es por proceso: sirve para local y para no perder el
100% del beneficio si Redis parpadea, pero no es un reemplazo en producción.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from typing import Any

from app.core.config import settings

logger = logging.getLogger(__name__)

try:
    from redis import asyncio as aioredis
except ImportError:  # pragma: no cover
    aioredis = None  # type: ignore[assignment]


def make_key(prefix: str, *parts: Any) -> str:
    """Construye una clave de cache estable y acotada.

    Las partes se serializan y se hashean. Motivos:
      - Longitud fija: un rango temporal en ISO 8601 más un service_id largo
        producen claves de 100+ caracteres que desperdician memoria en Redis.
      - Sin caracteres conflictivos: los timestamps ISO traen '+' y ':' que
        complican el debugging con redis-cli y los patrones de SCAN.
      - El prefijo se mantiene legible para poder invalidar por familia
        (delete_prefix) y para inspeccionar con KEYS durante el desarrollo.
    """
    raw = "|".join(str(p) for p in parts)
    digest = hashlib.sha256(raw.encode()).hexdigest()[:24]
    return f"{prefix}:{digest}"


class CacheClient:
    def __init__(self) -> None:
        self._redis: Any = None
        self._local: dict[str, tuple[float, str]] = {}
        self._healthy = False

    async def connect(self) -> None:
        if not settings.redis_url or aioredis is None:
            logger.info("cache_disabled", extra={"reason": "no redis_url or lib"})
            return
        try:
            self._redis = aioredis.from_url(
                settings.redis_url,
                encoding="utf-8",
                decode_responses=True,
                socket_connect_timeout=2,
                socket_timeout=2,
                health_check_interval=30,
            )
            await self._redis.ping()
            self._healthy = True
            logger.info("cache_connected")
        except Exception as exc:
            logger.warning("cache_connect_failed", extra={"error": str(exc)})
            self._redis = None
            self._healthy = False

    async def close(self) -> None:
        if self._redis is not None:
            await self._redis.aclose()

    @property
    def healthy(self) -> bool:
        return self._healthy

    async def ping(self) -> bool:
        if self._redis is None:
            return False
        try:
            await self._redis.ping()
            self._healthy = True
            return True
        except Exception:
            self._healthy = False
            return False

    async def get(self, key: str) -> Any | None:
        if self._redis is not None:
            try:
                raw = await self._redis.get(key)
                return json.loads(raw) if raw else None
            except Exception as exc:
                logger.warning("cache_get_failed", extra={"key": key, "error": str(exc)})
                self._healthy = False
        entry = self._local.get(key)
        if entry and entry[0] > time.time():
            return json.loads(entry[1])
        self._local.pop(key, None)
        return None

    async def set(self, key: str, value: Any, ttl: int) -> None:
        payload = json.dumps(value, default=str)
        if self._redis is not None:
            try:
                await self._redis.setex(key, ttl, payload)
                return
            except Exception as exc:
                logger.warning("cache_set_failed", extra={"key": key, "error": str(exc)})
                self._healthy = False
        if len(self._local) < 5000:
            self._local[key] = (time.time() + ttl, payload)

    async def delete_prefix(self, prefix: str) -> int:
        """Invalidación por prefijo. Usa SCAN, nunca KEYS (KEYS bloquea Redis)."""
        removed = 0
        if self._redis is not None:
            try:
                async for key in self._redis.scan_iter(match=f"{prefix}*", count=500):
                    await self._redis.delete(key)
                    removed += 1
            except Exception as exc:
                logger.warning("cache_invalidate_failed", extra={"error": str(exc)})
        for key in [k for k in self._local if k.startswith(prefix)]:
            self._local.pop(key, None)
            removed += 1
        return removed


cache = CacheClient()
