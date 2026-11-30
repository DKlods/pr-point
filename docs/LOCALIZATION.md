# PR Point — Localization (Phase 0)

**Status:** Approved localization design — catalogs implemented  
**Date:** 19 November 2026  
**Canonical source:** [`PR_Point_Technical_Specification_v1.1_EN.md`](../PR_Point_Technical_Specification_v1.1_EN.md)  
**Implementation state (30 November 2026):** RU/EN gettext catalogs, aiogram I18n wiring, locale normalization, and a Telegram-fallback resolver exist since Phase 1; Phase 3 adds database-backed locale preference, the ReplyKeyboard action registry, and localized registration/menu/profile copy. Phase 6 adds localized categories, cards, screenshot submission, review, and error states for reaction, bot-action, Web App, and Premium Boost tasks. Locale completeness and placeholder parity run in tests; the Redis locale cache and the dedicated `scripts/check_locales.py` static checker are not implemented.

---

## 1. Policy

- Technical documentation, code identifiers, database identifiers, API contracts, log event codes, and AI instructions are **English**.
- User-facing product copy is **Russian (`ru`) and English (`en`)** from the first release.
- `ru` is the fallback/default locale unless the owner changes the setting.
- Future locales must be addable without changing business logic, database domain models, financial rules, or task verifiers.
- Advertiser-authored content is **not** silently translated. Its `content_locale` is stored and shown as authored.

---

## 2. Locale resolution

Precedence:

1. `users.locale` — the saved preference/source of truth.
2. On first registration only: supported Telegram `from_user.language_code`.
3. Configured fallback (`ru`).

Rules:

- Once a locale is saved, it remains authoritative. A later Telegram language change does not overwrite it.
- A manual language change sets `users.locale` and `locale_source='manual'` and always wins.
- A first-registration Telegram match sets `locale_source='telegram'`.
- Fallback sets `locale_source='fallback'`.
- Unsupported/absent Telegram language falls back to `ru`; do not guess from country, script, or username.
- The language selector is available in My Account at any time.
- Switching locale mid-FSM preserves all form data and re-renders the current screen.

### 2.1 Locale source enum

| Source | Meaning |
|---|---|
| `telegram` | Detected from Telegram `language_code` at first registration |
| `manual` | Explicitly selected by the user |
| `fallback` | No supported Telegram language; default used |

---

## 3. Implementation choice

Use **aiogram I18n + GNU gettext + Babel**:

```python
from aiogram.utils.i18n import I18n, gettext as _, lazy_gettext as __

i18n = I18n(path="locales", default_locale="ru", domain="messages")
```

- `aiogram.utils.i18n` is built on Python `gettext` and Babel.
- `Babel` is installed as an aiogram `i18n` extra dependency or pinned directly.
- `.po` files are the translator-facing format; `.mo` files are compiled and loaded at runtime.
- `.pot` is the extraction template.

Do not introduce a second localization mechanism (Fluent, custom JSON, etc.) without a recorded decision.

---

## 4. Message ID convention

### 4.1 Semantic keys, not English sentences

PR Point uses **stable semantic message IDs as gettext `msgid` values**:

```python
await message.answer(_("menu.earn"))
await message.answer(_("task.subscribe_channel.title"))
await message.answer(_("tasks.count.one", "tasks.count.many", count))
```

Catalog (`locales/en/LC_MESSAGES/messages.po`):

```po
msgid "menu.earn"
msgstr "💰 Earn"

msgid "task.subscribe_channel.title"
msgstr "Subscribe to Channel"

msgid "tasks.count.one"
msgid_plural "tasks.count.many"
msgstr[0] "{count} task"
msgstr[1] "{count} tasks"
```

Catalog (`locales/ru/LC_MESSAGES/messages.po`):

```po
msgid "menu.earn"
msgstr "💰 Заработать"

msgid "task.subscribe_channel.title"
msgstr "Подписка на канал"

msgid "tasks.count.one"
msgid_plural "tasks.count.many"
msgstr[0] "{count} задание"
msgstr[1] "{count} задания"
msgstr[2] "{count} заданий"
```

Why:

- Changing English copy does not change the key or break Russian translations.
- Keys are language-neutral and reviewable.
- No handler contains user-facing prose.
- Callback data and action IDs stay independent.

Every key must be a literal in source so Babel can extract it. Do not build keys dynamically from variables; use a static mapping table for dynamic cases.

### 4.2 Key naming

Use lowercase dot-separated namespaces:

```text
menu.*
common.*
validation.*
task.*
task_type.*
campaign.*
cheque.*
payment.*
account.*
referral.*
level.*
moderation.*
support.*
admin.*
notification.*
error.*
```

Plural keys use `.one` / `.many` msgids (gettext supplies the actual plural forms per locale).

### 4.3 Placeholders

- Use named placeholders: `{name}`, `{count}`, `{amount}`, `{date}`.
- Never concatenate translated fragments to form a sentence.
- Never use f-strings as translation keys.
- Escape user-authored/HTML content at render time (`aiogram.html.quote` or entities).
- Validate placeholder parity between `en` and `ru`; a translation missing `{amount}` is a CI failure.

### 4.4 What is not a message key

- Callback data.
- Database enum values.
- Log event codes.
- Internal error class names.
- Advertiser content.
- Proper names/brand names that must not be translated (allowlist).

---

## 5. Catalog structure

```text
locales/
  messages.pot
  ru/LC_MESSAGES/messages.po
  ru/LC_MESSAGES/messages.mo
  en/LC_MESSAGES/messages.po
  en/LC_MESSAGES/messages.mo
```

Commands (development/CI):

```bash
# Extract keys from source
pybabel extract -k _:1,1t -k _:1,2 -k __ --input-dirs=src/pr_point -o locales/messages.pot

# Initialize a new locale
pybabel init -i locales/messages.pot -d locales -D messages -l ru
pybabel init -i locales/messages.pot -d locales -D messages -l en

# Update catalogs after key changes
pybabel update -d locales -D messages -i locales/messages.pot

# Compile
pybabel compile -d locales -D messages
```

`uv run` prefixes are used in CI so the pinned Babel version is used. `.mo` files are build artifacts but are committed or produced in the Docker build; the release process must guarantee they match the `.po` files.

---

## 6. Middleware and context

### 6.1 Update pipeline

```text
Update
  -> dedupe/update guard
  -> user resolution (create/update, role, status)
  -> locale resolution (Redis cache -> PostgreSQL -> Telegram -> fallback)
  -> I18n context binding
  -> rate limit
  -> role/status guard
  -> router/handler
```

The user-resolution middleware runs before the I18n binding so the saved `users.locale` is available. A custom `I18nMiddleware` implements `get_locale(event, data)` using the resolved user context.

### 6.2 Cache

- Redis key: `locale:user:{telegram_id}` with a bounded TTL.
- On miss, read `users.locale` from PostgreSQL and repopulate.
- Manual change updates PostgreSQL and the cache atomically enough: DB first, then cache invalidation/set. If cache update fails, the next update re-reads DB; do not fail the user action.
- Redis loss only causes extra DB reads; locale truth remains PostgreSQL.

### 6.3 Locale for non-user events

| Event | Locale source |
|---|---|
| Private message/callback | `from_user` → `users.locale` |
| Group message/callback | `from_user` → `users.locale` |
| `channel_post` (auto task) | No user; no end-user message. Owner notification uses owner's locale snapshot. |
| `my_chat_member` | Campaign owner's locale for owner notifications |
| Payment update | Order user's locale |
| Worker notification | `notification_outbox.locale` snapshot |

For channel posts, never send a localized message into the channel unless the product explicitly supports it; default is owner notification only.

---

## 7. ReplyKeyboard action registry

ReplyKeyboard sends **text**, not callback data. A translated label must be mapped centrally to a stable action ID.

### 7.1 Registry

At startup, build for each supported locale:

```text
localized label -> stable action ID
```

Example:

| Locale | Label | Action ID |
|---|---|---|
| `ru` | 💰 Заработать | `menu.earn` |
| `en` | 💰 Earn | `menu.earn` |
| `ru` | 📢 Рекламировать | `menu.advertise` |
| `en` | 📢 Advertise | `menu.advertise` |

Rules:

- Every main-menu label comes from a message key.
- Labels must be unique per locale. Duplicate labels are a startup failure.
- A middleware normalizes incoming text to an action ID before routing.
- Handlers listen for the action ID, never for a raw translated string.
- No `F.text == "Заработать"` or `F.text == "Earn"` comparisons.
- InlineKeyboard buttons use callback data with stable action IDs, not labels.

### 7.2 Action ID format

```text
menu.earn
menu.advertise
menu.cheques
menu.account
menu.mandatory_subscriptions
menu.statistics
menu.useful_links
menu.instructions
action.task.open
action.task.check
action.task.confirm_view
action.task.send_screenshot
action.task.hide
action.task.report
action.campaign.pause
...
```

Action IDs are language-neutral and stable across releases.

---

## 8. Pluralization

Use gettext plural forms through aiogram's `_()` alias:

```python
text = _("tasks.count.one", "tasks.count.many", count).format(count=count)
```

Rules:

- Russian has three plural forms: one, few, many.
- English has two: one, other.
- Do not implement `if count == 1` manually.
- Do not concatenate a number and a noun from separate translations.
- Validate plural form counts in CI.
- Test values: 1, 2, 5, 11, 21, 22, 25, 101, 111.

---

## 9. Formatting

- Use Babel for locale-aware number/date/time formatting.
- Store timestamps in UTC (`TIMESTAMPTZ`).
- Display UTC by default and label it; Telegram does not provide a trustworthy timezone. A future user-selected timezone is a separate feature.
- Format Points with locale-aware grouping, then append the localized unit label:
  - English: `1,250 Points`
  - Russian: `1 250 Поинтов` (or the approved Russian form; do not hardcode grammar in handlers)
- Country names use Babel territory names for the active locale.
- Stars are formatted as integers with the localized "Stars" label.
- Never format money with floats.

---

## 10. User-generated content

- Store `content_locale` on campaigns/tasks.
- Show a localized label such as "Author's language: Russian" / "Язык автора: русский".
- Do not machine-translate advertiser instructions in v1.
- Do not silently rewrite advertiser text.
- Escape/validate advertiser content before rendering.
- A future translation feature must show original/translated toggle and preserve the original.

---

## 11. Notifications and errors

### 11.1 Notifications

`notification_outbox` stores:

- `template_key` (semantic message key);
- `params` (safe values, no secrets);
- `locale` snapshot;
- `idempotency_key`.

Render at send time with the snapshot locale. If the user changed locale after the event, the notification still uses the event-time locale; a new event uses the new locale. This avoids mixed-language notifications for a single transaction.

### 11.2 Errors

- Domain errors have stable codes.
- A central error mapper maps code -> message key -> localized text.
- Never show raw exceptions, SQL errors, Telegram error text, or stack traces.
- Validation errors identify the field and expected range in localized copy.
- Financial errors never reveal internal balances of other users.

---

## 12. Localization CI checks

CI must fail when:

1. A key in `locales/messages.pot` is missing in `ru` or `en`.
2. A translated string is empty.
3. Placeholder sets differ between source and translation.
4. A plural entry has the wrong number of forms for its locale.
5. A ReplyKeyboard label has no action ID mapping.
6. Two labels in the same locale map to different actions (duplicate label).
7. A user-visible hardcoded string appears in designated presentation modules without an allowlist entry.
8. Callback data contains translated text or user-facing labels.
9. `.mo` files are missing or older than their `.po` source.
10. A handler compares `F.text` to a translated literal.

Suggested implementation:

- `scripts/check_locales.py` (planned, not implemented) parses `.po`/`.pot` with Babel/`polib` or Python `gettext`.
- Ruff custom rule or a grep-based allowlist check for hardcoded strings.
- Pytest tests for locale resolution, action registry, plural forms, and mid-FSM switching.
- CI job runs after `uv sync --frozen`.

Allowlist examples: brand name "PR Point", "Telegram", "Stars", protocol codes, emoji-only labels.

---

## 13. Adding a future locale

1. Create `locales/<locale>/LC_MESSAGES/`.
2. Extract keys to `messages.pot`.
3. Initialize/translate the `.po`.
4. Compile `.mo`.
5. Add the locale to supported-locale configuration.
6. Add keyboards/action registry entries if the menu copy changes.
7. Run completeness, placeholder, plural, keyboard, and flow tests.
8. Enable it in the language selector.

No business handler, database schema, financial rule, or task verifier changes.

---

## 14. Locale switch mid-FSM

Example: user is creating a campaign and changes language on the preview screen.

Required behavior:

- Update `users.locale` and cache.
- Keep FSM data unchanged (IDs/enums/numbers, not translated labels).
- Re-render the current screen in the new locale.
- Keep the same step, validation state, and draft values.
- Do not create a new attempt/reservation or duplicate a message.
- Do not lose typed advertiser content; it is user-authored and remains as entered.

If the FSM stored a translated label (forbidden), the switch would corrupt the flow. The action registry and language-neutral FSM data prevent this.

---

## 15. Localization acceptance checklist

- [x] RU/EN from launch; `ru` fallback.
- [x] Resolution order and `locale_source` defined.
- [x] aiogram I18n + gettext/Babel chosen.
- [x] Semantic message IDs defined.
- [x] Catalog structure and commands defined.
- [x] Middleware/cache design defined.
- [x] ReplyKeyboard action registry defined.
- [x] Plural and formatting rules defined.
- [x] Content locale policy defined.
- [x] CI checks defined.
- [x] Mid-FSM switch behavior defined.
- [x] Catalogs, middleware, and the action registry (Phase 3); the Redis cache and `check_locales.py` remain planned.
