"""Minimal HTTP health endpoints.

Liveness (``/healthz``) proves the process is running. Readiness
(``/readyz``) additionally pings PostgreSQL and Redis. Docker Compose uses
readiness so a container is not reported healthy while its dependencies are
unreachable.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from aiohttp import web

if TYPE_CHECKING:
    from pr_point.core.config import Settings
    from pr_point.infrastructure.db import Database
    from pr_point.infrastructure.redis import RedisClient

logger = logging.getLogger(__name__)


class HealthServer:
    """Owns the aiohttp application used only for health probes."""

    def __init__(
        self,
        settings: Settings,
        database: Database,
        redis_client: RedisClient,
    ) -> None:
        self._host = settings.health_host
        self._port = settings.health_port
        self._database = database
        self._redis = redis_client
        self._runner: web.AppRunner | None = None

    async def _liveness(self, request: web.Request) -> web.Response:
        return web.json_response({"status": "ok", "checks": {"process": "ok"}})

    async def _readiness(self, request: web.Request) -> web.Response:
        checks: dict[str, str] = {}
        healthy = True
        for name, probe in (("postgres", self._database.ping), ("redis", self._redis.ping)):
            try:
                await probe()
            except Exception as exc:
                checks[name] = f"error: {type(exc).__name__}"
                healthy = False
            else:
                checks[name] = "ok"
        return web.json_response(
            {"status": "ok" if healthy else "unavailable", "checks": checks},
            status=200 if healthy else 503,
        )

    async def start(self) -> None:
        app = web.Application()
        app.router.add_get("/healthz", self._liveness)
        app.router.add_get("/readyz", self._readiness)
        self._runner = web.AppRunner(app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self._host, self._port)
        await site.start()
        logger.info("health.started host=%s port=%s", self._host, self._port)

    async def stop(self) -> None:
        if self._runner is not None:
            await self._runner.cleanup()
            self._runner = None
            logger.info("health.stopped")
