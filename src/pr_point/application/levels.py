"""Data-driven level lookup, assignment, and the Levels & Benefits read model.

Levels live in the ``levels`` table. No threshold or formula is hardcoded here;
changing a row changes the progression for future settlements without rewriting
historical completions. The display model resolves each level through its
configured ``name_message_key`` and ``description_message_key`` so custom codes
work without a code whitelist.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from pr_point.infrastructure.db.models.identity import Level, User


@dataclass(frozen=True, slots=True)
class LevelView:
    code: str
    name_key: str
    description_key: str
    threshold: int
    sort_order: int
    benefits: object
    is_current: bool
    is_next: bool


@dataclass(frozen=True, slots=True)
class LevelsView:
    levels: list[LevelView]
    current_code: str | None
    current_name_key: str | None
    next_code: str | None
    next_name_key: str | None
    next_threshold: int | None
    completed_tasks: int
    remaining_to_next: int | None
    progress_percent: int | None
    is_max: bool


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


async def list_active_levels(session: AsyncSession) -> list[Level]:
    """Return every active level in display order."""
    return list(
        (
            await session.execute(
                select(Level)
                .where(Level.is_active.is_(True))
                .order_by(
                    Level.sort_order.asc(),
                    Level.threshold_completed_tasks.asc(),
                    Level.id.asc(),
                )
            )
        )
        .scalars()
        .all()
    )


def resolve_level_state(
    levels: list[Level],
    completed_tasks: int,
    current_level_id: int | None,
) -> tuple[Level | None, Level | None]:
    """Resolve the current and next active level from the loaded level list.

    The persisted ``users.current_level_id`` wins when it points at an active
    level. Otherwise the highest reached threshold is used, which keeps legacy
    rows and deactivated levels coherent without rewriting history.
    """
    current = next((level for level in levels if level.id == current_level_id), None)
    if current is None:
        current = max(
            (level for level in levels if level.threshold_completed_tasks <= completed_tasks),
            key=lambda level: level.threshold_completed_tasks,
            default=None,
        )
    next_level = min(
        (level for level in levels if level.threshold_completed_tasks > completed_tasks),
        key=lambda level: level.threshold_completed_tasks,
        default=None,
    )
    return current, next_level


async def get_levels_view(session: AsyncSession, user: User) -> LevelsView:
    """Build the localized-key display model for the Levels & Benefits screen."""
    levels = await list_active_levels(session)
    current, next_level = resolve_level_state(
        levels, user.completed_tasks_count, user.current_level_id
    )
    completed = user.completed_tasks_count

    if next_level is None:
        remaining = None
        progress = 100 if current is not None else 0
    else:
        remaining = max(0, next_level.threshold_completed_tasks - completed)
        if current is None:
            progress = 0
        else:
            span = next_level.threshold_completed_tasks - current.threshold_completed_tasks
            progress = (
                100
                if span <= 0
                else max(
                    0,
                    min(
                        100,
                        (completed - current.threshold_completed_tasks) * 100 // span,
                    ),
                )
            )

    return LevelsView(
        levels=[
            LevelView(
                code=level.code,
                name_key=level.name_message_key,
                description_key=level.description_message_key,
                threshold=level.threshold_completed_tasks,
                sort_order=level.sort_order,
                benefits=level.benefits,
                is_current=current is not None and level.id == current.id,
                is_next=next_level is not None and level.id == next_level.id,
            )
            for level in levels
        ],
        current_code=current.code if current else None,
        current_name_key=current.name_message_key if current else None,
        next_code=next_level.code if next_level else None,
        next_name_key=next_level.name_message_key if next_level else None,
        next_threshold=next_level.threshold_completed_tasks if next_level else None,
        completed_tasks=completed,
        remaining_to_next=remaining,
        progress_percent=progress,
        is_max=current is not None and next_level is None,
    )


async def refresh_user_level(session: AsyncSession, user: User) -> Level | None:
    """Assign ``users.current_level_id`` from the current completed count.

    The caller must hold the user row lock when this runs inside settlement so
    two concurrent completions cannot interleave the counter and level update.
    """
    level = await level_at_or_below(session, user.completed_tasks_count)
    user.current_level_id = level.id if level is not None else None
    return level
