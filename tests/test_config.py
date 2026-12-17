from __future__ import annotations

from openai import AsyncOpenAI
from pydantic import SecretStr

from personal_assistant.config import Settings, settings
from personal_assistant.modules.assistant.orchestrator import Assistant


def test_openai_base_url_defaults_to_empty(monkeypatch) -> None:
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    assert Settings(_env_file=None).openai_base_url == ""


def test_openai_base_url_read_from_env(monkeypatch) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "https://openrouter.ai/api/v1")
    assert Settings(_env_file=None).openai_base_url == "https://openrouter.ai/api/v1"


async def test_client_uses_default_openai_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "openai_api_key", SecretStr("test-key"))
    monkeypatch.setattr(settings, "openai_base_url", "")
    assistant = Assistant()
    try:
        client = assistant.client
        assert isinstance(client, AsyncOpenAI)
        assert str(client.base_url).rstrip("/") == "https://api.openai.com/v1"
        assert "X-OpenRouter-Title" not in client.default_headers
    finally:
        await assistant.close()


async def test_client_uses_configured_openrouter_endpoint(monkeypatch) -> None:
    monkeypatch.setattr(settings, "openai_api_key", SecretStr("test-key"))
    monkeypatch.setattr(settings, "openai_base_url", "https://openrouter.ai/api/v1")
    assistant = Assistant()
    try:
        client = assistant.client
        assert str(client.base_url).rstrip("/") == "https://openrouter.ai/api/v1"
        assert client.default_headers.get("X-OpenRouter-Title") == "Personal Assistant"
    finally:
        await assistant.close()
