from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class DependencyCheck(BaseModel):
    name: str
    status: Literal["ok", "degraded", "down"]
    latency_ms: float | None = None
    detail: str | None = None


class LivenessResponse(BaseModel):
    status: Literal["alive"] = "alive"
    service: str
    version: str
    uptime_seconds: float


class ReadinessResponse(BaseModel):
    status: Literal["ready", "not_ready"]
    checks: list[DependencyCheck] = Field(default_factory=list)
    checked_at: datetime
