from __future__ import annotations

from unittest.mock import Mock

import discord
import pytest

from personal_assistant.config import settings
from personal_assistant.modules.discord_bot.bot import (
    _chunk_message,
    _gmail_oauth_result_message,
    bot,
    parse_confirmation_reply,
    should_handle_dm_message,
)
from personal_assistant.modules.gmail import ApprovalChoice, OAuthLoginResult

COMMAND_NAMES = ("ask", "connect_gmail", "reminders", "tasks", "cancel_reminder")


def _dm_message(*, user_id: int = 123, is_bot: bool = False, channel_cls=discord.DMChannel):
    message = Mock()
    message.author = Mock()
    message.author.id = user_id
    message.author.bot = is_bot
    message.channel = Mock(spec=channel_cls)
    return message


def test_commands_are_user_installable() -> None:
    for name in COMMAND_NAMES:
        command = bot.tree.get_command(name)
        assert command is not None, f"missing command: {name}"
        assert command.allowed_installs is not None
        assert command.allowed_installs.guild is True
        assert command.allowed_installs.user is True


def test_commands_allowed_in_dms() -> None:
    for name in COMMAND_NAMES:
        command = bot.tree.get_command(name)
        assert command is not None, f"missing command: {name}"
        assert command.allowed_contexts is not None
        assert command.allowed_contexts.guild is True
        assert command.allowed_contexts.dm_channel is True
        assert command.allowed_contexts.private_channel is True


def test_bot_intents_only_enable_dm_messages() -> None:
    assert bot.intents.dm_messages is True
    assert bot.intents.guild_messages is False
    assert bot.intents.message_content is False


def test_authorized_dm_message_is_handled(monkeypatch) -> None:
    monkeypatch.setattr(settings, "discord_allowed_user_ids", "123")
    assert should_handle_dm_message(_dm_message(user_id=123)) is True


def test_unauthorized_dm_message_is_ignored(monkeypatch) -> None:
    monkeypatch.setattr(settings, "discord_allowed_user_ids", "123")
    assert should_handle_dm_message(_dm_message(user_id=999)) is False


def test_bot_dm_message_is_ignored(monkeypatch) -> None:
    monkeypatch.setattr(settings, "discord_allowed_user_ids", "123")
    assert should_handle_dm_message(_dm_message(user_id=123, is_bot=True)) is False


def test_group_dm_message_is_ignored(monkeypatch) -> None:
    monkeypatch.setattr(settings, "discord_allowed_user_ids", "123")
    message = _dm_message(user_id=123, channel_cls=discord.GroupChannel)
    assert should_handle_dm_message(message) is False


def test_guild_channel_message_is_ignored(monkeypatch) -> None:
    monkeypatch.setattr(settings, "discord_allowed_user_ids", "123")
    message = _dm_message(user_id=123, channel_cls=discord.TextChannel)
    assert should_handle_dm_message(message) is False


def test_chunk_message_splits_long_text() -> None:
    text = "a" * 4000
    chunks = _chunk_message(text)
    assert len(chunks) == 3
    assert all(len(chunk) <= 1900 for chunk in chunks)
    assert "".join(chunks) == text


def test_chunk_message_prefers_newline_boundaries() -> None:
    text = ("line\n" * 600).strip()
    chunks = _chunk_message(text)
    assert all(len(chunk) <= 1900 for chunk in chunks)
    assert all(not chunk.startswith("\n") for chunk in chunks)
    assert "\n".join(chunks) == text


def test_parse_confirmation_reply_maps_number_and_labels() -> None:
    choices = (
        ApprovalChoice("ALLOW_ONCE", "Allow once"),
        ApprovalChoice("DENY_ONCE", "Don't allow"),
    )
    assert parse_confirmation_reply("1", choices) == "ALLOW_ONCE"
    assert parse_confirmation_reply("2", choices) == "DENY_ONCE"
    assert parse_confirmation_reply("allow once", choices) == "ALLOW_ONCE"
    assert parse_confirmation_reply("yes", choices) == "ALLOW_ONCE"
    assert parse_confirmation_reply("cancel", choices) is None


def test_parse_confirmation_reply_rejects_unknown_choice() -> None:
    choices = (ApprovalChoice("ALLOW_ONCE", "Allow once"),)
    with pytest.raises(ValueError):
        parse_confirmation_reply("3", choices)
    with pytest.raises(ValueError):
        parse_confirmation_reply("maybe", choices)


def test_gmail_oauth_result_messages() -> None:
    success = _gmail_oauth_result_message(OAuthLoginResult(True, "Gmail connected."))
    assert "Gmail login successful" in success

    failure = _gmail_oauth_result_message(OAuthLoginResult(False, "access denied"))
    assert "Gmail connection failed: access denied" in failure
    assert "/connect_gmail" in failure


async def test_finish_gmail_oauth_sends_dm_and_chat_confirmation(monkeypatch) -> None:
    class FakeLogin:
        authorization_url = "https://example.test/oauth"

        def __init__(self, result: OAuthLoginResult) -> None:
            self._result = result
            self.closed = False

        async def wait(self) -> OAuthLoginResult:
            return self._result

        async def close(self) -> None:
            self.closed = True

    class FakeUser:
        def __init__(self) -> None:
            self.messages: list[str] = []

        async def send(self, content: str) -> None:
            self.messages.append(content)

    login = FakeLogin(OAuthLoginResult(True, "Gmail connected."))
    user = FakeUser()
    chat_messages: list[str] = []

    async def notifier(message: str) -> None:
        chat_messages.append(message)

    monkeypatch.setattr(bot, "_gmail_oauth_login", login)
    monkeypatch.setattr(bot, "_gmail_oauth_task", object())
    monkeypatch.setattr(bot, "_gmail_oauth_notifiers", [notifier])
    monkeypatch.setattr(bot, "get_user", lambda discord_user_id: user)

    await bot._finish_gmail_oauth(login, 123)  # type: ignore[arg-type]

    assert login.closed is True
    assert len(user.messages) == 1
    assert "Gmail login successful" in user.messages[0]
    assert chat_messages == user.messages
    assert bot._gmail_oauth_login is None
    assert bot._gmail_oauth_notifiers == []
