# PR Point — Deployment (Phase 1)

**Status:** Phase 1 infrastructure skeleton  
**Date:** 19 November 2026  
**Scope:** local and single-host deployment of the bot, worker, PostgreSQL, and Redis. Production hardening (TLS termination, managed PostgreSQL, backup automation, secret manager, observability stack) is deliberately out of scope for this phase.

---

## 1. Supported runtime

| Component | Pinned version |
|---|---|
| Python | 3.14.10 |
| uv | 0.13.9 |
| PostgreSQL | 18.7 |
| Redis | 8.10.3 |
| Docker Engine | 29.9.3 (verified) |
| Docker Compose | v5.7.0 (verified) |

The application refuses to run on a different Python minor version (`requires-python = "==3.14.*"`). `uv` downloads and pins the interpreter; the host interpreter is not used.

Images are pinned by digest:

```text
python:3.14.10-slim@sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f
postgres:18.7@sha256:2ea8630df176ad090ec92136dee850397c5af8781e4bcf2e4162593691c61bbc
redis:8.10.3@sha256:1f88291b4c57bdf249f02eb085a8669889b2d2954e91d4de5118a5da6b78dd53
```

---

## 2. Environment variables

Copy `.env.example` to `.env`. Never commit `.env`.

| Variable | Required by | Default | Notes |
|---|---|---|---|
| `ENVIRONMENT` | both | `development` | `development`, `test`, or `production` |
| `BOT_TOKEN` | bot | — | Real token from @BotFather; validated as `<digits>:<secret>` |
| `DATABASE_URL` | both | local DSN | Must use `postgresql+asyncpg://` |
| `REDIS_URL` | both | local DSN | Must use `redis://` or `rediss://` |
| `LOG_LEVEL` | both | `INFO` | `CRITICAL`…`DEBUG` |
| `LOG_JSON` | both | `true` | JSON logs in production; text for interactive debugging |
| `DEFAULT_LOCALE` | both | `ru` | Must be listed in `SUPPORTED_LOCALES` |
| `SUPPORTED_LOCALES` | both | `ru,en` | Comma-separated; only `ru`/`en` accepted in Phase 1 |
| `DB_POOL_SIZE` | both | `5` | 1–50 |
| `DB_MAX_OVERFLOW` | both | `5` | 0–50 |
| `DB_POOL_TIMEOUT_SECONDS` | both | `10` | > 0 |
| `REDIS_MAX_CONNECTIONS` | both | `20` | 1–200 |
| `STARTUP_TIMEOUT_SECONDS` | both | `10` | Connect/read timeout |
| `POLLING_TIMEOUT_SECONDS` | bot | `10` | Telegram long-poll timeout |
| `WORKER_HEARTBEAT_SECONDS` | worker | `10` | Heartbeat interval |
| `WORKER_HEARTBEAT_TTL_SECONDS` | worker | `30` | Redis key expiry |
| `HEALTH_HOST` | bot | `127.0.0.1` | Compose sets `0.0.0.0` |
| `HEALTH_PORT` | bot | `8080` | Must be free on the host/container |
| `VIEW_CONFIRM_SECRET` | bot | — | Required in production; at least 32 characters; signs timed view-post callbacks |
| `CHEQUE_SECRET` | bot | — | Version-0 cheque key; at least 32 characters. Required in production unless `CHEQUE_KEYS` supplies the active version. Keep while version-0 cheques are outstanding. |
| `CHEQUE_KEYS` | bot | `{}` | JSON map of retained non-zero key versions, for example `{"1":"<32+ chars>"}`. Never commit real values. |
| `CHEQUE_ACTIVE_KEY_VERSION` | bot | `0` | Version used for new cheques; must exist in `CHEQUE_SECRET` or `CHEQUE_KEYS`. Existing rows keep their stored version. |
| `RATE_LIMIT_CHEQUE_CLAIM_PER_MINUTE` | bot | `10` | Per-user cheque claim attempts; Redis unavailable fails closed. Per-hour/per-cheque buckets are not implemented. |
| `RATE_LIMIT_MANDATORY_VERIFY_PER_MINUTE` | bot | `10` | Participant subscription checks; separate from Earn and cheque buckets. |
| `RATE_LIMIT_MANDATORY_ADD_PER_MINUTE` | bot | `5` | Owner add-chat attempts. |
| `RATE_LIMIT_MANDATORY_CHECK_PER_MINUTE` | bot | `10` | Owner access checks. |
| `RATE_LIMIT_MANDATORY_CONFIG_PER_MINUTE` | bot | `20` | Owner item/config mutations. |
| `RATE_LIMIT_MANDATORY_CALLBACK_PER_MINUTE` | bot | `60` | Mandatory-subscription callback spam guard. |
| `MANDATORY_GLOBAL_CONFIG_ID` | bot | unset | Optional platform-wide gate. Must reference an active config owned by a trusted `admin` with at least one required item. Unset keeps the gate disabled. |

Secrets are parsed as `SecretStr`. `Settings.safe_summary()`, the JSON formatter, and configuration errors never print a token or DSN password. Validation errors are rendered without pydantic's `input_value`.

---

## 3. Local development

```powershell
uv python install 3.14.10
uv sync --frozen --all-extras
Copy-Item .env.example .env
docker compose up -d postgres redis
uv run pr-point-bot --check
uv run pytest -q
```

On Linux/macOS use `cp .env.example .env` instead of `Copy-Item`.

Live PostgreSQL/Redis tests are skipped unless test URLs are exported:

```powershell
$env:PR_POINT_TEST_DATABASE_URL="postgresql+asyncpg://prpoint:prpoint@127.0.0.1:15432/prpoint_test"
$env:PR_POINT_TEST_REDIS_URL="redis://127.0.0.1:16379/15"
uv run pytest -q
```

The published ports above are an example. Compose does not publish ports by default; use an uncommitted override or `docker compose exec`.

---

## 4. Docker Compose

### 4.1 Dependency-only stack

```bash
docker compose up -d
docker compose ps
docker compose down
```

Starts `postgres` and `redis` with health checks and named volumes. Useful for tests and for running the app from the host with `uv`.

### 4.2 Full stack

```bash
cp .env.example .env
# edit .env and set a real BOT_TOKEN
docker compose --profile app up -d --build
docker compose ps
docker compose logs -f bot worker
docker compose down
```

The `app` profile contains `bot` and `worker`. They are not started by default because the bot must never poll with a placeholder token.

Both app containers:

- run as the non-root `prpoint` user (UID/GID 1001);
- wait for PostgreSQL and Redis to become healthy;
- use `stop_grace_period: 30s` and exit cleanly on `SIGTERM`;
- restart with `unless-stopped` after crashes (an invalid token is a configuration error and exits `3` rather than looping silently).

### 4.3 PostgreSQL 18 volume path

PostgreSQL 18+ images require the volume at `/var/lib/postgresql`, not `/var/lib/postgresql/data`. The Compose file already uses the correct path. Changing it produces the image's "unused mount/volume" error at startup.

### 4.4 First start checklist

```bash
docker compose --profile app ps
docker compose --profile app exec postgres pg_isready -U prpoint
docker compose --profile app exec redis redis-cli ping
docker compose --profile app logs --tail 50 bot
```

Successful bot startup logs `bot.authenticated bot_id=…` followed by `health.started`. The worker logs `worker.started` and `worker.heartbeat`.

---

## 5. Health and shutdown

| Probe | URL / check | Healthy when |
|---|---|---|
| Bot liveness | `http://<host>:8080/healthz` | HTTP 200 |
| Bot readiness | `http://<host>:8080/readyz` | HTTP 200; PostgreSQL and Redis reachable |
| Bot container | Compose healthcheck | `/readyz` returns 200 |
| Worker container | Compose healthcheck | `pr_point:worker:heartbeat` exists in Redis |
| PostgreSQL | `pg_isready` | Server accepts connections |
| Redis | `redis-cli ping` | `PONG` |

Readiness returns HTTP 503 with per-dependency status when a probe fails; the process stays alive so Docker can report the failure instead of killing it.

Shutdown order on `SIGTERM`:

1. Polling (bot) or the heartbeat loop (worker) stops accepting new work.
2. In-flight update tasks drain (aiogram default behavior).
3. The health server stops, then the bot session, SQLAlchemy engine, and Redis client close.
4. The process exits `0`.

`docker stop` waits up to 30 seconds before sending `SIGKILL`.

---

## 6. Verification commands

```bash
# Configuration and wiring, no network calls
uv run pr-point-bot --check
uv run pr-point-worker --check

# Quality gates
uv run ruff check .
uv run ruff format --check .
uv run pytest -q

# Compose validity without starting containers
docker compose config --quiet
docker compose --profile app config --quiet

# Compose lifecycle
docker compose up -d
docker compose restart
docker compose down
```

Exit codes for the entry points:

| Code | Meaning |
|---|---|
| `0` | Success / graceful shutdown |
| `1` | Unexpected error |
| `2` | Invalid or missing configuration (including `BOT_TOKEN`) |
| `3` | Telegram rejected the token |
| `4` | PostgreSQL or Redis unreachable at startup |
| `130` | Interactive `Ctrl+C` |

---

## 7. Logs

JSON lines on stdout with fields `ts`, `level`, `logger`, `event`, and optional correlation IDs. The formatter redacts:

- bot tokens (`<digits>:<secret>`);
- URL passwords (`user:***@host`);
- private invite links (`https://t.me/+…`, `joinchat/…`);
- cheque payloads (`start=cheque_…`);
- Telegram `initData` hashes.

Redaction applies to exception text as well. Application logs must never include tokens, invite links, cheque payloads, or personal data beyond an internal ID.

Docker log rotation is not configured in Phase 1; configure the daemon or an external collector before production.

---

## 8. Backups and data

Named volumes: `pr-point_pgdata`, `pr-point_redisdata`.

```bash
# Logical backup
docker compose exec -T postgres pg_dump -U prpoint -Fc prpoint > prpoint.dump

# Restore into an empty database
docker compose exec -T postgres pg_restore -U prpoint -d prpoint --clean --if-exists < prpoint.dump
```

Redis holds FSM state, caches, rate limits, and worker locks. It is not a source of truth for Points or payments; losing it is recoverable and must never corrupt financial state.

Phase 2 adds the initial Alembic revision. Apply migrations before starting the
application:

```bash
export DATABASE_URL=postgresql+asyncpg://prpoint:prpoint@postgres:5432/prpoint
uv run alembic upgrade head
```

`alembic upgrade head` creates all 38 approved tables, native enum types, ledger
triggers, six system wallet accounts, five levels, and the `economy.*` settings.
It is idempotent only in the sense of Alembic's version table: re-running it on a
current database is a no-op; migrating a non-empty unmanaged database is not
supported.

Downgrade to an empty schema is supported (`uv run alembic downgrade base`) and is
exercised by the migration test.

---

## 9. CI

`.github/workflows/ci.yml` runs on Python 3.14.10 with pinned PostgreSQL 18.7 and Redis 8.10.3 services:

1. `uv lock --check`
2. `uv sync --frozen --all-extras`
3. catalog compilation with `pybabel`
4. `ruff check`, `ruff format --check`
5. `pytest -q` with live PostgreSQL/Redis smoke tests enabled

A lockfile change without a matching commit fails the first step.

---

## 10. Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| Exit `2`, `BOT_TOKEN is not set` | No token in environment/`.env` | Set a real token; placeholders are rejected |
| Exit `3`, `Telegram rejected BOT_TOKEN` | Revoked/invalid token | Issue a new token in @BotFather |
| Exit `4`, dependency unreachable | PostgreSQL/Redis down or wrong URL | `docker compose ps`; check service names and DSN |
| Bot unhealthy, `/readyz` 503 | One dependency down | Inspect `checks` in the response and dependency logs |
| PostgreSQL restarts on start | Volume mounted at `/var/lib/postgresql/data` | Mount `/var/lib/postgresql` (PostgreSQL 18+) |
| `address already in use` for `HEALTH_PORT` | Another process uses 8080 | Set `HEALTH_PORT` or stop the other process |
| `greenlet` import error | `sqlalchemy` installed without the `asyncio` extra | `uv sync --frozen --all-extras` |
| Locale key returns itself | `.mo` missing/stale | `uv run pybabel compile -d src/pr_point/locales -D messages` |

---

## 11. Security notes for this phase

- No secrets are committed; `.env` and common key formats are ignored.
- Containers run as a non-root user.
- PostgreSQL and Redis are not exposed on the host by default.
- The bot does not start without a validated token.
- Health endpoints expose only status and dependency names, no configuration or secrets.
- `LOG_JSON=true` is the production default; JSON is parsed by log collectors rather than evaluated.

Production checklist before public launch: TLS termination, managed database with point-in-time recovery, external secret storage, log retention, alerting on readiness and exit codes, and resource limits on all services.
