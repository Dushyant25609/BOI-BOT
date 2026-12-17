from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from zoneinfo import ZoneInfo

from .views import TaskView


def format_daily_summary(
    *,
    active: Sequence[TaskView],
    completed_today: Sequence[TaskView],
    timezone: ZoneInfo,
    now: datetime,
) -> str | None:
    """Build the two-section daily task summary, or None when there is nothing to report."""
    if not active and not completed_today:
        return None

    local_now = now.astimezone(timezone)
    lines = [f"**Daily task summary — {local_now.strftime('%a %d %b %Y')}**", ""]

    lines.append("**Active tasks**")
    if active:
        for task in active:
            deadline_local = task.deadline.astimezone(timezone)
            line = (
                f"• **{task.title}** — {task.status.replace('_', ' ')}, "
                f"{task.priority} priority, owner: {task.owner}, "
                f"due {deadline_local.strftime('%d %b %I:%M %p')}"
            )
            if task.deadline < now:
                line += " ⚠️ overdue"
            lines.append(line)
    else:
        lines.append("_No active tasks._")

    lines.append("")
    lines.append("**Completed today**")
    if completed_today:
        for task in completed_today:
            lines.append(f"• **{task.title}** — {task.brief or 'No brief provided.'}")
    else:
        lines.append("_No tasks completed today._")

    return "\n".join(lines)
