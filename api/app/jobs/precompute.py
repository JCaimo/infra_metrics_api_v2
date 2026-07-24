"""Job de precómputo de ventanas de disponibilidad.

Corre como ECS Scheduled Task (EventBridge Scheduler -> RunTask), no como un
proceso dentro de la API. Razones:
  - No compite por CPU con el tráfico de requests.
  - Escala y falla de forma independiente.
  - Es idempotente: recalcular un día ya calculado da el mismo resultado.

Deliberadamente NO usamos Airflow / Step Functions. Es un UPSERT sobre unos
pocos miles de filas; la complejidad operativa de un orquestador no se justifica.

Uso:
    python -m app.jobs.precompute --days 7
    python -m app.jobs.precompute --from 2026-01-01 --to 2026-06-30   # backfill
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import time
from datetime import date, datetime, time as dtime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

from app.core.database import WriteSession, dispose_engines
from app.core.logging import configure_logging
from app.models.domain import (
    SEVERITY_IMPACT_FACTOR,
    AvailabilityWindow,
    Deployment,
    Incident,
    Service,
)
from app.services.availability import SECONDS_PER_DAY, compute_downtime

logger = logging.getLogger(__name__)


async def compute_window(session, service_id: str, day: date) -> dict:
    start = datetime.combine(day, dtime.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)

    incidents = list(
        (
            await session.execute(
                select(Incident).where(
                    Incident.service_id == service_id,
                    Incident.started_at < end,
                    (Incident.resolved_at.is_(None)) | (Incident.resolved_at > start),
                    Incident.severity.in_(list(SEVERITY_IMPACT_FACTOR.keys())),
                )
            )
        ).scalars()
    )
    deployments = list(
        (
            await session.execute(
                select(Deployment.id).where(
                    Deployment.service_id == service_id,
                    Deployment.deployed_at >= start,
                    Deployment.deployed_at < end,
                )
            )
        ).scalars()
    )

    # Para un día cerrado, 'now' es el fin del día: no truncamos por el reloj.
    downtime, incident_count = compute_downtime(incidents, start, end, now=end)
    uptime = round(max(0.0, 1 - downtime / SECONDS_PER_DAY) * 100, 4)

    return {
        "service_id": service_id,
        "window_date": day,
        "uptime_percentage": uptime,
        "downtime_seconds": int(downtime),
        "incident_count": incident_count,
        "deployment_count": len(deployments),
        "computed_at": datetime.now(timezone.utc),
    }


async def run(start_date: date, end_date: date) -> dict:
    """Recalcula ventanas para todos los servicios entre start y end (inclusive)."""
    started = time.perf_counter()
    processed = 0

    async with WriteSession() as session:
        service_ids = list((await session.execute(select(Service.id))).scalars())
        logger.info(
            "precompute_started",
            extra={
                "services": len(service_ids),
                "from": start_date.isoformat(),
                "to": end_date.isoformat(),
            },
        )

        for service_id in service_ids:
            rows = []
            day = start_date
            while day <= end_date:
                rows.append(await compute_window(session, service_id, day))
                day += timedelta(days=1)

            if rows:
                # UPSERT: el job es idempotente y re-ejecutable sin efectos raros.
                stmt = insert(AvailabilityWindow).values(rows)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["service_id", "window_date"],
                    set_={
                        "uptime_percentage": stmt.excluded.uptime_percentage,
                        "downtime_seconds": stmt.excluded.downtime_seconds,
                        "incident_count": stmt.excluded.incident_count,
                        "deployment_count": stmt.excluded.deployment_count,
                        "computed_at": stmt.excluded.computed_at,
                    },
                )
                await session.execute(stmt)
                processed += len(rows)

        await session.commit()

    elapsed = time.perf_counter() - started
    logger.info(
        "precompute_completed",
        extra={"windows_written": processed, "duration_seconds": round(elapsed, 2)},
    )
    return {"windows": processed, "duration_seconds": elapsed}


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Precómputo de ventanas de disponibilidad")
    parser.add_argument("--days", type=int, default=2,
                        help="Recalcular los últimos N días cerrados (default: 2)")
    parser.add_argument("--from", dest="from_date", type=str, help="Backfill: fecha inicial")
    parser.add_argument("--to", dest="to_date", type=str, help="Backfill: fecha final")
    return parser.parse_args()


async def main() -> None:
    configure_logging()
    args = _parse_args()
    today = datetime.now(timezone.utc).date()

    if args.from_date and args.to_date:
        start = date.fromisoformat(args.from_date)
        end = min(date.fromisoformat(args.to_date), today - timedelta(days=1))
    else:
        # Recalculamos los últimos N días, no sólo ayer: un incidente puede
        # resolverse tarde o corregirse de forma retroactiva.
        end = today - timedelta(days=1)
        start = end - timedelta(days=max(args.days - 1, 0))

    if start > end:
        logger.info("precompute_skipped", extra={"reason": "no hay días cerrados"})
        return

    try:
        await run(start, end)
    finally:
        await dispose_engines()


if __name__ == "__main__":
    asyncio.run(main())
