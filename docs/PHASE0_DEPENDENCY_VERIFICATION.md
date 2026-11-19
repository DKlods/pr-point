# PR Point — Phase 0 Dependency and Environment Verification

**Status:** Completed for Phase 0 — owner review pending  
**Verification date:** 19 November 2026  
**Verified by:** actual package install, import test, and live PostgreSQL/Redis/aiogram FSM test  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state:** No `pyproject.toml`, lockfile, or application code exists yet. These pins become the Phase 1 baseline.

---

## 1. Verification method

The local host runs Windows with Python 3.15.0 installed, no `uv`, and no Git. To verify the *actual* target runtime instead of the host interpreter, all checks ran inside Docker:

1. **Import/compatibility test** in `python:3.14.10-slim`:
   - install the exact pins below with `pip`;
   - import every runtime/test dependency;
   - assert aiogram reports Bot API `10.4`;
   - assert pydantic is `2.14.x`;
   - construct `I18n`, `RedisStorage`, `AiohttpSession`;
   - import the exact Telegram types used by the design (`Message`, `ChatMemberRestricted`, `MessageReactionUpdated`).
2. **Live integration test** with real services:
   - `postgres:18.7`;
   - `redis:8.10.3`;
   - SQLAlchemy async engine query (`select version()`, `select 1`);
   - raw `asyncpg` connection and `show server_version`;
   - redis-py `INFO server`;
   - aiogram `RedisStorage` `set_state`/`get_state`/`set_data`/`get_data` against a real Redis database.

Both tests exited successfully (`IMPORT_CHECK_OK`, `LIVE_CHECK_OK`). Temporary containers and the temporary network were removed afterward. Unrelated containers (`referral-bot-*`) were not touched.

Reproduction scripts are preserved outside the repository, in the Approved temp directory:

```text
C:\Users\dklod\AppData\Local\Temp\opencode\prpoint-phase0\requirements.txt
C:\Users\dklod\AppData\Local\Temp\opencode\prpoint-phase0\import_check.py
C:\Users\dklod\AppData\Local\Temp\opencode\prpoint-phase0\live_check.py
```

They are verification artifacts, not production code. Phase 1 should re-create them as CI smoke tests under `tests/` or `scripts/`.

---

## 2. Verified runtime versions

| Component | Verified version | Notes |
|---|---|---|
| Python | **3.14.10** | Target runtime; spec requires 3.14.x |
| aiogram | **3.32.0** | `__api_version__ == "10.4"` |
| Telegram Bot API | **10.4** | Matches aiogram declaration and official changelog |
| pydantic | **2.14.3** | aiogram requires `>=2.7,<2.15` |
| pydantic-settings | **2.16.3** | Compatible with pydantic 2.14.3 |
| SQLAlchemy | **2.1.9** | asyncio extra |
| asyncpg | **0.32.0** | Supports Python 3.14 |
| Alembic | **1.20.1** | SQLAlchemy 2.x compatible |
| redis-py (client) | **7.4.1** | aiogram extra pins `redis<8` |
| Redis server | **8.10.3** | Current stable server used in the live test |
| FastAPI | **0.165.0** | Later phase (Web App/integrations) |
| uvicorn | **0.54.0** | Later phase |
| Babel | **2.18.0** | gettext extraction/compilation and formatting |
| pytest | **9.2.0** | Test runner |
| pytest-asyncio | **1.5.0** | Async tests |
| httpx | **0.28.1** | HTTP client / test transport |
| uv | **0.13.9** | Planned package/environment manager |
| Ruff | **0.17.5** | Planned lint/format tool |
| mypy | **2.4.1** | Optional type check |
| PostgreSQL | **18.7** | Current stable minor |
| cryptography | **50.0.2** (planned) | AES-GCM for cheque code encryption, Phase 2 |

`cryptography`, `Ruff`, and `mypy` were not part of the runtime import test because they are not required for Phase 0 behavior. They must be verified in Phase 1 when `pyproject.toml` is created.

---

## 3. Exact pinned requirements used in the runtime test

```text
aiogram==3.32.0
pydantic==2.14.3
aiohttp==3.14.5
aiofiles==25.1.0
magic-filter==1.0.12
typing-extensions==4.16.0
SQLAlchemy[asyncio]==2.1.9
asyncpg==0.32.0
alembic==1.20.1
redis==7.4.1
pydantic-settings==2.16.3
fastapi==0.165.0
uvicorn==0.54.0
Babel==2.18.0
pytest==9.2.0
pytest-asyncio==1.5.0
httpx==0.28.1
```

Transitive pins observed and compatible:

- aiogram 3.32.0 constrains `pydantic>=2.7,<2.15` and `aiohttp<3.15`; pydantic 2.14.3 and aiohttp 3.14.5 satisfy both.
- aiogram's optional `redis` extra constrains `redis[hiredis]<8,>=6.2.0`; therefore install aiogram **core** plus `redis==7.4.1`, not `aiogram[redis]`.
- FastAPI 0.165.0 pulls `opentelemetry-api`; accepted, no telemetry backend required.

The full transitive set must be captured in `uv.lock` in Phase 1. Do not hand-maintain transitive pins in documentation after that.

---

## 4. Test output record

Import test (abridged):

```text
python 3.14.10
aiogram 3.32.0 bot_api 10.4
pydantic 2.14.3
sqlalchemy 2.1.9
asyncpg 0.32.0
alembic 1.20.1
redis 7.4.1
fastapi 0.165.0
babel 2.18.0
IMPORT_CHECK_OK
```

Live test (abridged):

```text
postgres: PostgreSQL 18.7 ...
asyncpg: 18.7
redis: 8.10.3
aiogram RedisStorage: OK
LIVE_CHECK_OK
```

Assertions that passed:

- `aiogram.__api_version__ == "10.4"`
- `pydantic.VERSION.startswith("2.14.")`
- `I18n(path="locales", default_locale="en")` constructs
- `gettext` / `lazy_gettext` are callable
- `RedisStorage.from_url(...)` constructs
- `AiohttpSession`, `create_async_engine`, `AsyncSession`, `BaseSettings` are callable/importable
- `Message`, `ChatMemberRestricted`, `MessageReactionUpdated` import
- SQLAlchemy async engine executes against PostgreSQL 18.7
- `asyncpg` connects and reports server version
- redis-py reports server version 8.10.3
- aiogram FSM state/data round-trips through real Redis

This is sufficient to prove the runtime stack is internally compatible. It is **not** a performance, load, or security test.

---

## 5. Container image digests

Verified on 19 November 2026:

| Image | Digest |
|---|---|
| `python:3.14.10-slim` | `sha256:9aaa474097d094040649f2162a627c0049b408f52138d980916788d80f04802f` |
| `postgres:18.7` | `sha256:2ea8630df176ad090ec92136dee850397c5af8781e4bcf2e4162593691c61bbc` |
| `redis:8.10.3` | `sha256:1f88291b4c57bdf249f02eb085a8669889b2d2954e91d4de5118a5da6b78dd53` |

Rules:

- Production `docker-compose`/deployment files pin by digest, not floating tag.
- Re-verify digests at the start of Phase 1 and before launch; update deliberately with a test run.
- Platform-specific digests (e.g. `linux/amd64` vs `linux/arm64` manifest lists) must be resolved by the deployment target in Phase 1.

---

## 6. Telegram capability verification record

Facts checked directly against official sources on 19 November 2026:

| Fact | Verified | Consequence |
|---|---|---|
| Bot API 10.4 is current | Yes | aiogram 3.32.0 matches |
| `getChatMember` guaranteed for other users only if bot is chat admin | Yes | Publication gate for channel/group tasks |
| `message_reaction` requires bot admin + explicit `allowed_updates`; not sent for bot reactions; anonymous uses `message_reaction_count` | Yes | Automatic reaction mode only when personal update matches |
| `getUserChatBoosts` requires admin rights | Yes | Boost task needs admin or manual mode |
| No `getChatHistory` for arbitrary channels | Yes | Auto tasks use `channel_post` only; old posts need manual link |
| `channel_post` / `edited_channel_post` are the supported post updates | Yes | Auto-task ingestion design |
| Stars: `XTR`, empty provider token, exactly one price item | Yes | Invoice builder contract |
| `pre_checkout_query` must be answered within 10 seconds | Yes | Fast validation path, no heavy work |
| Credit only on `successful_payment`; store `telegram_payment_charge_id` | Yes | Payment state machine |
| `refundStarPayment(user_id, charge_id)` exists | Yes | Refund flow |
| `/paysupport` is required for digital goods | Yes | Support flow |
| Deep-link start payload max 64 chars, charset `A-Za-z0-9_-` | Yes | Cheque code 39 chars fits |
| `initData` HMAC-SHA256 with secret `HMAC_SHA256(bot_token, "WebAppData")`; check `auth_date` | Yes | Web App verifier contract |
| Broadcast guidance: ~1 msg/s per chat, 20/min per group, ~30/s bulk | Yes | Outbox throttling |
| `update_id` may be chosen randomly after a week of inactivity | Yes | Domain idempotency is primary |

Details and implications are in `docs/TELEGRAM_LIMITATIONS.md`.

---

## 7. Environment gaps and Phase 1 prerequisites

Observed on the host:

| Item | State | Phase 1 action |
|---|---|---|
| Git | Not on PATH; workspace is not a repo | Install Git; `git init`; add `.gitignore`, `.gitattributes` |
| uv | Not installed | Install uv 0.13.9; create `pyproject.toml`; `uv lock` |
| Host Python | 3.15.0 | Do not use for the app; use uv-managed 3.14.10 or Docker |
| Docker | Available | Use for PostgreSQL/Redis and reproducible test runs |
| Local PostgreSQL/Redis | Not assumed | Use Docker Compose services |

No application code, migrations, `pyproject.toml`, `uv.lock`, `Dockerfile`, or `compose.yaml` has been created in Phase 0.

---

## 8. Acceptance checklist

- [x] Python 3.14.10 runtime verified by actual install/import.
- [x] aiogram 3.32.0 / Bot API 10.4 verified.
- [x] All required runtime dependencies import successfully together.
- [x] PostgreSQL 18.7 verified with SQLAlchemy async and asyncpg.
- [x] Redis 8.10.3 verified with redis-py and aiogram `RedisStorage`.
- [x] Container image digests recorded.
- [x] Telegram capability facts checked against official documentation.
- [x] Version conflicts (pydantic upper bound, redis<8 extra) identified with resolutions.
- [x] Environment gaps recorded with Phase 1 actions.
- [ ] `pyproject.toml` + `uv.lock` with the full transitive graph (Phase 1).
- [ ] CI smoke test running the same import/live checks (Phase 1).
- [ ] Load/soak test (pre-launch).
