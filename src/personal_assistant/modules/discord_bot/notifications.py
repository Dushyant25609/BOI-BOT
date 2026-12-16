from __future__ import annotations

from zoneinfo import ZoneInfo

import discord

from personal_assistant.modules.reminders import ReminderView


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
