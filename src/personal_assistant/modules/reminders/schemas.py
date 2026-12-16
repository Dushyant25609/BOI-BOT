import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, field_validator


class CreateReminderArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str
    scheduled_at: datetime

    @field_validator("scheduled_at")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("scheduled_at must include a timezone offset")
        return value


class CancelReminderArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    reminder_id: uuid.UUID
