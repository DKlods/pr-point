"""Unit of work: one application service call owns one transaction."""

from __future__ import annotations

from types import TracebackType

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker


class UnitOfWork:
    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self.session: AsyncSession

    async def __aenter__(self) -> UnitOfWork:
        self.session = self._session_factory()
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        try:
            if exc_type is None or getattr(exc, "commit_on_raise", False):
                # A fail-closed validation may persist a durable anomaly/review
                # transition and still reject the operation by raising. Only
                # exceptions explicitly marked ``commit_on_raise`` commit; all
                # other failures keep the normal rollback contract.
                await self.session.commit()
            else:
                await self.session.rollback()
        except BaseException:
            await self.session.rollback()
            raise
        finally:
            await self.session.close()
