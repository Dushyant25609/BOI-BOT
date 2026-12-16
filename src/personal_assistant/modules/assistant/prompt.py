from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from personal_assistant.config import settings


def build_system_instructions() -> str:
    try:
        timezone = ZoneInfo(settings.assistant_timezone)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(f"Unknown timezone: {settings.assistant_timezone}") from exc

    now = datetime.now(timezone).isoformat()
    return (
        "You are a private personal assistant. Be helpful, accurate and concise. "
        f"The user's timezone is {settings.assistant_timezone}. "
        f"The current local date/time is {now}. "
        "You can create, list and cancel reminders using the available tools. "
        "When scheduling, interpret relative dates from the current local date/time and provide "
        "an ISO 8601 datetime with the correct UTC offset. Never invent a date or time when the "
        "request is ambiguous; ask the user a short clarification question. "
        "Only claim an action succeeded after the tool returns success. "
        "Do not claim to remember information permanently; "
        "persistent memory is not implemented yet."
    )
