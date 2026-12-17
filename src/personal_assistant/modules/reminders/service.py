from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from .models import Reminder


@dataclass(frozen=True, slots=True)
class ReminderView:
    id: uuid.UUID
    discord_user_id: str
    task_id: uuid.UUID | None
    title: str
    scheduled_at: datetime
    timezone: str
    status: str


class ReminderService:
    MAX_ATTEMPTS = 5

    async def create(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        title: str,
        scheduled_at: datetime,
        timezone: str,
        task_id: uuid.UUID | None = None,
    ) -> ReminderView:
        title = title.strip()
        if not title:
            raise ValueError("A reminder title is required.")
        if len(title) > 240:
            raise ValueError("Reminder titles must be 240 characters or fewer.")
        if scheduled_at.tzinfo is None or scheduled_at.utcoffset() is None:
            raise ValueError("The reminder time must include a timezone offset.")

        scheduled_at = scheduled_at.astimezone(UTC)
        if scheduled_at <= datetime.now(UTC):
            raise ValueError("That time is in the past. Please choose a future time.")

        reminder = Reminder(
            discord_user_id=discord_user_id,
            task_id=task_id,
            title=title,
            scheduled_at=scheduled_at,
            timezone=timezone,
            status="pending",
        )
        session.add(reminder)
        await session.commit()
        await session.refresh(reminder)
        return self._to_view(reminder)

    async def list_pending(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        limit: int = 20,
    ) -> Sequence[ReminderView]:
        result = await session.scalars(
            select(Reminder)
            .where(
                Reminder.discord_user_id == discord_user_id,
                Reminder.status == "pending",
            )
            .order_by(Reminder.scheduled_at.asc())
            .limit(limit)
        )
        return [self._to_view(item) for item in result.all()]

    async def cancel(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        reminder_id: uuid.UUID,
    ) -> bool:
        reminder = await session.scalar(
            select(Reminder).where(
                Reminder.id == reminder_id,
                Reminder.discord_user_id == discord_user_id,
                Reminder.status == "pending",
            )
        )
        if reminder is None:
            return False

        reminder.status = "cancelled"
        await session.commit()
        return True

    async def cancel_pending_for_task(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        task_id: uuid.UUID,
    ) -> int:
        result = await session.execute(
            update(Reminder)
            .where(
                Reminder.discord_user_id == discord_user_id,
                Reminder.task_id == task_id,
                Reminder.status == "pending",
            )
            .values(status="cancelled")
        )
        await session.commit()
        return result.rowcount or 0

    async def claim_due(
        self,
        session: AsyncSession,
        *,
        limit: int = 25,
    ) -> list[ReminderView]:
        now = datetime.now(UTC)
        due_at = func.coalesce(Reminder.next_attempt_at, Reminder.scheduled_at)
        async with session.begin():
            result = await session.scalars(
                select(Reminder)
                .where(
                    Reminder.status == "pending",
                    due_at <= now,
                )
                .order_by(due_at.asc())
                .limit(limit)
                .with_for_update(skip_locked=True)
            )
            reminders = list(result.all())
            for reminder in reminders:
                reminder.status = "sending"
                reminder.claimed_at = now
            return [self._to_view(item) for item in reminders]

    async def mark_delivered(self, session: AsyncSession, reminder_id: uuid.UUID) -> None:
        reminder = await session.get(Reminder, reminder_id)
        if reminder is None:
            return
        reminder.status = "delivered"
        reminder.sent_at = datetime.now(UTC)
        reminder.claimed_at = None
        reminder.next_attempt_at = None
        reminder.last_error = None
        await session.commit()

    async def mark_failed(
        self,
        session: AsyncSession,
        reminder_id: uuid.UUID,
        error: str,
    ) -> None:
        reminder = await session.get(Reminder, reminder_id)
        if reminder is None:
            return

        reminder.attempt_count += 1
        reminder.claimed_at = None
        reminder.last_error = error[:2000]
        if reminder.attempt_count >= self.MAX_ATTEMPTS:
            reminder.status = "failed"
            reminder.next_attempt_at = None
        else:
            reminder.status = "pending"
            delay_minutes = min(2**reminder.attempt_count, 30)
            reminder.next_attempt_at = datetime.now(UTC) + timedelta(minutes=delay_minutes)
        await session.commit()

    async def recover_stale_claims(
        self,
        session: AsyncSession,
        *,
        stale_after: timedelta = timedelta(minutes=5),
    ) -> int:
        cutoff = datetime.now(UTC) - stale_after
        result = await session.scalars(
            select(Reminder).where(
                Reminder.status == "sending",
                Reminder.claimed_at < cutoff,
            )
        )
        reminders = list(result.all())
        for reminder in reminders:
            reminder.status = "pending"
            reminder.claimed_at = None
            reminder.next_attempt_at = datetime.now(UTC)
            reminder.last_error = "Recovered after an interrupted delivery attempt."
        await session.commit()
        return len(reminders)

    @staticmethod
    def _to_view(reminder: Reminder) -> ReminderView:
        return ReminderView(
            id=reminder.id,
            discord_user_id=reminder.discord_user_id,
            task_id=reminder.task_id,
            title=reminder.title,
            scheduled_at=reminder.scheduled_at,
            timezone=reminder.timezone,
            status=reminder.status,
        )


reminder_service = ReminderService()
