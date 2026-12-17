from __future__ import annotations

from zoneinfo import ZoneInfo

import discord

from personal_assistant.modules.reminders import ReminderView


def _split_message(text: str, limit: int = 1900) -> list[str]:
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


async def send_reminder_dm(bot: discord.Client, reminder: ReminderView) -> None:
    user = bot.get_user(int(reminder.discord_user_id))
    if user is None:
        user = await bot.fetch_user(int(reminder.discord_user_id))

    local_time = reminder.scheduled_at.astimezone(ZoneInfo(reminder.timezone))
    message = (
        "⏰ **Your reminder**\n"
        f"{reminder.title}\n"
        f"Scheduled for: {local_time.strftime('%d %b %Y, %I:%M %p %Z')}"
    )
    await user.send(message)


async def send_task_summary_dm(bot: discord.Client, discord_user_id: str, message: str) -> None:
    user = bot.get_user(int(discord_user_id))
    if user is None:
        user = await bot.fetch_user(int(discord_user_id))
    for chunk in _split_message(message):
        await user.send(chunk)
