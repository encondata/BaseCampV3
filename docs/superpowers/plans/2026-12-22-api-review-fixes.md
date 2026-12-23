# API review fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix the 14 "Fix first" findings of the 2026-12-22 API review and apply Jimmy's four rulings.

**Architecture:** Eleven independent fixes on one branch, each with its own tests. Four of them add a migration (0137 to 0140), in task order. Rules that several callers share (which scan is newer, which truck holds a crate, when a label is out of date, how a PDF is rendered) each get one small module that every caller uses.

**Tech Stack:** Python 3.13, FastAPI, SQLAlchemy 2 async + asyncpg, Alembic, Postgres 16+, openpyxl, WeasyPrint; React + TypeScript + Vitest for the portal.

**Spec:** `docs/api-code-review-2026-12-22.md`, section 1 (Fix first), plus the rulings below.

## Rulings (Jimmy, 2026-12-22)

1. An older scan never overwrites a newer status.
2. A crate is never on two trucks. The portal moves it, as the kiosk does.
3. Changing a server's rack marks its label out of date.
4. Client logins may not change their own tier, status or account manager.

## Global Constraints

- Work only in this worktree. Never touch the main checkout, the dev database, running workers, or any deployed environment.
- API tests: `cd api && PYTHONPATH=$PWD/src SS_TEST_DB=serversherpa_test_review .venv/bin/python -m pytest -q <files>`. `PYTHONPATH` is required: without it the tests run the main checkout's code. Run tests in the foreground, never the whole suite; split a long list of files over several databases (`serversherpa_test_review_a`, `_b`, `_c`) run side by side.
- Portal tests: `cd portal && npx vitest run <files>` and `npx tsc -b`. Never run `npm install` in the worktree.
- Write the failing test first and see it fail for the reason the finding gives.
- American English in all copy, comments and docs. No em dashes in new user-facing copy.
- User-facing times are 24-hour.
- A docstring that describes the old behavior is part of the fix: correct it in the same commit.
- Production and rc1 run two copies of every worker against one database. Never re-queue or fail "every running job"; judge each job by its own heartbeat.
- Inactive scan types and statuses stay usable (hidden from pickers only, never refused).
- Tests that pin the Alembic head as a literal must assert a single head instead.
- Every migration has a working downgrade, and its test covers upgrade over existing bad data.
- Do not commit `api/src/serversherpa/_dev_reload.py`, `.env`, or the `node_modules` / `.venv` links.
- Commit messages end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

1. **A kiosk whose clock runs fast** (scans dated in the future) must not block later, correct scans. Owned by Task 3.
2. **A long import on one slot while the other slot sweeps** must not be started a second time. Owned by Task 1.
3. **A newer scan that no rule acted on** must not stop an older scan from setting the status. Owned by Task 3.
4. **A client login saving the organization form without touching tier, status or manager** must still save. Owned by Task 5.
5. **A label that prints a live status** must not turn out of date on every scan. Owned by Task 6.

---

### Task 1: Interrupted imports

**Files:**
- Modify: `api/src/serversherpa/imports/jobs.py`, `api/src/serversherpa/imports/worker.py`, `api/src/serversherpa/imports/move_assets.py`
- Test: `api/tests/test_import_worker.py`, `api/tests/test_import_reprocess_pipeline.py`

**Interfaces:**
- Produces: `jobs.recover_stale(db, *, now: datetime | None = None) -> RecoveredJobs` where `RecoveredJobs` is a dataclass `(requeued: list[uuid.UUID], failed: list[uuid.UUID])`; replaces `requeue_stale`.
- Produces: `jobs.beat(sessionmaker, job_id: uuid.UUID) -> None`; constants `STALE_MINUTES = 10`, `GIVE_UP_HOURS = 2`, `BEAT_SECONDS = 60`, `RECOVER_SECONDS = 60`.

Behavior:
- While a job is being processed the worker calls `beat` every `BEAT_SECONDS` from a background task with its own session. It sets `progress_at = now()` only on a row still `running`, and takes the row with `FOR UPDATE SKIP LOCKED` so it never waits on the job's own transaction. A failed beat is logged and never stops the job.
- `recover_stale` runs at start-up and every `RECOVER_SECONDS` in the loop (not while paused). A `running` job whose `progress_at` is older than `STALE_MINUTES` is put back in the queue; older than `GIVE_UP_HOURS`, it is failed instead. A failed sweep is logged once per outage and never stops the loop (same rule as `reports/worker.py::_sweep_stale`).
- A given-up job ends the way a crashed one does today: `move_setup` jobs through `move_setup.mark_failed` (draft stays editable), others through `_finish(job, "failed", ...)`; an asset bulk update drops its payload; the owner is told through `_tell_the_owner`. The message: `The import stopped partway and was not restarted. Rows saved before it stopped are kept. Upload the file again to finish.`
- A re-queued job must not create second copies of rows that had no serial. Generated serials are drawn once per job: stored on the job (`options["generated_serials"]`, `{str(row number): serial}`) and committed before the first batch is written, and reused by the next run of the same job. Validate runs store nothing. `move_setup` runs in one transaction and needs nothing.

- [ ] **Step 1: Write the failing tests**
  - `test_stale_job_is_requeued_while_the_worker_runs`: a job `running` with `progress_at` 11 minutes old is re-queued by a sweep that is not the start-up one.
  - `test_job_stuck_for_hours_is_failed_not_rerun`: `progress_at` 3 hours old: `status == "failed"`, `error` holds the message above, a roster row's status set to `racked` beforehand is still `racked`.
  - `test_beating_job_is_not_requeued`: `progress_at` 11 minutes old, `beat(...)`, then `recover_stale` returns nothing.
  - `test_beat_leaves_a_finished_job_alone`.
  - `test_beat_does_not_wait_for_the_jobs_own_transaction`: another session holds the row lock; `beat` returns within 2 seconds.
  - `test_rerun_of_an_interrupted_import_adds_no_second_copies`: a sheet of rows without serials (two of them sharing a name) is stopped after its first batch, re-queued and run: the number of assets equals the number of rows.
  - `test_given_up_move_setup_draft_stays_editable`, `test_given_up_job_tells_its_owner`.
- [ ] **Step 2: Run them; each fails because the sweep runs only at start-up, or because the function is missing.**
- [ ] **Step 3: Implement as above. Correct the docstrings of `jobs.py` that call re-running safe.**
- [ ] **Step 4: Run `tests/test_import_worker.py tests/test_import_reprocess_pipeline.py tests/test_import_reprocess_api.py tests/test_import_jobs_model.py tests/test_cli_import_worker.py` and every `tests/test_move_setup*.py`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(imports): sweep interrupted jobs every minute, give up after 2 hours, no second copies on a re-run`

### Task 2: A resent kiosk scan is processed once

**Files:**
- Create: `api/migrations/versions/0137_processed_scan_client_id_unique.py`
- Modify: `api/src/serversherpa/db/models.py` (ProcessedScan), `api/src/serversherpa/scans/worker.py`, docstrings in `api/src/serversherpa/api/routes/kiosk.py` that describe `client_scan_id` as idempotent
- Test: `api/tests/test_scan_worker.py`, `api/tests/test_migration_0137_processed_scan_client_id.py`

**Interfaces:**
- Produces: `process_raw_scan` may also return `"duplicate"`; unique partial index `uq_processed_scans_client_scan_id` on `processed_scans(client_scan_id) WHERE client_scan_id IS NOT NULL`.

Behavior:
- Upgrade: where a `client_scan_id` appears more than once, the earliest row (by `processed_at`, then `id`) keeps it and the later ones get NULL. No scan row is deleted. Then the index is created.
- The worker, holding the raw row's lock and before matching, looks for a processed scan with the same `client_scan_id`. If there is one it deletes the raw row, commits, runs no rule, and returns `"duplicate"`. The index is the backstop: a violation goes through the existing error path and the next pass drops the row.

- [ ] **Step 1: Write the failing tests**
  - `test_resent_scan_is_dropped_and_runs_no_rules`: process a scan with a rule setting `racked`; set the asset to `complete`; insert a new raw row with the same `client_scan_id`; process it: returns `"duplicate"`, status still `complete`, one processed scan, one execution, no raw row.
  - `test_scans_without_a_client_id_are_never_duplicates`.
  - `test_resent_batch_end_to_end`: `POST /kiosk/scans`, run the worker, post the same body again, run the worker: accepted both times, one processed scan.
  - Migration test: two processed scans sharing an id survive the upgrade, the earlier keeps it; a third insert with that id raises `UniqueViolation`; downgrade drops the index.
- [ ] **Step 2: Run; expect two processed scans / a missing index.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `tests/test_scan_worker*.py tests/test_kiosk_scans_api.py tests/test_kiosk_station_scans.py tests/test_scan_reprocess.py` and the migration test. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(scans): a resent kiosk scan is processed once`

### Task 3: An older scan never overwrites a newer status

**Files:**
- Create: `api/migrations/versions/0138_status_times.py`, `api/src/serversherpa/status_rules/recency.py`
- Modify: `api/src/serversherpa/db/models.py`, `status_rules/catalog.py`, `status_rules/context.py`, `status_rules/engine.py`, `scans/worker.py`, `scans/manual.py`, `scans/reprocess.py` (docstring), every place that writes an asset's, roster row's or container's status, or an asset's site or location, by hand; `portal/src/components/statusRules/ExecutionDetail.tsx`
- Test: `api/tests/test_status_rules_recency.py` (new), `api/tests/test_scan_worker.py`, `portal/src/components/statusRules/ExecutionsTab.test.tsx`

**Interfaces:**
- Produces nullable `timestamptz` columns `assets.status_at`, `assets.location_at`, `initiative_assets.status_at`, `containers.status_at`: when what the row says now was true. NULL means unknown and never blocks a scan.
- Produces in `recency.py`: `OLDER_REASON = "older_than_current"`, `happened_at(scan: ProcessedScan, received_at: datetime | None = None) -> datetime` = the earlier of `scan.scanned_at` and `received_at or scan.processed_at`; `is_older(at: datetime, stamped: datetime | None) -> bool`, true only when `stamped` is set and `at < stamped`.
- `apply_rules(..., received_at: datetime | None = None)`; the scan worker passes `raw.created_at`. `Context` gains `happened_at: datetime` and `replay: bool = False`.

Behavior:
- Each action compares `ctx.happened_at` with the stamp of the thing it writes, and when older returns `ActionOutcome(False, OLDER_REASON)` and writes nothing. When it applies, it writes and stamps `ctx.happened_at`. `set_asset_status` uses `assets.status_at`; `set_initiative_asset_status` the roster row's; `set_container_status` the container's; every action that sets or clears an asset's site or location uses `assets.location_at`.
- `set_initiative_asset_verified`: `true` always applies (the check did happen); `false` is refused when older than the roster row's `status_at`. It never stamps.
- `touch_container_audit` is refused when the scan is older than `last_audit_at`.
- `notify` is unchanged. Every other action of the rule still runs: one refused action never stops the rest.
- Equal times apply.
- A scan no rule acted on stamps nothing, so it never blocks an older one.
- In a replay (`reprocess_job_id` given) the check is off, because the job already replays oldest first and its review already warns about hand edits it overwrites; the stamps are still written.
- A status set by hand stamps now: `record_status_edit` stamps the roster row, `record_asset_status_edit` the asset, before the rules run. The other writers found by reading every assignment and `setattr` loop over these columns (container edit and imports, asset edit, bulk update, a re-uploaded From-To list resetting an existing roster row to `loaded_in_system`, container bulk tools) stamp too, and only when the value really changes or is reset. New rows are left NULL.
- Portal: reason text `older_than_current` reads `Skipped: a newer scan or edit already set this`.

- [ ] **Step 1: Write the failing tests**, in `test_status_rules_recency.py` unless named otherwise:
  - `test_late_scan_does_not_overwrite_a_newer_status`: scan at 14:00 sets `racked`; a scan taken at 09:00 and processed after it triggers a rule setting `loaded_in_system`: both the roster row and the asset still say `racked`, and the execution logs `older_than_current` for each status action.
  - `test_late_scan_does_not_overwrite_a_hand_edit`, through `PATCH` of the roster row.
  - `test_late_scan_does_not_move_the_asset_back` (site and location).
  - `test_late_scan_still_marks_the_side_verified` and `test_late_scan_does_not_clear_verified`.
  - `test_late_scan_for_another_move_updates_that_moves_row`.
  - `test_newer_scan_without_a_rule_does_not_block_an_older_one`.
  - `test_future_dated_scan_does_not_block_later_scans`: a scan dated tomorrow, received at 10:00, applies; a scan at 10:05 then applies too.
  - `test_scans_in_order_apply_as_before`, `test_same_time_applies`, `test_late_scan_does_not_move_container_audit_back`, `test_late_container_scan_does_not_overwrite_status`.
  - `test_reprocess_still_replays_every_scan` in `test_scan_reprocess.py`.
  - Migration: columns exist, are nullable and NULL on existing rows; downgrade drops them.
  - Portal: an execution with `older_than_current` shows the text above.
- [ ] **Step 2: Run; the late scan overwrites the status.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run every `tests/test_status_rule*.py tests/test_scan_*.py`, the tests of each writer touched, and the two portal files. Expected: PASS. `npx tsc -b` clean.**
- [ ] **Step 5: Commit** `fix(rules): an older scan never overwrites a newer status or location`

### Task 4: A crate rides on one truck

**Files:**
- Create: `api/migrations/versions/0139_crate_on_one_truck.py`, `api/src/serversherpa/trucks/crates.py`
- Modify: `api/src/serversherpa/db/models.py` (TruckContainer), `api/routes/kiosk.py` (truck load/unload), `api/routes/trucks.py` (create, update), `trucks/bulk_import.py`, `api/schemas.py` where docstrings say otherwise; the portal's truck import preview
- Test: `api/tests/test_trucks_api.py`, `api/tests/test_trucks_bulk_import_service.py`, `api/tests/test_kiosk_trucks_api.py`, `api/tests/test_migration_0139_crate_on_one_truck.py`, the portal's truck import test

**Interfaces:**
- Produces in `crates.py`: `async def put_on_truck(db, truck: Truck, container_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Truck]`: puts each crate on `truck` and returns, for each crate that came off another truck, that truck. Locks the container rows (`FOR UPDATE`, ordered by id) first, so two requests for one crate queue up instead of colliding. Sets `updated_at` on every truck it changed. Commits nothing. A crate already on `truck` is left alone.
- Produces: `async def current_truck(db, container_id) -> Truck | None`.
- Unique index `uq_truck_containers_container_id` on `truck_containers(container_id)`, replacing `ix_truck_containers_container_id` from 0135.

Behavior:
- Upgrade: a crate on several trucks keeps the link added last (`added_at`, then `truck_id`). Each removed link writes an `audit_log` row for the truck it came off: `entity_type 'truck'`, `action 'update'`, `changes {"containers": {"from": [name], "to": []}, "note": "The crate was on two trucks; the most recent one keeps it."}`, no actor.
- Portal create and update, the import and the kiosk all use `put_on_truck`. The truck a crate came off gets its own audit row (`action "update"`, `containers` from/to as full lists of names, the import's vocabulary). The kiosk keeps the audit row and reply it has now.
- Import: a crate named by two rows of one file is an error on both: `container '<name>' is on more than one row`. Every previewed row carries `crate_moves: [{"container": name, "from_truck": name}]`, empty when none, and the portal's preview shows each as `<crate> comes off <truck>`, for new trucks as well as changed ones.

- [ ] **Step 1: Write the failing tests**
  - `test_adding_a_crate_in_the_portal_moves_it`: crate on A; `PATCH` B with it: only B holds it, A's audit names it.
  - `test_creating_a_truck_with_a_crate_from_another_moves_it`.
  - `test_kiosk_can_load_a_crate_the_portal_moved`: load, portal move, load back: 200 each time.
  - `test_two_loads_at_once_leave_one_link`: two sessions, two trucks, run together with `asyncio.gather`: neither raises, one link.
  - `test_import_preview_lists_crate_moves`, `test_import_commit_moves_the_crate`, `test_import_refuses_a_crate_on_two_rows`, `test_import_swaps_two_crates_between_trucks`.
  - Migration test: duplicates collapse to the latest, audit row written, a second link raises, downgrade restores the plain index.
  - Portal: the preview shows `Crate 7 comes off Truck A`.
- [ ] **Step 2: Run; the crate is on both trucks.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run every `tests/test_truck*.py tests/test_kiosk_trucks_api.py`, the migration test, the portal test and `npx tsc -b`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(trucks): a crate rides on one truck, whichever screen loads it`

### Task 5: What a client login may change

**Files:**
- Modify: `api/src/serversherpa/api/routes/stakeholders.py`, `portal/src/pages/OrgDirectory.tsx` and whatever else in the portal edits these fields
- Test: `api/tests/test_stakeholders.py`, the portal test of that form

Behavior:
- `remove_contact` runs `_check_rank(db, actor, person_id)` for anyone but the caller, after the contact is found (a missing contact stays 404 `contact_not_found`) and before anything is written. Removing yourself stays allowed.
- `update_org`: for an actor who is not global, `tier`, `status` and `account_manager_id` are refused with 403 `staff_only_field` (`field` names it) when the value differs from the stored one. A value equal to the stored one is dropped, so a form that sends every field still saves. This holds for partners too (`status`, `account_manager_id`), which share the route.
- Portal: for a login that is not staff those three show as plain text, not controls, and are not sent.

- [ ] **Step 1: Write the failing tests**: `test_client_admin_cannot_remove_the_owner` (403 `rank_too_low`, grant still active), `test_client_admin_can_remove_a_viewer`, `test_contact_can_remove_themselves`, `test_removing_an_unknown_contact_is_404`, `test_client_login_cannot_change_tier_status_or_manager` (parametrized), `test_client_login_can_save_the_form_with_those_unchanged`, `test_vendor_login_cannot_change_status_or_manager`, `test_staff_still_can`; portal: a client login sees no tier, status or manager control and saves its phone number.
- [ ] **Step 2: Run; the owner is removed and the tier changes.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `tests/test_stakeholders.py tests/test_client_groups_contacts.py`, other tests that call these routes, the portal test and `npx tsc -b`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(access): client logins can't remove a higher contact or change tier, status or account manager`

### Task 6: Labels that no longer match their server

**Files:**
- Create: `api/src/serversherpa/labels/generate/staleness.py`
- Modify: `labels/generate/runner.py`, `api/routes/labels.py` (preview, generated list, bundle), `db/models.py` (GeneratedLabel docstring)
- Test: `api/tests/test_label_staleness.py` (new), `api/tests/test_label_generate_runner.py`, `api/tests/test_label_generate_api.py`, `api/tests/test_kiosk_label_bundle_api.py`

**Interfaces:**
- Produces: `SCAN_FIELDS = frozenset({"asset_status", "roster_status", "location_detail", "container_status"})`; `values_differ(stored: dict[str, str], fresh: dict[str, str]) -> bool`; `async def out_of_date_ids(db, labels: Sequence[GeneratedLabel]) -> set[uuid.UUID]`.

Behavior:
- A label is out of date when a value it was printed from is different now. This is worked out when labels are read, from the values stored on the label, so no code that edits a server has to remember to mark it.
- `values_differ` compares the stored keys only. `SCAN_FIELDS` are skipped: every scan changes them. A stored `ft:` key missing now counts as blank; any other key missing now is ignored.
- `out_of_date_ids` builds fresh values exactly as the runner does (`field_values` for a builder template, `values_for_row` with the template's own generation rules otherwise; share the code, don't copy it), one roster query per move and entity kind, only for the entities asked about. Labels with no move, or whose server or crate is no longer on the move, are left out.
- The runner skips a label only when template, version and values all match. The preview counts out-of-date labels under `stale`. The generated list and the bundle (portal and kiosk) return `stale: true` for them. The stored `stale` flag still counts.

- [ ] **Step 1: Write the failing tests**: `test_changing_the_rack_marks_the_label_out_of_date` (bundle says `stale` after a roster `PATCH`), `test_generating_again_replaces_it` (new rack in the code, then `stale` false), `test_generating_again_skips_unchanged_labels`, `test_renaming_the_server_and_changing_the_ru_count_too`, `test_a_scan_does_not_make_a_label_out_of_date`, `test_moving_the_date_marks_every_label_that_prints_it`, `test_crate_rename_marks_the_crate_label`, `test_preview_counts_out_of_date_labels`, `test_kiosk_bundle_says_stale`, for both a builder template and an older one.
- [ ] **Step 2: Run; the label stays ready.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run every `tests/test_label_generate*.py`, the new file and the bundle test. Then time the bundle for a move of 2,000 servers before and after, with a throwaway script, and put both numbers in the report. If it adds more than 1 second, say so as a concern. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(labels): a label whose server changed is out of date and is generated again`

### Task 7: Reports that can be stopped

**Files:**
- Create: `api/src/serversherpa/reports/child_pdf.py`, `api/migrations/versions/0140_report_run_attempts.py`
- Modify: `reports/project_plan/pdf.py`, `reports/project_plan/__init__.py`, the `pdf.py` / `__init__.py` of `move_report`, `move_scan_history`, `timesheet`, `learning_compliance`; `reports/jobs.py`, `reports/worker.py`, `db/models.py` (ReportRun)
- Test: `api/tests/test_report_child_pdf.py` (new), `api/tests/test_report_worker.py`, the project plan PDF tests

**Interfaces:**
- Produces in `child_pdf.py`: `RenderFailed`, `CHILD_GRACE_SECONDS`, `async def run_in_child(target, args: tuple, *, timeout: float, name: str) -> bytes` (moved from `project_plan/pdf.py`, behavior unchanged), and `async def render_html_in_child(html: str, *, timeout: float = 300.0) -> bytes`.
- `project_plan/pdf.py` keeps exporting `render_pdf_in_child`, `RenderFailed` and `CHILD_GRACE_SECONDS`.
- Produces: `report_runs.attempts integer NOT NULL DEFAULT 0`; `jobs.MAX_ATTEMPTS = 3`; `jobs.recover_stale(db) -> RecoveredRuns(requeued: list[uuid.UUID], failed: list[uuid.UUID])`, replacing `requeue_stale`.

Behavior:
- Every PDF the report worker makes is printed in a child process that is killed when the run times out. The two PDFs the API makes itself (learning certificate, code sheet) stay as they are.
- A child killed by the system (out of memory) fails the run with the existing `RenderFailed` text; the worker lives on.
- `claim_next` adds 1 to `attempts`. A stale run with `attempts >= MAX_ATTEMPTS` is failed, not re-queued: `The report worker stopped 3 times while making this report. Try fewer sections, or ask a developer to look at the log.` The person who asked for it is notified as for any failed run.

- [ ] **Step 1: Write the failing tests**: `test_a_slow_render_is_killed` (a target that sleeps; `TimeoutError` in under 5 s; the child is gone), `test_cancelling_the_wait_kills_the_child`, `test_a_child_that_dies_is_render_failed`, `test_html_becomes_a_pdf`, `test_worker_pdf_reports_render_in_a_child` (parametrized over the four reports: `render_pdf_async` is never called), `test_run_that_keeps_crashing_is_failed_after_three_tries` and its notice, `test_first_crash_is_retried`, migration up and down.
- [ ] **Step 2: Run; the render outlives the timeout and the run is re-queued forever.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `tests/test_report*.py tests/test_cli_report_worker.py tests/test_move_report*.py tests/test_move_scan_history*.py tests/test_timesheet*.py tests/test_learning_compliance*.py tests/test_project_plan*.py`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(reports): PDFs render in a process the timeout can kill; a crashing report stops after 3 tries`

### Task 8: Scan counts that count the right scans

**Files:**
- Modify: `api/src/serversherpa/reports/move_scan_history/gather.py`, `api/src/serversherpa/api/routes/scans.py`
- Test: `api/tests/test_move_scan_history_gather.py`, the test file that covers `/scans/stats/daily`

Behavior:
- Move Scan History counts a scan when it is not an off-move sighting and either names this move, or names no move and its server is on no other move's roster.
- `GET /scans/stats/daily` counts raw scans plus processed scans that came from a device (`raw_scan_id IS NOT NULL`), by UTC day of `scanned_at`. Hand edits don't count.

- [ ] **Step 1: Write the failing tests**: `test_scans_from_another_move_are_left_out`, `test_off_move_sightings_are_left_out`, `test_scan_naming_no_move_counts_when_the_server_has_one_move`, `test_scan_naming_no_move_is_left_out_when_the_server_has_two`, `test_daily_counts_include_matched_scans`, `test_daily_counts_leave_out_hand_edits`.
- [ ] **Step 2: Run; wrong counts.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `tests/test_move_scan_history*.py` and every `tests/test_scans*.py`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(scans): Move Scan History and Home count the right scans`

### Task 9: Excel exports that don't freeze the API

**Files:**
- Modify: `api/src/serversherpa/imports/bulk.py` (`build_rows_xlsx`), and its callers in `assets/bulk_update.py`, `people/team_bulk.py`, `api/routes/workers.py`, `sites.py`, `trucks.py`
- Test: `api/tests/test_bulk_xlsx.py` (new)

Behavior: the row number is counted, never read from `ws.max_row`. Every caller builds the workbook with `asyncio.to_thread`. The file's contents don't change, including `=` cells pinned to text.

- [ ] **Step 1: Write the failing tests**: `test_max_row_is_not_read_per_row` (patch `Worksheet.max_row` with a counting property, 50 rows, at most 2 reads), `test_formula_text_stays_text` for `=HYPERLINK(...)`, `test_exports_build_off_the_event_loop` (parametrized over the five exports: the builder records `threading.current_thread()`, never the main one).
- [ ] **Step 2: Run; 50 reads, on the main thread.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the new file and the export tests of the five callers. Time 8,000 rows x 13 columns once: under 2 s; put the number in the report. Expected: PASS.**
- [ ] **Step 5: Commit** `perf(export): Excel exports take linear time and run off the event loop`

### Task 10: Developer deletes that do what they say

**Files:**
- Modify: `api/src/serversherpa/db/models.py` (PersonRole, ContactProfile), `api/src/serversherpa/devtools/cascade.py` (docstrings), `api/src/serversherpa/api/routes/devtools.py`, the portal's Backups tab
- Test: `api/tests/test_devtools_cascade.py`, `api/tests/test_db_testing.py`, the portal's Backups test

Behavior:
- The models declare the CHECK constraints the database has, with the same names and SQL: `person_roles_client_scope_check` (0128), `person_roles_partner_scope_check` (0009), `person_roles_revoke_pair_check` (0002), `contact_profiles_org_scope_check` (0010). Read the live definitions from `pg_constraint`.
- A guard test keeps it so: every CHECK in the migrated database that mentions a nullable foreign key column is declared on that table's model. Any others it finds are declared too.
- `DELETE /devtools/backups/{id}` answers 409 `snapshot_in_use` when an unfinished DB Testing session, or a failed one that can still be reverted, points at that backup. Nothing is deleted from storage. Portal text: `This backup is the snapshot of the DB Testing session that is running. End the session first.`

- [ ] **Step 1: Write the failing tests**: `test_cascade_delete_of_a_client_with_contacts` (preview lists `person_roles` and `contact_profiles` as deleted; the delete succeeds; the person stays), the same for a partner, `test_force_delete_of_a_client_with_contacts`, `test_models_declare_every_check_on_a_nullable_fk`, `test_snapshot_of_an_active_session_cannot_be_deleted` (409, object still in storage), `test_snapshot_of_an_ended_session_can`; portal: the 409 shows the text above.
- [ ] **Step 2: Run; the delete fails on the CHECK, the snapshot is deleted.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `tests/test_devtools*.py tests/test_db_testing*.py`, the portal test and `npx tsc -b`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(devtools): cascade delete handles contacts; a live test snapshot can't be deleted`

### Task 11: Logs that keep real errors

**Files:**
- Modify: `api/src/serversherpa/system/db_logging.py`
- Test: `api/tests/test_db_logging.py`

Behavior:
- `emit` drops a record below the configured level before it is formatted or queued. The level is still refreshed by the flusher thread, and a level set to DEBUG still works.
- `install` sets `botocore`, `boto3`, `s3transfer` and `urllib3` to WARNING, as it already does for `httpx`.

- [ ] **Step 1: Write the failing tests**: `test_records_below_the_level_never_enter_the_queue` (queue size 5: one ERROR then 50 DEBUG records; the ERROR is still queued), `test_debug_level_still_records_debug`, `test_install_quiets_the_storage_client`.
- [ ] **Step 2: Run; the ERROR is gone.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run `tests/test_db_logging.py`. Expected: PASS.**
- [ ] **Step 5: Commit** `fix(logging): filter by level before the queue so errors are never pushed out`

---

## After the last task

Mark the fixed findings in `docs/api-code-review-2026-12-22.md` with their commits, run the whole API suite split over several databases, the whole portal suite, `npx tsc -b`, and the four migrations up, down and up again on a scratch database.
