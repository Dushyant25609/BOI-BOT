from __future__ import annotations

import asyncio
import html
import logging
import secrets
import webbrowser
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlencode, urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory

from .models import GmailOAuthToken

logger = logging.getLogger(__name__)

AUTHORIZATION_ENDPOINT = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_ENDPOINT = "https://oauth2.googleapis.com/token"
DEFAULT_SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
)


def _callback_listen_address() -> tuple[str, int, str]:
    redirect = urlparse(settings.gmail_oauth_redirect_uri)
    if redirect.scheme != "http" or redirect.hostname not in {"localhost", "127.0.0.1"}:
        raise GmailNotConfigured(
            "GMAIL_OAUTH_REDIRECT_URI must be an http://localhost or http://127.0.0.1 URL."
        )
    return redirect.hostname, redirect.port or 80, redirect.path or "/"


def _html_bytes(title: str, message: str) -> bytes:
    page = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{html.escape(title)}</title>
</head>
<body style="font-family: system-ui, sans-serif; max-width: 32rem; margin: 3rem auto;
             padding: 0 1rem;">
  <h1>{html.escape(title)}</h1>
  <p>{html.escape(message)}</p>
</body>
</html>
"""
    return page.encode("utf-8")


async def _write_http_response(
    writer: asyncio.StreamWriter,
    *,
    status: str,
    body: bytes,
) -> None:
    try:
        writer.write(
            (
                f"HTTP/1.1 {status}\r\n"
                "Content-Type: text/html; charset=utf-8\r\n"
                f"Content-Length: {len(body)}\r\n"
                "Connection: close\r\n\r\n"
            ).encode()
            + body
        )
        await writer.drain()
    except (ConnectionError, OSError):
        pass
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ConnectionError, OSError):
            pass


@dataclass(frozen=True)
class OAuthLoginResult:
    success: bool
    message: str


class GmailOAuthLogin:
    """In-process Gmail OAuth redirect flow used by the Discord bot.

    The bot sends `authorization_url` to the owner, Google redirects the browser back to the
    configured localhost callback URI, and this object exchanges the code and stores the token.
    """

    def __init__(self, *, timeout_seconds: int = 600) -> None:
        self.timeout_seconds = timeout_seconds
        self._state: str | None = None
        self._authorization_url: str | None = None
        self._server: asyncio.Server | None = None
        self._result: asyncio.Future[OAuthLoginResult] | None = None
        self._completed = False
        self._callback_path = "/"

    @property
    def authorization_url(self) -> str | None:
        return self._authorization_url

    async def start(self) -> str:
        if self._server is not None:
            if self._authorization_url is not None:
                return self._authorization_url
            raise GmailOAuthError("Gmail OAuth login flow is already running.")
        if (
            not settings.gmail_oauth_client_id
            or not settings.gmail_oauth_client_secret.get_secret_value()
        ):
            raise GmailNotConfigured(
                "Set GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET in your .env file."
            )
        host, port, callback_path = _callback_listen_address()
        self._callback_path = callback_path
        self._state = secrets.token_urlsafe(32)
        self._authorization_url = build_authorization_url(self._state)
        self._result = asyncio.get_running_loop().create_future()
        try:
            self._server = await asyncio.start_server(self._handle_callback, host, port)
        except OSError as exc:
            self._server = None
            self._result = None
            self._state = None
            self._authorization_url = None
            raise GmailOAuthError(f"Could not listen on {host}:{port}: {exc}") from exc
        return self._authorization_url

    async def wait(self) -> OAuthLoginResult:
        if self._result is None:
            raise GmailOAuthError("Gmail OAuth login flow has not been started.")
        try:
            return await asyncio.wait_for(self._result, timeout=self.timeout_seconds)
        except TimeoutError:
            return OAuthLoginResult(
                False,
                f"Timed out waiting for Gmail authorization after {self.timeout_seconds} seconds.",
            )
        finally:
            await self.close()

    async def close(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            server.close()
            try:
                await server.wait_closed()
            except Exception:
                logger.debug("Ignoring error while closing Gmail OAuth callback server")
        if self._result is not None and not self._result.done():
            self._result.set_result(OAuthLoginResult(False, "Gmail authorization was cancelled."))

    async def _handle_callback(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        status = "400 Bad Request"
        body = _html_bytes(
            "Gmail connection failed",
            "Invalid request. Try connecting Gmail again from Discord.",
        )
        result: OAuthLoginResult | None = None
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            while True:
                line = await reader.readline()
                if line in {b"\r\n", b"\n", b""}:
                    break
            parts = request_line.decode("utf-8", errors="replace").split(" ", 2)
            target = parts[1] if len(parts) >= 2 else "/"
            parsed_target = urlparse(target)
            if parsed_target.path != self._callback_path:
                status = "404 Not Found"
                body = _html_bytes("Not found", "This is not a Gmail OAuth callback URL.")
            else:
                params = parse_qs(parsed_target.query)
                received_state = params.get("state", [""])[0]
                error = params.get("error", [""])[0] or None
                code = params.get("code", [""])[0] or None
                if self._completed or received_state != self._state:
                    status = "400 Bad Request"
                    body = _html_bytes(
                        "Gmail connection failed",
                        "This Gmail authorization link is invalid or has expired. "
                        "Request a new link from Discord.",
                    )
                else:
                    self._completed = True
                    if error:
                        status = "400 Bad Request"
                        body = _html_bytes(
                            "Gmail connection failed",
                            f"Google returned an error: {error}. You can close this window and "
                            "try again from Discord.",
                        )
                        result = OAuthLoginResult(False, f"Google returned an error: {error}")
                    elif code:
                        try:
                            await complete_authorization(code)
                        except Exception as exc:
                            logger.exception("Gmail OAuth callback failed while storing token")
                            status = "500 Internal Server Error"
                            body = _html_bytes(
                                "Gmail connection failed",
                                "Could not store Gmail authorization. Check the bot logs and try "
                                "again from Discord.",
                            )
                            result = OAuthLoginResult(
                                False,
                                f"Could not complete Gmail authorization: {exc}",
                            )
                        else:
                            status = "200 OK"
                            body = _html_bytes(
                                "Gmail connected",
                                "Gmail is connected. You can close this window and return to "
                                "Discord.",
                            )
                            result = OAuthLoginResult(True, "Gmail connected successfully.")
                    else:
                        body = _html_bytes(
                            "Gmail connection failed",
                            "Missing authorization code. Try again from Discord.",
                        )
                        result = OAuthLoginResult(False, "Missing authorization code.")
        except Exception as exc:
            logger.exception("Gmail OAuth callback handler failed")
            status = "500 Internal Server Error"
            body = _html_bytes(
                "Gmail connection failed",
                "An unexpected error occurred. Check the bot logs and try again from Discord.",
            )
            result = OAuthLoginResult(False, f"OAuth callback failed: {exc}")
        finally:
            await _write_http_response(writer, status=status, body=body)
            if result is not None and self._result is not None and not self._result.done():
                self._result.set_result(result)


class GmailNotConfigured(RuntimeError):
    pass


class GmailAuthRequired(RuntimeError):
    pass


class GmailOAuthError(RuntimeError):
    pass


def configured_scopes() -> list[str]:
    scopes = settings.gmail_oauth_scopes.split()
    return scopes or list(DEFAULT_SCOPES)


def build_authorization_url(
    state: str,
    *,
    client_id: str | None = None,
    redirect_uri: str | None = None,
    scopes: Sequence[str] | None = None,
) -> str:
    client_id = client_id if client_id is not None else settings.gmail_oauth_client_id
    redirect_uri = redirect_uri if redirect_uri is not None else settings.gmail_oauth_redirect_uri
    scopes = list(scopes) if scopes is not None else configured_scopes()
    if not client_id:
        raise GmailNotConfigured("Set GMAIL_OAUTH_CLIENT_ID in your .env file.")
    if not redirect_uri:
        raise GmailNotConfigured("Set GMAIL_OAUTH_REDIRECT_URI in your .env file.")
    if not scopes:
        raise GmailNotConfigured("At least one Gmail OAuth scope is required.")
    query = urlencode(
        {
            "client_id": client_id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": " ".join(scopes),
            "access_type": "offline",
            "prompt": "consent",
            "include_granted_scopes": "true",
            "state": state,
        }
    )
    return f"{AUTHORIZATION_ENDPOINT}?{query}"


def _client_credentials(client_id: str | None, client_secret: str | None) -> tuple[str, str]:
    client_id = client_id if client_id is not None else settings.gmail_oauth_client_id
    if client_secret is None:
        client_secret = settings.gmail_oauth_client_secret.get_secret_value()
    if not client_id or not client_secret:
        raise GmailNotConfigured(
            "Set GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET in your .env file."
        )
    return client_id, client_secret


async def _request_token(
    data: dict[str, str],
    *,
    http_client: httpx.AsyncClient | None = None,
) -> dict:
    owns_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=30.0)
    try:
        response = await client.post(
            TOKEN_ENDPOINT,
            data=data,
            headers={"Accept": "application/json"},
        )
    except httpx.HTTPError as exc:
        raise GmailOAuthError(f"Could not reach Google OAuth: {exc}") from exc
    finally:
        if owns_client:
            await client.aclose()

    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code >= 400 or "access_token" not in payload:
        detail = (
            payload.get("error_description")
            or payload.get("error")
            or f"HTTP {response.status_code}"
        )
        raise GmailOAuthError(f"Google OAuth failed: {detail}")
    return payload


async def exchange_code(
    code: str,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    redirect_uri: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict:
    client_id, client_secret = _client_credentials(client_id, client_secret)
    redirect_uri = redirect_uri if redirect_uri is not None else settings.gmail_oauth_redirect_uri
    return await _request_token(
        {
            "code": code,
            "client_id": client_id,
            "client_secret": client_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
        http_client=http_client,
    )


async def complete_authorization(code: str) -> GmailOAuthToken:
    payload = await exchange_code(code)
    async with SessionFactory() as session:
        return await store_token_response(session, payload)


async def refresh_access_token(
    refresh_token: str,
    *,
    client_id: str | None = None,
    client_secret: str | None = None,
    http_client: httpx.AsyncClient | None = None,
) -> dict:
    client_id, client_secret = _client_credentials(client_id, client_secret)
    return await _request_token(
        {
            "refresh_token": refresh_token,
            "client_id": client_id,
            "client_secret": client_secret,
            "grant_type": "refresh_token",
        },
        http_client=http_client,
    )


def token_expires_at(payload: dict, *, now: datetime | None = None) -> datetime:
    current = now or datetime.now(UTC)
    try:
        expires_in = int(payload.get("expires_in", 3600))
    except (TypeError, ValueError):
        expires_in = 3600
    return current + timedelta(seconds=max(expires_in, 0))


async def store_token_response(
    session: AsyncSession,
    payload: dict,
    *,
    account_email: str | None = None,
) -> GmailOAuthToken:
    token = await session.scalar(select(GmailOAuthToken).where(GmailOAuthToken.provider == "gmail"))
    refresh_token = payload.get("refresh_token")
    access_token = payload.get("access_token")
    if not access_token:
        raise GmailOAuthError("Google OAuth response did not include an access token.")

    if token is None:
        if not refresh_token:
            raise GmailOAuthError(
                "Google did not return a refresh token. Remove the app from your Google "
                "Account connections and run `/connect_gmail` or `uv run gmail-auth` again."
            )
        token = GmailOAuthToken(
            provider="gmail",
            account_email=account_email,
            refresh_token=refresh_token,
            access_token=access_token,
            expires_at=token_expires_at(payload),
            scopes=str(payload.get("scope") or " ".join(configured_scopes())),
        )
        session.add(token)
    else:
        if refresh_token:
            token.refresh_token = refresh_token
        if account_email:
            token.account_email = account_email
        token.access_token = access_token
        token.expires_at = token_expires_at(payload)
        if payload.get("scope"):
            token.scopes = str(payload["scope"])

    await session.commit()
    await session.refresh(token)
    return token


async def get_valid_access_token(
    session: AsyncSession,
    *,
    http_client: httpx.AsyncClient | None = None,
) -> str:
    token = await session.scalar(select(GmailOAuthToken).where(GmailOAuthToken.provider == "gmail"))
    if token is None:
        raise GmailAuthRequired(
            "Gmail is not connected. Use `/connect_gmail` to get an OAuth login link."
        )
    expires_at = token.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=UTC)
    if expires_at <= datetime.now(UTC) + timedelta(seconds=60):
        try:
            payload = await refresh_access_token(
                token.refresh_token,
                http_client=http_client,
            )
        except GmailOAuthError as exc:
            raise GmailAuthRequired(
                "Gmail authorization expired or was revoked. Use `/connect_gmail` to reconnect "
                "Gmail."
            ) from exc
        token = await store_token_response(session, payload)
    return token.access_token


async def _auth_cli() -> None:
    if (
        not settings.gmail_oauth_client_id
        or not settings.gmail_oauth_client_secret.get_secret_value()
    ):
        raise GmailNotConfigured(
            "Set GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET in your .env file."
        )
    host, port, callback_path = _callback_listen_address()
    state = secrets.token_urlsafe(32)
    authorization_url = build_authorization_url(state)
    loop = asyncio.get_running_loop()
    result: asyncio.Future[tuple[str | None, str | None]] = loop.create_future()

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        status = "200 OK"
        body = b"Gmail authentication complete. You can close this window."
        try:
            request_line = await reader.readline()
            if not request_line:
                return
            while True:
                line = await reader.readline()
                if line in {b"\r\n", b"\n", b""}:
                    break
            parts = request_line.decode("utf-8", errors="replace").split(" ", 2)
            target = parts[1] if len(parts) >= 2 else "/"
            parsed_target = urlparse(target)
            if parsed_target.path != callback_path:
                status = "404 Not Found"
                body = b"Not found."
            else:
                params = parse_qs(parsed_target.query)
                received_state = params.get("state", [""])[0]
                error = params.get("error", [""])[0] or None
                code = params.get("code", [""])[0] or None
                if received_state != state:
                    status = "400 Bad Request"
                    body = b"Invalid OAuth state."
                    if not result.done():
                        result.set_exception(GmailOAuthError("Invalid OAuth state."))
                elif error:
                    status = "400 Bad Request"
                    body = b"Authentication was cancelled or failed. You can close this window."
                    if not result.done():
                        result.set_result((None, error))
                elif code:
                    if not result.done():
                        result.set_result((code, None))
                else:
                    status = "400 Bad Request"
                    body = b"Missing authorization code."
                    if not result.done():
                        result.set_exception(GmailOAuthError("Missing authorization code."))
        finally:
            writer.write(
                (
                    f"HTTP/1.1 {status}\r\n"
                    "Content-Type: text/plain; charset=utf-8\r\n"
                    f"Content-Length: {len(body)}\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
                + body
            )
            await writer.drain()
            writer.close()
            await writer.wait_closed()

    try:
        server = await asyncio.start_server(handle, host, port)
    except OSError as exc:
        raise GmailOAuthError(f"Could not listen on {host}:{port}: {exc}") from exc
    print("Open this URL in your browser to authorize Gmail:")
    print(authorization_url)
    webbrowser.open(authorization_url)
    try:
        try:
            code, error = await asyncio.wait_for(result, timeout=300)
        except TimeoutError as exc:
            raise GmailOAuthError("Timed out waiting for the Google OAuth callback.") from exc
    finally:
        server.close()
        await server.wait_closed()

    if error:
        raise GmailOAuthError(f"Google returned an error: {error}")
    if not code:
        raise GmailOAuthError("No authorization code was received.")
    await complete_authorization(code)
    print("Gmail authentication complete. Token stored in PostgreSQL.")


def run_auth_cli() -> None:
    try:
        asyncio.run(_auth_cli())
    except (GmailNotConfigured, GmailOAuthError, RuntimeError, OSError) as exc:
        raise SystemExit(f"Gmail authentication failed: {exc}") from exc
