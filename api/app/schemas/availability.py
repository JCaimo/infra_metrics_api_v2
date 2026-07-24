from datetime import date, datetime
from enum import Enum

from pydantic import BaseModel, Field


class Granularity(str, Enum):
    HOUR = "hour"
    DAY = "day"
    WEEK = "week"
    MONTH = "month"


class DataSource(str, Enum):
    PRECOMPUTED = "precomputed"   # todo el rango son ventanas cerradas
    REALTIME = "realtime"          # todo calculado al vuelo
    MIXED = "mixed"                # cerradas + ventana en curso


class AvailabilityPoint(BaseModel):
    period_start: date | datetime
    uptime_percentage: float
    downtime_seconds: int
    incident_count: int
    deployment_count: int = 0
    is_partial: bool = False       # true si el período todavía no cerró


class AvailabilityMeta(BaseModel):
    computed_at: datetime
    source: DataSource
    is_partial: bool               # true si algún punto del rango es parcial
    granularity_adjusted: bool = False
    requested_granularity: Granularity | None = None
    cache_hit: bool = False


class AvailabilityResponse(BaseModel):
    service_id: str
    from_: datetime = Field(alias="from")
    to: datetime
    granularity: Granularity
    uptime_percentage: float
    total_downtime_seconds: int
    incident_count: int
    slo_target: float
    slo_status: str                # meeting | at_risk | breaching
    error_budget_remaining_pct: float
    windows: list[AvailabilityPoint]

    model_config = {"populate_by_name": True}


class AvailabilityEnvelope(BaseModel):
    data: AvailabilityResponse
    meta: AvailabilityMeta
