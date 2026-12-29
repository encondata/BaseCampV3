# Raw F-Ts in the import — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Drop a client's raw From-To on a move, match its columns once, and have every later version import the same way without losing asset statuses or storing sensitive columns.

**Architecture:** The browser reads the file, matches it, strips the sensitive columns and uploads a cleaned one-sheet workbook plus a small `ft` JSON field (header row, name map, matches). The API refuses raw files before storing anything, saves the matches on the move or wizard draft, and the import worker updates only the columns the file carries, recording what changed.

**Tech Stack:** FastAPI, SQLAlchemy async, Alembic, Postgres, openpyxl, pytest; React, TypeScript, SheetJS (`xlsx` 0.20.3), vitest.

**Spec:** `docs/superpowers/specs/2026-12-28-raw-ft-in-imports-design.md` (approved 2026-12-28). Read it with this plan.

## Global Constraints

- Work only in this feature's worktree. Never touch the main checkout, the dev database `serversherpa`, or running dev servers and workers.
- API tests, from `api/`: `SS_TEST_DB=serversherpa_test_rawft PYTHONPATH=$PWD/src .venv/bin/python -m pytest <files> -q`. Without `PYTHONPATH` the main checkout's code is tested. Never run the whole API suite (over 2 hours).
- Portal tests, from `portal/`: `npx vitest run <files>`; types with `npx tsc --noEmit`. Never run `npm install` (node_modules is a link to the main checkout).
- Run everything in the foreground. Never commit `api/src/serversherpa/_dev_reload.py`.
- The client's original file never leaves the browser. If the template columns fail to load, the import pages show an error and upload nothing.
- The values of stripped columns never reach the server or a log line. Their names appear only in the saved matches, so the choice is remembered.
- JSONB columns are reassigned, never edited in place.
- Migration number 0142 (`down_revision` 0141). New columns are nullable or defaulted.
- American English; 24-hour times; ComboBox, DataTable and `chip c-*` idioms; theme colors only; action buttons always visible.
- Commit messages end with `Co-Authored-By: Claude Opus 5.6 <noreply@anthropic.com>`.

## Review Focus

1. **The same file uploaded twice:** every row is "unchanged", no status moves, no "FT updated" appears. (Task 4)
2. **A value that only looks different** (`12` against `12.0`, trailing spaces): not a change. (Task 4)
3. **A serial listed twice in an updated F-T:** one record whose "from" is the value before the import. (Task 4)
4. **A skipped column named exactly like ours** (a second `Owner`): never fills Owner, still kept in `raw_ft` as `Owner`. (Tasks 3 and 6)
5. **A different file, sheet or header row chosen after matching:** the old matches are not sent with it. (Task 8)

## File Structure

| File | Responsibility |
|---|---|
| `api/migrations/versions/0142_ft_updates.py` | the four new columns |
| `api/src/serversherpa/imports/sensitive.py` (new) | which headers are sensitive |
| `api/src/serversherpa/imports/upload_check.py` (new) | refuse a file before it is stored |
| `api/src/serversherpa/imports/ft_matches.py` (new) | validate and merge saved matches |
| `api/src/serversherpa/imports/ft_record.py` (new) | compare a row with the roster, record the update, decide the chip |
| `imports/parsing.py`, `move_assets.py`, `worker.py`, `move_setup.py` | header row, present columns, client names, no status reset |
| `portal/src/lib/fixtures/sensitiveHeaders.json` (new) | shared cases, read by both test suites |
| `portal/src/lib/ftSensitive.ts` (new) | the browser's sensitive rule |
| `portal/src/lib/ftConvert.ts` | suggestions, template detection, cleaned file |
| `portal/src/lib/ftMatches.ts` (new) | apply and build saved matches |
| `portal/src/components/imports/FtMatchPanel.tsx` (new) | the shared match step: sheet, header row, table, notes |
| `portal/src/components/imports/FtUpdateBlock.tsx` (new) | old and new values on the asset's page |

---

### Task 1: Columns, models and API output

**Files:**
- Create: `api/migrations/versions/0142_ft_updates.py`, `api/src/serversherpa/imports/ft_record.py`
- Modify: `api/src/serversherpa/db/models.py` (Initiative, InitiativeAsset), `api/src/serversherpa/api/schemas.py` (InitiativeAssetOut), `api/src/serversherpa/api/routes/initiatives.py` (`_initiative_asset_rows`), `portal/src/lib/api.ts` (InitiativeAssetRow)
- Test: `api/tests/test_ft_record.py`, `api/tests/test_migration_0142_ft_updates.py`

**Interfaces:**
- Produces: `initiatives.ft_matches` JSONB null; `initiative_assets.ft_updated_at` timestamptz null, `ft_location_changed` boolean not null default false, `ft_changes` JSONB null.
- Produces: `ft_record.is_flagged(changes: dict | None) -> bool`: true when `changes["status"]` is not in `racks.recheck.RESETTABLE`; false for None.
- Produces: `InitiativeAssetOut` and `InitiativeAssetRow` gain `ft_updated_at`, `ft_location_changed`, `ft_changes`, `ft_flagged`.
- TypeScript: `interface FtChanges { job_id: string | null; status: string; fields: Record<string, { from: unknown; to: unknown } | { changed: true }> }`.

- [ ] **Step 1: Write the failing tests.** Migration test: follow `test_migration_0094_cleanup_indexes.py`; assert all four columns exist after upgrade with the types above and are gone after downgrade. Record test:

```python
@pytest.mark.parametrize("status,flagged", [
    ("loaded_in_system", False), ("location_collision", False), ("orphan_node", False),
    ("labeled", True), ("on_truck", True), ("complete", True)])
def test_flag_needs_a_status_past_loaded(status, flagged):
    assert is_flagged({"job_id": None, "status": status, "fields": {}}) is flagged

def test_no_record_is_not_flagged():
    assert is_flagged(None) is False
```

  Plus an API test in `test_initiative_assets_api.py`: `GET /initiatives/{id}/assets` returns the four keys, with `None, False, None, False` on a fresh row.
- [ ] **Step 2: Run them;** expected FAIL (missing module and columns).
- [ ] **Step 3: Implement.** Migration in the style of 0138: `autocommit_block`, `ADD COLUMN IF NOT EXISTS`, one statement per table.
- [ ] **Step 4: Run them, plus** `tests/test_initiative_assets_api.py` and `npx tsc --noEmit`; expected PASS. Fixtures that build an `InitiativeAssetRow` get the new keys.
- [ ] **Step 5: Commit** `feat(api): columns for F-T updates and remembered matches (0142)`

### Task 2: Refuse raw files before they are stored

**Files:**
- Create: `api/src/serversherpa/imports/sensitive.py`, `api/src/serversherpa/imports/upload_check.py`, `portal/src/lib/fixtures/sensitiveHeaders.json`
- Modify: `routes/initiatives.py` (`create_move_asset_import_job`), `routes/move_setup.py` (`upload_draft_assets`), `portal/src/lib/moveAssetImport.ts` (`IMPORT_ERRORS`)
- Test: `api/tests/test_import_upload_check.py`, `api/tests/test_move_asset_import_api.py`, `api/tests/test_move_setup_api.py`

**Interfaces:**
- Produces: `sensitive.sensitive_kind(header: str) -> Literal["ip", "data", "mgmt"] | None`.
- Produces: `upload_check.check_upload(filename: str, content: bytes) -> None`, raising `ImportFileError` with code `missing_serial_column`, `several_sheets`, `sensitive_columns` (extra `columns: list[str]`), `invalid_csv` or `invalid_xlsx`.
- Fixture shape: `[{"header": str, "kind": "ip" | "data" | "mgmt" | null}]`.

- [ ] **Step 1: Write the fixture** with exactly these cases:
  - ip: `IDRAC IP`, `idrac_ip`, `iDRAC9`, `iLO IP`, `ILO`, `IPMI`, `BMC Address`, `IP`, `IP Address`, `MGMT IP`, `Management IP`, `DATA 1 IP`, `IPv4`
  - data: `DATA 1`, `DATA1`, `data_2`, `Data Port 3`, `Data Port`, `Data`, `DATA 12`
  - mgmt: `MGMT 1`, `MGMT1`, `mgmt_3`, `Mgmt`, `Management`, `Management 2`, `Management Port`
  - null: `Data Center`, `Data Center 2`, `DataCentre`, `Data Centre`, `Database`, `Description`, `Shipping`, `Pilot`, `Owner`, `Future Rack`, `Serial Number`, `Ship Date`
- [ ] **Step 2: Write the failing tests.** `sensitive_kind` matches every fixture case. `check_upload`:

```python
def test_refuses_a_sensitive_column_by_name():
    with pytest.raises(ImportFileError) as e:
        check_upload("a.xlsx", xlsx([["Serial Number", "IDRAC IP", "MGMT 3"], ["S1", "10.0.0.1", "x"]]))
    assert e.value.code == "sensitive_columns"
    assert e.value.extra["columns"] == ["IDRAC IP", "MGMT 3"]

def test_our_own_template_passes():
    check_upload("t.xlsx", build_template_xlsx())
    check_upload("t.csv", build_template_csv().encode())
```

  Also: a title row above the headers gives `missing_serial_column`; a second sheet with data gives `several_sheets`; `Data 1` and `Mgmt 2` pass; other unknown columns pass. API tests, on both routes: 422 with the code and columns, **`put_object` is never called, and no `import_jobs` row is left**.
- [ ] **Step 3: Run;** expected FAIL.
- [ ] **Step 4: Implement.** Tokens are the header lower-cased with every run of non-alphanumerics as one space. IP is checked first. Only the header row and "does another sheet have a filled cell" are read; a sheet titled `Reference` is ignored. The routes call it through `asyncio.to_thread` after the size and empty checks and before adding the job. Error copy:
  - `sensitive_columns`: `This file has columns we never store (DATA, MGMT or IP). Match its columns on this page before importing.`
  - `several_sheets`: `The file has more than one sheet with data. Keep only the From-To sheet.`
- [ ] **Step 5: Run the three test files;** expected PASS. Existing tests that upload unreadable content now get the 422 at upload; update them to expect it.
- [ ] **Step 6: Commit** `feat(api): refuse a raw F-T with DATA, MGMT or IP columns before storing it`

### Task 3: Row numbers, present columns and the client's own names

**Files:**
- Modify: `imports/parsing.py`, `imports/move_assets.py` (`parse_row`), `imports/worker.py`, `imports/move_setup.py` (`prepare`)
- Test: `api/tests/test_move_asset_import_parsing.py`, `api/tests/test_move_asset_import_rows.py`

**Interfaces:**
- Produces: `parse_upload(filename, content, *, header_row: int = 1)`: the cleaned file's header is still its first row, but rows are numbered from `header_row + 1`.
- Produces: `parsing.present_fields(raw: dict) -> frozenset[str]`: canonical fields whose header is in the row, blank or not.
- Produces: `parsing.client_row(raw: dict, names: dict[str, str | None]) -> dict`: renames file headers to the client's; `None` drops the column.
- Produces: `parse_row(..., present: frozenset[str] | None = None)`; the returned row gains `"present"`. `None` means every canonical field.
- Consumes from job options: `header_row: int`, `ft_names: dict[str, str | None]` (Task 5 writes them; both may be absent).

- [ ] **Step 1: Write the failing tests:**

```python
def test_rows_keep_the_clients_numbers():
    rows = parse_upload("a.xlsx", xlsx([["Serial Number"], ["S1"], [], ["S3"]]), header_row=3)
    assert [n for n, _, _ in rows] == [4, 6]

def test_present_fields_include_blank_columns():
    assert present_fields({"Owner": "", "Future Notes": "x"}) == {"owner"}

def test_client_row_restores_their_names():
    raw = {"Destination Rack": "BJ08", "Owner": "Ops", "Owner (client)": "Bob", "Serial Number": ""}
    names = {"Destination Rack": "Future Rack", "Owner": "DCIM/Ownership", "Owner (client)": "Owner", "Serial Number": None}
    assert client_row(raw, names) == {"Future Rack": "BJ08", "DCIM/Ownership": "Ops", "Owner": "Bob"}
```

  And `parse_row` on a row with `Owner (client)`: `owner` comes only from `Owner`.
- [ ] **Step 2: Run;** expected FAIL.
- [ ] **Step 3: Implement.** `worker.process_job` and `move_setup.prepare` both read the two options and pass `present_fields(raw)` and `client_row(raw, names)` to `parse_row`; put that in one shared helper, `move_assets.rows_from_file(filename, content, options) -> list[dict]`.
- [ ] **Step 4: Run both files plus** `tests/test_move_setup_worker.py`; expected PASS.
- [ ] **Step 5: Commit** `feat(api): imports keep the client's row numbers and column names`

### Task 4: What an updated F-T does

**Files:**
- Modify: `imports/ft_record.py`, `imports/move_assets.py` (`_apply_row`, `_one_row`, summary), `imports/crate_estimate.py`, docstrings in `imports/worker.py`, `imports/jobs.py`, `status_rules/recency.py`
- Test: `api/tests/test_ft_record.py`, `api/tests/test_move_asset_import_updates.py` (new), `test_move_asset_import_commit.py`, `test_status_rules_recency.py`, the crate estimate tests

**Interfaces:**
- Consumes: Task 3's `present` on each row.
- Produces: `ft_record.roster_values(row: dict, assoc: InitiativeAsset | None) -> dict[str, Any]`: roster column → new value, only for columns in the file. `ft_record.changed(assoc, values) -> dict[str, tuple[Any, Any]]`. `ft_record.record(assoc, changes, *, job_id, now) -> None`. `ft_record.describe(changes) -> str`.
- Produces: row result `status: "unchanged"`, message `No changes`; `summary["unchanged"]`. `updated` no longer counts unchanged rows.

**Rules the tests pin:**
- Tracked columns: `priority_wave`, `disposition`, `owner`, `cable_info`, `vendor_involved`, and `LOCATION_FIELDS`. `ft_location_changed` = any `destination_*` one of those changed.
- `cable_info` merges per key: only `data_n` / `mgmt_n` columns in the file are set or removed; the rest stay. It compares as a dict and is recorded as `{"changed": true}`. Text that is not the importer's JSON is replaced only when the file has a cable column.
- RU compares as `Decimal`; stored in `ft_changes` as a number.
- On a row already on the move: `status` and `status_at` are never written; a changed `destination_*` sets `destination_verified` to None; `updated_at` and the three `ft_*` columns are written only when something changed; `raw_ft` is always replaced.
- `ft_changes.status` is the row's status before this job. When `ft_changes.job_id` is already this job's, each field keeps its first `from`, and a field back at its first value is dropped.
- A new RFID tag is written and reported as `updated` with `RFID tag` in the message, but sets no `ft_*` column. The asset's tag and `updated_at` are written only when the stored tag differs.
- The asset's `pod_number` is written only when the row is new to the move or its `source_pod` changed, so an updated F-T cannot put a moved asset's pod back.
- A row a Continue moved from another client is `updated`, never `unchanged`.
- A row created by this run gets no `ft_*` values, even when the file repeats its serial.
- Message: `Asset updated in move. Destination Rack: B1 → B2; Owner: Platform → blank; Cable info changed`. Labels are the template headers, `Wave` for `priority_wave`.

- [ ] **Step 1: Write the failing tests** in `test_move_asset_import_updates.py`, each importing a first file, setting statuses, then importing a second with `write=True`:
  - `test_a_progressed_asset_keeps_its_status`: `on_truck` with a `status_at` stays exactly so; `ft_updated_at` set; `ft_location_changed` True; `ft_changes == {"job_id": ..., "status": "on_truck", "fields": {"destination_rack": {"from": "B1", "to": "B2"}}}`.
  - `test_the_same_file_twice_changes_nothing`: all `unchanged`; both `updated_at` values, statuses and `ft_*` untouched, with an RFID tag in the file.
  - `test_formatting_is_not_a_change`: RU `12` then `12.0`, owner with trailing spaces.
  - `test_source_and_owner_changes_do_not_set_location_changed`, parametrized over the four source fields and owner; and a parametrized test that each of the four destination fields does set it.
  - `test_verified_clears_only_for_the_destination`.
  - `test_a_column_not_in_the_file_keeps_its_value` and `test_a_blank_cell_clears_it`.
  - `test_cable_info_survives_a_file_without_cable_columns` and one where only `data_1` is present.
  - `test_a_repeated_serial_keeps_the_first_from`; `test_a_rerun_of_the_same_job_keeps_the_first_from`.
  - `test_a_new_tag_is_not_an_f_t_update`.
  - `test_the_same_source_pod_does_not_reset_the_assets_pod`: `pod_number` edited after the first import stays.
  - `test_the_check_reports_the_same_result_without_writing`: `write=False` gives the same statuses and messages and leaves the rows alone.
  - `test_placement_still_restates_loaded_rows`: a collision row whose destination moved returns to `loaded_in_system`.
- [ ] **Step 2: Run;** expected FAIL.
- [ ] **Step 3: Implement.** `crate_estimate` counts `unchanged` with `updated`.
- [ ] **Step 4: Change the tests that assert the old reset:** `test_reimport_updates_and_resets_status` becomes `test_reimport_updates_and_keeps_status`; the two re-uploaded-list tests in `test_status_rules_recency.py` now assert the status and `status_at` are untouched and that a scan taken before the import but received after it applies.
- [ ] **Step 5: Run** all `test_move_asset_import_*.py`, `test_move_setup_*.py`, `test_status_rules_recency.py`, `test_ft_record.py`, `test_crate_estimate.py`, `test_label_refresh.py`, `test_bulk_action_notices.py` and `test_ft_client_of_record.py`; expected PASS. An unchanged row is not counted as left out.
- [ ] **Step 6: Commit** `feat(api): an updated F-T keeps statuses and records what it changed`

### Task 5: Save and serve the matches

**Files:**
- Create: `imports/ft_matches.py`
- Modify: `api/schemas.py`, `routes/initiatives.py` (upload route, new GET, template permission), `routes/move_setup.py` (upload), `imports/move_setup.py` (`Plan`, `prepare`, `apply_job`, payload docstring)
- Test: `api/tests/test_ft_matches.py`, `test_move_asset_import_api.py`, `test_move_setup_api.py`, `test_move_setup_worker.py`

**Interfaces:**
- Produces: both upload routes accept a form field `ft`, a JSON string:

```json
{"header_row": 3,
 "names": {"Destination Rack": "Future Rack", "Serial Number": null},
 "matches": {"columns": {"future rack": {"header": "Future Rack", "target": "destination_rack"},
                         "notes": {"header": "Notes", "target": null}},
             "last_targets": ["destination_rack"], "sheet": "Sheet1", "header_row": 3}}
```

  `matches` may be null. `target` is a `parsing.CANONICAL` field. Anything malformed: 422 `invalid_ft`. No `ft` field works as today.
- Produces: `ft_matches.merge(saved: dict | None, new: dict, *, person_id: uuid.UUID, now: datetime) -> dict`.
- Produces: `GET /initiatives/{initiative_id}/assets/ft-matches` → the saved object or `null`; same gate as the upload route.
- Produces: `payload["ft_matches"]` on a wizard draft, returned by its existing routes.

**Merge rules:** the new version's columns replace saved ones with the same key; saved columns absent from it stay; a saved column whose target now belongs to a different column is dropped. When `last_targets` is null (a file in our own template), the saved `last_targets`, `sheet` and `header_row` stay. `saved_at` and `saved_by` are stamped here.

- [ ] **Step 1: Write the failing tests.** `merge`: one test per rule, including `Future Rack` renamed to `New Rack` leaving one owner of `destination_rack`. Upload: matches are on the move after a 201, and not after a refused upload; `header_row` and `ft_names` are in the job's options and survive reprocess and the wizard's re-check. Wizard: matches survive uploading a different file and skipping the step, and land on the created move. Template columns: a user with `initiatives:add` and global scope but no `change` gets 200 for all three formats; one with neither gets 403.
- [ ] **Step 2: Run;** expected FAIL.
- [ ] **Step 3: Implement.** Validate `ft` with a pydantic model that forbids extras; save matches in the same transaction as the job.
- [ ] **Step 4: Run the four test files;** expected PASS.
- [ ] **Step 5: Commit** `feat(api): remember F-T column matches on the move and the wizard draft`

### Task 6: The browser's matching rules and cleaned file

**Files:**
- Create: `portal/src/lib/ftSensitive.ts`, `portal/src/lib/ftSensitive.test.ts`
- Modify: `portal/src/lib/ftConvert.ts`, `portal/src/lib/ftConvert.test.ts`

**Interfaces:**
- Produces: `sensitiveKind(header: string): 'ip' | 'data' | 'mgmt' | null`; `mostlyIps(values: string[]): boolean`: more than half of the filled values are an IPv4 or IPv6 address, with an optional `/prefix`.
- Produces: `SourceColumn` gains `unnamed: boolean` and `ipValues: boolean`.
- Produces: `columnFate(col: SourceColumn, target: string | undefined): 'matched' | 'kept' | 'stripped'`. A column that is IP by name is always `'stripped'`. A DATA or MGMT column is `'matched'` only when the target is one of `Data 1`-`Data 6` or `Mgmt 1`-`Mgmt 2`, else `'stripped'`.
- Produces: `targetsFor(col: SourceColumn, template): MoveAssetTemplateColumn[]`, what its picker may offer: none for IP by name, only the Data and Mgmt columns for DATA or MGMT, all for the rest.
- Produces: `readyForImport(sheets: SheetData[], template: MoveAssetTemplateColumn[]): 'as-is' | 'cables' | null`: `'as-is'` for a file in our template, `'cables'` for one with values in Data or Mgmt columns, `null` for a raw F-T.
- Produces: `convertRows(...)` returns `Conversion { header: string[]; rows: string[][]; names: Record<string, string | null>; blankRows: number; kept: string[]; stripped: string[] }`. `rows` holds `[]` for a blank row, in place.

- [ ] **Step 1: Write the failing tests:**
  - `sensitiveKind` over every case in `fixtures/sensitiveHeaders.json`.
  - Suggestions: `Future Rack`, `Future RU`, `Future Position`, `Future Pod` → the Destination column, also when they come before `Rack` and `RU`; `DCIM/Ownership` → Owner; `DATA 1`, `DATA1`, `MGMT 2`, `Data 1` → Skip; `Current Rack` → Source Rack. Existing keyword tests for data and mgmt change to null.
  - `convertRows` on `Hostname, Owner, DCIM/Ownership, Future Rack, Notes, DATA 1, IDRAC IP` with Owner skipped: header is `Serial Number, Asset Name, Owner, Destination Rack, Owner (client), Notes` in template order then extras; `names` maps back to theirs with `Serial Number: null`; `stripped` is `['DATA 1', 'IDRAC IP']`; and `JSON.stringify` of the conversion contains neither stripped header's cell values.
  - `DATA 1` matched to `Data 1` is in the file; `DATA 1` given Asset Name is stripped, and `targetsFor` never offers it. An IP-named column given a target is still stripped. A skipped column named `OOB` full of addresses is stripped; matched to Asset Name it is kept.
  - A blank row stays as `[]`, and a written-then-read workbook has the next row at the right number.
  - `readyForImport`: our template, a subset of it, and one with a Reference sheet are `'as-is'`; with a Data value, `'cables'`; with an extra header, a headerless column with data, a second data sheet, a title row, or no Serial Number, `null`.
- [ ] **Step 2: Run;** expected FAIL.
- [ ] **Step 3: Implement.** Add `future` to `DEST_WORDS` and `ownership` to the owner rule; drop Data and Mgmt from all three suggestion passes.
- [ ] **Step 4: Run both test files and `npx tsc --noEmit`;** expected PASS, with type errors only in files Task 8 changes. Fix those minimally so the build is clean.
- [ ] **Step 5: Commit** `feat(portal): raw F-T rules — Future is Destination, sensitive columns are stripped, extras kept`

### Task 7: Applying and building remembered matches

**Files:**
- Create: `portal/src/lib/ftMatches.ts`, `portal/src/lib/ftMatches.test.ts`
- Modify: `portal/src/lib/api.ts`

**Interfaces:**
- Produces in `api.ts`: `FtMatches { columns: Record<string, { header: string; target: string | null }>; last_targets: string[] | null; sheet: string | null; header_row: number | null; saved_at?: string }`; `FtUpload { header_row: number; names: Record<string, string | null>; matches: FtMatches | null }`; `getFtMatches(initiativeId: string): Promise<FtMatches | null>`; `createMoveAssetImportJob` and `uploadMoveSetupAssets` take `ft?: FtUpload | null` in their options; `MoveSetupPayload.ft_matches?: FtMatches | null`; `ImportRowDetail.status` gains `'unchanged'`.
- Produces: `applyMatches(columns: SourceColumn[], template, saved: FtMatches | null): { mapping: ColumnMapping; fresh: number[]; remembered: number[]; missing: { header: string; target: string }[]; complete: boolean }`. `mapping` uses template headers; `target` in saved data is the field.
- Produces: `buildMatches(columns, mapping, template, sheet: string, headerRow: number, cablesOnly: boolean): FtMatches`.
- Produces: `pickHeaderRow(rows: string[][], template, saved): number` and `pickSheet(sheets, saved): SheetData`: the remembered one when at least half of the saved columns are in it, otherwise as detected today.

- [ ] **Step 1: Write the failing tests**, one per rule:
  - no saved matches → suggestions, `complete` false;
  - every column remembered → `complete` true and the same mapping, including Skips and a chosen DATA match;
  - a new column → `complete` false, `fresh` holds it, with a suggestion that never takes a remembered target;
  - a target in `last_targets` unfilled → `complete` false and `missing` names the old header;
  - two columns claiming one target → `complete` false;
  - a column spelled like ours matches itself without being saved; saved only when changed, and `Data 1` always;
  - an unnamed column: remembered Skip passes, remembered match → `complete` false;
  - `Rack` and `Rack #` keep separate keys;
  - `cablesOnly` saves only Data and Mgmt with `last_targets: null`;
  - the rename story end to end: v1 `Future Rack`, v2 `New Rack` asks, v3 same as v2 is `complete` (merge in the test the way Task 5 defines it).
- [ ] **Step 2: Run;** expected FAIL. **Step 3: Implement.** **Step 4: Run with `npx tsc --noEmit`;** expected PASS.
- [ ] **Step 5: Commit** `feat(portal): reuse a move's remembered F-T matches`

### Task 8: The shared match step, and Convert Raw F-T on it

**Files:**
- Create: `portal/src/components/imports/FtMatchPanel.tsx` and `FtMatchPanel.test.tsx`
- Modify: `components/bulk/rawFt/useRawFtConvert.ts`, `UploadStep.tsx`, `MatchStep.tsx`, `DownloadStep.tsx`, `pages/BulkConvertRawFt.tsx`, `lib/importHandoff.ts`, `styles/bulk.css`
- Test: the existing rawFt, handoff and BulkConvertRawFt tests

**Interfaces:**
- Produces: `useRawFtConvert(template: MoveAssetTemplateColumn[], saved?: FtMatches | null)` additionally returns `ready: 'as-is' | 'cables' | null`, `needsMatch: boolean`, `autoMatched: boolean`, `applied: ReturnType<typeof applyMatches>`, `stripped: string[]`, and `upload(): { file: File; ft: FtUpload | null } | null` (the original file and `ft: null` only when `ready` is `'as-is'`; otherwise the cleaned workbook, named as the client's file with an `.xlsx` extension).
- Produces: `<FtMatchPanel convert={...} template={...} />`: sheet and header row fields, missing-match lines, the table and its markers.
- Produces: `handOffImportFile(initiativeId, file, ft: FtUpload | null)` and `peekHandedOffImportFile` returning `{ file, ft } | null`.

**Copy, exact:** markers `Suggested` (c-blue), `Remembered` (c-green), `New` (c-amber), `Kept as extra` (c-slate), `Not saved` (c-slate). An IP-named row shows `Stripped` instead of the picker. Missing line: `{header} was matched to {target} last time and isn't in this file.` New columns are listed first. Preview counts: `{n} rows converted · {b} blank rows · {k} columns kept as extra · {s} columns not saved`.

- [ ] **Step 1: Write the failing tests:** each marker; an IP row has no combobox; the missing line; new columns first; **choosing another file, sheet or header row after a manual match drops that match from `upload()`**; `upload()` for each `ready` value; the handoff carries `ft`; the downloaded workbook has the kept extras and no stripped column.
- [ ] **Step 2: Run;** expected FAIL. **Step 3: Implement,** moving the sheet and header row fields out of `UploadStep` into a component both use.
- [ ] **Step 4: Run** `npx vitest run src/components/bulk/rawFt src/components/imports src/lib/importHandoff.test.ts src/pages/BulkConvertRawFt.test.tsx` and `npx tsc --noEmit`; expected PASS.
- [ ] **Step 5: Commit** `feat(portal): one match step for every page that takes a raw F-T`

### Task 9: Import assets

**Files:**
- Modify: `portal/src/pages/ImportMoveAssets.tsx`, `styles/initiatives.css`
- Test: `ImportMoveAssets.test.tsx`, `ImportMoveAssets.choices.test.tsx`

**Behavior:**
- Loads the template columns and `getFtMatches(id)` first. If either fails: `Couldn't load the column matches. Reload the page to try again.` and nothing can be uploaded.
- Steps are Upload, Match, Review, Import. The upload button reads `Match columns` when `needsMatch`, else `Validate file`. The match card has `Back` and `Validate file`.
- Under the file, and at the top of Review: `Matched the same way as last time ({longDate(saved_at)})`, then `Not saved: DATA 1, IDRAC IP` when any were stripped, and a `Change matches` button. From Review it returns to the match card with the same file and drops the unimported check.
- A handed-off file uploads with its `ft`. It is already cleaned, so it has no Change matches button; its columns were matched on the page it came from.
- After a successful upload the page reads the saved matches again, so a second file in the same visit uses them.

- [ ] **Step 1: Write the failing tests** for each line above, including: a raw file is never passed to `createMoveAssetImportJob` as dropped (assert the uploaded File's sheet has no `IDRAC IP` header); a template file is passed unchanged; a complete remembered file goes from drop to Validate with no match card.
- [ ] **Step 2: Run;** expected FAIL. **Step 3: Implement.** **Step 4: Run both test files with `npx tsc --noEmit`;** expected PASS.
- [ ] **Step 5: Commit** `feat(portal): Import assets matches a client's raw F-T and remembers it`

### Task 10: Create a move in steps

**Files:**
- Modify: `portal/src/components/moveSetup/AssetsStep.tsx`, `portal/src/pages/BulkNewMove.tsx` (reads the draft again after an upload, so the step has the matches just saved)
- Test: `AssetsStep.test.tsx`, `AssetsStep.choices.test.tsx`

**Behavior:** the same flow inside the step: the drop zone, then the match card with `Back` and `Check file`, then the review. Saved matches come from `draft.payload.ft_matches`. "Upload a different file" reuses them. On a resumed draft the Not saved names come from the saved matches: skipped columns that `sensitiveKind` recognizes. The step count stays "Step x of 5". The remembered and Not saved lines and Change matches read as on Import assets.

- [ ] **Step 1: Write the failing tests** mirroring Task 9's, against `uploadMoveSetupAssets`. **Step 2: Run;** FAIL. **Step 3: Implement;** share the remembered line with Task 9 as one component in `components/imports/`. **Step 4: Run with `npx tsc --noEmit`;** PASS.
- [ ] **Step 5: Commit** `feat(portal): Create a move in steps takes a client's raw F-T`

### Task 11: Review, report, asset list and asset page

**Files:**
- Create: `portal/src/components/imports/FtUpdateBlock.tsx`
- Modify: `ImportReport.tsx`, `lib/moveAssetImport.ts` (`ImportCounts`, `countDetails`), `lib/importReport.ts`, `lib/moveSetup.ts` (`assetSummary`), `pages/ImportMoveAssets.tsx` (headline), `lib/initiatives.ts` (`MOVE_ASSET_COLUMNS`, `moveAssetCellText`), `pages/InitiativeDetail.tsx`, `pages/MoveAssetDetail.tsx`
- Test: the matching test files

**Behavior:**
- `unchanged`: chip `c-slate`, summary chip `{n} unchanged` shown when above 0, report label `Unchanged`, and an `Unchanged` summary row in the .xlsx when above 0. Import stays available when every row is unchanged, because `raw_ft` is still replaced.
- Status cell: when `ft_flagged`, a `chip c-amber` reading `FT updated {longDate(ft_updated_at)}` beside the status chip, with the changes in its `title`, one per line.
- Columns `ft_updated` (`FT Updated`, date, sorted by the timestamp) and `ft_location_changed` (`FT Location Changed`, `Yes`, `No`, or blank when never updated), both off by default, in filters and CSV.
- `FtUpdateBlock`: heading `From-To update`, rows Updated (`fullDateTime`), Location changed, then each field as `old → new`; cable info reads `Changed`. Not drawn when `ft_updated_at` is null.

- [ ] **Step 1: Write the failing tests** for each line, including: no chip when `ft_updated_at` is set but `ft_flagged` is false, while the asset page still shows the block. **Step 2: Run;** FAIL. **Step 3: Implement.** One label map for field names, shared by the chip and the block. **Step 4: Run with `npx tsc --noEmit`;** PASS.
- [ ] **Step 5: Commit** `feat(portal): show what an updated F-T changed`

### Task 12: Browser to importer, end to end

**Files:**
- Create: `api/tests/fixtures/raw_ft_cleaned.xlsx` and `raw_ft_cleaned.json` (the matching `ft` field), written by a small generator test in `portal/src/lib/ftConvert.fixture.test.ts` guarded by an environment variable
- Test: `api/tests/test_raw_ft_end_to_end.py`

- [ ] **Step 1:** Generate the fixture from an invented raw F-T: a title row, headers on row 3, Hostname, Serial Number, Make, Model, Current Rack, Current RU, Future Rack, Future RU, DCIM/Ownership, Notes, IDRAC IP, MGMT 1, DATA 1, one blank row between assets.
- [ ] **Step 2: Write the test:** upload it through the API, run the worker's check and import, and assert the roster values, the client's row numbers, `raw_ft` under the client's names with `Notes`, and that no value from the three sensitive columns appears anywhere in the stored file, `raw_ft`, `cable_info`, the job row or `initiatives.ft_matches`. Then import a second version with one new Future Rack on an `on_truck` asset and assert its status and record.
- [ ] **Step 3: Run it;** expected PASS. A failure is a defect in an earlier task: fix it there.
- [ ] **Step 4: Run** every API test file this plan touched, and the full portal suite (`npx vitest run`); expected PASS.
- [ ] **Step 5: Commit** `test: a raw F-T from the browser through the importer`

## After the build

Not part of any task: a live check in the browser, and, once merged, the parity sheet, Harbor Master (reword SS-507) and the Features wiki page, per `.claude/parity-sheet.md`.
