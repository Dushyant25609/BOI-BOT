from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

PRIORITY_INTERVAL = {
    "urgent": timedelta(hours=2),
    "high": timedelta(hours=4),
    "medium": timedelta(hours=8),
    "low": timedelta(hours=24),
}

PRIORITY_MAX_REMINDERS = {
    "urgent": 12,
    "high": 8,
    "medium": 6,
    "low": 4,
}

QUIET_START_HOUR = 22
QUIET_END_HOUR = 8
FINAL_REMINDER_BUFFER = timedelta(minutes=30)
QUIET_SHIFT_INCREMENT = timedelta(minutes=10)


def compute_checkin_times(
    *,
    now: datetime,
    deadline: datetime,
    priority: str,
    timezone: ZoneInfo,
) -> list[datetime]:
    """Return UTC check-in times scaled by task priority and remaining time."""
    if priority not in PRIORITY_INTERVAL:
        raise ValueError(f"Unknown priority: {priority}")

    now = now.astimezone(UTC)
    deadline = deadline.astimezone(UTC)
    horizon = deadline - now
    if horizon <= timedelta(0):
        return []

    interval = PRIORITY_INTERVAL[priority]
    count = math.ceil(horizon / interval)
    count = max(1, min(count, PRIORITY_MAX_REMINDERS[priority]))

    buffer = min(FINAL_REMINDER_BUFFER, horizon / 10)
    end = deadline - buffer
    if end <= now:
        return []

    step = (end - now) / count
    slots: list[datetime] = []
    used: set[datetime] = set()
    for index in range(1, count + 1):
        slot = now + step * index
        if index < count:
            shifted = _shift_out_of_quiet_hours(slot, timezone)
            if shifted < deadline:
                slot = shifted
            while slot in used:
                slot += QUIET_SHIFT_INCREMENT
        if now < slot < deadline:
            slots.append(slot)
            used.add(slot)

    return sorted(slots)


def _shift_out_of_quiet_hours(slot: datetime, timezone: ZoneInfo) -> datetime:
    local = slot.astimezone(timezone)
    if local.hour >= QUIET_START_HOUR:
        local = (local + timedelta(days=1)).replace(
            hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0
        )
    elif local.hour < QUIET_END_HOUR:
        local = local.replace(hour=QUIET_END_HOUR, minute=0, second=0, microsecond=0)
    return local.astimezone(UTC)
