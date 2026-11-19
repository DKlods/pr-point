from __future__ import annotations

from dataclasses import dataclass

import pytest
from aiohttp import ClientSession, ClientTimeout

from pr_point.core.config import Settings
from pr_point.core.health import HealthServer


@dataclass
class Probe:
    error: Exception | None = None

    async def ping(self) -> None:
        if self.error is not None:
            raise self.error


def make_server(port: int, db: Probe, redis: Probe) -> HealthServer:
    settings = Settings(
        _env_file=None,
        health_host="127.0.0.1",
        health_port=port,
    )
    return HealthServer(settings, db, redis)  # type: ignore[arg-type]


async def test_liveness_and_readiness_ok(free_port: int) -> None:
    server = make_server(free_port, Probe(), Probe())
    await server.start()
    try:
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            live = await session.get(f"http://127.0.0.1:{free_port}/healthz")
            assert live.status == 200
            assert (await live.json())["status"] == "ok"

            ready = await session.get(f"http://127.0.0.1:{free_port}/readyz")
            assert ready.status == 200
            body = await ready.json()
            assert body["checks"] == {"postgres": "ok", "redis": "ok"}
    finally:
        await server.stop()


async def test_readiness_reports_dependency_failure(free_port: int) -> None:
    server = make_server(free_port, Probe(), Probe(RuntimeError("redis down")))
    await server.start()
    try:
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            ready = await session.get(f"http://127.0.0.1:{free_port}/readyz")
            assert ready.status == 503
            body = await ready.json()
            assert body["status"] == "unavailable"
            assert body["checks"]["postgres"] == "ok"
            assert body["checks"]["redis"] == "error: RuntimeError"
    finally:
        await server.stop()


async def test_stop_is_idempotent(free_port: int) -> None:
    server = make_server(free_port, Probe(), Probe())
    await server.start()
    await server.stop()
    await server.stop()


@pytest.mark.parametrize("path", ["/healthz", "/readyz"])
async def test_unknown_method_is_not_served(free_port: int, path: str) -> None:
    server = make_server(free_port, Probe(), Probe())
    await server.start()
    try:
        async with ClientSession(timeout=ClientTimeout(total=5)) as session:
            response = await session.post(f"http://127.0.0.1:{free_port}{path}")
            assert response.status == 405
    finally:
        await server.stop()
