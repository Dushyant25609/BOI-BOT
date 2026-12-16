from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import timedelta

from personal_assistant.db.session import SessionFactory

from .service import ReminderView, reminder_service

logger = logging.getLogger(__name__)

ReminderNotifier = Callable[[ReminderView], Awaitable[None]]
WaitUntilReady = Callable[[], Awaitable[None]]
IsClosed = Callable[[], bool]


async def _deliver_one(notify: ReminderNotifier, reminder: ReminderView) -> None:
    try:
        await notify(reminder)

        async with SessionFactory() as session:
            await reminder_service.mark_delivered(session, reminder.id)
    except Exception as exc:  # Discord/network errors are retried by the dispatcher.
        logger.exception("Reminder delivery failed: %s", reminder.id)
        async with SessionFactory() as session:
            await reminder_service.mark_failed(session, reminder.id, str(exc))


async def run_reminder_dispatcher(
    notify: ReminderNotifier,
    *,
    wait_until_ready: WaitUntilReady | None = None,
    is_closed: IsClosed | None = None,
    interval_seconds: int = 10,
) -> None:
    logger.info("Reminder dispatcher started")
    if wait_until_ready is not None:
        await wait_until_ready()

    while is_closed is None or not is_closed():
        try:
            async with SessionFactory() as session:
                recovered = await reminder_service.recover_stale_claims(
                    session, stale_after=timedelta(minutes=5)
                )
                if recovered:
                    logger.warning("Recovered %s stale reminder deliveries", recovered)
                due_reminders = await reminder_service.claim_due(session)

            for reminder in due_reminders:
                await _deliver_one(notify, reminder)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Reminder dispatcher iteration failed")

        await asyncio.sleep(interval_seconds)
