from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.domain import DeploymentStatus


class DeploymentCreate(BaseModel):
    service_id: str = Field(max_length=64)
    version: str = Field(min_length=1, max_length=64)
    environment: str = Field(default="production", max_length=32)
    status: DeploymentStatus
    initiated_by: str = Field(min_length=1, max_length=128)
    commit_sha: str | None = Field(default=None, max_length=64)
    duration_seconds: int | None = Field(default=None, ge=0)
    deployed_at: datetime | None = None


class DeploymentRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    service_id: str
    version: str
    environment: str
    status: DeploymentStatus
    initiated_by: str
    commit_sha: str | None
    duration_seconds: int | None
    deployed_at: datetime
