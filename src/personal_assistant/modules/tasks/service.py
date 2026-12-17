from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from personal_assistant.modules.reminders import reminder_service

from .models import Task, TaskSummaryRun, TaskUpdate
from .scheduling import compute_checkin_times
from .summary import format_daily_summary
from .views import TaskView

PRIORITIES = ("low", "medium", "high", "urgent")
ACTIVE_STATUSES = ("pending", "in_progress", "blocked")
STATUSES = ("pending", "in_progress", "blocked", "completed", "cancelled")


class TaskService:
    async def create(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        title: str,
        description: str,
        priority: str,
        owner: str,
        deadline: datetime,
        timezone: str,
    ) -> tuple[TaskView, int]:
        description = description.strip()
        if not description:
            raise ValueError("A task description is required.")
        if priority not in PRIORITIES:
            raise ValueError(f"Unknown priority: {priority}")
        title = self._clean_title(title, description)
        owner = owner.strip() or "me"
        deadline = self._normalize_deadline(deadline)

        task = Task(
            discord_user_id=discord_user_id,
            title=title,
            description=description,
            priority=priority,
            owner=owner,
            deadline=deadline,
            status="pending",
        )
        session.add(task)
        await session.flush()

        reminders_scheduled = await self._schedule_checkins(session, task, timezone)
        session.add(
            TaskUpdate(
                task_id=task.id,
                discord_user_id=discord_user_id,
                status="pending",
                note="Task created.",
            )
        )
        await session.commit()
        await session.refresh(task)
        return self._to_view(task), reminders_scheduled

    async def list_active(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        limit: int = 50,
    ) -> Sequence[TaskView]:
        result = await session.scalars(
            select(Task)
            .where(
                Task.discord_user_id == discord_user_id,
                Task.status.in_(ACTIVE_STATUSES),
            )
            .order_by(Task.deadline.asc())
            .limit(limit)
        )
        return [self._to_view(item) for item in result.all()]

    async def list_completed_today(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        timezone: ZoneInfo,
        now: datetime | None = None,
        limit: int = 50,
    ) -> Sequence[TaskView]:
        current = (now or datetime.now(UTC)).astimezone(timezone)
        start_local = current.replace(hour=0, minute=0, second=0, microsecond=0)
        end_local = start_local + timedelta(days=1)
        start = start_local.astimezone(UTC)
        end = end_local.astimezone(UTC)

        result = await session.scalars(
            select(Task)
            .where(
                Task.discord_user_id == discord_user_id,
                Task.status == "completed",
                Task.completed_at >= start,
                Task.completed_at < end,
            )
            .order_by(Task.completed_at.asc())
            .limit(limit)
        )
        return [self._to_view(item) for item in result.all()]

    async def update(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        task_id: uuid.UUID,
        status: str | None = None,
        priority: str | None = None,
        owner: str | None = None,
        deadline: datetime | None = None,
        note: str | None = None,
        timezone: str,
    ) -> TaskView:
        task = await self._get_model(session, discord_user_id=discord_user_id, task_id=task_id)

        if status is not None and status not in STATUSES:
            raise ValueError(f"Unknown task status: {status}")
        if priority is not None and priority not in PRIORITIES:
            raise ValueError(f"Unknown priority: {priority}")

        previous_priority = task.priority
        previous_status = task.status
        reschedule = False

        if deadline is not None:
            task.deadline = self._normalize_deadline(deadline)
            reschedule = True
        if priority is not None and priority != previous_priority:
            task.priority = priority
            reschedule = True
        if owner is not None:
            task.owner = owner.strip() or "me"

        new_status = status or task.status
        if new_status == "completed" and previous_status != "completed":
            brief = (note or task.brief or "").strip()
            if not brief:
                raise ValueError(
                    "Provide a brief summary when completing a task, or use complete_task."
                )
            task.brief = brief
            task.completed_at = datetime.now(UTC)
        elif new_status != "completed":
            task.completed_at = None
        task.status = new_status

        was_active = previous_status in ACTIVE_STATUSES
        is_active = new_status in ACTIVE_STATUSES
        if not is_active:
            await reminder_service.cancel_pending_for_task(
                session, discord_user_id=discord_user_id, task_id=task.id
            )
        elif reschedule or not was_active:
            await reminder_service.cancel_pending_for_task(
                session, discord_user_id=discord_user_id, task_id=task.id
            )
            await self._schedule_checkins(session, task, timezone)

        session.add(
            TaskUpdate(
                task_id=task.id,
                discord_user_id=discord_user_id,
                status=new_status,
                note=note,
            )
        )
        await session.commit()
        await session.refresh(task)
        return self._to_view(task)

    async def complete(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        task_id: uuid.UUID,
        brief: str,
        timezone: str,
    ) -> TaskView:
        task = await self._get_model(session, discord_user_id=discord_user_id, task_id=task_id)
        brief = brief.strip()
        if not brief:
            raise ValueError("A brief summary is required when completing a task.")

        task.status = "completed"
        task.brief = brief
        task.completed_at = datetime.now(UTC)
        await reminder_service.cancel_pending_for_task(
            session, discord_user_id=discord_user_id, task_id=task.id
        )
        session.add(
            TaskUpdate(
                task_id=task.id,
                discord_user_id=discord_user_id,
                status="completed",
                note=brief,
            )
        )
        await session.commit()
        await session.refresh(task)
        return self._to_view(task)

    async def build_daily_summary(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        timezone: ZoneInfo,
        now: datetime | None = None,
    ) -> str | None:
        current = now or datetime.now(UTC)
        active = await self.list_active(session, discord_user_id=discord_user_id)
        completed_today = await self.list_completed_today(
            session,
            discord_user_id=discord_user_id,
            timezone=timezone,
            now=current,
        )
        return format_daily_summary(
            active=active,
            completed_today=completed_today,
            timezone=timezone,
            now=current,
        )

    async def summary_already_sent(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        summary_date: date,
    ) -> bool:
        existing = await session.scalar(
            select(TaskSummaryRun.id).where(
                TaskSummaryRun.discord_user_id == discord_user_id,
                TaskSummaryRun.summary_date == summary_date,
            )
        )
        return existing is not None

    async def record_summary_run(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        summary_date: date,
    ) -> None:
        session.add(TaskSummaryRun(discord_user_id=discord_user_id, summary_date=summary_date))
        try:
            await session.commit()
        except IntegrityError:
            await session.rollback()

    async def _get_model(
        self,
        session: AsyncSession,
        *,
        discord_user_id: str,
        task_id: uuid.UUID,
    ) -> Task:
        task = await session.scalar(
            select(Task).where(
                Task.id == task_id,
                Task.discord_user_id == discord_user_id,
            )
        )
        if task is None:
            raise ValueError("No matching task was found.")
        return task

    async def _schedule_checkins(self, session: AsyncSession, task: Task, timezone: str) -> int:
        zone = ZoneInfo(timezone)
        slots = compute_checkin_times(
            now=datetime.now(UTC),
            deadline=task.deadline,
            priority=task.priority,
            timezone=zone,
        )
        title = self._reminder_title(task, zone)
        scheduled = 0
        for slot in slots:
            await reminder_service.create(
                session,
                discord_user_id=task.discord_user_id,
                title=title,
                scheduled_at=slot,
                timezone=timezone,
                task_id=task.id,
            )
            scheduled += 1
        return scheduled

    @staticmethod
    def _reminder_title(task: Task, timezone: ZoneInfo) -> str:
        deadline_local = task.deadline.astimezone(timezone)
        title = (
            f"Task check-in: {task.title} "
            f"({task.priority} priority, due {deadline_local.strftime('%d %b %I:%M %p')}). "
            "Reply with an update."
        )
        return title[:240]

    @staticmethod
    def _clean_title(title: str, description: str) -> str:
        cleaned = " ".join(title.split())
        if not cleaned:
            cleaned = " ".join(description.split())[:80]
        if not cleaned:
            raise ValueError("A task title is required.")
        return cleaned[:200]

    @staticmethod
    def _normalize_deadline(deadline: datetime) -> datetime:
        if deadline.tzinfo is None or deadline.utcoffset() is None:
            raise ValueError("The task deadline must include a timezone offset.")
        deadline = deadline.astimezone(UTC)
        if deadline <= datetime.now(UTC):
            raise ValueError("Task deadlines must be in the future.")
        return deadline

    @staticmethod
    def _to_view(task: Task) -> TaskView:
        return TaskView(
            id=task.id,
            discord_user_id=task.discord_user_id,
            title=task.title,
            description=task.description,
            priority=task.priority,
            owner=task.owner,
            deadline=task.deadline,
            status=task.status,
            brief=task.brief,
            completed_at=task.completed_at,
            created_at=task.created_at,
            updated_at=task.updated_at,
        )


task_service = TaskService()
