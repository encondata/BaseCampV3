# Test Inbox Switch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A developer-only switch in System Config that sends every outgoing email to one test inbox.

**Architecture:** A new `email` section in the existing `system_config` store. The notification worker reads it just before each send and swaps the recipient and subject; the outbox row keeps the real ones. A new Email tab in the portal edits it through `GET`/`PUT /system/config/email`.

**Tech Stack:** FastAPI, SQLAlchemy async, Pydantic v2, pytest; React + TypeScript, vitest.

**Spec:** docs/superpowers/specs/2026-12-28-email-test-inbox-design.md

## Global Constraints

- American English in all copy, comments and docs. Plain words in the UI.
- Permission on both routes: `require_permission("devtools", "change")`.
- Subject while on: `[To: <real address>] <original subject>`, exactly.
- Fail closed: if the setting cannot be read, or is on with a blank address, the real person must not get the email.
- The delivery log's `detail` never carries an email address (existing rule in `notifications/delivery_log.py`).
- `email_outbox.to_address` and `email_outbox.subject` are never rewritten.
- No migration, no environment variable, no Sirdar change.
- Never commit `api/src/serversherpa/_dev_reload.py`, `api/.venv` or `portal/node_modules` (both are symlinks here).
- API tests: run from `api/` with `SS_TEST_DB=serversherpa_test_email_inbox .venv/bin/python -m pytest <files> -q`, in the foreground.
- Portal checks: run from `portal/` with `npx vitest run <files>` and `npx tsc -b --noEmit` (or the project's own typecheck script if it differs).

## Review Focus

1. Email already queued when the switch is turned on: goes to the test inbox (Task 1 test).
2. Switch on with a blank stored address: skipped, never sent to the real person (Task 1 test).
3. A retry after a failed send, with the switch flipped in between: the setting is read again, and the subject is never prefixed twice (Task 1 test).
4. Turning the switch off while an invalid address is typed in the box: it still turns off (Task 2 test).
5. A failed save: the switch shows the saved state, not the clicked one (Task 2 test).

---

### Task 1: API setting and delivery

**Files:**
- Create: `api/src/serversherpa/mail/test_inbox.py`
- Create: `api/tests/test_email_config_api.py`
- Modify: `api/src/serversherpa/system/config_store.py` (DEFAULTS)
- Modify: `api/src/serversherpa/mail/delivery.py` (`_deliver`)
- Modify: `api/src/serversherpa/api/schemas.py` (after `LabelSettingsIn`)
- Modify: `api/src/serversherpa/api/routes/system.py` (after the logging config routes; module docstring)
- Test: `api/tests/test_mail_delivery.py`

**Interfaces:**
- Produces:
  - `config_store.DEFAULTS["email"] = {"test_inbox_enabled": False, "test_inbox_address": ""}`
  - `mail.test_inbox.SECTION = "email"`
  - `mail.test_inbox.TestInbox` — frozen dataclass, `enabled: bool`, `address: str`. Set `__test__ = False` on it so pytest never collects it.
  - `async mail.test_inbox.read_test_inbox(db: AsyncSession) -> TestInbox` (address stripped)
  - `mail.test_inbox.redirected_subject(to_address: str, subject: str) -> str`
  - `GET /system/config/email` and `PUT /system/config/email`, both answering `{"test_inbox_enabled": bool, "test_inbox_address": str}`
  - `PUT` takes both keys, both required, no extras. A bad address answers 422 with detail `{"code": "invalid_email_config", "fields": {"test_inbox_address": "<message>"}}`
  - delivery log: `email_sent` detail gains `"test_inbox": true` only when redirected; new skip reason `test_inbox_no_address`

- [ ] **Step 1: Write the failing delivery tests** in `api/tests/test_mail_delivery.py`, using the file's `_queue`, `_get`, `_logs`, `FakeSend`, `_assert_dropped`. Add a helper `_test_inbox(enabled, address)` that upserts the `SystemConfig` row for section `email` in its own session and commits.

  - `test_test_inbox_gets_mail_that_was_already_queued`: queue, then turn on with `tester@test.example.com`, then `deliver_once`. Assert `send.calls[0]["to"] == "tester@test.example.com"`, `send.calls[0]["subject"] == "[To: alice@test.example.com] Your ServerSherpa password was changed"`, exactly one call, row `status == "sent"`, row `to_address == "alice@test.example.com"`, row subject unchanged, and the `email_sent` log detail is `{"attempt": 1, "test_inbox": True}`.
  - `test_test_inbox_off_sends_to_the_real_person`: section stored with enabled False and an address. Assert `to` is alice, the subject has no prefix, and the `email_sent` detail is `{"attempt": 1}`.
  - `test_test_inbox_on_without_an_address_sends_nothing`: enabled True, address `"  "`. Assert `send.calls == []` and `_assert_dropped(row_id, "test_inbox_no_address")`.
  - `test_test_inbox_is_read_again_on_a_retry`: turn on, first `deliver_once` with a failing sender, set `next_attempt_at` to now, change the address to `second@test.example.com`, deliver again. Assert the second call's `to` is the new address and its subject has exactly one `[To: ` prefix.
  - `test_test_inbox_that_cannot_be_read_sends_nothing`: monkeypatch `serversherpa.mail.delivery.read_test_inbox` to raise `RuntimeError`. Assert `send.calls == []` and the row is not `sent`.

- [ ] **Step 2: Run them.** `SS_TEST_DB=serversherpa_test_email_inbox .venv/bin/python -m pytest tests/test_mail_delivery.py -q -k test_inbox` — expected: FAIL (no redirect, no such name).

- [ ] **Step 3: Implement** `mail/test_inbox.py`, the DEFAULTS entry, and the `_deliver` change. Read the setting after `recheck_before_send` and before `row.attempts += 1`; skip with `_skip(db, row, "test_inbox_no_address")` when on and blank. Log line for a redirected send must not carry either address.

- [ ] **Step 4: Run the whole file.** `… pytest tests/test_mail_delivery.py -q` — expected: all pass.

- [ ] **Step 5: Write the failing API tests** in `api/tests/test_email_config_api.py`, using `login`, `_developer_headers`, `_super_admin_headers` as `test_logging_config_api.py` does.

  - `test_gates`: staff and super admin get 403 on both GET and PUT.
  - `test_off_by_default`: developer GET answers `{"test_inbox_enabled": False, "test_inbox_address": ""}`.
  - `test_put_saves_and_audits`: PUT on with `"  tester@test.example.com "` answers the stripped address; GET agrees; one `AuditLog` row with `action == "email_config_update"`, `entity_type == "system"`, `entity_id == "email"`, and `changes["test_inbox_enabled"] == {"from": False, "to": True}`.
  - `test_same_values_write_no_audit`: PUT the defaults; no audit row.
  - `test_cannot_turn_on_without_an_address`: PUT on with `""` and with `"   "`: 422, code `invalid_email_config`, `fields["test_inbox_address"] == "Enter an address first."`; GET still shows off.
  - `test_rejects_a_malformed_address`: `"not-an-address"` and `"a@test.example.com\nBcc: x@test.example.com"`, with the switch on and with it off: 422, `fields["test_inbox_address"] == "Enter a valid email address."`.
  - `test_can_turn_off_and_keep_the_address`: on, then off with the same address: 200, address kept.
  - `test_rejects_bad_bodies`: a missing key, an extra key, and `"maybe"` for the switch: 422.

- [ ] **Step 6: Run them.** Expected: FAIL with 404.

- [ ] **Step 7: Implement** `EmailConfigOut` and `EmailConfigIn` (`extra="forbid"`, both fields required, `test_inbox_address: str` with `max_length=254`) and the two routes. Validate with the same rules `EmailStr` uses, through a Pydantic `TypeAdapter(EmailStr)`, so the errors keep the `fields` shape above. Audit only when something changed.

- [ ] **Step 8: Run both files plus** `tests/test_system_api.py tests/test_system_admin_api.py tests/test_logging_config_api.py tests/test_label_settings_api.py tests/test_notification_email.py tests/test_notification_summary.py`. Expected: all pass.

- [ ] **Step 9: Commit** `feat(api): a switch that sends all outbound email to one test inbox (SS-676)`.

### Task 2: Email tab in System Config

**Files:**
- Create: `portal/src/components/system/EmailTab.tsx`
- Create: `portal/src/components/system/EmailTab.test.tsx`
- Create: `portal/src/pages/SystemConfig.test.tsx`
- Modify: `portal/src/pages/SystemConfig.tsx` (TABS)
- Modify: `portal/src/lib/api.ts` (beside the logging config calls)
- Modify: `portal/src/lib/systemConfig.ts` (`serverFieldErrors`) and its test
- Modify: `portal/src/lib/deliveryLog.ts` and `portal/src/lib/deliveryLog.test.ts`
- Modify: `portal/src/components/notifications/DeliveryLogTrail.tsx` and its test, if one exists

**Interfaces:**
- Consumes (Task 1): `GET`/`PUT /system/config/email`, the 422 shape, `detail.test_inbox`, skip reason `test_inbox_no_address`.
- Produces:
  - `interface EmailConfig { test_inbox_enabled: boolean; test_inbox_address: string }`
  - `getEmailConfig(): Promise<EmailConfig>`, `putEmailConfig(cfg: EmailConfig): Promise<EmailConfig>`
  - `serverFieldErrors` also reads code `invalid_email_config`

**Behavior and exact copy:**
- New last tab: `{ key: 'email', label: 'Email', component: EmailTab }`.
- One `init-panel sysconf-card`. Eyebrow `Test inbox`. Description: `Send every email from this environment to one address instead of the real person.`
- The shared `Switch` (components/Switch.tsx) with visible text and accessible name `Send all email to a test inbox`.
- A `type="email"` input labeled `Test inbox address`, with a `Save address` button beside it.
- Status line, from the **saved** values only (`role="status"`):
  - on: `On: every email goes to <saved address>. Nobody else receives email from this environment.`
  - off: `Off: email goes to the real people.`
- The switch saves at once: on sends `{enabled: true, address: <typed>}`; off sends `{enabled: false, address: <saved>}`, so a bad typed address never blocks turning it off.
- `Save address` sends `{enabled: <saved>, address: <typed>}`; it is disabled when the typed address equals the saved one.
- Turning on with a blank box makes no request, shows `Enter an address first.` under the input, and leaves the switch off.
- Server field errors show under the input. Any other failure shows `Could not save the email settings.`; `read_only_mode` shows the server's message (as LabelControls does). The switch keeps showing the saved value after any failure.
- Load failure: `Could not load the email settings.`
- A typed address survives a switch save. Editing the box clears its error. Controls are disabled while saving.
- Reuse existing classes (`sysconf-*`, `pf-error`, `btn-solid`/`mini-btn`); it must read well in light and dark. No confirm dialog, no extra widgets.

- [ ] **Step 1: Write the failing tests.** `EmailTab.test.tsx`, mocking `../../lib/api` as `SpecLookupTab.test.tsx` does:
  - shows off and the off status line; shows on with the saved address in the status line
  - turning on sends `{test_inbox_enabled: true, test_inbox_address: 'tester@test.example.com'}` and then shows the on line
  - turning on with a blank box: `putEmailConfig` not called, message shown, switch unchecked
  - turning off with `nonsense` typed sends the saved address, and `nonsense` stays in the box
  - `Save address` is disabled until the text changes, and sends the saved switch value
  - a 422 `invalid_email_config` shows its message under the input and the switch stays at the saved value
  - a plain failure shows `Could not save the email settings.`; `read_only_mode` shows its message
  - a load failure shows `Could not load the email settings.`

  `SystemConfig.test.tsx`: the four tabs show in order Logging, Environment, Spec lookup, Email; clicking Email shows the switch.
  `deliveryLog.test.ts`: `email_sent` with `{attempt: 1, test_inbox: true}` reads `Sent to the test inbox on attempt 1`; without it, `Sent on attempt 1` as today; `REASON_LABELS.test_inbox_no_address` is `Test inbox is on but has no address`.
  Trail: with a redirected `email_sent` row the foot line reads `Email to ada@example.com (contact email), sent to the test inbox instead`; otherwise as today.

- [ ] **Step 2: Run them.** Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** the files above plus `portal/src/lib/systemConfig.test.ts`, then the typecheck. Expected: all pass, no type errors.
- [ ] **Step 5: Run the whole portal suite once** (`npx vitest run`) and `npm run build`. Expected: pass. Remove any build output that git would pick up.
- [ ] **Step 6: Commit** `feat(portal): System Config › Email sends all email to a test inbox (SS-676)`.
