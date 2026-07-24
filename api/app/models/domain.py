"""Modelo de dominio.

Decisiones:
- Deployment e Incident son eventos append-only (Incident sólo muta su estado
  de resolución). Eso los hace altamente cacheables.
- AvailabilityWindow es una proyección precomputada: no es fuente de verdad,
  se deriva de Incident. Se puede reconstruir entera si hace falta (backfill).
- Los IDs son strings legibles (svc_checkout, dep_...) en vez de UUID crudos:
  facilitan debugging en logs y son parte del contrato público.
"""
from __future__ import annotations

import enum
from datetime import date, datetime

from sqlalchemy import (
    JSON,
    CheckConstraint,
    Date,
    DateTime,
    Enum as SAEnum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base
from app.core.datetimes import ensure_utc


# JSONB en Postgres (índices GIN, operadores de contención), JSON genérico en
# el resto. Los tests corren sobre SQLite, que no conoce JSONB; sin la variante
# el create_all del esquema de test falla al compilar el DDL.
JSONType = JSON().with_variant(JSONB(), "postgresql")


class ServiceTier(str, enum.Enum):
    CRITICAL = "critical"
    STANDARD = "standard"
    EXPERIMENTAL = "experimental"


class ServiceStatus(str, enum.Enum):
    HEALTHY = "healthy"
    DEGRADED = "degraded"
    DOWN = "down"


class DeploymentStatus(str, enum.Enum):
    SUCCESS = "success"
    FAILED = "failed"
    ROLLED_BACK = "rolled_back"
    IN_PROGRESS = "in_progress"


class IncidentSeverity(str, enum.Enum):
    SEV1 = "sev1"   # caída total, impacto en cliente
    SEV2 = "sev2"   # degradación mayor
    SEV3 = "sev3"   # degradación menor
    SEV4 = "sev4"   # sin impacto en cliente


class IncidentStatus(str, enum.Enum):
    OPEN = "open"
    MITIGATED = "mitigated"
    RESOLVED = "resolved"


# Sólo SEV1 y SEV2 descuentan disponibilidad. Es una regla de negocio explícita:
# un SEV3 es ruido operativo, no downtime desde la perspectiva del cliente.
DOWNTIME_SEVERITIES = {IncidentSeverity.SEV1, IncidentSeverity.SEV2}

# SEV1 = caída total (factor 1.0), SEV2 = degradación parcial (factor 0.5).
SEVERITY_IMPACT_FACTOR = {
    IncidentSeverity.SEV1: 1.0,
    IncidentSeverity.SEV2: 0.5,
}


class Service(Base):
    __tablename__ = "services"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    team: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    tier: Mapped[ServiceTier] = mapped_column(
        SAEnum(ServiceTier, name="service_tier"), nullable=False, index=True
    )
    description: Mapped[str | None] = mapped_column(Text)
    current_status: Mapped[ServiceStatus] = mapped_column(
        SAEnum(ServiceStatus, name="service_status"),
        nullable=False,
        default=ServiceStatus.HEALTHY,
        index=True,
    )
    # Lista de service_id de los que depende. JSONB para no armar una tabla
    # de aristas por un grafo que sólo leemos completo.
    dependencies: Mapped[list[str]] = mapped_column(
        JSONType, nullable=False, default=list
    )
    # Objetivo de disponibilidad. Habilita comparar uptime real vs SLO.
    slo_target: Mapped[float] = mapped_column(Float, nullable=False, default=99.9)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )

    deployments: Mapped[list[Deployment]] = relationship(
        back_populates="service", cascade="all, delete-orphan", lazy="noload"
    )
    incidents: Mapped[list[Incident]] = relationship(
        back_populates="service", cascade="all, delete-orphan", lazy="noload"
    )

    __table_args__ = (
        CheckConstraint("slo_target > 0 AND slo_target <= 100", name="ck_slo_range"),
        Index("ix_services_team_tier", "team", "tier"),
    )


class Deployment(Base):
    __tablename__ = "deployments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_id: Mapped[str] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    environment: Mapped[str] = mapped_column(String(32), nullable=False, default="production")
    status: Mapped[DeploymentStatus] = mapped_column(
        SAEnum(DeploymentStatus, name="deployment_status"), nullable=False
    )
    initiated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    commit_sha: Mapped[str | None] = mapped_column(String(64))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    deployed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    # Clave de idempotencia: un pipeline que reintenta no duplica el evento.
    idempotency_key: Mapped[str | None] = mapped_column(String(128))

    service: Mapped[Service] = relationship(back_populates="deployments", lazy="noload")

    __table_args__ = (
        # Índice principal de consulta: timeline por servicio, más reciente primero.
        Index("ix_deployments_service_time", "service_id", "deployed_at"),
        Index("ix_deployments_time", "deployed_at"),
        UniqueConstraint("idempotency_key", name="uq_deployments_idempotency"),
        # Salvaguarda de negocio: el mismo commit no se despliega dos veces
        # al mismo ambiente aunque el cliente no mande Idempotency-Key.
        UniqueConstraint(
            "service_id", "commit_sha", "environment", name="uq_deployments_natural"
        ),
        CheckConstraint("duration_seconds IS NULL OR duration_seconds >= 0",
                        name="ck_deploy_duration"),
    )


class Incident(Base):
    __tablename__ = "incidents"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    service_id: Mapped[str] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    severity: Mapped[IncidentSeverity] = mapped_column(
        SAEnum(IncidentSeverity, name="incident_severity"), nullable=False, index=True
    )
    status: Mapped[IncidentStatus] = mapped_column(
        SAEnum(IncidentStatus, name="incident_status"),
        nullable=False,
        default=IncidentStatus.OPEN,
        index=True,
    )
    source: Mapped[str] = mapped_column(String(64), nullable=False, default="manual")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    mitigated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Deploy sospechoso de haber causado el incidente. Nullable a propósito:
    # la correlación es una hipótesis, no un hecho.
    related_deployment_id: Mapped[str | None] = mapped_column(
        ForeignKey("deployments.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
    idempotency_key: Mapped[str | None] = mapped_column(String(128))

    service: Mapped[Service] = relationship(back_populates="incidents", lazy="noload")

    __table_args__ = (
        Index("ix_incidents_service_time", "service_id", "started_at"),
        Index("ix_incidents_open", "service_id", "status"),
        Index("ix_incidents_time", "started_at"),
        UniqueConstraint("idempotency_key", name="uq_incidents_idempotency"),
        CheckConstraint(
            "resolved_at IS NULL OR resolved_at >= started_at", name="ck_incident_resolution_order"
        ),
    )

    @property
    def duration_seconds(self) -> int | None:
        """Duración del incidente en segundos, o None si sigue abierto.

        Normaliza a UTC aware: la base puede devolver datetimes naive y restar
        naive con aware lanza TypeError.
        """
        if self.resolved_at is None:
            return None
        resolved = ensure_utc(self.resolved_at)
        started = ensure_utc(self.started_at)
        if resolved is None or started is None:
            return None
        return int((resolved - started).total_seconds())


class AvailabilityWindow(Base):
    """Proyección precomputada de disponibilidad por servicio y día.

    No es fuente de verdad: se deriva de incidents y es reconstruible.
    Sólo se materializan días cerrados; el día en curso se calcula al vuelo.
    """

    __tablename__ = "availability_windows"

    service_id: Mapped[str] = mapped_column(
        ForeignKey("services.id", ondelete="CASCADE"), primary_key=True
    )
    window_date: Mapped[date] = mapped_column(Date, primary_key=True)
    uptime_percentage: Mapped[float] = mapped_column(Float, nullable=False)
    downtime_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    incident_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    deployment_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    computed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_availability_date", "window_date"),
        CheckConstraint(
            "uptime_percentage >= 0 AND uptime_percentage <= 100", name="ck_uptime_range"
        ),
    )
