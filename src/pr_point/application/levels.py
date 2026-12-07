"""Data-driven level lookup and atomic user-level assignment.

Levels live in the ``levels`` table. No threshold or formula is hardcoded here;
changing a row changes the progression for future settlements without rewriting
historical completions.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.infrastructure.db.models.identity import Level, User


async def level_at_or_below(session: AsyncSession, completed_tasks: int) -> Level | None:
    """Return the highest active level whose threshold the user has reached."""
    return (
        await session.execute(
            select(Level)
            .where(
                Level.is_active.is_(True),
                Level.threshold_completed_tasks <= completed_tasks,
            )
            .order_by(Level.threshold_completed_tasks.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def next_level_above(session: AsyncSession, completed_tasks: int) -> Level | None:
    """Return the next active level above the user's completed-task count."""
    return (
        await session.execute(
            select(Level)
            .where(
                Level.is_active.is_(True),
                Level.threshold_completed_tasks > completed_tasks,
            )
            .order_by(Level.threshold_completed_tasks.asc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def refresh_user_level(session: AsyncSession, user: User) -> Level | None:
    """Assign ``users.current_level_id`` from the current completed count.

    The caller must hold the user row lock when this runs inside settlement so
    two concurrent completions cannot interleave the counter and level update.
    """
    level = await level_at_or_below(session, user.completed_tasks_count)
    user.current_level_id = level.id if level is not None else None
    return level
