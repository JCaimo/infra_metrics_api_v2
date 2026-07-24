from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.domain import ServiceStatus, ServiceTier


class ServiceBase(BaseModel):
    name: str = Field(min_length=1, max_length=128)
    team: str = Field(min_length=1, max_length=64)
    tier: ServiceTier
    description: str | None = None
    dependencies: list[str] = Field(default_factory=list)
    slo_target: float = Field(default=99.9, gt=0, le=100)


class ServiceCreate(ServiceBase):
    id: str = Field(pattern=r"^svc_[a-z0-9_-]{1,58}$")


class ServiceRead(ServiceBase):
    model_config = ConfigDict(from_attributes=True)

    id: str
    current_status: ServiceStatus
    created_at: datetime
    updated_at: datetime


class DeploymentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    version: str
    status: str
    deployed_at: datetime


class IncidentSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    title: str
    severity: str
    status: str
    started_at: datetime


class ServiceDetail(ServiceRead):
    """Detalle enriquecido: evita que el consumidor haga N+1 llamadas."""

    last_deployment: DeploymentSummary | None = None
    open_incidents: list[IncidentSummary] = Field(default_factory=list)
    uptime_30d: float | None = None
    slo_status: str | None = None  # meeting | at_risk | breaching
