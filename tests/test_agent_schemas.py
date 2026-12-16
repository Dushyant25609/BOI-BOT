import pytest
from pydantic import ValidationError

from personal_assistant.modules.assistant.tools import FUNCTION_TOOLS
from personal_assistant.modules.reminders import CreateReminderArguments


def test_reminder_requires_timezone_offset() -> None:
    with pytest.raises(ValidationError):
        CreateReminderArguments(
            title="Submit timesheet",
            scheduled_at="2026-12-16T10:00:00",
        )


def test_reminder_accepts_timezone_aware_datetime() -> None:
    value = CreateReminderArguments(
        title="Submit timesheet",
        scheduled_at="2026-12-16T10:00:00+05:30",
    )
    assert value.scheduled_at.utcoffset() is not None


def test_tool_schemas_are_strict() -> None:
    assert all(tool["strict"] is True for tool in FUNCTION_TOOLS)
    assert all(tool["parameters"]["additionalProperties"] is False for tool in FUNCTION_TOOLS)
