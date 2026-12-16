from __future__ import annotations

import json
import logging

from pydantic import ValidationError

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory
from personal_assistant.modules.reminders import (
    CancelReminderArguments,
    CreateReminderArguments,
    reminder_service,
)

logger = logging.getLogger(__name__)

FUNCTION_TOOLS = [
    {
        "type": "function",
        "name": "create_reminder",
        "description": (
            "Create a personal reminder. Interpret the requested time in the user's configured "
            "timezone. scheduled_at must be an ISO 8601 datetime with an explicit UTC offset. "
            "If the date or time is unclear, ask a clarification question instead of guessing."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short description of the reminder."},
                "scheduled_at": {
                    "type": "string",
                    "description": (
                        "ISO 8601 datetime including a UTC offset, "
                        "for example 2026-12-16T10:00:00+05:30."
                    ),
                },
            },
            "required": ["title", "scheduled_at"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "list_reminders",
        "description": "List the user's upcoming pending reminders.",
        "parameters": {
            "type": "object",
            "properties": {},
            "required": [],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "cancel_reminder",
        "description": "Cancel one of the user's pending reminders using its reminder ID.",
        "parameters": {
            "type": "object",
            "properties": {
                "reminder_id": {"type": "string", "description": "UUID of the reminder to cancel."}
            },
            "required": ["reminder_id"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


async def execute_tool(
    *,
    name: str,
    arguments: str,
    discord_user_id: str,
) -> dict:
    try:
        payload = json.loads(arguments)
        async with SessionFactory() as session:
            if name == "create_reminder":
                args = CreateReminderArguments.model_validate(payload)
                reminder = await reminder_service.create(
                    session,
                    discord_user_id=discord_user_id,
                    title=args.title,
                    scheduled_at=args.scheduled_at,
                    timezone=settings.assistant_timezone,
                )
                return {
                    "success": True,
                    "reminder_id": str(reminder.id),
                    "title": reminder.title,
                    "scheduled_at": reminder.scheduled_at.isoformat(),
                    "timezone": reminder.timezone,
                    "status": reminder.status,
                }

            if name == "list_reminders":
                reminders = await reminder_service.list_pending(
                    session,
                    discord_user_id=discord_user_id,
                )
                return {
                    "success": True,
                    "reminders": [
                        {
                            "id": str(item.id),
                            "title": item.title,
                            "scheduled_at": item.scheduled_at.isoformat(),
                            "timezone": item.timezone,
                        }
                        for item in reminders
                    ],
                }

            if name == "cancel_reminder":
                args = CancelReminderArguments.model_validate(payload)
                cancelled = await reminder_service.cancel(
                    session,
                    discord_user_id=discord_user_id,
                    reminder_id=args.reminder_id,
                )
                return {
                    "success": cancelled,
                    "message": "Reminder cancelled."
                    if cancelled
                    else "No matching pending reminder was found.",
                }

        return {"success": False, "error": f"Unknown tool: {name}"}

    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    except Exception:
        logger.exception("Tool execution failed: %s", name)
        return {"success": False, "error": "The operation failed unexpectedly."}
