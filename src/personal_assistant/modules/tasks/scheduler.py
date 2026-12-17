from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable, Iterable
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from personal_assistant.db.session import SessionFactory

from .service import task_service

logger = logging.getLogger(__name__)

SummaryNotifier = Callable[[str, str], Awaitable[None]]
WaitUntilReady = Callable[[], Awaitable[None]]
IsClosed = Callable[[], bool]

SUMMARY_HOUR = 17
SUMMARY_MINUTE = 30
MAX_SLEEP_SECONDS = 1800
MIN_SLEEP_SECONDS = 30


async def run_daily_task_summary(
    notify: SummaryNotifier,
    *,
    discord_user_ids: Iterable[str],
    timezone_name: str,
    wait_until_ready: WaitUntilReady | None = None,
    is_closed: IsClosed | None = None,
) -> None:
    """Send the two-section task summary at 17:30 local time, once per day."""
    user_ids = tuple(discord_user_ids)
    timezone = ZoneInfo(timezone_name)
    logger.info("Task summary scheduler started for %s user(s)", len(user_ids))

    if wait_until_ready is not None:
        await wait_until_ready()

    while is_closed is None or not is_closed():
        now = datetime.now(timezone)
        target = now.replace(hour=SUMMARY_HOUR, minute=SUMMARY_MINUTE, second=0, microsecond=0)
        if now >= target:
            try:
                await _send_due_summaries(notify, user_ids, timezone, now)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Task summary dispatch failed")
            target = (now + timedelta(days=1)).replace(
                hour=SUMMARY_HOUR,
                minute=SUMMARY_MINUTE,
                second=0,
                microsecond=0,
            )

        delay = (target - datetime.now(timezone)).total_seconds()
        await asyncio.sleep(max(MIN_SLEEP_SECONDS, min(delay, MAX_SLEEP_SECONDS)))


async def _send_due_summaries(
    notify: SummaryNotifier,
    user_ids: tuple[str, ...],
    timezone: ZoneInfo,
    now: datetime,
) -> None:
    today = now.date()
    for user_id in user_ids:
        try:
            async with SessionFactory() as session:
                if await task_service.summary_already_sent(
                    session, discord_user_id=user_id, summary_date=today
                ):
                    continue
                summary = await task_service.build_daily_summary(
                    session,
                    discord_user_id=user_id,
                    timezone=timezone,
                    now=now.astimezone(UTC),
                )

            if summary is not None:
                await notify(user_id, summary)

            async with SessionFactory() as session:
                await task_service.record_summary_run(
                    session, discord_user_id=user_id, summary_date=today
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Task summary delivery failed for user %s", user_id)
