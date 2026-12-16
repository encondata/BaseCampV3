# Reprocess Scans Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Scans update the move they name, and developers can replay one move's last-24-hours device scans through the current status rules (dry run, then apply) as a scan-worker job.

**Architecture:** Part 1 changes `status_rules/engine.py` `_build_context` so a scan with `initiative_id` anchors to that move's row. Part 2 adds a `scan_reprocess_jobs` table (migration 0136), a runner module `scans/reprocess.py` the scan worker calls between batches (it holds the single active-worker lock), `/devtools/scan-reprocess` routes, and a `/dev/reprocess-scans` portal page plus a "Reprocess" chip on Status rules › Executions.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, pytest (real Postgres); React + TypeScript, Vitest + Testing Library.

**Spec:** `docs/superpowers/specs/2026-12-16-reprocess-scans-design.md`

## Global Constraints

- Only scans with `scanned_at >= <job started_at> - 24 hours` are ever replayed.
- Developer only: API under `require_permission("devtools", "view")` for reads and `("devtools", "change")` for creating jobs; portal route wrapped in `<ProtectedRoute resource="devtools">`.
- Replay never sends notifications: the `notify` action is recorded as skipped with reason `not_sent_on_reprocess`.
- Replay never touches `Asset.last_seen_at` and never re-matches scans.
- An Apply is all-or-nothing: one transaction; a failure changes nothing.
- Skip-reason wording (portal `SKIP_REASONS` in `portal/src/components/statusRules/ExecutionDetail.tsx`):
  - `asset_not_on_scan_move` → "The asset isn't on the move this scan was for"
  - `not_sent_on_reprocess` → "Not sent during a reprocess"
- American English in all copy, comments and docs. Times shown 24-hour.
- Every new modal uses the house report header (`.eyebrow`, `h3`, one-line `page-hint`) and keeps its buttons visible (never behind a scroll). Screens follow light/dark theme; any sideways-scrolling box gets the slim themed scrollbar.
- Tests run in the foreground with a long timeout; never background a suite. API tests use `SS_TEST_DB=serversherpa_test_reprocess`.
- API dependency changes (none expected) would need `api/constraints.txt` refreshed with `lock_deps.py`.

## Review Focus

1. A move with **no** eligible scans (none in 24 h, or all hand edits/off-move): dry run finishes `done` with zero counts and an empty `changed` list; the page shows "Nothing to replay" — test in Task 4 and Task 7.
2. A scan in the window whose asset has **left the move** (no `initiative_assets` row): its move-side actions skip with `asset_not_on_scan_move`; the job still succeeds — test in Task 4.
3. **Second job requested** while one is queued/running for the same move: API answers 409 `reprocess_in_progress` — test in Task 6.
4. **Worker restarted mid-job**: a job left `running` from before startup is marked `failed` with error "The scan worker stopped before it finished" — test in Task 5.
5. **Container scans** in the window (match_type `container`): replayed too and counted in `containers_changed`, not listed — test in Task 4.

---

## File Structure

- `api/src/serversherpa/status_rules/context.py` — `Context` gains `scan_named_move: bool = False`.
- `api/src/serversherpa/status_rules/engine.py` — named-move anchoring; replay options on `apply_rules`.
- `api/src/serversherpa/status_rules/catalog.py` — move-side actions return `asset_not_on_scan_move`.
- `api/migrations/versions/0136_scan_reprocess.py` — table + execution column.
- `api/src/serversherpa/db/models.py` — `ScanReprocessJob`; `StatusRuleExecution.reprocess_job_id`.
- `api/src/serversherpa/scans/reprocess.py` — select, snapshot, replay, results, claim/run job.
- `api/src/serversherpa/scans/worker.py` — run queued jobs between batches; fail stale jobs at start.
- `api/src/serversherpa/api/routes/scan_reprocess.py` + `api/src/serversherpa/api/schemas.py` + `api/app.py` — routes; `StatusRuleExecutionItem.reprocess_job_id`.
- `portal/src/lib/api.ts` — types + client functions.
- `portal/src/pages/ReprocessScans.tsx`, `portal/src/styles/reprocess-scans.css` — the page and its confirm modal.
- `portal/src/pages/Dev.tsx`, `portal/src/App.tsx` — tool list item and route.
- `portal/src/components/statusRules/ExecutionsTab.tsx`, `ExecutionDetail.tsx` — chip + reasons.

---

### Task 1: Scans update the move they name

**Files:**
- Modify: `api/src/serversherpa/status_rules/context.py`, `api/src/serversherpa/status_rules/engine.py` (`_build_context`), `api/src/serversherpa/status_rules/catalog.py` (`_set_initiative_asset_status`, `_set_asset_location_from_initiative`, `_set_initiative_asset_verified`)
- Modify: `portal/src/components/statusRules/ExecutionDetail.tsx` (`SKIP_REASONS`)
- Test: `api/tests/test_status_rules_engine.py`, `portal/src/components/statusRules/ExecutionsTab.test.tsx`

**Interfaces:**
- Produces: `Context.scan_named_move: bool` — True when the context's move came from `scan.initiative_id` (not off-move, no explicit anchor). Move-side actions return `ActionOutcome(False, "asset_not_on_scan_move")` when `ctx.initiative_asset is None and ctx.scan_named_move`, else the existing `"no_active_initiative"`.

- [ ] **Step 1: Write the failing engine tests** (reuse `_rule`, `_asset_scan`; give `_asset_scan` an `initiative_id=None` keyword that sets `ProcessedScan.initiative_id`)

```python
async def test_scan_naming_a_planned_move_updates_that_move(db):
    # asset on Planned move P and In-progress move L; scan names P
    ...
    assert p_row.status == "rfid_4_into_cage"
    assert l_row.status == "loaded_in_system"

async def test_scan_naming_a_move_the_asset_is_not_on_skips(db):
    # asset only on In-progress move L; scan names other move O
    ex = (await db.scalars(select(StatusRuleExecution))).one()
    assert ex.actions_applied[1:] == [{"action_type": "set_initiative_asset_status",
                                       "applied": False, "reason": "asset_not_on_scan_move"}]
    assert l_row.status == "loaded_in_system"

async def test_scan_naming_no_move_still_guesses_in_progress(db):
    # existing behavior: initiative_id None -> in-progress move updated

async def test_named_move_ignores_archived_and_status(db):
    # scan names an archived, on_hold move holding the asset -> that row updated
```

Also: `test_explicit_initiative_asset_overrides_in_progress_lookup` and the off-move tests in `test_status_rules_off_move.py` must pass unchanged.

- [ ] **Step 2: Run them to see the new ones fail**

Run: `cd api && SS_TEST_DB=serversherpa_test_reprocess .venv/bin/pytest tests/test_status_rules_engine.py tests/test_status_rules_off_move.py -q`
Expected: the 2 named-move-update tests and the skip test FAIL.

- [ ] **Step 3: Implement** — in `_build_context`, the asset branch's `else:` becomes: if `scan.initiative_id` is set, `ctx.initiative = await db.get(Initiative, scan.initiative_id)`, `ctx.initiative_asset = <InitiativeAsset where initiative_id and asset_id match, or None>`, `ctx.scan_named_move = True`; otherwise the existing in-progress query. Update the three catalog actions as in Interfaces. Update the module docstrings (engine top and `_build_context`) to describe the named-move rule.

- [ ] **Step 4: Portal reason** — add `['asset_not_on_scan_move', "The asset isn't on the move this scan was for"]` to `SKIP_REASONS`; add a test in `ExecutionsTab.test.tsx` that an opened row with that reason shows the words.

- [ ] **Step 5: Run tests** — the API command above, plus `cd portal && npx vitest run src/components/statusRules` — all PASS.

- [ ] **Step 6: Commit** — `feat(status-rules): a scan updates the move it names, whatever that move's status`

---

### Task 2: Migration 0136 and models

**Files:**
- Create: `api/migrations/versions/0136_scan_reprocess.py` (`down_revision = "0135"`)
- Modify: `api/src/serversherpa/db/models.py`
- Test: `api/tests/test_migration_0136_scan_reprocess.py` (same shape as `test_migration_0115_status_rule_notified.py`: columns at head on the shared DB; upgrade/downgrade on a throwaway `<SS_TEST_DB>_m0136`)

**Interfaces:**
- Produces: model `ScanReprocessJob` (`__tablename__ = "scan_reprocess_jobs"`):
  `id uuid pk gen_random_uuid()`, `initiative_id uuid NOT NULL FK initiatives ON DELETE CASCADE`, `mode text NOT NULL CHECK in ('dry_run','apply')`, `status text NOT NULL default 'queued' CHECK in ('queued','running','done','failed')`, `created_by uuid FK people ON DELETE SET NULL`, `scans_total int NOT NULL default 0`, `scans_done int NOT NULL default 0`, `results jsonb NULL`, `error text NULL`, `created_at timestamptz NOT NULL default now()`, `started_at timestamptz NULL`, `finished_at timestamptz NULL`. Index on `(initiative_id, created_at DESC)`; partial index on `status` where `status IN ('queued','running')`.
- Produces: `StatusRuleExecution.reprocess_job_id: uuid | None` FK `scan_reprocess_jobs.id` ON DELETE SET NULL, indexed.

- [ ] **Step 1: Write the migration test** — columns/types/nullability/defaults as listed; deleting an initiative deletes its jobs; deleting a job nulls `status_rule_executions.reprocess_job_id`; downgrade drops both.
- [ ] **Step 2: Run it** — `.venv/bin/pytest tests/test_migration_0136_scan_reprocess.py -q` → FAIL (no table).
- [ ] **Step 3: Write migration 0136 and the models.**
- [ ] **Step 4: Upgrade the test DB and run** — the test DB is migrated by the suite's conftest; run the test again → PASS. Also run `tests/test_status_rules_models.py` → PASS.
- [ ] **Step 5: Commit** — `feat(db): migration 0136 adds scan_reprocess_jobs and status_rule_executions.reprocess_job_id`

---

### Task 3: Replay options on apply_rules

**Files:**
- Modify: `api/src/serversherpa/status_rules/engine.py`
- Test: `api/tests/test_status_rules_engine.py`

**Interfaces:**
- Consumes: `StatusRuleExecution.reprocess_job_id` (Task 2).
- Produces: `apply_rules(db, scan, *, initiative_asset=None, off_move_initiative_id=None, matched_on=None, reprocess_job_id: uuid.UUID | None = None) -> int`. When `reprocess_job_id` is set: every `notify` action is not called and is logged `{"action_type": "notify", "applied": False, "reason": "not_sent_on_reprocess"}`; every execution row gets `reprocess_job_id`. Nothing else changes.

- [ ] **Step 1: Failing tests**

```python
async def test_reprocess_does_not_send_notifications(db, ...):
    # rule with ("notify", {"people": [str(person.id)]}) and set_asset_status
    await apply_rules(db, scan, reprocess_job_id=job.id)
    ex = ...one()
    assert ex.reprocess_job_id == job.id
    assert {"action_type": "notify", "applied": False, "reason": "not_sent_on_reprocess"} in ex.actions_applied
    assert no Notification rows and no StatusRuleNotified rows

async def test_live_scan_execution_has_no_reprocess_job(db):
    assert ex.reprocess_job_id is None
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** engine + `test_status_rule_notify.py` → PASS.
- [ ] **Step 5: Commit** — `feat(status-rules): apply_rules replay mode — no notifications, executions tagged with the reprocess job`

---

### Task 4: The reprocess runner

**Files:**
- Create: `api/src/serversherpa/scans/reprocess.py`
- Test: `api/tests/test_scan_reprocess.py`

**Interfaces:**
- Consumes: `ScanReprocessJob` (Task 2), `apply_rules(..., reprocess_job_id=)` (Task 3), `services.audit.audit`.
- Produces:
  - `WINDOW = timedelta(hours=24)`; `PROGRESS_EVERY = 100`.
  - `eligible_scans_query(initiative_id: uuid.UUID, since: datetime) -> Select` — `ProcessedScan` rows with `initiative_id == M`, `raw_scan_id IS NOT NULL`, `off_move IS false`, `archived_at IS NULL`, `status IS NOT NULL`, `scanned_at >= since`, ordered `scanned_at, processed_at, id`.
  - `async def run_job(maker, job_id: uuid.UUID) -> None` — runs a job already marked `running` (sets `started_at` if unset) to `done` or `failed`.
  - `async def claim_next_job(maker) -> uuid.UUID | None` — oldest `queued` job, `FOR UPDATE SKIP LOCKED`, set `running` + `started_at`, commit, return id.
  - `async def fail_stale_jobs(maker) -> int` — `running` jobs → `failed`, error "The scan worker stopped before it finished", `finished_at` now.
  - `results` shape (the portal relies on it exactly):

```json
{"scans": 70, "assets_touched": 10, "assets_changed": 10, "assets_unchanged": 0,
 "hand_edits_overwritten": 0, "containers_changed": 0, "executions": 70,
 "skipped": {"no_scan_location": 10},
 "changed": [{"asset_id": "…", "name": "test-server-01", "serial_number": "59908a",
   "move_status": ["loaded_in_system", "rfid_4_into_cage"],
   "asset_status": ["rfid_4_into_cage", "rfid_4_into_cage"],
   "site": ["DAL-7", "DAL-7"], "location_detail": ["", ""],
   "source_verified": [false, false], "destination_verified": [false, false],
   "hand_edit_overwritten": false}]}
```

  `move_status` is `[null, null]` when the asset has no row on the move. `site` holds site names (null when none). `changed` holds only assets where any pair differs, ordered by name. `skipped` counts skip reasons across all executions.

`run_job` algorithm (the order matters):
1. Load the job; `since = started_at - WINDOW`; in one session, select eligible scans.
2. Snapshot before: for each distinct `asset_id`, its `InitiativeAsset` on M (status, source_verified, destination_verified) and the `Asset` (status, site name, location_detail); for each container touched (container scans' `container_id` plus `ContainerAsset` containers of the touched assets), (status, last_audit_at).
3. For each scan in order: `await apply_rules(db, scan, matched_on=(scan.match_trace or {}).get("matched_on"), reprocess_job_id=job.id)`; every `PROGRESS_EVERY` scans write `scans_done` through a separate short session (`maker()`), and `scans_total` once at the start the same way.
4. Snapshot after (flush first); build `results`; `hand_edit_overwritten` = the asset has a `ProcessedScan` with `initiative_id == M`, `raw_scan_id IS NULL`, `scanned_at` later than the asset's last replayed scan.
5. `dry_run`: `await db.rollback()`, then save `results`, `status done`, `scans_done`, `finished_at` in a new session. `apply`: in the same session set those fields on the job row, write `audit(db, actor_id=job.created_by, entity_type="initiative", entity_id=str(M), action="scans_reprocess", changes={"job_id": str(job.id), "scans": n, "assets_changed": k})`, commit.
6. On any exception: rollback; in a new session mark `failed` with `error` = `"Rule '<name>' failed on <scanned_value> at <scanned_at HH:MM>: <cause>"` for `RuleExecutionError`, else `str(exc)`; for a `RuleExecutionError` also add a `StatusRuleExecution(rule_id, rule_name, processed_scan_id=<scan id>, conditions_met=True, error=<text>, reprocess_job_id=job.id)`.

- [ ] **Step 1: Failing tests** (build data directly; commit before calling `run_job(get_sessionmaker(), job.id)` as `test_scan_worker.py` does):
  - `test_dry_run_reports_and_changes_nothing` — 2 assets on Planned→now In-progress move M, 3 device scans each in order (statuses A, B, C); dry run → results `scans == 6`, `assets_changed == 2`, `move_status == ["loaded_in_system", "C"]`; DB rows unchanged; no executions kept; job `done`.
  - `test_apply_replays_oldest_first_and_tags_executions` — same data, apply → rows at C; 6 executions with `reprocess_job_id == job.id`; one `AuditLog` with action `scans_reprocess`.
  - `test_only_last_24_hours` — a scan at now-25h is not replayed (`scans == ...`).
  - `test_hand_edits_and_off_move_are_not_replayed` — a `raw_scan_id=None` scan and an `off_move=True` scan are excluded; a later hand edit sets `hand_edit_overwritten` true.
  - `test_scans_of_other_moves_are_ignored` — a scan naming move N is not replayed.
  - `test_asset_left_the_move_skips_and_job_succeeds` — Review Focus 2.
  - `test_nothing_to_replay` — Review Focus 1.
  - `test_container_scans_counted` — Review Focus 5.
  - `test_rule_failure_changes_nothing_and_fails_job` — monkeypatch an action to raise; apply → rows unchanged, job `failed` with "Rule '" in error, one error execution with the job id.
  - `test_claim_next_job_takes_oldest_queued` and `test_fail_stale_jobs`.
- [ ] **Step 2: Run** `.venv/bin/pytest tests/test_scan_reprocess.py -q` → FAIL (no module).
- [ ] **Step 3: Implement `scans/reprocess.py`.**
- [ ] **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** — `feat(scans): reprocess runner — replay a move's last 24 h of device scans as a dry run or apply`

---

### Task 5: The scan worker runs reprocess jobs

**Files:**
- Modify: `api/src/serversherpa/scans/worker.py` (`run_forever`, module docstring)
- Test: `api/tests/test_scan_worker.py` (run_forever smoke style already there)

**Interfaces:**
- Consumes: `reprocess.claim_next_job`, `reprocess.run_job`, `reprocess.fail_stale_jobs` (Task 4).
- Produces: in `run_forever`, after the lock is first acquired, `await reprocess.fail_stale_jobs(maker)` once; in the loop, while holding the lock and not paused, before `run_once`: `job_id = await reprocess.claim_next_job(maker)`; if a job was claimed, `await reprocess.run_job(maker, job_id)` and `continue` (next loop iteration picks up scans or another job). Standby or paused workers claim no jobs.

- [ ] **Step 1: Failing tests** — `test_run_forever_runs_a_queued_reprocess_job` (queue a dry-run job, run the loop briefly as the existing smoke test does, job ends `done`); `test_run_forever_fails_jobs_left_running` (Review Focus 4); `test_standby_worker_claims_no_job` (monkeypatch the lock to not held, job stays `queued`).
- [ ] **Step 2: Run** `tests/test_scan_worker.py tests/test_scan_worker_active.py -q` → new ones FAIL.
- [ ] **Step 3: Implement.** **Step 4: Run** → PASS (plus `tests/test_scan_worker_lanes.py`, `tests/test_cli_scan_matching_worker.py`).
- [ ] **Step 5: Commit** — `feat(scans): the scan worker runs reprocess jobs between batches`

---

### Task 6: API routes and the Executions field

**Files:**
- Create: `api/src/serversherpa/api/routes/scan_reprocess.py` (`router = APIRouter(prefix="/devtools/scan-reprocess", tags=["devtools"])`)
- Modify: `api/src/serversherpa/api/app.py` (include router next to `matching_rules`), `api/src/serversherpa/api/schemas.py`, `api/src/serversherpa/api/routes/status_rules.py` (`list_executions` returns `reprocess_job_id`)
- Test: `api/tests/test_scan_reprocess_api.py`, `api/tests/test_status_rules_api.py`

**Interfaces:**
- Produces (schemas):
  - `ScanReprocessIn { initiative_id: uuid, mode: Literal["dry_run", "apply"] }`
  - `ScanReprocessJobOut { id, initiative_id, initiative_name: str, mode, status, scans_total: int, scans_done: int, results: dict | None, error: str | None, created_by_name: str | None, created_at, started_at, finished_at }`
  - `ScanReprocessMoveOut { initiative_id, name: str, status: str, scans: int }`
  - `StatusRuleExecutionItem.reprocess_job_id: uuid.UUID | None`
- Produces (routes):
  - `GET /devtools/scan-reprocess/moves` (view) → unarchived moves with ≥1 eligible scan in the last 24 h, most scans first.
  - `POST /devtools/scan-reprocess` (change) → 202 `ScanReprocessJobOut`, status `queued`. 404 `initiative_not_found`; 409 `reprocess_in_progress` when that move has a queued or running job.
  - `GET /devtools/scan-reprocess/{job_id}` (view) → job; 404 `job_not_found`.
  - `GET /devtools/scan-reprocess?initiative_id=` (view) → that move's latest job or `null`.

- [ ] **Step 1: Failing tests** — permission (a non-developer gets 403 on all four); create returns queued; 409 on a second create (Review Focus 3); moves list counts only eligible scans; latest-job lookup; executions list carries `reprocess_job_id`.
- [ ] **Step 2: Run** → FAIL. **Step 3: Implement** (eligible counts reuse `reprocess.eligible_scans_query`). **Step 4: Run** → PASS.
- [ ] **Step 5: Commit** — `feat(api): /devtools/scan-reprocess routes; executions carry reprocess_job_id`

---

### Task 7: Portal — Reprocess scans page and Executions chip

**Files:**
- Modify: `portal/src/lib/api.ts` (types mirroring Task 6 schemas: `ScanReprocessJob`, `ScanReprocessMove`, `ScanReprocessResults`; functions `listScanReprocessMoves()`, `createScanReprocess(initiativeId, mode)`, `getScanReprocess(jobId)`, `latestScanReprocess(initiativeId)`; `StatusRuleExecution.reprocess_job_id: string | null`)
- Create: `portal/src/pages/ReprocessScans.tsx`, `portal/src/pages/ReprocessScans.test.tsx`, `portal/src/styles/reprocess-scans.css`
- Modify: `portal/src/pages/Dev.tsx` (item `{ key: 'reprocess-scans', title: 'Reprocess scans', description: "Run a move's device scans from the last 24 hours through the status rules again, oldest first, after reviewing what would change.", to: '/dev/reprocess-scans' }` after Matching rules), `portal/src/App.tsx` (route under `ProtectedRoute resource="devtools"`), `portal/src/components/statusRules/ExecutionsTab.tsx` (+ test), `ExecutionDetail.tsx` (`not_sent_on_reprocess` reason)

Page behavior (spec "Portal" section has the sketch):
- Header: eyebrow "Developer", title "Reprocess scans", hint: "Run a move's device scans from the last 24 hours through the current status rules again, oldest first. Portal status edits and off-move sightings aren't replayed, and no notifications are sent. Rules with conditions are checked against today's statuses."
- Move picker: house `ComboBox`, options from `listScanReprocessMoves()` as "<name> · <n> scans"; empty → `dir-empty` "Nothing to replay" / "No move has device scans from the last 24 hours." Picking a move loads `latestScanReprocess` and shows that job.
- "Run dry run" (`btn-solid`), disabled while a job for the move is queued/running. While queued/running: "Waiting for the scan worker…" / "Replaying 40 of 70 scans…", polled every 2000 ms with `getScanReprocess`; polling stops on done/failed and on unmount.
- Done: a summary line (`Dry run` or `Applied` · N scans · K assets would change / changed · U unchanged · H hand edits overwritten · C containers changed), then a `DataTable` aria-label "Changes" with columns Asset (name, bold) | Serial (mono) | Move status | Asset status | Location | Hand edit — each status/location cell "before → after" with labels from `listStatusValues()` (value→label, fallback value), "—" when the pair is equal; Hand edit shows `chip c-amber` "Overwritten" or "—". Location shows site and detail joined by a comma. Under it, skipped counts by reason in `SKIP_REASONS` words. No changes → "Nothing would change."
- After a done dry run with changes: "Apply to move…" (`btn-solid`) opens the confirm modal: eyebrow "Reprocess scans", h3 "Apply to <move>", hint "Replays N scans and changes K assets. This can't be undone.", buttons Cancel / Apply. Apply → `createScanReprocess(id, 'apply')`, closes the modal, shows that job's progress and results.
- Failed: `pf-error` with the job's error.
- 409 on create: "A reprocess for this move is already running."
- ExecutionsTab: when `exec.reprocess_job_id` is set, render `<span className="chip tag">Reprocess</span>` after the result chip in the Result cell.

- [ ] **Step 1: Failing tests** (mock `lib/api` as ExecutionsTab.test does): empty state; picker lists moves; dry run → polls to done → Changes table rows with before → after labels; "Nothing would change."; Apply modal copy and that Apply calls `createScanReprocess(id, 'apply')`; failed job shows its error; 409 message; polling stops after done (fake timers); Executions row with `reprocess_job_id` shows "Reprocess" chip; `not_sent_on_reprocess` words.
- [ ] **Step 2: Run** `cd portal && npx vitest run src/pages/ReprocessScans.test.tsx src/components/statusRules` → FAIL.
- [ ] **Step 3: Implement.** **Step 4: Run** those plus `src/styles` guardrails and `src/pages/Dev*` → PASS; `npx tsc -b` clean.
- [ ] **Step 5: Commit** — `feat(portal): Developer › Reprocess scans page; Reprocess chip on Status rules executions`

---

### Task 8: Whole-branch verification (controller)

- [ ] API: the touched test files from Tasks 1–6 plus `tests/test_status_rules_*.py tests/test_scan_worker*.py tests/test_scans*.py tests/test_kiosk*.py` (foreground, 600000 ms timeout).
- [ ] Portal: full `npx vitest run` and `npm run build`; `sirdar/web` tests and build (it imports `@portal/lib/api`).
- [ ] Final whole-branch review (fresh reviewer).
- [ ] Look at the page in light and dark (screenshot) before calling it done.
