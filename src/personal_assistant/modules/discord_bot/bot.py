from __future__ import annotations

import asyncio
import logging
import uuid
from functools import partial
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory
from personal_assistant.modules.assistant import assistant
from personal_assistant.modules.reminders import reminder_service, run_reminder_dispatcher
from personal_assistant.modules.tasks import run_daily_task_summary, task_service

from .notifications import send_reminder_dm, send_task_summary_dm

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)


class PersonalAssistantBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.none()
        intents.guilds = True
        intents.dm_messages = True
        intents.dm_polls = True
        intents.dm_reactions = True
        intents.dm_typing = True
        super().__init__(command_prefix="!", intents=intents)
        self._reminder_task: asyncio.Task | None = None
        self._task_summary_task: asyncio.Task | None = None

    async def setup_hook(self) -> None:
        # Global commands are required for user-install commands to work in DMs.
        await self.tree.sync()
        logger.info("Synced global slash commands")
        if settings.discord_guild_id:
            guild = discord.Object(id=int(settings.discord_guild_id))
            try:
                self.tree.copy_global_to(guild=guild)
                await self.tree.sync(guild=guild)
                logger.info(
                    "Synced slash commands to development guild %s", settings.discord_guild_id
                )
            except (discord.Forbidden, discord.NotFound):
                logger.warning(
                    "Bot is not a member of guild %s; skipping guild command sync. "
                    "Global commands (including user-install DMs) still work.",
                    settings.discord_guild_id,
                )

        self._reminder_task = asyncio.create_task(
            run_reminder_dispatcher(
                partial(send_reminder_dm, self),
                wait_until_ready=self.wait_until_ready,
                is_closed=self.is_closed,
            ),
            name="reminder-dispatcher",
        )
        self._task_summary_task = asyncio.create_task(
            run_daily_task_summary(
                partial(send_task_summary_dm, self),
                discord_user_ids=[str(uid) for uid in sorted(settings.allowed_discord_user_ids)],
                timezone_name=settings.assistant_timezone,
                wait_until_ready=self.wait_until_ready,
                is_closed=self.is_closed,
            ),
            name="task-summary-scheduler",
        )

    async def close(self) -> None:
        for task in (self._reminder_task, self._task_summary_task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await assistant.close()
        await super().close()


bot = PersonalAssistantBot()


def is_authorized(user_id: int) -> bool:
    return user_id in settings.allowed_discord_user_ids


def should_handle_dm_message(message: discord.Message) -> bool:
    return (
        not message.author.bot
        and isinstance(message.channel, discord.DMChannel)
        and is_authorized(message.author.id)
    )


def _chunk_message(text: str, limit: int = 1900) -> list[str]:
    chunks: list[str] = []
    while len(text) > limit:
        cut = text.rfind("\n", 0, limit)
        if cut <= 0:
            cut = limit
        chunks.append(text[:cut])
        text = text[cut:].lstrip("\n")
    if text:
        chunks.append(text)
    return chunks


@bot.tree.command(name="ask", description="Talk to your personal AI assistant.")
@app_commands.describe(message="Ask a question or give the assistant an instruction.")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def ask(interaction: discord.Interaction, message: str) -> None:
    if not is_authorized(interaction.user.id):
        await interaction.response.send_message(
            "You are not authorized to use this assistant.", ephemeral=True
        )
        return

    await interaction.response.defer(ephemeral=True, thinking=True)
    conversation_id = f"discord:{interaction.channel_id or 'dm'}:{interaction.user.id}"

    try:
        answer = await assistant.answer(
            discord_user_id=str(interaction.user.id),
            conversation_id=conversation_id,
            user_message=message,
        )
        await interaction.followup.send(answer[:1900], ephemeral=True)
    except Exception:
        logger.exception("Assistant request failed for Discord user %s", interaction.user.id)
        await interaction.followup.send(
            "I hit an error while processing that request. Please try again.",
            ephemeral=True,
        )


@bot.tree.command(name="reminders", description="List your pending reminders.")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def reminders(interaction: discord.Interaction) -> None:
    if not is_authorized(interaction.user.id):
        await interaction.response.send_message(
            "You are not authorized to use this assistant.", ephemeral=True
        )
        return

    async with SessionFactory() as session:
        items = await reminder_service.list_pending(
            session,
            discord_user_id=str(interaction.user.id),
        )

    if not items:
        await interaction.response.send_message("You have no pending reminders.", ephemeral=True)
        return

    timezone = ZoneInfo(settings.assistant_timezone)
    lines = ["**Your pending reminders**"]
    for item in items[:15]:
        local_time = item.scheduled_at.astimezone(timezone)
        lines.append(f"• `{item.id}` — {item.title} — {local_time.strftime('%d %b %Y, %I:%M %p')}")
    await interaction.response.send_message("\n".join(lines)[:1900], ephemeral=True)


@bot.tree.command(name="tasks", description="Show your active tasks and tasks completed today.")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def tasks(interaction: discord.Interaction) -> None:
    if not is_authorized(interaction.user.id):
        await interaction.response.send_message(
            "You are not authorized to use this assistant.", ephemeral=True
        )
        return

    timezone = ZoneInfo(settings.assistant_timezone)
    async with SessionFactory() as session:
        summary = await task_service.build_daily_summary(
            session,
            discord_user_id=str(interaction.user.id),
            timezone=timezone,
        )

    if summary is None:
        await interaction.response.send_message(
            "You have no active tasks and nothing completed today.", ephemeral=True
        )
        return

    chunks = _chunk_message(summary)
    await interaction.response.send_message(chunks[0], ephemeral=True)
    for chunk in chunks[1:]:
        await interaction.followup.send(chunk, ephemeral=True)


@bot.tree.command(name="cancel_reminder", description="Cancel one of your pending reminders.")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
@app_commands.describe(reminder_id="The reminder UUID shown by /reminders.")
async def cancel_reminder(interaction: discord.Interaction, reminder_id: str) -> None:
    if not is_authorized(interaction.user.id):
        await interaction.response.send_message(
            "You are not authorized to use this assistant.", ephemeral=True
        )
        return

    try:
        parsed_id = uuid.UUID(reminder_id)
    except ValueError:
        await interaction.response.send_message(
            "That reminder ID is not a valid UUID.", ephemeral=True
        )
        return

    async with SessionFactory() as session:
        cancelled = await reminder_service.cancel(
            session,
            discord_user_id=str(interaction.user.id),
            reminder_id=parsed_id,
        )

    message = "Reminder cancelled." if cancelled else "No matching pending reminder was found."
    await interaction.response.send_message(message, ephemeral=True)


@bot.event
async def on_message(message: discord.Message) -> None:
    if not should_handle_dm_message(message):
        return

    content = message.content.strip()
    if not content:
        return

    channel = message.channel
    assert isinstance(channel, discord.DMChannel)
    conversation_id = f"discord:{channel.id}:{message.author.id}"

    try:
        async with channel.typing():
            answer = await assistant.answer(
                discord_user_id=str(message.author.id),
                conversation_id=conversation_id,
                user_message=content,
            )
        for chunk in _chunk_message(answer):
            await channel.send(chunk)
    except Exception:
        logger.exception("Assistant request failed for Discord user %s", message.author.id)
        await channel.send("I hit an error while processing that request. Please try again.")


@bot.event
async def on_ready() -> None:
    logger.info("Logged in as %s (ID: %s)", bot.user, bot.user.id if bot.user else "unknown")


def run() -> None:
    if not settings.discord_bot_token.get_secret_value():
        raise RuntimeError("Set DISCORD_BOT_TOKEN in your .env file.")
    if not settings.allowed_discord_user_ids:
        raise RuntimeError("Set DISCORD_ALLOWED_USER_IDS in your .env file.")
    if not settings.openai_api_key.get_secret_value():
        raise RuntimeError("Set OPENAI_API_KEY in your .env file.")
    bot.run(settings.discord_bot_token.get_secret_value(), log_handler=None)


if __name__ == "__main__":
    run()
