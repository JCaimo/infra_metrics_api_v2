from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.models.domain import IncidentSeverity, IncidentStatus


class IncidentCreate(BaseModel):
    service_id: str = Field(max_length=64)
    title: str = Field(min_length=1, max_length=256)
    description: str | None = None
    severity: IncidentSeverity
    source: str = Field(default="manual", max_length=64)
    started_at: datetime | None = None
    related_deployment_id: str | None = None


class IncidentUpdate(BaseModel):
    """PATCH. Sólo permite avanzar el ciclo de vida del incidente."""

    status: IncidentStatus | None = None
    severity: IncidentSeverity | None = None
    description: str | None = None
    mitigated_at: datetime | None = None
    resolved_at: datetime | None = None

    @model_validator(mode="after")
    def _at_least_one(self) -> "IncidentUpdate":
        if not self.model_dump(exclude_none=True):
            raise ValueError("El body debe contener al menos un campo")
        return self


class IncidentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    service_id: str
    title: str
    description: str | None
    severity: IncidentSeverity
    status: IncidentStatus
    source: str
    started_at: datetime
    mitigated_at: datetime | None
    resolved_at: datetime | None
    related_deployment_id: str | None
    duration_seconds: int | None = None
