"""Servicio del catálogo de services + timeline correlacionado."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.datetimes import ensure_utc
from app.core.errors import ConflictError, NotFoundError
from app.models.domain import (
    Deployment,
    Incident,
    IncidentStatus,
    Service,
)
from app.schemas.service import ServiceCreate
from app.schemas.timeline import TimelineEvent, TimelineEventType, TimelineResponse

CORRELATION_WINDOW_MINUTES = 30


class CatalogService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(self, payload: ServiceCreate) -> Service:
        if await self.session.get(Service, payload.id):
            raise ConflictError(f"El servicio '{payload.id}' ya existe.")
        service = Service(**payload.model_dump())
        self.session.add(service)
        await self.session.flush()
        return service

    async def get(self, service_id: str) -> Service:
        service = await self.session.get(Service, service_id)
        if service is None:
            raise NotFoundError(f"El servicio '{service_id}' no existe.")
        return service

    async def list(
        self,
        *,
        team: str | None = None,
        tier: str | None = None,
        status: str | None = None,
        page: int = 1,
        page_size: int = 50,
    ) -> tuple[list[Service], int]:
        filters = []
        if team:
            filters.append(Service.team == team)
        if tier:
            filters.append(Service.tier == tier)
        if status:
            filters.append(Service.current_status == status)

        total = await self.session.scalar(
            select(func.count()).select_from(Service).where(*filters)
        ) or 0

        rows = list(
            (
                await self.session.execute(
                    select(Service)
                    .where(*filters)
                    .order_by(Service.tier, Service.name)
                    .offset((page - 1) * page_size)
                    .limit(page_size)
                )
            ).scalars()
        )
        return rows, total

    async def get_detail_extras(
        self, service_id: str
    ) -> tuple[Deployment | None, list[Incident]]:
        """Último deploy + incidentes abiertos, en dos queries acotadas.

        Se devuelven juntos con el detalle para evitar que el consumidor haga
        tres llamadas para armar una vista de servicio.
        """
        last_deployment = await self.session.scalar(
            select(Deployment)
            .where(Deployment.service_id == service_id)
            .order_by(Deployment.deployed_at.desc())
            .limit(1)
        )
        open_incidents = list(
            (
                await self.session.execute(
                    select(Incident)
                    .where(
                        Incident.service_id == service_id,
                        Incident.status != IncidentStatus.RESOLVED,
                    )
                    .order_by(Incident.started_at.desc())
                    .limit(20)
                )
            ).scalars()
        )
        return last_deployment, open_incidents

    async def get_timeline(
        self, service_id: str, start: datetime, end: datetime
    ) -> TimelineResponse:
        """Merge cronológico de deploys e incidentes.

        Existe porque es la pregunta que un equipo de infra hace de verdad:
        '¿este incidente vino después de un deploy?'. Resolverlo del lado del
        servidor evita que cada consumidor haga dos llamadas y ordene a mano.
        """
        await self.get(service_id)

        deployments = list(
            (
                await self.session.execute(
                    select(Deployment).where(
                        Deployment.service_id == service_id,
                        Deployment.deployed_at >= start,
                        Deployment.deployed_at < end,
                    )
                )
            ).scalars()
        )
        incidents = list(
            (
                await self.session.execute(
                    select(Incident).where(
                        Incident.service_id == service_id,
                        Incident.started_at >= start,
                        Incident.started_at < end,
                    )
                )
            ).scalars()
        )

        events: list[TimelineEvent] = []

        for dep in deployments:
            events.append(
                TimelineEvent(
                    type=TimelineEventType.DEPLOYMENT,
                    timestamp=ensure_utc(dep.deployed_at) or dep.deployed_at,
                    reference_id=dep.id,
                    summary=f"Deploy {dep.version} ({dep.status.value})",
                    attributes={
                        "version": dep.version,
                        "status": dep.status.value,
                        "initiated_by": dep.initiated_by,
                        "commit_sha": dep.commit_sha,
                        "duration_seconds": dep.duration_seconds,
                    },
                )
            )

        window = timedelta(minutes=CORRELATION_WINDOW_MINUTES)
        for inc in incidents:
            correlated = inc.related_deployment_id
            inc_started = ensure_utc(inc.started_at)
            if correlated is None and inc_started is not None:
                # Normalizamos ambos lados: los datetimes de la base pueden
                # venir naive y compararlos con aware lanza TypeError.
                candidates = [
                    d
                    for d in deployments
                    if (dep_at := ensure_utc(d.deployed_at)) is not None
                    and inc_started - window <= dep_at <= inc_started
                ]
                if candidates:
                    correlated = max(
                        candidates, key=lambda d: ensure_utc(d.deployed_at)
                    ).id

            events.append(
                TimelineEvent(
                    type=TimelineEventType.INCIDENT_STARTED,
                    timestamp=inc_started or inc.started_at,
                    reference_id=inc.id,
                    summary=f"[{inc.severity.value.upper()}] {inc.title}",
                    attributes={
                        "severity": inc.severity.value,
                        "status": inc.status.value,
                        "source": inc.source,
                    },
                    correlated_with=correlated,
                )
            )
            mitigated = ensure_utc(inc.mitigated_at)
            if mitigated and start <= mitigated < end:
                events.append(
                    TimelineEvent(
                        type=TimelineEventType.INCIDENT_MITIGATED,
                        timestamp=mitigated,
                        reference_id=inc.id,
                        summary=f"Mitigado: {inc.title}",
                        attributes={"severity": inc.severity.value},
                    )
                )
            resolved = ensure_utc(inc.resolved_at)
            if resolved and start <= resolved < end:
                events.append(
                    TimelineEvent(
                        type=TimelineEventType.INCIDENT_RESOLVED,
                        timestamp=resolved,
                        reference_id=inc.id,
                        summary=f"Resuelto: {inc.title}",
                        attributes={
                            "severity": inc.severity.value,
                            "duration_seconds": inc.duration_seconds,
                        },
                    )
                )

        events.sort(key=lambda e: e.timestamp)
        return TimelineResponse.model_validate(
            {
                "service_id": service_id,
                "from": start,
                "to": end,
                "events": events,
                "correlation_window_minutes": CORRELATION_WINDOW_MINUTES,
            }
        )

    async def uptime_30d(self, service_id: str) -> float | None:
        """Uptime aproximado de 30 días desde las ventanas precomputadas."""
        cutoff = (datetime.now(timezone.utc) - timedelta(days=30)).date()
        from app.models.domain import AvailabilityWindow

        avg = await self.session.scalar(
            select(func.avg(AvailabilityWindow.uptime_percentage)).where(
                AvailabilityWindow.service_id == service_id,
                AvailabilityWindow.window_date >= cutoff,
            )
        )
        return round(float(avg), 4) if avg is not None else None
