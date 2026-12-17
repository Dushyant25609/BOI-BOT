from __future__ import annotations

from unittest.mock import Mock

import discord

from personal_assistant.config import settings
from personal_assistant.modules.discord_bot.bot import (
    _chunk_message,
    bot,
    should_handle_dm_message,
)

COMMAND_NAMES = ("ask", "reminders", "tasks", "cancel_reminder")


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
