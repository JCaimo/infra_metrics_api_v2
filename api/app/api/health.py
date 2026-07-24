"""Health checks.

Separación deliberada entre liveness y readiness:

  /health/live  -> ¿el proceso está vivo? Sin dependencias externas.
                   Si esto chequeara la DB, un parpadeo de RDS haría que ECS
                   matara todas las tasks y una degradación se volvería caída.

  /health/ready -> ¿puedo servir tráfico? Chequea DB (y cache como no-crítico).
                   El target group del ALB apunta acá: saca la task de rotación
                   sin matarla.
"""
from __future__ import annotations

import time

from fastapi import APIRouter, Response, status
from sqlalchemy import text

from app.core.cache import cache
from app.core.database import ReadSession
from app.schemas.health import DependencyCheck, LivenessResponse, ReadinessResponse
from datetime import datetime, timezone

router = APIRouter(tags=["health"])

_STARTED_AT = time.time()
APP_VERSION = "1.0.0"


@router.get("/health/live", response_model=LivenessResponse, summary="Liveness probe")
async def liveness() -> LivenessResponse:
    return LivenessResponse(
        service="infra-metrics-api",
        version=APP_VERSION,
        uptime_seconds=round(time.time() - _STARTED_AT, 2),
    )


@router.get("/health/ready", response_model=ReadinessResponse, summary="Readiness probe")
async def readiness(response: Response) -> ReadinessResponse:
    checks: list[DependencyCheck] = []
    ready = True

    # Base de datos: dependencia crítica.
    started = time.perf_counter()
    try:
        async with ReadSession() as session:
            await session.execute(text("SELECT 1"))
        checks.append(
            DependencyCheck(
                name="database",
                status="ok",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        )
    except Exception as exc:
        ready = False
        checks.append(
            DependencyCheck(name="database", status="down", detail=type(exc).__name__)
        )

    # Cache: dependencia NO crítica. Sin cache servimos más lento, no fallamos.
    started = time.perf_counter()
    if await cache.ping():
        checks.append(
            DependencyCheck(
                name="cache",
                status="ok",
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
            )
        )
    else:
        checks.append(
            DependencyCheck(
                name="cache", status="degraded", detail="Sirviendo sin cache"
            )
        )

    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        checks=checks,
        checked_at=datetime.now(timezone.utc),
    )


@router.get("/health", include_in_schema=False)
async def health_alias(response: Response) -> ReadinessResponse:
    return await readiness(response)
