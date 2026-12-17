from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from functools import partial
from zoneinfo import ZoneInfo

import discord
from discord import app_commands
from discord.ext import commands

from personal_assistant.config import settings
from personal_assistant.db.session import SessionFactory
from personal_assistant.modules.assistant import assistant
from personal_assistant.modules.gmail import (
    ApprovalChoice,
    ApprovalRequest,
    GmailNotConfigured,
    GmailOAuthError,
    GmailOAuthLogin,
    OAuthLoginResult,
)
from personal_assistant.modules.reminders import reminder_service, run_reminder_dispatcher
from personal_assistant.modules.tasks import run_daily_task_summary, task_service

from .notifications import send_reminder_dm, send_task_summary_dm

logging.basicConfig(
    level=getattr(logging, settings.log_level.upper(), logging.INFO),
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)
logger = logging.getLogger(__name__)

CANCEL_WORDS = {"cancel", "no", "deny", "decline", "deny_once", "don't allow", "dont allow"}
APPROVE_WORDS = {"yes", "allow", "approve", "allow_once"}
GmailOAuthNotifier = Callable[[str], Awaitable[None]]


def _gmail_oauth_result_message(result: OAuthLoginResult) -> str:
    if result.success:
        return (
            "✅ Gmail login successful. Gmail is connected; you can now ask me to search, "
            "read, draft, reply to, or send email."
        )
    return f"❌ Gmail connection failed: {result.message}\nUse `/connect_gmail` to get a new link."


@dataclass
class _PendingConfirmation:
    future: asyncio.Future[str | None]
    choices: tuple[ApprovalChoice, ...]


def parse_confirmation_reply(content: str, choices: Sequence[ApprovalChoice]) -> str | None:
    """Map a Discord reply to an approval choice value, or None to cancel.

    Raises ValueError when the reply does not match any option.
    """
    text = content.strip()
    if not text:
        raise ValueError("Empty confirmation reply.")
    lowered = text.lower()
    if lowered in CANCEL_WORDS:
        return None
    if lowered in APPROVE_WORDS:
        for choice in choices:
            if choice.value.upper() == "ALLOW_ONCE":
                return choice.value
        for choice in choices:
            if choice.value.upper().startswith("ALLOW"):
                return choice.value
        return choices[0].value if choices else None
    if text.isdigit():
        index = int(text) - 1
        if 0 <= index < len(choices):
            return choices[index].value
        raise ValueError("Confirmation choice is out of range.")
    for choice in choices:
        if lowered in {choice.value.lower(), choice.label.lower()}:
            return choice.value
    raise ValueError("Unknown confirmation reply.")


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
        self._pending_confirmations: dict[int, _PendingConfirmation] = {}
        self._gmail_oauth_login: GmailOAuthLogin | None = None
        self._gmail_oauth_task: asyncio.Task | None = None
        self._gmail_oauth_notifiers: list[GmailOAuthNotifier] = []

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
        for pending in self._pending_confirmations.values():
            if not pending.future.done():
                pending.future.cancel()
        self._pending_confirmations.clear()
        for task in (self._reminder_task, self._task_summary_task):
            if task is None:
                continue
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self._cancel_gmail_oauth()
        await assistant.close()
        await super().close()

    async def request_confirmation(
        self,
        request: ApprovalRequest,
        *,
        discord_user_id: int,
    ) -> str | None:
        if not is_authorized(discord_user_id):
            return None
        if discord_user_id in self._pending_confirmations:
            logger.warning("Ignoring overlapping approval request for %s", discord_user_id)
            return None

        try:
            user = self.get_user(discord_user_id)
            if user is None:
                user = await self.fetch_user(discord_user_id)
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not fetch Discord user %s for Gmail approval", discord_user_id)
            return None

        lines = ["🔐 **Gmail approval required**"]
        if request.message.strip():
            lines.extend(["", request.message.strip()])
        lines.extend(["", f"**{request.question}**", "", "Reply with a number:"])
        for index, choice in enumerate(request.choices, start=1):
            lines.append(f"{index}. {choice.label}")
        lines.extend(["", "Reply `cancel` to deny this action."])
        text = "\n".join(lines)

        loop = asyncio.get_running_loop()
        future: asyncio.Future[str | None] = loop.create_future()
        self._pending_confirmations[discord_user_id] = _PendingConfirmation(
            future=future,
            choices=request.choices,
        )
        try:
            for chunk in _chunk_message(text):
                await user.send(chunk)
            return await asyncio.wait_for(
                future,
                timeout=settings.gmail_approval_timeout_seconds,
            )
        except TimeoutError:
            logger.info("Gmail approval timed out for Discord user %s", discord_user_id)
            try:
                await user.send("⌛ Approval timed out. The Gmail action was cancelled.")
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Could not send Gmail approval timeout DM")
            return None
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not send Gmail approval DM to Discord user %s", discord_user_id)
            return None
        finally:
            self._pending_confirmations.pop(discord_user_id, None)

    async def handle_confirmation_reply(self, message: discord.Message, content: str) -> bool:
        pending = self._pending_confirmations.get(message.author.id)
        if pending is None or pending.future.done():
            return False
        assert isinstance(message.channel, discord.DMChannel)
        try:
            decision = parse_confirmation_reply(content, pending.choices)
        except ValueError:
            await message.channel.send(
                "Please reply with a number from the approval prompt, or `cancel`."
            )
            return True
        pending.future.set_result(decision)
        await message.channel.send(
            "Action cancelled." if decision is None else "Approval received."
        )
        return True

    async def _cancel_gmail_oauth(self) -> None:
        task = self._gmail_oauth_task
        self._gmail_oauth_task = None
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        login = self._gmail_oauth_login
        self._gmail_oauth_login = None
        if login is not None:
            await login.close()
        self._gmail_oauth_notifiers = []

    async def begin_gmail_oauth(
        self,
        discord_user_id: int,
        *,
        notifier: GmailOAuthNotifier | None = None,
    ) -> str:
        if not settings.gmail_enabled:
            raise GmailNotConfigured(
                "Gmail is disabled. Set GMAIL_ENABLED=true and restart the bot."
            )
        existing = self._gmail_oauth_login
        if (
            existing is not None
            and existing.authorization_url is not None
            and self._gmail_oauth_task is not None
            and not self._gmail_oauth_task.done()
        ):
            if notifier is not None:
                self._gmail_oauth_notifiers.append(notifier)
            return existing.authorization_url
        await self._cancel_gmail_oauth()
        login = GmailOAuthLogin(timeout_seconds=settings.gmail_oauth_timeout_seconds)
        authorization_url = await login.start()
        self._gmail_oauth_login = login
        self._gmail_oauth_notifiers = [notifier] if notifier is not None else []
        self._gmail_oauth_task = asyncio.create_task(
            self._finish_gmail_oauth(login, discord_user_id),
            name="gmail-oauth-login",
        )
        return authorization_url

    async def _finish_gmail_oauth(self, login: GmailOAuthLogin, discord_user_id: int) -> None:
        notifiers: list[GmailOAuthNotifier] = []
        try:
            result = await login.wait()
        finally:
            await login.close()
            if self._gmail_oauth_login is login:
                self._gmail_oauth_login = None
                self._gmail_oauth_task = None
                notifiers = self._gmail_oauth_notifiers
                self._gmail_oauth_notifiers = []

        message = _gmail_oauth_result_message(result)
        try:
            user = self.get_user(discord_user_id) or await self.fetch_user(discord_user_id)
            await user.send(message)
        except (discord.Forbidden, discord.HTTPException):
            logger.exception("Could not send Gmail OAuth result DM to %s", discord_user_id)
        for notify in notifiers:
            try:
                await notify(message)
            except Exception:
                logger.exception("Could not send Gmail OAuth confirmation to Discord chat")

    async def send_gmail_oauth_prompt(
        self,
        discord_user_id: int,
        *,
        channel: discord.DMChannel | discord.User | None = None,
    ) -> None:
        authorization_url = await self.begin_gmail_oauth(discord_user_id)
        minutes = max(1, settings.gmail_oauth_timeout_seconds // 60)
        text = (
            "🔐 **Connect Gmail**\n"
            "Click this link to authorize Gmail:\n"
            f"{authorization_url}\n\n"
            f"This link expires in {minutes} minutes. "
            "After Google redirects you back, I'll confirm here."
        )
        if channel is None:
            try:
                user = self.get_user(discord_user_id) or await self.fetch_user(discord_user_id)
            except (discord.Forbidden, discord.HTTPException):
                logger.exception("Could not fetch Discord user %s for Gmail OAuth", discord_user_id)
                raise
            channel = user
        await channel.send(text)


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

    async def prompt_gmail_oauth() -> None:
        await bot.send_gmail_oauth_prompt(interaction.user.id)

    try:
        answer = await assistant.answer(
            discord_user_id=str(interaction.user.id),
            conversation_id=conversation_id,
            user_message=message,
            confirm=partial(bot.request_confirmation, discord_user_id=interaction.user.id),
            on_gmail_auth_required=prompt_gmail_oauth,
        )
        await interaction.followup.send(answer[:1900], ephemeral=True)
    except Exception:
        logger.exception("Assistant request failed for Discord user %s", interaction.user.id)
        await interaction.followup.send(
            "I hit an error while processing that request. Please try again.",
            ephemeral=True,
        )


@bot.tree.command(name="connect_gmail", description="Get a link to connect your Gmail account.")
@app_commands.allowed_installs(guilds=True, users=True)
@app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)
async def connect_gmail(interaction: discord.Interaction) -> None:
    if not is_authorized(interaction.user.id):
        await interaction.response.send_message(
            "You are not authorized to use this assistant.", ephemeral=True
        )
        return

    async def send_confirmation(message: str) -> None:
        try:
            await interaction.followup.send(message, ephemeral=True)
        except discord.HTTPException:
            logger.exception(
                "Could not send Gmail OAuth confirmation follow-up for Discord user %s",
                interaction.user.id,
            )

    try:
        authorization_url = await bot.begin_gmail_oauth(
            interaction.user.id,
            notifier=send_confirmation,
        )
    except (GmailNotConfigured, GmailOAuthError) as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
        return
    except Exception:
        logger.exception("Could not start Gmail OAuth for Discord user %s", interaction.user.id)
        await interaction.response.send_message(
            "I could not start Gmail authorization. Please try again.", ephemeral=True
        )
        return

    minutes = max(1, settings.gmail_oauth_timeout_seconds // 60)
    await interaction.response.send_message(
        "🔐 **Connect Gmail**\n"
        f"Click this link to authorize Gmail:\n{authorization_url}\n\n"
        f"This link expires in {minutes} minutes. "
        "After Google redirects you back, I'll confirm here and in DM.",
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

    if await bot.handle_confirmation_reply(message, content):
        return

    channel = message.channel
    assert isinstance(channel, discord.DMChannel)
    conversation_id = f"discord:{channel.id}:{message.author.id}"

    async def prompt_gmail_oauth() -> None:
        await bot.send_gmail_oauth_prompt(message.author.id, channel=channel)

    try:
        async with channel.typing():
            answer = await assistant.answer(
                discord_user_id=str(message.author.id),
                conversation_id=conversation_id,
                user_message=content,
                confirm=partial(bot.request_confirmation, discord_user_id=message.author.id),
                on_gmail_auth_required=prompt_gmail_oauth,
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
    if settings.gmail_enabled and (
        not settings.gmail_oauth_client_id
        or not settings.gmail_oauth_client_secret.get_secret_value()
    ):
        raise RuntimeError(
            "Set GMAIL_OAUTH_CLIENT_ID and GMAIL_OAUTH_CLIENT_SECRET in your .env file, "
            "or set GMAIL_ENABLED=false."
        )
    bot.run(settings.discord_bot_token.get_secret_value(), log_handler=None)


if __name__ == "__main__":
    run()
