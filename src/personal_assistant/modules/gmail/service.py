from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from personal_assistant.config import settings

from .client import ConfirmationHandler, GmailMCPClient
from .oauth import get_valid_access_token

MAX_BODY_CHARS = 6000
MAX_SNIPPET_CHARS = 500


def _truncate(value: Any, limit: int = MAX_BODY_CHARS) -> str:
    text = str(value or "")
    if len(text) <= limit:
        return text
    return text[:limit] + "\n… [truncated]"


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _format_message_metadata(message: dict) -> dict:
    attachments = []
    raw_attachments = message.get("attachments")
    if isinstance(raw_attachments, list):
        for item in raw_attachments:
            if isinstance(item, dict):
                attachments.append(
                    {
                        "attachment_id": item.get("id"),
                        "filename": item.get("filename"),
                        "mime_type": item.get("mimeType"),
                        "part_id": item.get("partId"),
                    }
                )
    return {
        "message_id": message.get("id"),
        "thread_id": message.get("threadId"),
        "subject": message.get("subject") or "",
        "sender": message.get("sender") or "",
        "to": _string_list(message.get("toRecipients")),
        "cc": _string_list(message.get("ccRecipients")),
        "bcc": _string_list(message.get("bccRecipients")),
        "date": message.get("date"),
        "snippet": _truncate(message.get("snippet"), MAX_SNIPPET_CHARS),
        "label_ids": _string_list(message.get("labelIds")),
        "view_url": message.get("viewUrl"),
        "attachments": attachments,
    }


def format_search_result(result: dict) -> dict:
    raw_threads = result.get("threads")
    threads: list[dict] = []
    if isinstance(raw_threads, list):
        for thread in raw_threads:
            if not isinstance(thread, dict):
                continue
            messages = []
            raw_messages = thread.get("messages")
            if isinstance(raw_messages, list):
                messages = [
                    _format_message_metadata(item)
                    for item in raw_messages[:5]
                    if isinstance(item, dict)
                ]
            threads.append(
                {
                    "thread_id": thread.get("id"),
                    "message_count": thread.get("messageCount"),
                    "view_url": thread.get("viewUrl"),
                    "messages": messages,
                }
            )
    payload: dict[str, Any] = {"threads": threads}
    if result.get("nextPageToken"):
        payload["next_page_token"] = result["nextPageToken"]
    if result.get("resultCountEstimate") is not None:
        payload["result_count_estimate"] = result["resultCountEstimate"]
    omitted = result.get("omittedContent")
    if isinstance(omitted, dict):
        payload["omitted_content"] = omitted
    return payload


def format_thread_result(result: dict) -> dict:
    messages = []
    raw_messages = result.get("messages")
    if isinstance(raw_messages, list):
        for item in raw_messages:
            if not isinstance(item, dict):
                continue
            message = _format_message_metadata(item)
            message["body"] = _truncate(item.get("plaintextBody"))
            messages.append(message)
    return {
        "thread_id": result.get("id"),
        "message_count": result.get("messageCount", len(messages)),
        "view_url": result.get("viewUrl"),
        "messages": messages,
    }


def format_labels_result(result: dict) -> dict:
    labels = []
    raw_labels = result.get("labels")
    if isinstance(raw_labels, list):
        for label in raw_labels:
            if not isinstance(label, dict):
                continue
            labels.append(
                {
                    "label_id": label.get("labelId"),
                    "name": label.get("name"),
                    "type": label.get("labelType"),
                    "threads_unread": label.get("threadsUnread"),
                    "messages_unread": label.get("messagesUnread"),
                }
            )
    labels.sort(key=lambda item: (str(item.get("name") or "").lower(), str(item.get("label_id"))))
    return {"labels": labels}


def format_drafts_result(result: dict) -> dict:
    drafts = []
    raw_drafts = result.get("drafts")
    if isinstance(raw_drafts, list):
        for draft in raw_drafts:
            if not isinstance(draft, dict):
                continue
            drafts.append(
                {
                    "draft_id": draft.get("id"),
                    "thread_id": draft.get("threadId"),
                    "message_id": draft.get("messageId"),
                    "subject": draft.get("subject") or "",
                    "to": _string_list(draft.get("toRecipients")),
                    "cc": _string_list(draft.get("ccRecipients")),
                    "bcc": _string_list(draft.get("bccRecipients")),
                    "date": draft.get("date"),
                    "snippet": _truncate(draft.get("snippet"), MAX_SNIPPET_CHARS),
                    "body": _truncate(draft.get("plaintextBody"), 2000),
                    "view_url": draft.get("viewUrl"),
                }
            )
    payload: dict[str, Any] = {"drafts": drafts}
    if result.get("nextPageToken"):
        payload["next_page_token"] = result["nextPageToken"]
    return payload


def format_filters_result(result: dict) -> dict:
    filters = []
    raw_filters = result.get("filters")
    if isinstance(raw_filters, list):
        for item in raw_filters:
            if not isinstance(item, dict):
                continue
            filters.append(
                {
                    "filter_id": item.get("id"),
                    "criteria": item.get("criteria") or {},
                    "action": item.get("action") or {},
                }
            )
    payload: dict[str, Any] = {"filters": filters}
    if result.get("nextPageToken"):
        payload["next_page_token"] = result["nextPageToken"]
    return payload


def format_draft_result(result: dict) -> dict:
    return {
        "draft_id": result.get("id"),
        "thread_id": result.get("threadId"),
        "message_id": result.get("messageId"),
        "subject": result.get("subject") or "",
        "to": _string_list(result.get("toRecipients")),
        "view_url": result.get("viewUrl"),
    }


def format_message_result(result: dict) -> dict:
    return {
        "message_id": result.get("id"),
        "thread_id": result.get("threadId"),
        "subject": result.get("subject") or "",
        "to": _string_list(result.get("toRecipients")),
        "view_url": result.get("viewUrl"),
    }


class GmailService:
    def __init__(
        self,
        client_factory: Callable[[], GmailMCPClient] | None = None,
    ) -> None:
        self._client_factory = client_factory or (lambda: GmailMCPClient(settings.gmail_mcp_url))

    async def _call(
        self,
        session: AsyncSession,
        tool_name: str,
        arguments: dict,
        *,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        access_token = await get_valid_access_token(session)
        client = self._client_factory()
        return await client.call_tool(
            tool_name,
            arguments,
            access_token=access_token,
            confirm=confirm,
        )

    async def search_emails(
        self,
        session: AsyncSession,
        *,
        query: str,
        max_results: int,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        arguments: dict[str, Any] = {
            "pageSize": max_results,
            "view": "THREAD_VIEW_SUMMARY",
        }
        if query:
            arguments["query"] = query
        result = await self._call(session, "search_threads", arguments, confirm=confirm)
        return {"success": True, **format_search_result(result)}

    async def read_email(
        self,
        session: AsyncSession,
        *,
        thread_id: str,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        result = await self._call(
            session,
            "get_thread",
            {"threadId": thread_id, "messageFormat": "PLAIN_TEXT"},
            confirm=confirm,
        )
        return {"success": True, **format_thread_result(result)}

    async def list_labels(
        self,
        session: AsyncSession,
        *,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        result = await self._call(session, "list_labels", {}, confirm=confirm)
        return {"success": True, **format_labels_result(result)}

    async def list_drafts(
        self,
        session: AsyncSession,
        *,
        max_results: int,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        result = await self._call(
            session,
            "list_drafts",
            {"pageSize": max_results, "view": "DRAFT_VIEW_FULL"},
            confirm=confirm,
        )
        return {"success": True, **format_drafts_result(result)}

    async def create_draft(
        self,
        session: AsyncSession,
        *,
        to: list[str],
        cc: list[str],
        bcc: list[str],
        subject: str,
        body: str,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        arguments: dict[str, Any] = {
            "to": to,
            "subject": subject,
            "body": body,
        }
        if cc:
            arguments["cc"] = cc
        if bcc:
            arguments["bcc"] = bcc
        result = await self._call(session, "create_draft", arguments, confirm=confirm)
        return {"success": True, **format_draft_result(result)}

    async def send_email(
        self,
        session: AsyncSession,
        *,
        to: list[str],
        cc: list[str],
        bcc: list[str],
        subject: str,
        body: str,
        confirm: ConfirmationHandler,
    ) -> dict:
        arguments: dict[str, Any] = {
            "to": to,
            "subject": subject,
            "body": body,
        }
        if cc:
            arguments["cc"] = cc
        if bcc:
            arguments["bcc"] = bcc
        result = await self._call(session, "send_message", arguments, confirm=confirm)
        return {"success": True, **format_message_result(result)}

    async def reply_email(
        self,
        session: AsyncSession,
        *,
        message_id: str,
        body: str,
        reply_all: bool,
        confirm: ConfirmationHandler,
    ) -> dict:
        result = await self._call(
            session,
            "reply",
            {
                "messageId": message_id,
                "body": body,
                "replyAll": reply_all,
            },
            confirm=confirm,
        )
        return {"success": True, **format_message_result(result)}

    async def list_filters(
        self,
        session: AsyncSession,
        *,
        max_results: int,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        result = await self._call(
            session,
            "list_filters",
            {"pageSize": max_results},
            confirm=confirm,
        )
        return {"success": True, **format_filters_result(result)}


gmail_service = GmailService()
