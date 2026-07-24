"""Carga de datos de ejemplo para desarrollo local y demos.

Genera 90 días de historia sintética: servicios, deploys diarios e incidentes
correlacionados (algunos justo después de un deploy, para que el endpoint de
timeline muestre la correlación).

Uso:  python -m scripts.seed
"""
from __future__ import annotations

import asyncio
import random
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select

from app.core.database import WriteSession, dispose_engines
from app.core.ids import deployment_id, incident_id
from app.core.logging import configure_logging
from app.models.domain import (
    AvailabilityWindow,
    Deployment,
    DeploymentStatus,
    Incident,
    IncidentSeverity,
    IncidentStatus,
    Service,
    ServiceStatus,
    ServiceTier,
)

random.seed(42)  # reproducible: la demo da siempre los mismos números

SERVICES = [
    ("svc_checkout", "checkout-api", "payments", ServiceTier.CRITICAL, 99.95,
     ["svc_payments", "svc_inventory"]),
    ("svc_payments", "payments-gateway", "payments", ServiceTier.CRITICAL, 99.99,
     ["svc_fraud"]),
    ("svc_inventory", "inventory-service", "logistics", ServiceTier.CRITICAL, 99.9,
     []),
    ("svc_fraud", "fraud-detection", "risk", ServiceTier.STANDARD, 99.5,
     []),
    ("svc_search", "search-api", "discovery", ServiceTier.STANDARD, 99.5,
     ["svc_inventory"]),
    ("svc_notifications", "notification-worker", "platform", ServiceTier.STANDARD, 99.0,
     []),
    ("svc_recommendations", "reco-engine", "discovery", ServiceTier.EXPERIMENTAL, 95.0,
     ["svc_search"]),
    ("svc_reporting", "reporting-api", "data", ServiceTier.STANDARD, 99.0,
     ["svc_checkout"]),
]

INCIDENT_TITLES = [
    ("Latencia p99 por encima del umbral", IncidentSeverity.SEV2),
    ("Pool de conexiones a la base agotado", IncidentSeverity.SEV1),
    ("Tasa de errores 5xx elevada", IncidentSeverity.SEV1),
    ("Degradación tras deploy", IncidentSeverity.SEV2),
    ("Timeouts en dependencia upstream", IncidentSeverity.SEV2),
    ("Alertas de uso de memoria", IncidentSeverity.SEV3),
    ("Certificado TLS próximo a vencer", IncidentSeverity.SEV4),
]

DAYS_OF_HISTORY = 90


async def seed() -> None:
    now = datetime.now(timezone.utc)

    async with WriteSession() as session:
        existing = await session.scalar(select(Service).limit(1))
        if existing:
            print("La base ya tiene datos. Limpiando antes de recargar...")
            await session.execute(delete(AvailabilityWindow))
            await session.execute(delete(Incident))
            await session.execute(delete(Deployment))
            await session.execute(delete(Service))
            await session.commit()

        for sid, name, team, tier, slo, deps in SERVICES:
            session.add(
                Service(
                    id=sid,
                    name=name,
                    team=team,
                    tier=tier,
                    slo_target=slo,
                    dependencies=deps,
                    description=f"Servicio {name} operado por el equipo {team}.",
                    current_status=ServiceStatus.HEALTHY,
                )
            )
        await session.flush()

        deployments: list[Deployment] = []
        for sid, *_rest in SERVICES:
            tier = _rest[2]
            # Los servicios críticos deployan más seguido.
            per_day = 2 if tier == ServiceTier.CRITICAL else 1
            for day_offset in range(DAYS_OF_HISTORY, 0, -1):
                if random.random() > (0.7 if per_day == 2 else 0.35):
                    continue
                ts = now - timedelta(
                    days=day_offset,
                    hours=random.randint(9, 19),
                    minutes=random.randint(0, 59),
                )
                status = random.choices(
                    [DeploymentStatus.SUCCESS, DeploymentStatus.FAILED,
                     DeploymentStatus.ROLLED_BACK],
                    weights=[0.88, 0.07, 0.05],
                )[0]
                dep = Deployment(
                    id=deployment_id(),
                    service_id=sid,
                    version=f"v{random.randint(1,4)}.{random.randint(0,20)}."
                            f"{random.randint(0,9)}",
                    environment="production",
                    status=status,
                    initiated_by=random.choice(
                        ["ci-pipeline", "github-actions", "manual-deploy"]
                    ),
                    commit_sha=f"{random.getrandbits(80):020x}",
                    duration_seconds=random.randint(45, 420),
                    deployed_at=ts,
                )
                deployments.append(dep)
                session.add(dep)
        await session.flush()
        print(f"  {len(deployments)} deployments creados")

        incident_count = 0
        for sid, *_rest in SERVICES:
            tier = _rest[2]
            # Los experimentales fallan más.
            base_rate = {
                ServiceTier.CRITICAL: 0.06,
                ServiceTier.STANDARD: 0.09,
                ServiceTier.EXPERIMENTAL: 0.18,
            }[tier]

            svc_deploys = [d for d in deployments if d.service_id == sid]

            for day_offset in range(DAYS_OF_HISTORY, 0, -1):
                if random.random() > base_rate:
                    continue

                title, severity = random.choice(INCIDENT_TITLES)
                day_start = now - timedelta(days=day_offset)

                # 40% de los incidentes ocurren poco después de un deploy:
                # así el endpoint /timeline tiene correlaciones reales que mostrar.
                related = None
                same_day = [
                    d for d in svc_deploys
                    if d.deployed_at.date() == day_start.date()
                ]
                if same_day and random.random() < 0.4:
                    chosen = random.choice(same_day)
                    started = chosen.deployed_at + timedelta(
                        minutes=random.randint(2, 25)
                    )
                    related = chosen.id
                    title = "Degradación tras deploy"
                else:
                    started = day_start.replace(
                        hour=random.randint(0, 23), minute=random.randint(0, 59)
                    )

                if started > now:
                    continue

                duration = timedelta(
                    minutes=random.choice([8, 15, 25, 40, 70, 120, 240])
                )
                resolved = started + duration
                is_open = resolved > now

                inc = Incident(
                    id=incident_id(),
                    service_id=sid,
                    title=title,
                    description="Incidente generado por el seed de desarrollo.",
                    severity=severity,
                    status=IncidentStatus.OPEN if is_open else IncidentStatus.RESOLVED,
                    source=random.choice(["alertmanager", "pagerduty", "manual"]),
                    started_at=started,
                    mitigated_at=None if is_open else started + duration * 0.7,
                    resolved_at=None if is_open else resolved,
                    related_deployment_id=related,
                )
                session.add(inc)
                incident_count += 1

        await session.commit()
        print(f"  {incident_count} incidentes creados")
        print(f"  {len(SERVICES)} servicios creados")


async def main() -> None:
    configure_logging()
    print("Cargando datos de ejemplo...")
    try:
        await seed()
        print("\nSeed completo. Ahora corré el precómputo:")
        print("  python -m app.jobs.precompute --days 90")
    finally:
        await dispose_engines()


if __name__ == "__main__":
    asyncio.run(main())
