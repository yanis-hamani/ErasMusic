from datetime import datetime
from enum import StrEnum
from typing import Self
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class EventType(StrEnum):
    RECOMMENDATION_IMPRESSION = "recommendation_impression"
    RECOMMENDATION_CLICKED = "recommendation_clicked"
    FRIEND_REQUEST_SENT = "friend_request_sent"
    GROUP_JOINED = "group_joined"


class TargetType(StrEnum):
    USER = "user"
    GROUP = "group"


class InteractionEvent(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    event_id: UUID = Field(alias="eventId")
    event_type: EventType = Field(alias="eventType")
    occurred_at: AwareDatetime = Field(alias="occurredAt")
    load_test_id: UUID | None = Field(default=None, alias="loadTestId")
    session_id: UUID = Field(alias="sessionId")
    user_id: str = Field(alias="userId", min_length=1, max_length=50)
    recommendation_id: UUID = Field(alias="recommendationId")
    target_type: TargetType = Field(alias="targetType")
    target_id: str = Field(alias="targetId", min_length=1, max_length=50)
    recommendation_type: str = Field(
        alias="recommendationType", min_length=1, max_length=100
    )
    reason_id: str = Field(alias="reasonId", min_length=1, max_length=255)
    position: int = Field(ge=1, le=32767)

    @model_validator(mode="after")
    def validate_conversion_target(self) -> Self:
        if (
            self.event_type == EventType.FRIEND_REQUEST_SENT
            and self.target_type != TargetType.USER
        ):
            raise ValueError("friend_request_sent must target a user")
        if (
            self.event_type == EventType.GROUP_JOINED
            and self.target_type != TargetType.GROUP
        ):
            raise ValueError("group_joined must target a group")
        return self

    @property
    def occurred_at_datetime(self) -> datetime:
        return self.occurred_at
