from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from zoneinfo import ZoneInfo

from pydantic import ValidationError

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory
from personal_assistant.modules.gmail import (
    ConfirmationHandler,
    CreateEmailDraftArguments,
    GmailApprovalDenied,
    GmailApprovalRequired,
    GmailAuthError,
    GmailAuthRequired,
    GmailMCPError,
    GmailNotConfigured,
    GmailOAuthError,
    ListEmailDraftsArguments,
    ListEmailFiltersArguments,
    ListEmailLabelsArguments,
    ReadEmailArguments,
    ReplyEmailArguments,
    SearchEmailsArguments,
    SendEmailArguments,
    gmail_service,
)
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

GmailAuthPromptHandler = Callable[[], Awaitable[None]]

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


GMAIL_FUNCTION_TOOLS = [
    {
        "type": "function",
        "name": "search_emails",
        "description": (
            "Search and filter Gmail threads using Gmail query syntax. Convert natural-language "
            "requests into Gmail queries, for example 'is:unread', 'from:alice@example.com', "
            "'subject:invoice newer_than:7d', 'label:work has:attachment', or 'in:inbox'. "
            "Returns thread IDs with recent message metadata and snippets. Use read_email to "
            "read the full thread. Leave query empty to list recent threads."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Gmail search query; empty string lists recent threads.",
                },
                "max_results": {
                    "type": "integer",
                    "description": "Number of threads to return, from 1 to 25.",
                },
            },
            "required": ["query", "max_results"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "read_email",
        "description": (
            "Read a Gmail thread and its messages by thread ID, including sender, recipients, "
            "date, labels, attachments and plain-text bodies. Use the thread ID from "
            "search_emails."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "thread_id": {"type": "string", "description": "Gmail thread ID to read."}
            },
            "required": ["thread_id"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "list_email_labels",
        "description": "List the user's Gmail labels with label IDs, names and unread counts.",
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
        "name": "list_email_drafts",
        "description": "List the user's Gmail drafts with recipients, subject and plain-text body.",
        "parameters": {
            "type": "object",
            "properties": {
                "max_results": {
                    "type": "integer",
                    "description": "Number of drafts to return, from 1 to 25.",
                }
            },
            "required": ["max_results"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "list_email_filters",
        "description": "List the user's existing Gmail filter rules and actions.",
        "parameters": {
            "type": "object",
            "properties": {
                "max_results": {
                    "type": "integer",
                    "description": "Number of filters to return, from 1 to 50.",
                }
            },
            "required": ["max_results"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "create_email_draft",
        "description": (
            "Create a draft email in Gmail. Body must be plain text, not Markdown. Use this when "
            "the user asks to draft or prepare an email without sending it."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Primary recipient email addresses.",
                },
                "cc": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "CC email addresses; use an empty list if none.",
                },
                "bcc": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "BCC email addresses; use an empty list if none.",
                },
                "subject": {"type": "string", "description": "Email subject."},
                "body": {
                    "type": "string",
                    "description": "Plain-text email body; do not use Markdown.",
                },
            },
            "required": ["to", "cc", "bcc", "subject", "body"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "send_email",
        "description": (
            "Send a new email immediately from Gmail. Only call when the user explicitly asked "
            "to send to these recipients with this content. Body must be plain text, not "
            "Markdown. Gmail will pause for a separate Discord approval before sending."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "to": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Primary recipient email addresses.",
                },
                "cc": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "CC email addresses; use an empty list if none.",
                },
                "bcc": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "BCC email addresses; use an empty list if none.",
                },
                "subject": {"type": "string", "description": "Email subject."},
                "body": {
                    "type": "string",
                    "description": "Plain-text email body; do not use Markdown.",
                },
            },
            "required": ["to", "cc", "bcc", "subject", "body"],
            "additionalProperties": False,
        },
        "strict": True,
    },
    {
        "type": "function",
        "name": "reply_email",
        "description": (
            "Reply to an existing email message by message ID. Get the latest message ID from "
            "read_email. Body must be plain text, not Markdown. Gmail will pause for a separate "
            "Discord approval before sending."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "message_id": {
                    "type": "string",
                    "description": "Gmail message ID to reply to.",
                },
                "body": {
                    "type": "string",
                    "description": "Plain-text reply body; do not use Markdown.",
                },
                "reply_all": {
                    "type": "boolean",
                    "description": "Whether to reply to all recipients.",
                },
            },
            "required": ["message_id", "body", "reply_all"],
            "additionalProperties": False,
        },
        "strict": True,
    },
]

GMAIL_TOOL_NAMES = {tool["name"] for tool in GMAIL_FUNCTION_TOOLS}


def build_function_tools(include_gmail: bool | None = None) -> list[dict]:
    if include_gmail is None:
        include_gmail = settings.gmail_enabled
    tools = list(FUNCTION_TOOLS)
    if include_gmail:
        tools.extend(GMAIL_FUNCTION_TOOLS)
    return tools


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
    confirm: ConfirmationHandler | None = None,
    on_gmail_auth_required: GmailAuthPromptHandler | None = None,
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

            if name in GMAIL_TOOL_NAMES:
                if not settings.gmail_enabled:
                    return {
                        "success": False,
                        "error": (
                            "Gmail tools are disabled. Set GMAIL_ENABLED=true and restart the bot."
                        ),
                    }

                if name == "search_emails":
                    args = SearchEmailsArguments.model_validate(payload)
                    return await gmail_service.search_emails(
                        session,
                        query=args.query,
                        max_results=args.max_results,
                        confirm=confirm,
                    )

                if name == "read_email":
                    args = ReadEmailArguments.model_validate(payload)
                    return await gmail_service.read_email(
                        session,
                        thread_id=args.thread_id,
                        confirm=confirm,
                    )

                if name == "list_email_labels":
                    ListEmailLabelsArguments.model_validate(payload)
                    return await gmail_service.list_labels(session, confirm=confirm)

                if name == "list_email_drafts":
                    args = ListEmailDraftsArguments.model_validate(payload)
                    return await gmail_service.list_drafts(
                        session,
                        max_results=args.max_results,
                        confirm=confirm,
                    )

                if name == "list_email_filters":
                    args = ListEmailFiltersArguments.model_validate(payload)
                    return await gmail_service.list_filters(
                        session,
                        max_results=args.max_results,
                        confirm=confirm,
                    )

                if name == "create_email_draft":
                    args = CreateEmailDraftArguments.model_validate(payload)
                    return await gmail_service.create_draft(
                        session,
                        to=args.to,
                        cc=args.cc,
                        bcc=args.bcc,
                        subject=args.subject,
                        body=args.body,
                        confirm=confirm,
                    )

                if name == "send_email":
                    args = SendEmailArguments.model_validate(payload)
                    if confirm is None:
                        return {
                            "success": False,
                            "error": (
                                "Sending email requires Discord approval, but no approval "
                                "handler is available."
                            ),
                        }
                    return await gmail_service.send_email(
                        session,
                        to=args.to,
                        cc=args.cc,
                        bcc=args.bcc,
                        subject=args.subject,
                        body=args.body,
                        confirm=confirm,
                    )

                if name == "reply_email":
                    args = ReplyEmailArguments.model_validate(payload)
                    if confirm is None:
                        return {
                            "success": False,
                            "error": (
                                "Replying to email requires Discord approval, but no approval "
                                "handler is available."
                            ),
                        }
                    return await gmail_service.reply_email(
                        session,
                        message_id=args.message_id,
                        body=args.body,
                        reply_all=args.reply_all,
                        confirm=confirm,
                    )

        return {"success": False, "error": f"Unknown tool: {name}"}

    except GmailApprovalDenied as exc:
        return {"success": False, "error": str(exc), "approval_denied": True}
    except (GmailAuthRequired, GmailAuthError) as exc:
        if on_gmail_auth_required is not None:
            try:
                await on_gmail_auth_required()
            except Exception:
                logger.exception("Could not send Gmail OAuth prompt")
                return {"success": False, "error": str(exc), "gmail_auth_required": True}
            return {
                "success": False,
                "error": (
                    "Gmail authorization is required. An OAuth login link was sent; click it, "
                    "complete the Google login, and retry the request."
                ),
                "gmail_auth_required": True,
            }
        return {"success": False, "error": str(exc), "gmail_auth_required": True}
    except (
        GmailApprovalRequired,
        GmailNotConfigured,
        GmailOAuthError,
        GmailMCPError,
    ) as exc:
        return {"success": False, "error": str(exc)}
    except (json.JSONDecodeError, ValidationError, ValueError) as exc:
        return {"success": False, "error": str(exc)}
    except Exception:
        logger.exception("Tool execution failed: %s", name)
        return {"success": False, "error": "The operation failed unexpectedly."}
