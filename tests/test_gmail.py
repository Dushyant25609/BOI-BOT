from __future__ import annotations

import json
import socket
from urllib.parse import parse_qs, urlparse

import httpx
import pytest
from pydantic import SecretStr, ValidationError

import personal_assistant.modules.gmail.oauth as oauth_module
import personal_assistant.modules.gmail.service as gmail_service_module
from personal_assistant.config import settings
from personal_assistant.modules.assistant.tools import (
    FUNCTION_TOOLS,
    GMAIL_FUNCTION_TOOLS,
    build_function_tools,
    execute_tool,
)
from personal_assistant.modules.gmail import (
    CreateEmailDraftArguments,
    GmailApprovalDenied,
    GmailAuthError,
    GmailAuthRequired,
    GmailMCPClient,
    GmailOAuthLogin,
    SearchEmailsArguments,
    SendEmailArguments,
    build_authorization_url,
)
from personal_assistant.modules.gmail.oauth import exchange_code, refresh_access_token
from personal_assistant.modules.gmail.service import (
    MAX_BODY_CHARS,
    GmailService,
    format_draft_result,
    format_drafts_result,
    format_filters_result,
    format_labels_result,
    format_message_result,
    format_search_result,
    format_thread_result,
)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
]


def test_authorization_url_requests_offline_access_with_state() -> None:
    url = build_authorization_url(
        "state-123",
        client_id="client-id",
        redirect_uri="http://localhost:8765/oauth/callback",
        scopes=SCOPES,
    )
    query = parse_qs(urlparse(url).query)
    assert url.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    assert query["client_id"] == ["client-id"]
    assert query["redirect_uri"] == ["http://localhost:8765/oauth/callback"]
    assert query["response_type"] == ["code"]
    assert query["access_type"] == ["offline"]
    assert query["prompt"] == ["consent"]
    assert query["state"] == ["state-123"]
    assert query["scope"] == [" ".join(SCOPES)]


def test_gmail_schemas_forbid_extra_fields() -> None:
    with pytest.raises(ValidationError):
        SearchEmailsArguments.model_validate({"query": "", "max_results": 5, "extra": "no"})


def test_email_draft_schema_requires_recipient_and_valid_addresses() -> None:
    with pytest.raises(ValidationError):
        CreateEmailDraftArguments(to=[], cc=[], bcc=[], subject="Hi", body="Hello")
    with pytest.raises(ValidationError):
        CreateEmailDraftArguments(to=["not-an-email"], cc=[], bcc=[], subject="Hi", body="Hello")
    with pytest.raises(ValidationError):
        CreateEmailDraftArguments(to=["a@example.com"], cc=[], bcc=[], subject="Hi", body="   ")
    with pytest.raises(ValidationError):
        SendEmailArguments(
            to=["a@example.com"], cc=[], bcc=[], subject="Hi", body="Hello", extra=True
        )


def test_gmail_tool_schemas_are_strict() -> None:
    all_tools = [*FUNCTION_TOOLS, *GMAIL_FUNCTION_TOOLS]
    assert all(tool["strict"] is True for tool in all_tools)
    assert all(tool["parameters"]["additionalProperties"] is False for tool in all_tools)
    for tool in GMAIL_FUNCTION_TOOLS:
        properties = tool["parameters"]["properties"]
        assert set(tool["parameters"]["required"]) == set(properties)


def test_build_function_tools_only_includes_gmail_when_enabled() -> None:
    base_names = {tool["name"] for tool in FUNCTION_TOOLS}
    gmail_names = {tool["name"] for tool in GMAIL_FUNCTION_TOOLS}
    assert {tool["name"] for tool in build_function_tools(include_gmail=False)} == base_names
    assert {tool["name"] for tool in build_function_tools(include_gmail=True)} == (
        base_names | gmail_names
    )


async def test_oauth_token_exchange_uses_refresh_grant(monkeypatch) -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"access_token": "new-access", "expires_in": 3600, "scope": " ".join(SCOPES)},
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        payload = await refresh_access_token(
            "refresh-token",
            client_id="client-id",
            client_secret="client-secret",
            http_client=http,
        )
        assert payload["access_token"] == "new-access"
        exchange_payload = await exchange_code(
            "auth-code",
            client_id="client-id",
            client_secret="client-secret",
            redirect_uri="http://localhost:8765/oauth/callback",
            http_client=http,
        )
        assert exchange_payload["access_token"] == "new-access"

    assert len(captured) == 2
    assert str(captured[0].url) == "https://oauth2.googleapis.com/token"
    refresh_body = parse_qs(captured[0].content.decode())
    assert refresh_body["grant_type"] == ["refresh_token"]
    assert refresh_body["refresh_token"] == ["refresh-token"]
    exchange_body = parse_qs(captured[1].content.decode())
    assert exchange_body["grant_type"] == ["authorization_code"]
    assert exchange_body["code"] == ["auth-code"]
    assert exchange_body["redirect_uri"] == ["http://localhost:8765/oauth/callback"]


async def test_gmail_oauth_login_handles_callback(monkeypatch) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    monkeypatch.setattr(settings, "gmail_oauth_client_id", "client-id")
    monkeypatch.setattr(settings, "gmail_oauth_client_secret", SecretStr("client-secret"))
    monkeypatch.setattr(
        settings,
        "gmail_oauth_redirect_uri",
        f"http://127.0.0.1:{port}/oauth/callback",
    )
    captured: list[str] = []

    async def fake_complete_authorization(code: str) -> None:
        captured.append(code)

    monkeypatch.setattr(oauth_module, "complete_authorization", fake_complete_authorization)

    login = GmailOAuthLogin(timeout_seconds=5)
    authorization_url = await login.start()
    state = parse_qs(urlparse(authorization_url).query)["state"][0]
    async with httpx.AsyncClient(trust_env=False) as client:
        response = await client.get(
            f"http://127.0.0.1:{port}/oauth/callback",
            params={"state": state, "code": "code-123"},
        )

    assert response.status_code == 200
    assert "Gmail connected" in response.text
    assert captured == ["code-123"]
    result = await login.wait()
    assert result.success is True
    await login.close()


async def test_execute_tool_prompts_oauth_on_gmail_auth_required(monkeypatch) -> None:
    monkeypatch.setattr(settings, "gmail_enabled", True)

    async def raise_auth(*args, **kwargs):
        raise GmailAuthRequired("not connected")

    monkeypatch.setattr(gmail_service_module.gmail_service, "search_emails", raise_auth)
    prompts: list[bool] = []

    async def prompt() -> None:
        prompts.append(True)

    result = await execute_tool(
        name="search_emails",
        arguments=json.dumps({"query": "", "max_results": 5}),
        discord_user_id="123",
        on_gmail_auth_required=prompt,
    )

    assert prompts == [True]
    assert result["success"] is False
    assert result["gmail_auth_required"] is True
    assert "OAuth login link was sent" in result["error"]


async def test_client_parses_json_and_sends_protocol_headers() -> None:
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "resultType": "complete",
                    "structuredContent": {"threads": [{"id": "thread-1"}]},
                },
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GmailMCPClient("https://gmailmcp.googleapis.com/mcp/v1", http_client=http)
        result = await client.call_tool(
            "search_threads",
            {"query": "is:unread", "pageSize": 5},
            access_token="access-token",
        )

    assert result == {"threads": [{"id": "thread-1"}]}
    request = captured[0]
    assert request.headers["authorization"] == "Bearer access-token"
    assert request.headers["mcp-protocol-version"] == "2026-07-28"
    assert request.headers["mcp-method"] == "tools/call"
    assert request.headers["mcp-name"] == "search_threads"
    assert "text/event-stream" in request.headers["accept"]
    body = json.loads(request.content)
    meta = body["params"]["_meta"]
    assert meta["io.modelcontextprotocol/protocolVersion"] == "2026-07-28"
    assert meta["io.modelcontextprotocol/clientCapabilities"] == {"elicitation": {"form": {}}}


async def test_client_parses_sse_response() -> None:
    payload = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "resultType": "complete",
            "structuredContent": {"labels": [{"labelId": "INBOX"}]},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = f"event: message\ndata: {json.dumps(payload)}\n\n"
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=body,
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GmailMCPClient("https://gmailmcp.googleapis.com/mcp/v1", http_client=http)
        result = await client.call_tool("list_labels", {}, access_token="token")

    assert result == {"labels": [{"labelId": "INBOX"}]}


async def test_client_elicitation_replays_exact_arguments() -> None:
    captured: list[dict] = []
    captured_headers: list[httpx.Headers] = []
    approval_message = {
        "jsonrpc": "2.0",
        "id": 1,
        "result": {
            "resultType": "input_required",
            "inputRequests": {
                "approval_choice": {
                    "method": "elicitation/create",
                    "params": {
                        "mode": "form",
                        "message": "**Send email**\nTo: a@example.com",
                        "requestedSchema": {
                            "type": "object",
                            "required": ["approval_choice"],
                            "properties": {
                                "approval_choice": {
                                    "type": "string",
                                    "title": "Allow BOI BOT to send this email?",
                                    "enum": ["ALLOW_ONCE", "DENY_ONCE"],
                                    "enumNames": ["Allow once", "Don't allow"],
                                }
                            },
                        },
                    },
                }
            },
            "requestState": "opaque-state",
        },
    }
    final_message = {
        "jsonrpc": "2.0",
        "id": 2,
        "result": {
            "resultType": "complete",
            "structuredContent": {"id": "msg-1", "threadId": "thread-1"},
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        captured_headers.append(request.headers)
        return httpx.Response(200, json=approval_message if len(captured) == 1 else final_message)

    arguments = {
        "to": ["a@example.com"],
        "subject": "Hello",
        "body": "Plain text",
    }
    seen: list = []

    async def confirm(request) -> str:
        seen.append(request)
        return "ALLOW_ONCE"

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GmailMCPClient("https://gmailmcp.googleapis.com/mcp/v1", http_client=http)
        result = await client.call_tool(
            "send_message",
            arguments,
            access_token="token",
            confirm=confirm,
        )

    assert result == {"id": "msg-1", "threadId": "thread-1"}
    assert len(captured) == 2
    assert captured[1]["params"]["name"] == "send_message"
    assert captured[1]["params"]["arguments"] == arguments
    assert captured[1]["params"]["requestState"] == "opaque-state"
    assert captured[1]["params"]["inputResponses"] == {
        "approval_choice": {
            "action": "accept",
            "content": {"approval_choice": "ALLOW_ONCE"},
        }
    }
    for headers in captured_headers:
        assert headers["mcp-method"] == "tools/call"
        assert headers["mcp-name"] == "send_message"
        assert headers["mcp-protocol-version"] == "2026-07-28"
    assert len(seen) == 1
    assert seen[0].message == "**Send email**\nTo: a@example.com"
    assert seen[0].question == "Allow BOI BOT to send this email?"
    assert [(choice.value, choice.label) for choice in seen[0].choices] == [
        ("ALLOW_ONCE", "Allow once"),
        ("DENY_ONCE", "Don't allow"),
    ]


async def test_client_approval_cancel_is_reported_as_denied() -> None:
    captured: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        captured.append(body)
        if len(captured) == 1:
            return httpx.Response(
                200,
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": {
                        "resultType": "input_required",
                        "inputRequests": {
                            "approval_choice": {
                                "method": "elicitation/create",
                                "params": {
                                    "mode": "form",
                                    "message": "Preview",
                                    "requestedSchema": {
                                        "type": "object",
                                        "properties": {
                                            "approval_choice": {
                                                "type": "string",
                                                "title": "Allow?",
                                                "enum": ["ALLOW_ONCE", "DENY_ONCE"],
                                                "enumNames": ["Allow once", "Don't allow"],
                                            }
                                        },
                                    },
                                },
                            }
                        },
                        "requestState": "state",
                    },
                },
            )
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "result": {
                    "resultType": "complete",
                    "isError": True,
                    "content": [
                        {
                            "type": "text",
                            "text": "Action canceled. The user declined the confirmation request.",
                        }
                    ],
                    "_meta": {
                        "google.com/error": {
                            "details": [{"reason": "UserDeniedAction"}],
                        }
                    },
                },
            },
        )

    async def decline(request) -> None:
        return None

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GmailMCPClient("https://gmailmcp.googleapis.com/mcp/v1", http_client=http)
        with pytest.raises(GmailApprovalDenied):
            await client.call_tool(
                "send_message",
                {"to": ["a@example.com"]},
                access_token="token",
                confirm=decline,
            )

    assert captured[1]["params"]["inputResponses"] == {"approval_choice": {"action": "cancel"}}


async def test_client_maps_401_to_auth_error() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "invalid_token"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http:
        client = GmailMCPClient("https://gmailmcp.googleapis.com/mcp/v1", http_client=http)
        with pytest.raises(GmailAuthError):
            await client.call_tool("list_labels", {}, access_token="expired")


async def test_gmail_service_forwards_confirmation_to_all_tools(monkeypatch) -> None:
    calls: list[tuple[str, dict, object]] = []

    class FakeClient:
        async def call_tool(self, name, arguments, *, access_token, confirm=None):
            calls.append((name, arguments, confirm))
            return {}

    async def fake_token(session, *, http_client=None):
        return "access-token"

    monkeypatch.setattr(gmail_service_module, "get_valid_access_token", fake_token)
    service = GmailService(client_factory=lambda: FakeClient())

    async def confirm(request) -> str:
        return "ALLOW_ONCE"

    session = object()
    await service.search_emails(session, query="", max_results=5, confirm=confirm)
    await service.read_email(session, thread_id="thread-1", confirm=confirm)
    await service.list_labels(session, confirm=confirm)
    await service.list_drafts(session, max_results=5, confirm=confirm)
    await service.list_filters(session, max_results=5, confirm=confirm)
    await service.create_draft(
        session,
        to=["a@example.com"],
        cc=[],
        bcc=[],
        subject="Hi",
        body="Hello",
        confirm=confirm,
    )
    await service.send_email(
        session,
        to=["a@example.com"],
        cc=[],
        bcc=[],
        subject="Hi",
        body="Hello",
        confirm=confirm,
    )
    await service.reply_email(
        session,
        message_id="msg-1",
        body="Hello",
        reply_all=False,
        confirm=confirm,
    )

    assert [call[0] for call in calls] == [
        "search_threads",
        "get_thread",
        "list_labels",
        "list_drafts",
        "list_filters",
        "create_draft",
        "send_message",
        "reply",
    ]
    assert all(call[2] is confirm for call in calls)


def test_format_search_result() -> None:
    result = format_search_result(
        {
            "threads": [
                {
                    "id": "thread-1",
                    "messageCount": 3,
                    "viewUrl": "https://mail.google.com/thread-1",
                    "messages": [
                        {
                            "id": "msg-1",
                            "sender": "alice@example.com",
                            "toRecipients": ["me@example.com"],
                            "subject": "Invoice",
                            "snippet": "Please pay",
                            "date": "2026-12-17T10:00:00Z",
                        }
                    ],
                }
            ],
            "nextPageToken": "next",
            "resultCountEstimate": "12",
        }
    )
    assert result["threads"][0]["thread_id"] == "thread-1"
    assert result["threads"][0]["messages"][0]["sender"] == "alice@example.com"
    assert result["next_page_token"] == "next"
    assert result["result_count_estimate"] == "12"


def test_format_thread_result_truncates_body() -> None:
    result = format_thread_result(
        {
            "id": "thread-1",
            "messages": [
                {
                    "id": "msg-1",
                    "sender": "alice@example.com",
                    "plaintextBody": "x" * (MAX_BODY_CHARS + 100),
                    "attachments": [
                        {"id": "att-1", "filename": "a.pdf", "mimeType": "application/pdf"}
                    ],
                }
            ],
        }
    )
    message = result["messages"][0]
    assert message["body"].endswith("[truncated]")
    assert len(message["body"]) < MAX_BODY_CHARS + 50
    assert message["attachments"][0]["filename"] == "a.pdf"


def test_format_labels_drafts_filters_and_actions() -> None:
    labels = format_labels_result(
        {
            "labels": [
                {"labelId": "INBOX", "name": "INBOX", "labelType": "SYSTEM"},
                {"labelId": "Label_1", "name": "Work", "threadsUnread": 2},
            ]
        }
    )
    assert [item["name"] for item in labels["labels"]] == ["INBOX", "Work"]

    drafts = format_drafts_result(
        {
            "drafts": [
                {
                    "id": "draft-1",
                    "threadId": "thread-1",
                    "messageId": "msg-1",
                    "subject": "Hello",
                    "toRecipients": ["a@example.com"],
                    "plaintextBody": "Body",
                }
            ]
        }
    )
    assert drafts["drafts"][0]["draft_id"] == "draft-1"

    filters = format_filters_result(
        {
            "filters": [
                {
                    "id": "filter-1",
                    "criteria": {"from": "alice@example.com"},
                    "action": {"addLabelIds": ["Label_1"]},
                }
            ]
        }
    )
    assert filters["filters"][0]["criteria"]["from"] == "alice@example.com"

    draft = format_draft_result(
        {"id": "draft-1", "threadId": "thread-1", "subject": "Hi", "toRecipients": ["a@b.com"]}
    )
    assert draft["draft_id"] == "draft-1"

    message = format_message_result(
        {"id": "msg-1", "threadId": "thread-1", "subject": "Hi", "toRecipients": ["a@b.com"]}
    )
    assert message["message_id"] == "msg-1"
