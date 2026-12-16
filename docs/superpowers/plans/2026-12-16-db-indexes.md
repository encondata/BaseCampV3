# Database indexes (SS-545, SS-546, SS-555, SS-559) — implementation plan

Spec: none written separately. The binding requirements are the Harbor
Master cards SS-545, SS-546, SS-555 (trigram part) and SS-559, plus the
2026-12-15 index re-check, as restated in Global Constraints below.

Branch `db-indexes`, worktree `.claude/worktrees/db-indexes`, off main
0d3651a11. Migration head on main is 0134; this adds 0135.

## Global Constraints

- **Running tests.** From `api/` in the worktree, always:
  `PYTHONPATH=src SS_TEST_DB=serversherpa_test_dbidx .venv/bin/pytest <files> -q`
  `.venv` is a symlink to the main checkout's venv, whose editable install
  points at the MAIN checkout's source; without `PYTHONPATH=src` the tests
  silently import main's code instead of this branch's. conftest creates and
  migrates `serversherpa_test_dbidx` itself. Never run the whole API suite
  (it takes over 2 hours); run the files each task names, FOREGROUND, in one
  run, with a long timeout (600000 ms). Never background a test run.
- **Never touch the dev database** (`serversherpa` on localhost:5433): no
  `alembic upgrade` against it, no writes. The dev stack runs from main.
- **Migration 0135** `api/migrations/versions/0135_db_indexes.py`,
  `revision = "0135"`, `down_revision = "0134"`. Plain `CREATE INDEX` /
  `DROP INDEX` inside alembic's normal transaction (tables are small; no
  CONCURRENTLY). `downgrade()` restores the exact previous state.
- **Indexes to ADD** (exact names and definitions):
  - `ix_log_entries_at` ON log_entries (at)
  - `ix_assets_name` ON assets (name)  — CITEXT btree, for the scan matcher's name tier
  - `ix_people_rfid_tag_lower` ON people (lower(rfid_tag))  — matcher badge tier compares lower()
  - `ix_assets_name_trgm` ON assets USING gin ((name::text) gin_trgm_ops)
  - `ix_assets_serial_number_trgm` ON assets USING gin ((serial_number::text) gin_trgm_ops)
  - `ix_assets_rfid_tag_trgm` ON assets USING gin ((rfid_tag::text) gin_trgm_ops)
  - `ix_containers_name_trgm` ON containers USING gin ((name::text) gin_trgm_ops)
  - `ix_containers_rfid_tag_trgm` ON containers USING gin ((rfid_tag::text) gin_trgm_ops)
  - `ix_status_rule_executions_processed_scan_id` ON status_rule_executions (processed_scan_id)
  - `ix_truck_containers_container_id` ON truck_containers (container_id)
- **Indexes to DROP** (each is a leading prefix of another index on the same
  table); downgrade recreates each with exactly this definition:
  - `raw_scans_scanned_at_idx`: `CREATE INDEX raw_scans_scanned_at_idx ON raw_scans USING btree (scanned_at DESC)` (covered by raw_scans_scanned_at_id_idx)
  - `initiative_assets_initiative_idx`: `... ON initiative_assets USING btree (initiative_id)` (covered by initiative_assets_uniq)
  - `initiative_people_initiative_idx`: `... ON initiative_people USING btree (initiative_id)` (covered by initiative_people_uniq)
  - `initiative_links_parent_idx`: `... ON initiative_links USING btree (parent_id)` (covered by initiative_links_uniq)
  - `device_dhcp_leases_device_idx`: `... ON device_dhcp_leases USING btree (device_id)` (covered by device_dhcp_leases_device_mac_uniq)
  - `site_survey_data_site_idx`: `... ON site_survey_data USING btree (site_id)` (covered by site_survey_data_site_field_uniq)
- `pg_trgm` is already installed (wiki migration). Do not create extensions.
- The asset/container `name`, `serial_number` and `rfid_tag` columns are
  CITEXT. A `gin_trgm_ops` index on `(col::text)` is used ONLY when the
  query also casts: `CAST(col AS TEXT) ILIKE …`. A plain `col ILIKE …` on
  citext is a sequential scan. Text ILIKE is case-insensitive too, so
  results do not change.
- Models (`db/models.py`) do not declare these tables' indexes today; do not
  add `Index(...)` entries for them. The migration is the single source.
- American English in comments and docs. Comments say why, briefly.
- Commit messages end with:
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`

## Task 1: Migration 0135 adding and dropping the indexes

**Files:**
- Create `api/migrations/versions/0135_db_indexes.py`
- Create `api/tests/test_migration_0135_db_indexes.py`
- Modify `api/tests/test_migration_0108_raw_scans_paging_indexes.py`

**Steps:**
1. Write `0135_db_indexes.py` in the house style (see 0134 and 0131 for the
   header docstring and revision variables). Docstring: one short paragraph
   per group (matcher indexes, log retention, trigram search, FK lookups,
   dropped duplicates), naming the cards SS-545, SS-546, SS-555, SS-559.
   `upgrade()` creates every index in "Indexes to ADD" and drops every index
   in "Indexes to DROP". `downgrade()` drops the added ones and recreates the
   dropped ones with their exact definitions. Use `op.execute` with raw SQL
   for the expression and GIN indexes; `op.create_index` is fine for plain
   ones.
2. `test_migration_0108_raw_scans_paging_indexes.py::test_the_older_indexes_are_untouched`
   asserts `raw_scans_scanned_at_idx` exists. 0135 drops it on purpose:
   remove that name from the asserted set and add a one-line comment that
   0135 dropped it as a duplicate of raw_scans_scanned_at_id_idx.
3. Write `test_migration_0135_db_indexes.py`:
   - At head (the `db` fixture): every ADD index exists with the expected
     definition fragment (e.g. `gin_trgm_ops`, `lower(rfid_tag)`), and none of
     the DROP indexes exist.
   - Downgrade/upgrade round trip on a throwaway database, following
     `tests/test_migration_0131_push_notifications.py` (its `throwaway_url`
     fixture and `_alembic` helper from test_migration_0099): upgrade head,
     downgrade to 0134 and check the six dropped indexes are back with their
     original definitions and the ten added ones are gone, then upgrade head
     again.
   - Planner checks on the `db` fixture, inside the test's transaction, with
     `SET LOCAL enable_seqscan = off` (tables are tiny, so the planner would
     otherwise always pick a seq scan): `EXPLAIN` of
     `SELECT id FROM assets WHERE name = 'x' AND archived_at IS NULL LIMIT 2`
     mentions `ix_assets_name`; `EXPLAIN` of
     `SELECT id FROM people WHERE lower(rfid_tag) = 'abc' AND archived_at IS NULL LIMIT 2`
     mentions `ix_people_rfid_tag_lower`; `EXPLAIN` of
     `DELETE FROM log_entries WHERE at < now() - interval '30 days'` mentions
     `ix_log_entries_at`.
4. Run: `test_migration_0135_db_indexes.py`, `test_migration_0108_raw_scans_paging_indexes.py`,
   `test_scan_matching.py`, `test_log_service.py`. All pass.
5. Commit: `feat(db): migration 0135 adds matcher, log, trigram and FK indexes, drops six duplicate indexes`.

## Task 2: Log retention without DISTINCT, every 5 minutes

**Files:**
- Modify `api/src/serversherpa/system/log_service.py`
- Modify `api/tests/test_log_service.py`

**Background.** `enforce_retention` runs every 10 s tick. It reads the whole
log table with `SELECT DISTINCT process FROM log_entries`, then per process
deletes past the row cap, then deletes rows older than the age cutoff.

**Steps:**
1. Replace `SELECT DISTINCT process FROM log_entries` with a recursive
   "skip scan" that walks the existing `log_entries_process_id_idx`
   (process, id) index one distinct value at a time:
   ```sql
   WITH RECURSIVE p AS (
     (SELECT process FROM log_entries ORDER BY process LIMIT 1)
     UNION ALL
     SELECT (SELECT process FROM log_entries WHERE process > p.process
             ORDER BY process LIMIT 1)
     FROM p WHERE p.process IS NOT NULL)
   SELECT process FROM p WHERE process IS NOT NULL
   ```
   It returns exactly the same set as DISTINCT (every process that has rows),
   so a process missing from the `processes` registry is still trimmed.
2. Run retention at most every `RETENTION_EVERY_SECONDS = 300` in
   `run_forever`, on a monotonic clock, and on the first tick. The web probe
   (every tick) and forwarding keep their own pace. `run_once` still runs
   retention every call. Keep the gate a small pure helper (for example
   `_retention_due(now, last) -> bool`) so it is testable without the loop.
3. Tests in `test_log_service.py`: the existing retention tests still pass;
   add one where three processes have rows and each is trimmed to the cap
   (proves the skip scan finds all processes, including one whose name sorts
   last); add tests for the gate helper (due on first call, not due at
   299 s, due at 300 s).
4. Run: `test_log_service.py`, `test_log_service_forwarding.py`,
   `test_cli_log_service.py`. All pass.
5. Commit: `perf(log-service): retention finds processes with an index skip scan and runs every 5 minutes`.

## Task 3: Search and Asset Lookup use the trigram indexes

**Files:**
- Modify `api/src/serversherpa/api/routes/search.py`
- Modify `api/src/serversherpa/services/asset_lookup.py`
- Create `api/tests/test_search_trigram_plans.py`

**Steps:**
1. In `search.py` `global_search`, the asset block's
   `Asset.serial_number.ilike(needle)`, `Asset.name.ilike(needle)`,
   `Asset.rfid_tag.ilike(needle)` and the container block's
   `Container.name.ilike(needle)`, `Container.rfid_tag.ilike(needle)` become
   `sa.cast(<col>, sa.Text).ilike(needle)` (same needle, same escape
   handling as today). Leave the people, org, model and initiative blocks
   alone (small tables). Add one short comment on why the cast is there
   (citext columns; the trigram index is on `col::text`).
2. In `asset_lookup.py` `find_assets`, the part-name fallback
   `Asset.name.ilike(f"%{…}%", escape="\\")` becomes the same cast. Leave the
   exact-match RFID key expression untouched.
3. `test_search_trigram_plans.py`: build the real SQLAlchemy statements the
   code runs (or a faithful copy of their WHERE clause), compile them with
   the PostgreSQL dialect and `literal_binds`, and `EXPLAIN` each inside the
   test transaction with `SET LOCAL enable_seqscan = off`. Assert the plan
   uses `ix_assets_name_trgm`, `ix_assets_serial_number_trgm`,
   `ix_assets_rfid_tag_trgm` (global search asset OR), the two container
   trigram indexes (global search container OR), and `ix_assets_name_trgm`
   (Asset Lookup fallback). Prefer reaching the statement through a small
   seam over copying SQL, so the test fails if the code drops the cast; if
   you add a seam, keep it minimal (e.g. a module-level helper that builds
   the WHERE clause, used by the route).
4. Run: `test_search_trigram_plans.py`, `test_search_api.py`,
   `test_search_assets.py`, `test_search_containers.py`,
   `test_search_initiatives.py`, `test_kiosk_asset_lookup_api.py`. All pass.
5. Commit: `perf(search): asset and container substring search casts citext to text so the trigram indexes apply`.
