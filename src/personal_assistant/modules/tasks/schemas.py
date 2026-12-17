from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

Priority = Literal["low", "medium", "high", "urgent"]
Status = Literal["pending", "in_progress", "blocked", "completed", "cancelled"]


def _strip_required(value: str) -> str:
    value = value.strip()
    if not value:
        raise ValueError("must not be empty")
    return value


class CreateTaskArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=8000)
    priority: Priority
    owner: str = Field(min_length=1, max_length=120)
    deadline: datetime

    @field_validator("title", "description", "owner")
    @classmethod
    def strip_text(cls, value: str) -> str:
        return _strip_required(value)

    @field_validator("deadline")
    @classmethod
    def require_timezone(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("deadline must include a timezone offset")
        return value


class ListTasksArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class UpdateTaskArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: uuid.UUID
    status: Status | None = None
    priority: Priority | None = None
    owner: str | None = Field(default=None, max_length=120)
    deadline: datetime | None = None
    note: str | None = Field(default=None, max_length=4000)

    @field_validator("owner", "note")
    @classmethod
    def strip_optional(cls, value: str | None) -> str | None:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("deadline")
    @classmethod
    def require_timezone(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("deadline must include a timezone offset")
        return value

    @model_validator(mode="after")
    def require_change(self) -> UpdateTaskArguments:
        if all(
            value is None
            for value in (self.status, self.priority, self.owner, self.deadline, self.note)
        ):
            raise ValueError("Provide at least one field to update")
        return self


class CompleteTaskArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: uuid.UUID
    brief: str = Field(min_length=1, max_length=4000)

    @field_validator("brief")
    @classmethod
    def strip_brief(cls, value: str) -> str:
        return _strip_required(value)
