"""Servicios de escritura y lectura de deployments e incidentes."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.datetimes import ensure_utc
from app.core.errors import ConflictError, InvalidStateTransitionError, NotFoundError
from app.core.ids import deployment_id, incident_id
from app.core.pagination import build_cursor, parse_cursor
from app.models.domain import (
    Deployment,
    Incident,
    IncidentStatus,
    Service,
    ServiceStatus,
)
from app.schemas.deployment import DeploymentCreate
from app.schemas.incident import IncidentCreate, IncidentUpdate

logger = logging.getLogger(__name__)

# Transiciones válidas del ciclo de vida de un incidente.
# No se puede reabrir un incidente resuelto: se crea uno nuevo. Eso mantiene
# el historial auditable y evita que el uptime histórico mute.
VALID_TRANSITIONS: dict[IncidentStatus, set[IncidentStatus]] = {
    IncidentStatus.OPEN: {IncidentStatus.MITIGATED, IncidentStatus.RESOLVED},
    IncidentStatus.MITIGATED: {IncidentStatus.RESOLVED},
    IncidentStatus.RESOLVED: set(),
}

# Ventana para correlacionar un incidente con un deploy previo.
CORRELATION_WINDOW = timedelta(minutes=30)


async def _ensure_service(session: AsyncSession, service_id: str) -> Service:
    svc = await session.get(Service, service_id)
    if svc is None:
        raise NotFoundError(f"El servicio '{service_id}' no existe.")
    return svc


class DeploymentService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self, payload: DeploymentCreate, idempotency_key: str | None = None
    ) -> tuple[Deployment, bool]:
        """Devuelve (deployment, created). created=False si fue un replay idempotente."""
        await _ensure_service(self.session, payload.service_id)

        if idempotency_key:
            existing = await self.session.scalar(
                select(Deployment).where(Deployment.idempotency_key == idempotency_key)
            )
            if existing is not None:
                return existing, False

        deployment = Deployment(
            id=deployment_id(),
            service_id=payload.service_id,
            version=payload.version,
            environment=payload.environment,
            status=payload.status,
            initiated_by=payload.initiated_by,
            commit_sha=payload.commit_sha,
            duration_seconds=payload.duration_seconds,
            deployed_at=payload.deployed_at or datetime.now(timezone.utc),
            idempotency_key=idempotency_key,
        )
        self.session.add(deployment)
        try:
            await self.session.flush()
        except IntegrityError as exc:
            await self.session.rollback()
            # La unique constraint natural (service+commit+env) también atrapa
            # reintentos que no mandaron Idempotency-Key.
            dup = await self.session.scalar(
                select(Deployment).where(
                    Deployment.service_id == payload.service_id,
                    Deployment.commit_sha == payload.commit_sha,
                    Deployment.environment == payload.environment,
                )
            )
            if dup is not None:
                return dup, False
            raise ConflictError("El deployment viola una restricción de unicidad.") from exc

        logger.info(
            "deployment_created",
            extra={
                "deployment_id": deployment.id,
                "service_id": deployment.service_id,
                "version": deployment.version,
                "status": deployment.status.value,
            },
        )
        return deployment, True

    async def list(
        self,
        *,
        service_id: str | None = None,
        status: str | None = None,
        environment: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        cursor: str | None = None,
        page_size: int = 50,
    ) -> tuple[list[Deployment], str | None, bool]:
        stmt = select(Deployment)
        if service_id:
            stmt = stmt.where(Deployment.service_id == service_id)
        if status:
            stmt = stmt.where(Deployment.status == status)
        if environment:
            stmt = stmt.where(Deployment.environment == environment)
        if start:
            stmt = stmt.where(Deployment.deployed_at >= start)
        if end:
            stmt = stmt.where(Deployment.deployed_at < end)

        if cursor:
            ts, last_id = parse_cursor(cursor)
            # Keyset: (deployed_at, id) < (ts, last_id) en orden descendente.
            stmt = stmt.where(
                (Deployment.deployed_at < ts)
                | ((Deployment.deployed_at == ts) & (Deployment.id < last_id))
            )

        stmt = stmt.order_by(Deployment.deployed_at.desc(), Deployment.id.desc())
        stmt = stmt.limit(page_size + 1)  # +1 para saber si hay más

        rows = list((await self.session.execute(stmt)).scalars())
        has_more = len(rows) > page_size
        rows = rows[:page_size]
        next_cursor = (
            build_cursor(rows[-1].deployed_at, rows[-1].id) if has_more and rows else None
        )
        return rows, next_cursor, has_more


class IncidentService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def _find_correlated_deployment(
        self, service_id: str, started_at: datetime
    ) -> str | None:
        """Último deploy del servicio dentro de la ventana previa al incidente."""
        started_at = ensure_utc(started_at) or started_at
        return await self.session.scalar(
            select(Deployment.id)
            .where(
                Deployment.service_id == service_id,
                Deployment.deployed_at <= started_at,
                Deployment.deployed_at >= started_at - CORRELATION_WINDOW,
            )
            .order_by(Deployment.deployed_at.desc())
            .limit(1)
        )

    async def create(
        self, payload: IncidentCreate, idempotency_key: str | None = None
    ) -> tuple[Incident, bool]:
        service = await _ensure_service(self.session, payload.service_id)

        if idempotency_key:
            existing = await self.session.scalar(
                select(Incident).where(Incident.idempotency_key == idempotency_key)
            )
            if existing is not None:
                return existing, False

        started_at = payload.started_at or datetime.now(timezone.utc)
        related = payload.related_deployment_id or await self._find_correlated_deployment(
            payload.service_id, started_at
        )

        incident = Incident(
            id=incident_id(),
            service_id=payload.service_id,
            title=payload.title,
            description=payload.description,
            severity=payload.severity,
            status=IncidentStatus.OPEN,
            source=payload.source,
            started_at=started_at,
            related_deployment_id=related,
            idempotency_key=idempotency_key,
        )
        self.session.add(incident)

        # El estado del servicio es un derivado del incidente más severo abierto.
        service.current_status = (
            ServiceStatus.DOWN
            if payload.severity.value == "sev1"
            else ServiceStatus.DEGRADED
            if payload.severity.value == "sev2"
            else service.current_status
        )

        await self.session.flush()
        logger.info(
            "incident_created",
            extra={
                "incident_id": incident.id,
                "service_id": incident.service_id,
                "severity": incident.severity.value,
                "correlated_deployment": related,
            },
        )
        return incident, True

    async def update(self, incident_id_: str, payload: IncidentUpdate) -> Incident:
        incident = await self.session.get(Incident, incident_id_)
        if incident is None:
            raise NotFoundError(f"El incidente '{incident_id_}' no existe.")

        now = datetime.now(timezone.utc)

        if payload.status is not None and payload.status != incident.status:
            allowed = VALID_TRANSITIONS[incident.status]
            if payload.status not in allowed:
                raise InvalidStateTransitionError(
                    f"No se puede pasar de '{incident.status.value}' a "
                    f"'{payload.status.value}'.",
                    extra={
                        "current_status": incident.status.value,
                        "allowed_transitions": sorted(s.value for s in allowed),
                    },
                )
            incident.status = payload.status
            if payload.status == IncidentStatus.MITIGATED:
                incident.mitigated_at = payload.mitigated_at or now
            elif payload.status == IncidentStatus.RESOLVED:
                incident.resolved_at = payload.resolved_at or now
                if incident.mitigated_at is None:
                    incident.mitigated_at = incident.resolved_at

        if payload.severity is not None:
            incident.severity = payload.severity
        if payload.description is not None:
            incident.description = payload.description

        # Normalizamos antes de comparar: la base puede devolver naive y el
        # payload de Pydantic viene aware.
        resolved = ensure_utc(incident.resolved_at)
        started = ensure_utc(incident.started_at)
        if resolved and started and resolved < started:
            raise ConflictError("resolved_at no puede ser anterior a started_at.")

        await self._recompute_service_status(incident.service_id)
        await self.session.flush()
        logger.info(
            "incident_updated",
            extra={"incident_id": incident.id, "status": incident.status.value},
        )
        return incident

    async def _recompute_service_status(self, service_id: str) -> None:
        """Recalcula el estado del servicio a partir de sus incidentes abiertos."""
        open_incidents = list(
            (
                await self.session.execute(
                    select(Incident).where(
                        Incident.service_id == service_id,
                        Incident.status != IncidentStatus.RESOLVED,
                    )
                )
            ).scalars()
        )
        service = await self.session.get(Service, service_id)
        if service is None:
            return
        severities = {i.severity.value for i in open_incidents}
        if "sev1" in severities:
            service.current_status = ServiceStatus.DOWN
        elif "sev2" in severities:
            service.current_status = ServiceStatus.DEGRADED
        else:
            service.current_status = ServiceStatus.HEALTHY

    async def list(
        self,
        *,
        service_id: str | None = None,
        severity: str | None = None,
        status: str | None = None,
        start: datetime | None = None,
        end: datetime | None = None,
        cursor: str | None = None,
        page_size: int = 50,
    ) -> tuple[list[Incident], str | None, bool]:
        stmt = select(Incident)
        if service_id:
            stmt = stmt.where(Incident.service_id == service_id)
        if severity:
            stmt = stmt.where(Incident.severity == severity)
        if status:
            stmt = stmt.where(Incident.status == status)
        if start:
            stmt = stmt.where(Incident.started_at >= start)
        if end:
            stmt = stmt.where(Incident.started_at < end)

        if cursor:
            ts, last_id = parse_cursor(cursor)
            stmt = stmt.where(
                (Incident.started_at < ts)
                | ((Incident.started_at == ts) & (Incident.id < last_id))
            )

        stmt = stmt.order_by(Incident.started_at.desc(), Incident.id.desc())
        stmt = stmt.limit(page_size + 1)

        rows = list((await self.session.execute(stmt)).scalars())
        has_more = len(rows) > page_size
        rows = rows[:page_size]
        next_cursor = (
            build_cursor(rows[-1].started_at, rows[-1].id) if has_more and rows else None
        )
        return rows, next_cursor, has_more
