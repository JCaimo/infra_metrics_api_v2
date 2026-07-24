from datetime import datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field

from app.schemas.common import Meta


class TimelineEventType(str, Enum):
    DEPLOYMENT = "deployment"
    INCIDENT_STARTED = "incident_started"
    INCIDENT_MITIGATED = "incident_mitigated"
    INCIDENT_RESOLVED = "incident_resolved"


class TimelineEvent(BaseModel):
    type: TimelineEventType
    timestamp: datetime
    reference_id: str
    summary: str
    attributes: dict[str, Any] = Field(default_factory=dict)
    # Correlación heurística: incidente que arrancó poco después de un deploy.
    correlated_with: str | None = None


class TimelineResponse(BaseModel):
    service_id: str
    from_: datetime = Field(alias="from")
    to: datetime
    events: list[TimelineEvent]
    correlation_window_minutes: int

    model_config = {"populate_by_name": True}


class TimelineEnvelope(BaseModel):
    data: TimelineResponse
    meta: Meta = Field(default_factory=Meta)
