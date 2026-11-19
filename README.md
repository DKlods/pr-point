# PR Point

Telegram bot for earn tasks, advertising campaigns, an internal Points economy,
cheques, and Telegram Stars top-ups.

This repository is at **Phase 1: repository and infrastructure skeleton**. It
contains configuration, logging, process entry points, localization plumbing,
Docker Compose for local PostgreSQL/Redis, and smoke tests. It intentionally
contains **no business logic** yet: no wallet, tasks, campaigns, cheques,
payments, referrals, moderation, or admin workflows.

- Canonical requirements: [`PR_Point_Technical_Specification_v1.1_EN.md`](PR_Point_Technical_Specification_v1.1_EN.md)
- Architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)
- Economy and ledger: [`docs/ECONOMY.md`](docs/ECONOMY.md)
- Data model: [`docs/DATA_MODEL.md`](docs/DATA_MODEL.md)
- Deployment: [`docs/DEPLOYMENT.md`](docs/DEPLOYMENT.md)
- Progress: [`PROGRESS.md`](PROGRESS.md)

## Requirements

- Python **3.14.10** (managed by `uv`)
- `uv` **0.13.9**
- Docker with Compose v2 for local PostgreSQL and Redis
- Git

The host system Python is not used. `uv` downloads and pins 3.14.10.

## Quick start

### Windows PowerShell

```powershell
uv python install 3.14.10
uv sync --frozen --all-extras
Copy-Item .env.example .env
docker compose up -d postgres redis
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

### Linux / macOS

```bash
uv python install 3.14.10
uv sync --frozen --all-extras
cp .env.example .env
docker compose up -d postgres redis
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
```

## Running the processes

The bot refuses to start without a valid `BOT_TOKEN`; it never polls with a
placeholder.

```bash
uv run pr-point-bot
uv run pr-point-worker
```

With Docker Compose (requires a real `BOT_TOKEN` in `.env`):

```bash
cp .env.example .env   # then edit BOT_TOKEN
docker compose --profile app up --build
docker compose down
```

Without `--profile app`, Compose starts only PostgreSQL and Redis. This keeps
dependency-only workflows (tests, local tools) from starting a bot process
that has no valid token.

PostgreSQL and Redis are not published to the host by default; they are
reachable only on the internal Compose network. For local tooling, use
`docker compose exec` or add a temporary override file that is not committed.

## Health checks

The bot serves two endpoints on `HEALTH_PORT` (default `8080`):

| Endpoint | Meaning |
|---|---|
| `/healthz` | Liveness: the process and HTTP server are running |
| `/readyz` | Readiness: PostgreSQL and Redis both answer `PING`/`SELECT 1` |

Compose polls readiness for the bot and a Redis heartbeat key for the worker.
Both processes handle `SIGTERM` and stop within the 30-second grace period.

## Configuration validation without network access

```bash
uv run pr-point-bot --check
uv run pr-point-worker --check
uv run pr-point-bot --version
```

`--check` validates settings, locale catalogs, and wiring, then exits without
polling or connecting. Exit codes: `0` success, `2` configuration error,
`3` Telegram rejected the token, `4` PostgreSQL/Redis unreachable, `1`
unexpected error.


## Configuration

All settings are environment variables; see [`.env.example`](.env.example).
Secrets are read as `SecretStr`, redacted in logs, and never committed.

`BOT_TOKEN` is required only by the bot process. Missing or malformed tokens
produce a clear, non-secret error and a non-zero exit.

## Quality gates

```bash
uv sync --frozen --all-extras
uv run ruff check .
uv run ruff format --check .
uv run pytest -q
```

PostgreSQL/Redis smoke tests are skipped with a clear message when
`PR_POINT_TEST_DATABASE_URL` / `PR_POINT_TEST_REDIS_URL` are absent. They are
not replaced with fake passing tests.

## Phase boundary

Phase 1 stops at infrastructure. Phase 2 adds database models, migrations, and
the wallet/ledger service. Do not add business handlers before that phase is
approved.
