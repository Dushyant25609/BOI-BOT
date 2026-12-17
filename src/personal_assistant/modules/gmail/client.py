from __future__ import annotations

import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from itertools import count
from typing import Any

import httpx

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2026-07-28"
CLIENT_NAME = "BOI BOT"
CLIENT_VERSION = "0.1.0"
MAX_ELICITATION_ROUNDS = 3


class GmailMCPError(RuntimeError):
    pass


class GmailAuthError(GmailMCPError):
    pass


class GmailApprovalRequired(GmailMCPError):
    pass


class GmailApprovalDenied(GmailMCPError):
    pass


@dataclass(frozen=True)
class ApprovalChoice:
    value: str
    label: str


@dataclass(frozen=True)
class ApprovalRequest:
    message: str
    question: str
    choices: tuple[ApprovalChoice, ...]
    request_state: str
    tool_name: str
    request_key: str = "approval_choice"


ConfirmationHandler = Callable[[ApprovalRequest], Awaitable[str | None]]


def _extract_content_text(result: dict) -> str:
    content = result.get("content")
    if not isinstance(content, list):
        return ""
    texts: list[str] = []
    for item in content:
        if isinstance(item, dict) and item.get("type") == "text":
            text = item.get("text")
            if isinstance(text, str):
                texts.append(text)
    return "\n".join(texts).strip()


def _is_user_denied(result: dict, text: str = "") -> bool:
    meta = result.get("_meta")
    if isinstance(meta, dict):
        error = meta.get("google.com/error")
        if isinstance(error, dict):
            details = error.get("details")
            if isinstance(details, list) and any(
                isinstance(item, dict) and item.get("reason") == "UserDeniedAction"
                for item in details
            ):
                return True
    lowered = text.lower()
    return any(
        phrase in lowered
        for phrase in ("user declined", "action canceled", "action cancelled", "denied once")
    )


def _parse_approval_request(result: dict, tool_name: str) -> ApprovalRequest:
    requests = result.get("inputRequests")
    if not isinstance(requests, dict) or not requests:
        raise GmailMCPError("Gmail requested approval but provided no input request.")
    request_key = "approval_choice" if "approval_choice" in requests else next(iter(requests))
    request = requests.get(request_key)
    if not isinstance(request, dict):
        raise GmailMCPError("Gmail returned a malformed approval request.")
    params = request.get("params")
    if not isinstance(params, dict):
        raise GmailMCPError("Gmail approval request is missing params.")
    schema = params.get("requestedSchema")
    properties: dict[str, Any] = {}
    if isinstance(schema, dict) and isinstance(schema.get("properties"), dict):
        properties = schema["properties"]
    field = properties.get(request_key)
    if not isinstance(field, dict):
        field = {}
    raw_values = field.get("enum")
    raw_labels = field.get("enumNames")
    values = [str(item) for item in raw_values] if isinstance(raw_values, list) else []
    labels = [str(item) for item in raw_labels] if isinstance(raw_labels, list) else []
    if not values:
        values = ["ALLOW_ONCE", "DENY_ONCE"]
        labels = ["Allow once", "Don't allow"]
    choices = tuple(
        ApprovalChoice(value=value, label=labels[index] if index < len(labels) else value)
        for index, value in enumerate(values)
    )
    message = str(params.get("message") or "").strip()
    question = str(field.get("title") or "Confirm this Gmail action?").strip()
    request_state = result.get("requestState")
    if not isinstance(request_state, str) or not request_state:
        raise GmailMCPError("Gmail approval request is missing requestState.")
    return ApprovalRequest(
        message=message,
        question=question,
        choices=choices,
        request_state=request_state,
        tool_name=tool_name,
        request_key=request_key,
    )


def _extract_tool_result(result: dict) -> dict:
    structured = result.get("structuredContent")
    if isinstance(structured, dict):
        return structured
    text = _extract_content_text(result)
    if text:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            return {"text": text}
        if isinstance(parsed, dict):
            return parsed
        return {"result": parsed}
    ignored = {"content", "structuredContent", "isError", "resultType", "_meta"}
    remaining = {key: value for key, value in result.items() if key not in ignored}
    return remaining


def _parse_sse_json(text: str, request_id: int) -> dict:
    events: list[dict] = []
    data_lines: list[str] = []
    for line in text.splitlines():
        if line.startswith("data:"):
            data_lines.append(line[5:].lstrip())
            continue
        if line.strip() == "" and data_lines:
            raw = "\n".join(data_lines)
            data_lines = []
            if raw == "[DONE]":
                continue
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                continue
            if isinstance(payload, dict):
                events.append(payload)
    if data_lines:
        raw = "\n".join(data_lines)
        if raw != "[DONE]":
            try:
                payload = json.loads(raw)
            except json.JSONDecodeError:
                payload = None
            if isinstance(payload, dict):
                events.append(payload)
    if not events:
        raise GmailMCPError("Gmail MCP returned an empty SSE response.")
    for event in reversed(events):
        if event.get("id") == request_id:
            return event
    return events[-1]


class GmailMCPClient:
    def __init__(
        self,
        url: str,
        *,
        timeout: float = 30.0,
        http_client: httpx.AsyncClient | None = None,
        accept_language: str = "en-US",
    ) -> None:
        self.url = url
        self.timeout = timeout
        self._http_client = http_client
        self._accept_language = accept_language
        self._ids = count(1)

    def _meta(self) -> dict:
        return {
            "io.modelcontextprotocol/protocolVersion": PROTOCOL_VERSION,
            "io.modelcontextprotocol/clientInfo": {
                "name": CLIENT_NAME,
                "version": CLIENT_VERSION,
            },
            "io.modelcontextprotocol/clientCapabilities": {
                "elicitation": {"form": {}},
            },
        }

    def _headers(self, payload: dict, access_token: str) -> dict[str, str]:
        params = payload.get("params")
        protocol_version = PROTOCOL_VERSION
        if isinstance(params, dict):
            meta = params.get("_meta")
            if isinstance(meta, dict):
                meta_version = meta.get("io.modelcontextprotocol/protocolVersion")
                if isinstance(meta_version, str) and meta_version:
                    protocol_version = meta_version
        headers = {
            "Authorization": f"Bearer {access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
            "MCP-Protocol-Version": protocol_version,
            "Accept-Language": self._accept_language,
        }
        method = payload.get("method")
        if isinstance(method, str) and method:
            headers["Mcp-Method"] = method
        if isinstance(params, dict):
            name = params.get("name")
            if isinstance(name, str) and name:
                headers["Mcp-Name"] = name
        return headers

    async def _post(self, payload: dict, access_token: str) -> dict:
        if self._http_client is not None:
            return await self._post_with(self._http_client, payload, access_token)
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            return await self._post_with(client, payload, access_token)

    async def _post_with(
        self,
        client: httpx.AsyncClient,
        payload: dict,
        access_token: str,
    ) -> dict:
        try:
            response = await client.post(
                self.url,
                json=payload,
                headers=self._headers(payload, access_token),
                timeout=self.timeout,
            )
        except httpx.HTTPError as exc:
            raise GmailMCPError(f"Could not reach the Gmail MCP server: {exc}") from exc

        if response.status_code in {401, 403}:
            raise GmailAuthError(
                "Gmail rejected the authorization. Use `/connect_gmail` to reconnect Gmail."
            )
        if response.status_code >= 400:
            detail = response.text[:500]
            raise GmailMCPError(f"Gmail MCP HTTP {response.status_code}: {detail}")

        content_type = response.headers.get("content-type", "").lower()
        request_id = int(payload["id"])
        if "text/event-stream" in content_type:
            message = _parse_sse_json(response.text, request_id)
        else:
            try:
                message = response.json()
            except ValueError as exc:
                raise GmailMCPError("Gmail MCP returned invalid JSON.") from exc
        if not isinstance(message, dict):
            raise GmailMCPError("Gmail MCP returned an unexpected response.")
        return message

    async def call_tool(
        self,
        name: str,
        arguments: dict[str, Any],
        *,
        access_token: str,
        confirm: ConfirmationHandler | None = None,
    ) -> dict:
        params: dict[str, Any] = {
            "name": name,
            "arguments": arguments,
            "_meta": self._meta(),
        }
        for round_index in range(MAX_ELICITATION_ROUNDS + 1):
            request_id = next(self._ids)
            payload = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "tools/call",
                "params": params,
            }
            response = await self._post(payload, access_token)
            error = response.get("error")
            if isinstance(error, dict):
                code = error.get("code")
                message = error.get("message") or "Gmail MCP request failed."
                if code == -32021:
                    raise GmailMCPError(
                        "The Gmail MCP server rejected the client capabilities. "
                        "Make sure the bot supports MCP form elicitation."
                    )
                raise GmailMCPError(str(message))
            result = response.get("result")
            if not isinstance(result, dict):
                raise GmailMCPError("Gmail MCP response did not include a result.")

            if result.get("resultType") == "input_required" or (
                result.get("inputRequests") and not result.get("resultType")
            ):
                if round_index >= MAX_ELICITATION_ROUNDS:
                    raise GmailMCPError("Gmail requested too many approval rounds.")
                approval = _parse_approval_request(result, name)
                if confirm is None:
                    raise GmailApprovalRequired(
                        "Gmail needs user approval for this action, but no approval handler is "
                        "available."
                    )
                decision = await confirm(approval)
                if decision is None:
                    input_response = {"action": "cancel"}
                else:
                    input_response = {
                        "action": "accept",
                        "content": {approval.request_key: decision},
                    }
                params = {
                    "name": name,
                    "arguments": arguments,
                    "requestState": approval.request_state,
                    "inputResponses": {approval.request_key: input_response},
                    "_meta": self._meta(),
                }
                continue

            if result.get("isError"):
                text = _extract_content_text(result) or "Gmail MCP tool call failed."
                if _is_user_denied(result, text):
                    raise GmailApprovalDenied(text)
                raise GmailMCPError(text)
            return _extract_tool_result(result)

        raise GmailMCPError("Gmail MCP request did not complete.")
