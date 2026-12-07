from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


def to_camel(value: str) -> str:
    first, *rest = value.split("_")
    return first + "".join(word.capitalize() for word in rest)


class ApiModel(BaseModel):
    model_config = ConfigDict(
        alias_generator=to_camel,
        populate_by_name=True,
        from_attributes=True,
    )


class LoadTestStatus(StrEnum):
    PENDING = "pending"
    RUNNING = "running"
    STOPPING = "stopping"
    COMPLETED = "completed"
    STOPPED = "stopped"
    FAILED = "failed"
    INTERRUPTED = "interrupted"


ACTIVE_STATUSES = {
    LoadTestStatus.PENDING,
    LoadTestStatus.RUNNING,
    LoadTestStatus.STOPPING,
}


class LoadTestCreate(ApiModel):
    events: int = Field(default=100, ge=1, le=1_000_000)
    events_per_second: float = Field(default=20.0, gt=0, le=50_000)
    virtual_users: int = Field(default=10, ge=1, le=10_000)
    click_probability: float = Field(default=0.25, ge=0, le=1)
    conversion_probability: float = Field(default=0.10, ge=0, le=1)
    duplicate_probability: float = Field(default=0.0, ge=0, le=1)
    malformed_probability: float = Field(default=0.0, ge=0, le=1)
    seed: int = Field(default=42, ge=-2_147_483_648, le=2_147_483_647)


class LoadTestRun(ApiModel):
    id: UUID
    status: LoadTestStatus
    requested_events: int
    produced_events: int
    stored_events: int
    events_per_second: float
    actual_events_per_second: float
    virtual_users: int
    click_probability: float
    conversion_probability: float
    duplicate_probability: float
    malformed_probability: float
    seed: int
    event_counts: dict[str, int]
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    elapsed_seconds: float
    error: str | None


class LoadTestList(ApiModel):
    runs: list[LoadTestRun]
