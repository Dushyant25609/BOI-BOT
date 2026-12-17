from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class TaskView:
    id: uuid.UUID
    discord_user_id: str
    title: str
    description: str
    priority: str
    owner: str
    deadline: datetime
    status: str
    brief: str | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime
