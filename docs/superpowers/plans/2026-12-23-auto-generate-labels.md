# Auto generate labels on location update — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A System settings › Labels switch that makes an asset's labels generate again when its source or destination changes on an initiative.

**Architecture:** The switch is a `system_config` section. The two writers of roster locations call one function, which reads the switch and adds rows to a `label_refresh_queue` table in the caller's transaction. `label-worker` empties that table between runs, reusing the runner's per-asset generation.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, pytest; React, TypeScript, vitest.

**Spec:** docs/superpowers/specs/2026-12-23-auto-generate-labels-design.md

## Global Constraints

- Section `labels`, key `auto_generate_on_location_update`, default `False`.
- Location fields, exactly: `source_pod`, `source_rack`, `source_ru`, `source_position`, `destination_pod`, `destination_rack`, `destination_ru`, `destination_position`.
- Switch title: `Auto generate labels on location update`. Tab label: `Labels`. Tab path: `/settings/labels`. American English in all copy and comments.
- Queue rows are added in the caller's transaction; the queue function never commits.
- No new notifications, lists, badges or run-history entries.
- Work only in this worktree. Never touch the main checkout, the dev database `serversherpa`, running dev servers or workers, or databases named `serversherpa_test_orgroles*`.
- API tests: from `api/`, `SS_TEST_DB=serversherpa_test_autolabels PYTHONPATH=$PWD/src .venv/bin/python -m pytest <files> -q`. Without `PYTHONPATH` the main checkout's code is tested. Never run the whole API suite (over 2 hours).
- Portal tests: from `portal/`, `npx vitest run <files>`; types with `npx tsc --noEmit`. Never run `npm install` (node_modules is a link to the main checkout).
- `api/.venv`, `portal/node_modules` and `.env` are links; never commit them.

## Review Focus

- Same value saved again (`12` over `12.0`, or `""` over empty): nothing is queued. → Task 2
- Asset taken off the initiative between the edit and the refresh: its queue row goes away, no label, no error. → Task 2
- Edit made while a run is processing the same initiative: the label ends up with the newer location. → Task 2
- One asset's broken template: the other queued assets still get their labels, and the queue does not retry forever. → Task 2
- Re-import where only some rows moved: only those are queued. → Task 3
- One label the database refuses inside a batch of 200: the other 199 are written and the counts say so. → Task 5

---

### Task 1: The setting (API)

**Files:**
- Modify: `api/src/serversherpa/system/config_store.py` (DEFAULTS), `api/src/serversherpa/api/schemas.py` (beside `AiLookupConfigOut`), `api/src/serversherpa/api/routes/system.py` (after the AI lookup routes; add Labels to the module docstring)
- Test: `api/tests/test_label_settings_api.py`

**Interfaces:**
- Produces: `GET /system/labels` and `PUT /system/labels`, both answering `LabelSettingsOut {auto_generate_on_location_update: bool}`; `read_section(db, "labels")["auto_generate_on_location_update"]`.

- [ ] **Step 1: Write the failing tests**, modeled on `tests/test_ai_lookup_config_api.py` (same login helpers):
  - `test_off_by_default`: GET as staff → 200, `{"auto_generate_on_location_update": False}`.
  - `test_staff_cannot_change`: PUT as staff → 403.
  - `test_put_saves_and_audits`: PUT `true` as super admin → 200 and `True`; GET says `True`; the `AuditLog` row with action `label_settings_update` has `changes["auto_generate_on_location_update"] == {"from": False, "to": True}`.
  - `test_same_value_writes_no_audit`: PUT `false` → 200, no such audit row.
  - `test_rejects_bad_values`: PUT `{"nope": true}` → 422 and `{"auto_generate_on_location_update": "maybe"}` → 422.
- [ ] **Step 2: Run them**; expected: 404s.
- [ ] **Step 3: Implement.** `LabelSettingsIn` is a partial update with `extra="forbid"`, like `AiLookupConfigIn`. Routes `get_label_settings` / `put_label_settings`, `LABELS_SECTION = "labels"`, permissions `settings:view` / `settings:change`, audit `entity_id="labels"`.
- [ ] **Step 4: Run** the new file plus `tests/test_ai_lookup_config_api.py`; expected: PASS. Run `.venv/bin/ruff check` on the changed files if the repo configures ruff.
- [ ] **Step 5: Commit** `feat(api): label settings section with the auto-generate switch`.

### Task 2: The queue and the refresh (API, label worker)

**Files:**
- Create: `api/migrations/versions/0141_label_refresh_queue.py` (down_revision `0140`), `api/src/serversherpa/labels/generate/refresh.py`
- Modify: `api/src/serversherpa/db/models.py` (after `GeneratedLabel`), `api/src/serversherpa/labels/generate/runner.py`, `api/src/serversherpa/labels/generate/worker.py`, `api/src/serversherpa/labels/generate/__init__.py` (docstring), `api/src/serversherpa/cli.py` (`label_worker` docstring and `--once`)
- Test: `api/tests/test_label_refresh.py`, `api/tests/test_migration_0141_label_refresh_queue.py`

**Interfaces:**
- Consumes: `read_section(db, "labels")["auto_generate_on_location_update"]` (Task 1).
- Produces, in `labels/generate/refresh.py`:
  - `LOCATION_FIELDS: tuple[str, ...]` (the eight fields)
  - `def location_of(row: InitiativeAsset) -> tuple` (their values, in order)
  - `async def queue_location_refresh(db: AsyncSession, initiative_id: uuid.UUID, asset_ids: Collection[uuid.UUID]) -> int` (rows added; 0 when the switch is off or `asset_ids` is empty; de-duplicates; never commits)
  - `async def refresh_once(sessionmaker) -> bool` (one batch; False when nothing could be done)
- Produces the model `LabelRefresh`, table `label_refresh_queue`: `id` uuid primary key `gen_random_uuid()`, `initiative_id` uuid NOT NULL → `initiatives.id` ON DELETE CASCADE, `asset_id` uuid NOT NULL → `assets.id` ON DELETE CASCADE, `created_at` timestamptz NOT NULL default `now()`. No unique constraint: an edit during a refresh must add its own row and must never wait on the worker's lock.

**How `refresh_once` works** (the signature does not determine this):
1. Take up to 200 rows, oldest first, `FOR UPDATE SKIP LOCKED`, leaving out initiatives that have a `running` run. None → return False.
2. Per initiative: `load_move`, then `load_roster(db, initiative_id, "asset", asset_ids)`. Assets no longer on the initiative are simply absent.
3. The label types and DPIs to make are the distinct `(label_type, dpi_key)` of the initiative's `generated_labels` with `entity_type = "asset"`. When it has none: `FIRST_LABEL_TYPES = ("top", "front")` at `FIRST_LABEL_DPI = "300"`, leaving out a type that is not an active `type` in `label_vocab` or for which `select_template` finds nothing (an info line, not a warning).
4. For each, the template per asset is that of the asset's own label, else that of the initiative's newest label of that type and DPI (`generated_at`), else `select_template(db, label_type, destination_site_id or origin_site_id, dpi_key)`. A template that is not active, is a tree parent, or prints at another DPI is replaced by the `select_template` choice too. None for a type already in use → log a warning and go on. An asset with no label of that type and DPI is left out when all eight of its location fields are empty.
5. Generate through the runner's `_generate_one` with `regenerate_existing=False` and `run_id=None`, so an unchanged label is skipped and one asset's error stays its own. Give `_load_existing_for_type` an optional `entity_ids` filter instead of loading every label. Pull the template-usable check and the size/DPI/`printed_from` setup out of `process_run` into helpers both use, rather than copying them.
6. Delete exactly the rows taken, commit, log one info line per initiative (assets, generated, skipped, errors) and a warning with the details when there were errors.
7. An unexpected exception for one initiative: roll back, log it with its traceback, then delete that initiative's taken rows in a new session so they are not retried forever. If that delete fails too (the database is down), let it raise; the rows stay and are tried again. Other initiatives' rows must not be lost to it: process one initiative per transaction.

**Worker:** `run_forever` calls `refresh_once` before `run_once` on each pass, with its own log-once-per-outage handling (a failing refresh never blocks runs, and the reverse). Sleep only when neither did anything. Paused workers do neither. `--once` empties the refresh queue, then processes at most one run; keep its two messages.

- [ ] **Step 1: Write the failing tests** in `test_label_refresh.py`. Reuse `_seed_initiative`, `_seed_template`, `_queued_run` from `tests.test_label_generate_runner` (203 DPI templates); seed labels by calling `process_run`; turn the switch on with a `SystemConfig(section="labels", data={"auto_generate_on_location_update": True})` row, and make sure it cannot leak into other tests (check how existing tests reset `system_config`).
  - `test_switch_off_queues_nothing`: returns 0, table empty.
  - `test_switch_on_queues_each_asset_once`: ids `[a, a, b]` → 2 rows; nothing visible to another session before the caller commits.
  - `test_location_of_ignores_equal_numbers`: `Decimal("12")` and `Decimal("12.0")` give equal tuples; changing any one of the eight fields gives a different tuple (parametrize over `LOCATION_FIELDS`).
  - `test_refresh_replaces_only_the_moved_assets_label`: template code `{asset_id}|{destination_raw}`; change one asset's `destination_rack` to `NAP11 R99`; after `refresh_once` that label's code holds `NAP11 R99`, its `run_id` is NULL, the other labels' `generated_at` is unchanged, `out_of_date_ids` is empty and the queue is empty.
  - `test_refresh_covers_every_type_and_dpi_in_use`: labels at `top`/203 and `rail`/300 → both replaced.
  - `test_first_labels_are_top_and_front_at_300`: no labels on the initiative, active `top` and `front` templates at 300 and a `rail` one → a `top` and a `front` label at 300, no `rail`.
  - `test_first_labels_skip_a_type_without_a_template_or_switched_off`: only `top` has a template → only `top`; with neither → no labels, queue emptied, returns True, no warning logged; `front` inactive in `label_vocab` → only `top`.
  - `test_asset_without_a_label_gets_the_types_in_use`: siblings have `top`/203 only → it gets `top`/203 and no `front`.
  - `test_empty_location_makes_no_first_label`: all eight fields empty and no label → none; an asset that has a label and whose location was cleared → its label is replaced.
  - `test_keeps_the_hand_picked_template`: the label came from a template that `select_template` would not choose; the refresh still uses it.
  - `test_switched_off_template_falls_back_to_the_automatic_choice`, and `test_no_usable_template_keeps_the_old_label` (old code unchanged, queue empty, warning logged).
  - `test_unchanged_text_is_skipped`: a template that prints only the source, destination edited → `generated_at` unchanged.
  - `test_asset_no_longer_on_the_initiative`: queue emptied, no error.
  - `test_waits_for_a_running_run`: with a `running` run `refresh_once` returns False and keeps the row; once it is `completed` the label has the new location.
  - `test_row_added_during_a_refresh_is_kept`: a second session commits another row for the same asset while a refresh is under way (patch `_generate_one` to do it) → one row left afterwards, and the next `refresh_once` returns True.
  - `test_one_broken_asset_does_not_stop_the_rest` and `test_a_failing_initiative_is_dropped_and_others_go_on`.
  - `test_run_once_path`: the CLI `--once` flow empties the queue and still processes a queued run.
- [ ] **Step 2: Write the migration test**, modeled on `tests/test_migration_0140_report_run_attempts.py`: at head the table exists with those columns and both cascades; upgrade from `0139`/`0140` and downgrade work; deleting an asset or an initiative removes its queue rows.
- [ ] **Step 3: Run**; expected: import errors.
- [ ] **Step 4: Implement** migration, model, `refresh.py`, runner helpers, worker, CLI. Update the docstrings that say what the worker and the package do.
- [ ] **Step 5: Run** both new files plus `tests/test_label_generate_runner.py tests/test_label_staleness.py tests/test_label_generate_api.py tests/test_devtools_cascade.py tests/test_cleanup_history.py`; expected: PASS. A test that lists tables and now misses the new one is updated, not loosened.
- [ ] **Step 6: Commit** `feat(api): label worker generates an asset's labels again after a location update`.

### Task 3: The two places a location is edited (API)

**Files:**
- Modify: `api/src/serversherpa/api/routes/initiatives.py` (`update_initiative_asset`), `api/src/serversherpa/imports/move_assets.py` (`run_import`; the move setup wizard calls it too)
- Test: `api/tests/test_label_refresh_triggers.py`

**Interfaces:**
- Consumes: `LOCATION_FIELDS`, `location_of`, `queue_location_refresh`, `refresh_once`, `LabelRefresh` (Task 2).

- [ ] **Step 1: Write the failing tests.** For the route, use the helpers of `tests/test_initiative_assets_api.py`; for the import, those of `tests/test_move_asset_import_commit.py`.
  - `test_edit_queues_the_asset` parametrized over the eight fields; switch on → one row with the right initiative and asset.
  - `test_edit_with_the_switch_off_queues_nothing`.
  - `test_other_fields_queue_nothing`: `owner`, `priority_wave`, `source_verified`, `status`.
  - `test_same_value_queues_nothing`: `destination_ru` 12 saved over 12, and `source_rack` `""` over NULL.
  - `test_failed_rule_leaves_no_queue_row`: location and status in one PATCH, the rule fails → 409 and an empty queue (see how existing tests make a rule fail).
  - `test_reimport_queues_only_the_moved_rows`: three rows imported, imported again with one `destination_rack` changed → one row.
  - `test_first_import_queues_the_rows_with_a_location`: three new rows, one with none of the eight fields → two rows queued.
  - `test_import_with_the_switch_off_queues_nothing`, `test_import_check_queues_nothing` (`write=False`), `test_uncommitted_import_queues_in_the_same_transaction` (`commit=False`, rolled back → empty queue).
  - `test_edit_to_new_label`: labels generated, PATCH the destination, `refresh_once` → `GET /labels/generated` for that asset has the new location and `stale` false.
- [ ] **Step 2: Run**; expected: FAIL, no rows.
- [ ] **Step 3: Implement.** Route: after the field diff, when any `LOCATION_FIELDS` is in `changes`. Import: compare `location_of(assoc)` around `_apply_row`; a new roster row counts when any of its eight fields is filled in, an existing one when any changed. Queue each batch's assets in that batch's own transaction (beside the Owner re-match), including the last one and a cancelled import's.
- [ ] **Step 4: Run** the new file plus `tests/test_initiative_assets_api.py tests/test_move_asset_import_commit.py tests/test_move_asset_import_api.py tests/test_generated_serials.py` and the move setup tests; expected: PASS.
- [ ] **Step 5: Commit** `feat(api): location edits and re-imports queue the asset's labels`.

### Task 4: The Labels tab (portal)

**Files:**
- Create: `portal/src/components/settings/LabelControls.tsx`, `portal/src/components/settings/LabelControls.test.tsx`
- Modify: `portal/src/lib/api.ts` (after the AI lookup config), `portal/src/pages/Settings.tsx`, `portal/src/App.tsx`, `portal/src/pages/Settings.test.tsx`

**Interfaces:**
- Consumes: `GET`/`PUT /system/labels` (Task 1).
- Produces: `interface LabelSettings { auto_generate_on_location_update: boolean }`, `getLabelSettings()`, `updateLabelSettings(patch: Partial<LabelSettings>)`, `LabelControls({ canChange })`.

**Copy:** section heading `Labels`; section text `How asset labels are generated.`; switch title `Auto generate labels on location update`; hint `When an asset's source or destination is set or changed on an initiative, generate its labels with the new location. Covers the label types and printer DPIs that initiative already has, or Top and Front at 300 DPI when it has none yet. When off, labels are only made on Generate Labels.` Errors: `Could not load label settings.` / `Could not save.`

- [ ] **Step 1: Write the failing tests**, modeled on `AiLookupControls.test.tsx`: shows the server's value (on and off); a click sends `{ auto_generate_on_location_update: true }` and shows the answer; a failed save shows the error and keeps the old value; disabled without `canChange` and until loaded; a failed load shows its error. In `Settings.test.tsx`: `/settings/labels` selects the Labels tab and shows the heading; the tab sits right after Branding.
- [ ] **Step 2: Run**; expected: FAIL.
- [ ] **Step 3: Implement** with the existing `set-section`, `set-head`, `set-row`, `set-label` and `Switch` idioms, no new CSS. The switch must be reachable by its title for screen readers if `Switch` supports a label. Add the route in `App.tsx` and `settingsTabFor`, and the tab to the file comment.
- [ ] **Step 4: Run** both test files and `npx tsc --noEmit`; expected: PASS, no type errors.
- [ ] **Step 5: Commit** `feat(portal): System settings › Labels with the auto-generate switch`.

### Task 5: Write labels in batches (SS-553; done after Task 2, before Task 3)

**Files:**
- Modify: `api/src/serversherpa/labels/generate/runner.py`, `api/src/serversherpa/labels/generate/refresh.py`
- Test: `api/tests/test_label_generate_runner.py`, `api/tests/test_label_refresh.py`

**Interfaces:**
- Consumes: `_generate_one`, `_upsert_label` (runner), `refresh_once` (Task 2).
- Produces: rendering and writing as two steps in `runner.py`, shared by `process_run` and `refresh_once`: rendering one row gives a skip, an error, or a label waiting to be written; `async def _write_labels(db, pending) -> list[tuple[<pending label>, Exception]]` writes the waiting labels and returns the ones the database refused.

**Rules the signature does not determine:**
- One `INSERT ... VALUES (many) ON CONFLICT ... DO UPDATE SET col = excluded.col` per batch, in one savepoint. If it fails, roll back to the savepoint and write that batch one label at a time, each in its own savepoint. Keep the inline `NIL_UUID_SQL` literal in the conflict target (its comment says why).
- `generated` counts a label only after it is written; a refused one counts as an error with the same `error_summary` / `error_details` entry as today. Write before every commit: the batch boundary, the end of the run, and a cancel. A `processed` count never includes an unwritten label.
- `run.current_item`, heartbeat, cancel check, skip rules and statuses do not change. Existing regression tests keep proving what they prove; adapt how they inject a failure, not what they assert.

- [ ] **Step 1: Write the failing tests.**
  - `test_a_batch_is_one_statement`: count `INSERT INTO generated_labels` statements with a SQLAlchemy `before_cursor_execute` listener; 25 assets, one type → 1 statement. With `BATCH_SIZE` patched to 10 → 3.
  - `test_one_refused_label_costs_only_itself`: a real database refusal for one of 12 → 11 written, `generated == 11`, `errors == 1`, its error row names the item.
  - `test_regenerate_replaces_every_field`: a second run with `regenerate_existing=True` after a template version change updates `code`, `values`, `template_version`, `run_id`, `generated_at` and clears `stale` on every row.
  - `test_cancel_keeps_the_written_batch`: canceled after the first batch → that batch's labels exist and `generated` matches the table.
  - `test_refresh_writes_in_one_statement`: 25 queued assets → 1 statement.
- [ ] **Step 2: Run them**; expected: the statement counts fail.
- [ ] **Step 3: Implement**, and update the runner docstring's session-discipline section.
- [ ] **Step 4: Run** both files plus `tests/test_label_staleness.py tests/test_label_generate_api.py`; expected: PASS.
- [ ] **Step 5: Measure** with a throwaway script outside the repo, on the test database: 1,000 assets × 2 types, before (the commit this task starts from) and after. Report seconds and the number of statements for both, and that `code` and `values` are identical per asset and type.
- [ ] **Step 6: Commit** `perf(api): label runs write a batch of labels in one statement (SS-553)`.
