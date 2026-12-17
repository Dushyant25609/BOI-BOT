from __future__ import annotations

import json
import logging
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory
from personal_assistant.modules.reminders import (
    CancelReminderArguments,
    CreateReminderArguments,
    reminder_service,
)
from personal_assistant.modules.tasks import (
    CompleteTaskArguments,
    CreateTaskArguments,
    ListTasksArguments,
    TaskView,
    UpdateTaskArguments,
    task_service,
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
    {
        "type": "function",
        "name": "create_task",
        "description": (
            "Create a task. Ask the user for any missing description, priority, owner or deadline "
            "before calling this tool. Generate a short, clear title yourself from the "
            "description; never ask the user for a title. deadline must be an ISO 8601 datetime "
            "with an explicit UTC offset. Check-in reminders are scheduled automatically from the "
            "priority and "
            "deadline."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {
                    "type": "string",
                    "description": "Concise title generated from the task description.",
                },
                "description": {
                    "type": "string",
                    "description": "The full task description supplied by the user.",
                },
                "priority": {
                    "type": "string",
                    "enum": ["low", "medium", "high", "urgent"],
                    "description": "Task priority.",
                },
                "owner": {
                    "type": "string",
                    "description": "Free-text task owner, for example 'me' or a person's name.",
                },
                "deadline": {
                    "type": "string",
                    "description": (
                        "ISO 8601 datetime including a UTC offset, "
                        "for example 2026-12-18T17:00:00+05:30."
                    ),
                },
            },
            "required": ["title", "description", "priority", "owner", "deadline"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "list_tasks",
        "description": "List the user's active tasks and the tasks completed today.",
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
        "name": "update_task",
        "description": (
            "Update a task's status, priority, owner or deadline, or add a progress note. "
            "Use this for progress updates and rescheduling. Use complete_task when the task is "
            "finished. Pass null for fields that should stay unchanged."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "UUID of the task to update."},
                "status": {
                    "type": ["string", "null"],
                    "description": (
                        "New status: pending, in_progress, blocked, completed or cancelled; "
                        "null to leave unchanged."
                    ),
                },
                "priority": {
                    "type": ["string", "null"],
                    "description": (
                        "New priority: low, medium, high or urgent; null to leave unchanged."
                    ),
                },
                "owner": {
                    "type": ["string", "null"],
                    "description": "New free-text owner; null to leave unchanged.",
                },
                "deadline": {
                    "type": ["string", "null"],
                    "description": (
                        "New ISO 8601 deadline with a UTC offset; null to leave unchanged."
                    ),
                },
                "note": {
                    "type": ["string", "null"],
                    "description": "Optional progress note to record with this update.",
                },
            },
            "required": ["task_id", "status", "priority", "owner", "deadline", "note"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "complete_task",
        "description": (
            "Mark a task completed and record a short brief summarizing what was done. "
            "Use this when the user says the task is finished."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task_id": {"type": "string", "description": "UUID of the task to complete."},
                "brief": {
                    "type": "string",
                    "description": "Short summary of what was completed.",
                },
            },
            "required": ["task_id", "brief"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]


def _task_payload(task: TaskView) -> dict:
    return {
        "task_id": str(task.id),
        "title": task.title,
        "description": task.description,
        "priority": task.priority,
        "owner": task.owner,
        "deadline": task.deadline.isoformat(),
        "status": task.status,
        "brief": task.brief,
        "completed_at": task.completed_at.isoformat() if task.completed_at else None,
    }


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

            if name == "create_task":
                args = CreateTaskArguments.model_validate(payload)
                task, reminders_scheduled = await task_service.create(
                    session,
                    discord_user_id=discord_user_id,
                    title=args.title,
                    description=args.description,
                    priority=args.priority,
                    owner=args.owner,
                    deadline=args.deadline,
                    timezone=settings.assistant_timezone,
                )
                return {
                    "success": True,
                    "task": _task_payload(task),
                    "reminders_scheduled": reminders_scheduled,
                }

            if name == "list_tasks":
                ListTasksArguments.model_validate(payload)
                timezone = ZoneInfo(settings.assistant_timezone)
                active = await task_service.list_active(
                    session,
                    discord_user_id=discord_user_id,
                )
                completed_today = await task_service.list_completed_today(
                    session,
                    discord_user_id=discord_user_id,
                    timezone=timezone,
                )
                return {
                    "success": True,
                    "active_tasks": [_task_payload(item) for item in active],
                    "completed_today": [_task_payload(item) for item in completed_today],
                }

            if name == "update_task":
                args = UpdateTaskArguments.model_validate(payload)
                task = await task_service.update(
                    session,
                    discord_user_id=discord_user_id,
                    task_id=args.task_id,
                    status=args.status,
                    priority=args.priority,
                    owner=args.owner,
                    deadline=args.deadline,
                    note=args.note,
                    timezone=settings.assistant_timezone,
                )
                return {"success": True, "task": _task_payload(task)}

            if name == "complete_task":
                args = CompleteTaskArguments.model_validate(payload)
                task = await task_service.complete(
                    session,
                    discord_user_id=discord_user_id,
                    task_id=args.task_id,
                    brief=args.brief,
                    timezone=settings.assistant_timezone,
                )
                return {
                    "success": True,
                    "task": _task_payload(task),
                    "message": "Task completed.",
                }

        return {"success": False, "error": f"Unknown tool: {name}"}

    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    except Exception:
        logger.exception("Tool execution failed: %s", name)
        return {"success": False, "error": "The operation failed unexpectedly."}
