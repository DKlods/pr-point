# PR Point

Telegram bot for earn tasks, advertising campaigns, an internal Points economy,
cheques, and Telegram Stars top-ups.

This repository is at **Phase 10: Telegram Stars top-ups and refunds**. It contains the bot entry points, PostgreSQL/Redis infrastructure, the wallet ledger, Earn task workflows, advertiser campaigns, cheques, the account/referral/levels surface, and Stars top-ups with refunds and fee waivers. Admin/support tooling, mandatory subscription checks, auto tasks, retention enforcement, and release hardening are not implemented yet. See [`PROGRESS.md`](PROGRESS.md) for the authoritative phase status.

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

`VIEW_CONFIRM_SECRET` (at least 32 characters) signs timed view-post
confirmation callbacks and is required when `ENVIRONMENT=production`. Without
it, view-post tasks cannot start and confirmation fails closed. Timed
confirmation is not proof that a post was read.

`CHEQUE_SECRET` (at least 32 characters, key version 0) derives the original
cheque lookup digest, AES-GCM ciphertext, and claim-token keys. Additional
retained versions are supplied through the JSON `CHEQUE_KEYS` map and selected
for new cheques with `CHEQUE_ACTIVE_KEY_VERSION`. Production requires either
`CHEQUE_SECRET` or a matching active entry in `CHEQUE_KEYS`. Version 0 remains
valid for already-issued cheques, and each cheque row records the version that
made it. See [`docs/SECURITY.md`](docs/SECURITY.md) for rotation and safe
retirement. `RATE_LIMIT_CHEQUE_CLAIM_PER_MINUTE` (default `10`) limits claim
attempts per user.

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

## Database and financial ledger

The schema is managed by Alembic and lives entirely in PostgreSQL. Apply it with:

```bash
export DATABASE_URL=postgresql+asyncpg://prpoint:prpoint@127.0.0.1:5432/prpoint
uv run alembic upgrade head
uv run alembic downgrade base   # only against disposable data
```

The initial revision creates 38 tables, native enums, the deferred double-entry
ledger triggers, append-only audit protection, six system wallet accounts, five
levels, and the `economy.*` settings.

Money is integer Points and moves only through `WalletLedgerService`:

```python
from pr_point.domain.ledger import EntrySpec
from pr_point.infrastructure.db.ledger import WalletLedgerService
from pr_point.infrastructure.db.unit_of_work import UnitOfWork

async with UnitOfWork(session_factory) as uow:
    await WalletLedgerService(uow.session).post(
        operation_type=LedgerOperationType.ATTEMPT_SETTLE,
        idempotency_key="task_attempt_settlement:123",
        reference_type="task_attempt",
        reference_id=123,
        description_code="task.settlement",
        entries=(
            EntrySpec(account_id=attempt_escrow_id, amount=-100),
            EntrySpec(account_id=performer_id, amount=90),
            EntrySpec(account_id=fee_revenue_id, amount=10),
        ),
    )
```

Rules enforced by PostgreSQL, not only by Python: at least two non-zero entries,
zero sum, one currency, posted rows immutable, spendable balances non-negative,
`referral_expense <= 0`. Repeating an idempotency key returns the original
transaction; reusing it with a different entry plan raises
`IdempotencyConflictError`.

## Phase boundary

Phase 2 stops after the database foundation and financial ledger. Phase 3 adds
users, `/start`, RU/EN handlers, and the basic account screen. No campaign,
cheque, Stars, referral, or admin workflow exists yet.
