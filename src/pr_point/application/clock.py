"""Authoritative time for attempt, confirmation, settlement, and expiry decisions.

PostgreSQL is the source of truth. ``clock_timestamp()`` is used instead of SQL
``now()`` because the latter returns transaction start time; settlement and
expiry run after row locks inside a transaction, so the real wall clock at that
point is the correct value.

Tests inject a fixed clock explicitly. Production wiring does not pass a clock,
so no caller can provide an arbitrary timestamp.
"""

from __future__ import annotations

from datetime import datetime
from typing import Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession


class Clock(Protocol):
    async def now(self, session: AsyncSession) -> datetime: ...


class DatabaseClock:
    """Read the authoritative PostgreSQL wall-clock time."""

    async def now(self, session: AsyncSession) -> datetime:
        return (await session.execute(select(func.clock_timestamp()))).scalar_one()
