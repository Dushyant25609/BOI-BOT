from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from pydantic import ValidationError

from personal_assistant.modules.assistant.tools import FUNCTION_TOOLS
from personal_assistant.modules.tasks import (
    CompleteTaskArguments,
    CreateTaskArguments,
    TaskView,
    UpdateTaskArguments,
    compute_checkin_times,
    format_daily_summary,
)

TZ = ZoneInfo("Asia/Kolkata")


def _task(**overrides) -> TaskView:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    values = {
        "id": uuid.uuid4(),
        "discord_user_id": "123",
        "title": "Submit report",
        "description": "Write and submit the quarterly report.",
        "priority": "high",
        "owner": "me",
        "deadline": now + timedelta(days=1),
        "status": "pending",
        "brief": None,
        "completed_at": None,
        "created_at": now,
        "updated_at": now,
    }
    values.update(overrides)
    return TaskView(**values)


def test_create_task_requires_timezone_offset() -> None:
    with pytest.raises(ValidationError):
        CreateTaskArguments(
            title="Submit report",
            description="Write and submit the quarterly report.",
            priority="high",
            owner="me",
            deadline="2026-12-18T17:00:00",
        )


def test_create_task_accepts_timezone_aware_deadline() -> None:
    value = CreateTaskArguments(
        title="Submit report",
        description="Write and submit the quarterly report.",
        priority="high",
        owner="me",
        deadline="2026-12-18T17:00:00+05:30",
    )
    assert value.deadline.utcoffset() is not None


def test_create_task_rejects_extra_fields_and_bad_priority() -> None:
    with pytest.raises(ValidationError):
        CreateTaskArguments(
            title="Submit report",
            description="Write and submit the quarterly report.",
            priority="critical",
            owner="me",
            deadline="2026-12-18T17:00:00+05:30",
        )
    with pytest.raises(ValidationError):
        CreateTaskArguments(
            title="Submit report",
            description="Write and submit the quarterly report.",
            priority="high",
            owner="me",
            deadline="2026-12-18T17:00:00+05:30",
            extra="nope",
        )


def test_update_task_requires_a_change_and_valid_deadline() -> None:
    task_id = uuid.uuid4()
    with pytest.raises(ValidationError):
        UpdateTaskArguments(task_id=task_id)
    with pytest.raises(ValidationError):
        UpdateTaskArguments(task_id=task_id, deadline="2026-12-18T17:00:00")
    value = UpdateTaskArguments(task_id=task_id, status="in_progress", note="Started")
    assert value.status == "in_progress"
    assert value.note == "Started"


def test_complete_task_requires_brief() -> None:
    with pytest.raises(ValidationError):
        CompleteTaskArguments(task_id=uuid.uuid4(), brief="   ")


@pytest.mark.parametrize(
    ("priority", "hours", "expected"),
    [
        ("urgent", 6, 3),
        ("high", 48, 8),
        ("medium", 72, 6),
        ("low", 120, 4),
        ("medium", 0.75, 1),
    ],
)
def test_checkin_count_scales_with_priority_and_deadline(
    priority: str, hours: float, expected: int
) -> None:
    now = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)
    deadline = now + timedelta(hours=hours)
    slots = compute_checkin_times(now=now, deadline=deadline, priority=priority, timezone=TZ)
    assert len(slots) == expected
    assert all(now < slot < deadline for slot in slots)


def test_checkin_times_shift_out_of_quiet_hours() -> None:
    now = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)  # 05:30 in Asia/Kolkata
    deadline = now + timedelta(hours=6)
    slots = compute_checkin_times(now=now, deadline=deadline, priority="urgent", timezone=TZ)
    assert len(slots) == 3
    assert any(slot.astimezone(TZ).hour == 8 for slot in slots)
    assert max(slots) == deadline - timedelta(minutes=30)


def test_checkin_times_empty_for_past_deadline() -> None:
    now = datetime(2026, 12, 17, 0, 0, tzinfo=UTC)
    assert (
        compute_checkin_times(
            now=now, deadline=now - timedelta(minutes=1), priority="urgent", timezone=TZ
        )
        == []
    )


def test_daily_summary_has_active_and_completed_sections() -> None:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    active = _task(title="Active task", status="in_progress", deadline=now + timedelta(days=1))
    completed = _task(
        title="Done task",
        status="completed",
        brief="Finished the draft.",
        completed_at=now,
    )
    summary = format_daily_summary(
        active=[active],
        completed_today=[completed],
        timezone=TZ,
        now=now,
    )
    assert summary is not None
    assert "Active tasks" in summary
    assert "Completed today" in summary
    assert "Active task" in summary
    assert "in progress" in summary
    assert "Done task" in summary
    assert "Finished the draft." in summary


def test_daily_summary_marks_overdue_tasks() -> None:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    overdue = _task(title="Late task", deadline=now - timedelta(hours=1))
    summary = format_daily_summary(active=[overdue], completed_today=[], timezone=TZ, now=now)
    assert summary is not None
    assert "overdue" in summary


def test_daily_summary_is_none_without_tasks() -> None:
    now = datetime(2026, 12, 17, 12, 0, tzinfo=UTC)
    assert format_daily_summary(active=[], completed_today=[], timezone=TZ, now=now) is None


def test_task_tools_are_registered() -> None:
    names = {tool["name"] for tool in FUNCTION_TOOLS}
    assert {"create_task", "list_tasks", "update_task", "complete_task"} <= names
