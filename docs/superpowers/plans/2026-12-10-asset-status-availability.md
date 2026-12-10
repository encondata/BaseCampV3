# Asset Status Availability Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the single "Available in pickers" switch on asset statuses with three settings (Portal, Kiosk web, Kiosk app), each Yes / No / Developers only, decided on the server for every asset status picker.

**Architecture:** A JSONB `availability` column on `status_values` plus one server helper, `status/availability.py`, that every picker list goes through with a surface (`portal`, `kiosk_web`, `kiosk_app`, `any`) and the caller's developer flag. `is_active` stays and is derived from `availability` for asset rows, so non-picker readers are untouched. Clients only say which surface they are.

**Tech Stack:** FastAPI + SQLAlchemy 2 async + Alembic + Postgres (api), pytest; React + TypeScript + Vitest (portal, kiosk); FastAPI + sqlite3 (kiosk_laptop/edge), pytest; Kotlin + OkHttp + MockWebServer (Android); Swift + Swift Testing (iOS).

**Spec:** `docs/superpowers/specs/2026-12-10-asset-status-availability-design.md`

## Global Constraints

- Values are exactly `"yes"`, `"no"`, `"dev"`; keys are exactly `portal`, `kiosk_web`, `kiosk_app`. UI labels: "Yes", "No", "Developers only"; "Portal", "Kiosk web", "Kiosk app".
- Developer = `"developer" in actor.roles`. No person behind a request → not a developer.
- Availability only decides what pickers offer. Nothing that already names a status is refused because of it (Jimmy, 2026-11-27).
- An asset row with `availability IS NULL` reads as all `yes` if `is_active`, all `no` otherwise.
- Non-asset rows: `availability` stays `NULL`; their checkbox is unchanged.
- Sub-type → surface: `web`, `laptop`, `pi` → `kiosk_web`; `android`, `zebra`, `ios` → `kiosk_app`; `None`/unknown → both kiosk surfaces must offer it.
- No `surface` on `/kiosk/setup-options` → offered on both kiosk surfaces.
- `GET /status-values?record_type=asset` with no `surface` keeps today's meaning (active list) for progress math.
- American English in all copy and comments. Every new modal follows the existing modal conventions (rounded corners).
- Migration number: the next free one in `api/migrations/versions` at execution time (0134 on 2026-12-10). Check `ls api/migrations/versions` first; other sessions add migrations.
- Run every test suite in the FOREGROUND with a long timeout (600000 ms). Never background a suite.
- API tests: `cd api && .venv/bin/pytest <file> -q`. If another session may be running the API suite, set `SS_TEST_DB=serversherpa_test_availability`.
- Never commit `api/src/serversherpa/_dev_reload.py`.

## Review Focus

1. A developer signs in on a shared laptop, then a worker signs in: the worker never sees a Developers-only scan type, online or offline (Task 6 test `test_developer_setup_options_not_cached`).
2. An asset sits on a status that is Portal: No; someone opens its edit dialog and saves without touching status: the save succeeds and the status stays (Task 11 test `keeps the current status that is not offered`).
3. A status is Portal: No, Kiosk app: Yes; an admin filters the Assets list, writes a rule, and sets a watch on it: all three offer it (Task 4 tests).
4. An Android build from before this change calls `/kiosk/setup-options` with no surface: it gets the both-kiosk list, never a web-only or app-only status (Task 3 test `test_setup_options_without_surface_needs_both_kiosks`).
5. A developer edits a status's availability to all No: `is_active` flips false and the Variables Active filter, progress lists and load-test readiness see it as inactive (Task 2 test `test_patch_availability_syncs_is_active`).

---

### Task 1: Availability column and rule

**Files:**
- Create: `api/migrations/versions/0134_status_availability.py` (renumber if taken)
- Modify: `api/src/serversherpa/db/models.py` (class `StatusValue`, ~line 671)
- Create: `api/src/serversherpa/status/availability.py`
- Test: `api/tests/test_status_availability.py`

**Interfaces:**
- Produces:
  - `Surface = Literal["portal", "kiosk_web", "kiosk_app", "any"]`
  - `SURFACES: tuple[str, ...] = ("portal", "kiosk_web", "kiosk_app")`
  - `VALUES: tuple[str, ...] = ("yes", "no", "dev")`
  - `def is_developer(actor) -> bool` — `actor is not None and "developer" in actor.roles`
  - `def effective_availability(row: StatusValue) -> dict[str, str]` — the stored dict, or the NULL fallback
  - `def offered(row: StatusValue, surface: Surface | None, developer: bool) -> bool` — `surface=None` means both kiosk surfaces must offer it
  - `def derived_is_active(availability: dict[str, str]) -> bool` — any value != `"no"`
  - `def validate_availability(value: object) -> dict[str, str]` — raises `ValueError` unless exactly the three keys with allowed values
  - `def surface_for_sub_type(sub_type: str | None) -> Surface | None`
  - `async def pickable_asset_statuses(db, surface: Surface | None, developer: bool) -> list[StatusValue]` — all asset rows filtered by `offered`, ordered `sort_order`, then `natural(label)`
  - `def includes_developer_only(rows: list[StatusValue], surface: Surface | None) -> bool` — true when any row is offered only because the caller is a developer
- `StatusValue.availability: Mapped[dict | None] = mapped_column(JSONB)`

- [ ] **Step 1: Write the failing tests** in `api/tests/test_status_availability.py`:
  - `test_offered_matrix` — parametrize surface ∈ portal/kiosk_web/kiosk_app × value ∈ yes/no/dev × developer ∈ True/False: `offered` is `value == "yes" or (value == "dev" and developer)`.
  - `test_offered_any_surface` — `{"portal":"no","kiosk_web":"no","kiosk_app":"dev"}`: `offered(row,"any",True)` true, `offered(row,"any",False)` false; `{"portal":"no","kiosk_web":"yes","kiosk_app":"no"}` offered on `any` to a non-developer.
  - `test_no_surface_needs_both_kiosks` — `{"portal":"yes","kiosk_web":"yes","kiosk_app":"no"}` not offered with `surface=None`; `kiosk_web:"dev", kiosk_app:"yes"` offered to a developer only.
  - `test_null_availability_follows_is_active` — `availability=None, is_active=True` → `effective_availability` all `"yes"`; `is_active=False` → all `"no"`.
  - `test_validate_availability` — accepts the three keys; raises on a missing key, an extra key, a value `"maybe"`, a non-dict.
  - `test_derived_is_active` — all `"no"` → False; any `"dev"` → True.
  - `test_surface_for_sub_type` — web/laptop/pi → `"kiosk_web"`; android/zebra/ios → `"kiosk_app"`; `None` and `"router"` → `None`.
  - `test_pickable_asset_statuses_orders_and_filters(db)` — seed three asset rows with different availability and sort orders; assert keys and order for `("kiosk_app", False)`.
  - `test_migration_backfills_asset_rows(db)` — after migrations, every asset row with `is_active` true has all `"yes"`, every inactive one all `"no"`, and every non-asset row has `availability IS NULL` (query the seeded vocabulary from migrations).

- [ ] **Step 2: Run them and see them fail**

Run: `cd api && .venv/bin/pytest tests/test_status_availability.py -q`
Expected: FAIL (`ModuleNotFoundError: serversherpa.status.availability`).

- [ ] **Step 3: Add the migration** — `ADD COLUMN availability JSONB NULL`, then one `UPDATE status_values SET availability = CASE WHEN is_active THEN '{"portal":"yes","kiosk_web":"yes","kiosk_app":"yes"}' ELSE '{"portal":"no","kiosk_web":"no","kiosk_app":"no"}' END::jsonb WHERE record_type = 'asset'`. Downgrade drops the column. Header docstring in the 0133 style.

- [ ] **Step 4: Add the model column and `status/availability.py`** with the interfaces above. `natural` comes from wherever `status/labels.py` imports it.

- [ ] **Step 5: Run the tests and see them pass**

Run: `cd api && .venv/bin/pytest tests/test_status_availability.py -q`
Expected: all pass.

- [ ] **Step 6: Commit**

```bash
git add api/migrations/versions/0134_status_availability.py api/src/serversherpa/db/models.py api/src/serversherpa/status/availability.py api/tests/test_status_availability.py
git commit -m "feat(api): status availability column and the picker rule"
```

---

### Task 2: Status values API reads and writes availability

**Files:**
- Modify: `api/src/serversherpa/api/schemas.py` (`StatusValueOut`, `StatusValueCreateIn`, `StatusValueUpdateIn`, ~1400-1445)
- Modify: `api/src/serversherpa/api/routes/status_values.py`
- Test: `api/tests/test_status_values_write.py`, `api/tests/test_status_values_read.py`

**Interfaces:**
- Consumes: Task 1 `validate_availability`, `derived_is_active`, `effective_availability`, `pickable_asset_statuses`, `is_developer`.
- Produces:
  - `StatusValueOut.availability: dict[str, str] | None` — for asset rows always the effective dict (never null), for others null.
  - `GET /status-values?record_type=asset&surface=<portal|kiosk_web|kiosk_app|any>` → `pickable_asset_statuses(db, surface, is_developer(actor))`. `surface` with any other record type → 422 `surface_not_supported`; an unknown surface → 422 `unknown_surface`. No `surface` → unchanged.
  - Create/PATCH accept `availability: Any = None` (validated in the route like `progress_weight`). Error codes: `invalid_availability`, `use_availability` (PATCH `is_active` on an asset row), `availability_not_supported` (availability on a non-asset row).
  - Asset create with no availability → all `"yes"`, `is_active=True`.
  - `availability` is added to `STATUS_FIELDS` so audit diffs include it.

- [ ] **Step 1: Write the failing tests**
  - In `test_status_values_write.py` (use the file's `_make(db, client, "developer", email)`):
    - `test_create_asset_status_defaults_to_yes_everywhere` — POST an asset status without availability → 201, `availability == {"portal":"yes","kiosk_web":"yes","kiosk_app":"yes"}`, `is_active` true.
    - `test_create_asset_status_with_availability` — POST with `{"portal":"no","kiosk_web":"dev","kiosk_app":"yes"}` → stored as sent.
    - `test_patch_availability_syncs_is_active` — PATCH all `"no"` → `is_active` false; PATCH `kiosk_app:"dev"` (rest no) → `is_active` true; the audit row's changes include `availability`.
    - `test_patch_is_active_on_asset_is_422_use_availability`.
    - `test_bad_availability_is_422` — missing key, extra key, `"maybe"`, a list → each 422 `invalid_availability`.
    - `test_availability_on_site_status_is_422` — POST and PATCH on `record_type="site"` → 422 `availability_not_supported`; the site checkbox PATCH (`is_active`) still works.
  - In `test_status_values_read.py`:
    - `test_surface_filters_for_non_developer` — seed asset rows `{portal: yes}`, `{portal: dev}`, `{portal: no}` (other surfaces yes); staff login → `?record_type=asset&surface=portal` returns only the first.
    - `test_surface_dev_rows_for_developer` — developer login gets the first two.
    - `test_no_surface_is_unchanged` — without `surface` the response equals the active list (includes a `portal: no` row whose kiosk settings are yes).
    - `test_surface_on_other_record_type_is_422` and `test_unknown_surface_is_422`.
    - `test_full_listing_includes_availability` — developer, no record_type: asset rows carry the dict, site rows carry null.

- [ ] **Step 2: Run them and see them fail**

Run: `cd api && .venv/bin/pytest tests/test_status_values_write.py tests/test_status_values_read.py -q`
Expected: new tests FAIL.

- [ ] **Step 3: Implement** schema fields, the `surface` query parameter, and create/PATCH handling. `StatusValueOut` gets `availability` from a `model_validator`/explicit construction using `effective_availability` for asset rows (rows built with `model_validate(row)` must not leak a raw `None` for an asset row).

- [ ] **Step 4: Run the two files and the existing status tests**

Run: `cd api && .venv/bin/pytest tests/test_status_values_write.py tests/test_status_values_read.py tests/test_status_record_types_api.py tests/test_vocabulary_colors_api.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api/src/serversherpa/api/schemas.py api/src/serversherpa/api/routes/status_values.py api/tests/test_status_values_write.py api/tests/test_status_values_read.py
git commit -m "feat(api): status values read and write availability, surface filter"
```

---

### Task 3: Kiosk setup options and per-kiosk scan types

**Files:**
- Modify: `api/src/serversherpa/api/routes/kiosk.py` (`_active_scan_types` ~731, `allowed_scan_types` ~751, `setup_options` ~766)
- Modify: `api/src/serversherpa/api/routes/devices.py` (device detail `options` ~635, `patch_device_scan_type` ~773)
- Modify: `api/src/serversherpa/api/schemas.py` (`SetupOptionsOut` ~3924)
- Test: `api/tests/test_kiosk_setup_api.py`, `api/tests/test_devices_config_api.py`

**Interfaces:**
- Consumes: Task 1 `pickable_asset_statuses`, `surface_for_sub_type`, `is_developer`, `includes_developer_only`.
- Produces:
  - `GET /kiosk/setup-options?surface=kiosk_web|kiosk_app` (optional). `portal`/`any`/unknown → 422 `unknown_surface`.
  - `SetupOptionsOut.developer_only_included: bool = False` — true when at least one returned scan type is there only because the person is a developer. Task 6 relies on this name.
  - `async def allowed_scan_types(db, device: Device, developer: bool) -> list[StatusValue]` — surface from `surface_for_sub_type(device.sub_type)`; station rules unchanged; then, when `device.sub_type == "web"`, drop labels containing "rfid" (any case) and key `"active"` (the browser kiosk's `webScanTypes` rule in `kiosk/src/lib/scanTypePicker.ts`; match what that file does for `pi`).
  - Device detail and `PATCH /devices/{id}/scan-type` pass `is_developer(actor)`.
  - `/kiosk/setup` validation is unchanged (key exists only).

- [ ] **Step 1: Write the failing tests**
  - `test_kiosk_setup_api.py`:
    - `test_setup_options_surface_kiosk_app` — rows: A `{kiosk_app: yes, kiosk_web: no}`, B `{kiosk_app: no, kiosk_web: yes}`, C `{kiosk_app: dev, kiosk_web: dev}`. Staff with `surface=kiosk_app` → A only, `developer_only_included` false.
    - `test_setup_options_developer_sees_dev_rows` — developer, `surface=kiosk_app` → A and C, `developer_only_included` true.
    - `test_setup_options_without_surface_needs_both_kiosks` — staff, no surface → neither A nor B; a row yes/yes is present.
    - `test_setup_options_unknown_surface_is_422`.
  - `test_devices_config_api.py`:
    - Update `test_super_admin_changes_scan_type` to use `_kiosk(db, sub_type="android", ...)`: a `web` kiosk can no longer be set to `active`.
    - `test_web_kiosk_options_hide_rfid_and_active` — detail `scan_type_options` of a `web` kiosk excludes `active` and any "RFID" label; PATCH to `active` → 422 `bad_scan_status`.
    - `test_scan_type_options_follow_device_kind` — a row `{kiosk_app: yes, kiosk_web: no}` is in an `android` kiosk's options and not a `laptop` kiosk's; PATCH follows the same.
    - `test_scan_type_dev_row_needs_developer_portal_user` — a `{kiosk_app: dev}` row: super admin (not developer) can't PATCH it (422); a user holding both roles (super_admin + developer) can.
    - `test_kiosk_keeps_scanning_as_hidden_status` — a kiosk already set to a status later PATCHed to all `no` still reports it in detail `scan_status`, and `/kiosk/setup` with that key still succeeds (anti-goal 1).

- [ ] **Step 2: Run them and see them fail**

Run: `cd api && .venv/bin/pytest tests/test_kiosk_setup_api.py tests/test_devices_config_api.py -q`
Expected: new tests FAIL; the edited test FAILS until the rule lands.

- [ ] **Step 3: Implement** the parameter, the flag, the new `allowed_scan_types` signature and its two callers. Delete `_active_scan_types` if nothing else uses it.

- [ ] **Step 4: Run the kiosk and device suites**

Run: `cd api && .venv/bin/pytest tests/test_kiosk_setup_api.py tests/test_devices_config_api.py tests/test_kiosk_timeclock_setup.py tests/test_move_password_api.py -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api/src/serversherpa/api/routes/kiosk.py api/src/serversherpa/api/routes/devices.py api/src/serversherpa/api/schemas.py api/tests/test_kiosk_setup_api.py api/tests/test_devices_config_api.py
git commit -m "feat(api): kiosk scan types follow the kiosk's surface and the browser kiosk rule"
```

---

### Task 4: Watches, Status Rules editor and Move Scan History use the `any` list

**Files:**
- Modify: `api/src/serversherpa/notifications/asset_watches.py` (`_check` ~290)
- Modify: `api/src/serversherpa/api/routes/status_rules.py` (`rule_schema` ~212)
- Modify: `api/src/serversherpa/reports/move_scan_history/gather.py` (~197)
- Test: `api/tests/test_asset_watches_api.py`, `api/tests/test_status_rules_api.py`, the existing Move Scan History gather test file (find with `grep -rl move_scan_history api/tests`)

**Interfaces:**
- Consumes: Task 1 `pickable_asset_statuses(db, "any", developer)`, `offered`, `is_developer`.
- Produces: `_check` takes the watcher's developer flag (thread it from the route's actor). `trigger_statuses` lists `any`-offered asset statuses for the caller; other record types in the schema keep `is_active`. Report "other" columns: `offered(row, "any", developer_of_runner) or key in counts`.

- [ ] **Step 1: Write the failing tests**
  - `test_watch_on_kiosk_only_status_is_accepted` — row `{portal: no, kiosk_app: yes, kiosk_web: no}`: a staff watcher creates "Status becomes X" → 2xx.
  - `test_watch_on_dev_only_status_needs_developer` — row all `dev`: staff → 422 `invalid_status`; developer → 2xx.
  - `test_rule_schema_offers_kiosk_only_status` — the kiosk-only row is in `trigger_statuses` for an admin; an all-`dev` row is not, and is for a developer.
  - `test_report_hides_unscanned_dev_only_column` — a non-developer's report has no column for an unscanned all-`dev` status; a scanned one still appears.

- [ ] **Step 2: Run them and see them fail**

Run: `cd api && .venv/bin/pytest tests/test_asset_watches_api.py tests/test_status_rules_api.py -q` (plus the report test file)
Expected: new tests FAIL.

- [ ] **Step 3: Implement** the three changes.

- [ ] **Step 4: Run the three files**

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api/src/serversherpa/notifications/asset_watches.py api/src/serversherpa/api/routes/status_rules.py api/src/serversherpa/reports/move_scan_history/gather.py api/tests
git commit -m "feat(api): watches, rule editor and scan history offer statuses from any surface"
```

---

### Task 5: Bulk Actions › Update assets follows Portal

**Files:**
- Modify: `api/src/serversherpa/assets/bulk_update.py` (`load_reference` ~163, `_resolve` ~267, status handling ~417, `_reference_lists` ~701)
- Modify: `api/src/serversherpa/api/routes/assets.py` (the three `preview_rows` callers ~189-234, and the template route that calls `_reference_lists`)
- Test: the existing bulk-update test file (find with `grep -rl bulk_update api/tests`)

**Interfaces:**
- Consumes: Task 1 `pickable_asset_statuses(db, "portal", developer)`, `is_developer`.
- Produces: `load_reference(db, numbered, *, developer: bool)` and `preview_rows(..., developer: bool)` (keyword, required); `_reference_lists(db, *, developer: bool)`. The status index holds Portal-offered statuses; a cell that names the asset's current status (by key or label, any availability) resolves to "no change" with no issue.

- [ ] **Step 1: Write the failing tests**
  - `test_unchanged_hidden_status_is_not_flagged` — an asset on a `portal: no` status, row repeats that status → no issue, no change.
  - `test_changing_to_portal_no_status_is_flagged` — row names a `portal: no` status the asset isn't on → unknown-status issue.
  - `test_dev_status_needs_developer_applier` — row names a `portal: dev` status: staff preview flags it; developer preview resolves it.
  - `test_template_reference_lists_follow_portal` — template "Statuses" list omits a `portal: no` row.

- [ ] **Step 2: Run them and see them fail**

- [ ] **Step 3: Implement**; thread `is_developer(actor)` from each route.

- [ ] **Step 4: Run the bulk-update test file and `tests/test_assets*` that touch bulk routes**

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add api/src/serversherpa/assets/bulk_update.py api/src/serversherpa/api/routes/assets.py api/tests
git commit -m "feat(api): bulk update matches statuses offered on Portal, unchanged always accepted"
```

---

### Task 6: Laptop edge asks as Kiosk web and never shares a developer's list

**Files:**
- Modify: `kiosk_laptop/edge/src/edge/sync.py` (`sync_paths` ~48, the cache write ~183)
- Modify: `kiosk_laptop/edge/src/edge/routes/proxy.py` (the read-through write ~261)
- Test: `kiosk_laptop/edge/tests/test_proxy.py`, `kiosk_laptop/edge/tests/test_sync.py` (or the existing sync test file)

**Interfaces:**
- Consumes: Task 3 `/kiosk/setup-options?surface=kiosk_web` and `developer_only_included`.
- Produces: `SETUP_OPTIONS = "/kiosk/setup-options?surface=kiosk_web"` used in `sync_paths`; `def shareable(path: str, body: str) -> bool` in `routes/proxy.py` — false for a setup-options body whose JSON has `developer_only_included: true`; both cache writers skip when it's false.

- [ ] **Step 1: Write the failing tests**
  - `test_developer_setup_options_not_cached` — the cloud answers `{"developer_only_included": true, ...}` through the proxy: the response reaches the browser, the cache row for that key is unchanged (an earlier non-developer copy is still served offline).
  - `test_non_developer_setup_options_cached` — `developer_only_included: false` → cached as before.
  - `test_sync_requests_kiosk_web_surface` — the sync pulls `/kiosk/setup-options?surface=kiosk_web` and skips the write for a developer body.
  - Update the existing tests that seed or assert the bare `/kiosk/setup-options` cache key.

- [ ] **Step 2: Run them and see them fail**

Run: `cd kiosk_laptop/edge && .venv/bin/pytest tests/test_proxy.py tests/test_sync.py -q` (create the venv first if missing: `python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'`)
Expected: new tests FAIL.

- [ ] **Step 3: Implement.**

- [ ] **Step 4: Run the edge suite**

Run: `cd kiosk_laptop/edge && .venv/bin/pytest -q`
Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/edge/src/edge/sync.py kiosk_laptop/edge/src/edge/routes/proxy.py kiosk_laptop/edge/tests
git commit -m "feat(edge): setup options as Kiosk web; never cache a developer's list"
```

---

### Task 7: Web kiosk says it is Kiosk web

**Files:**
- Modify: `kiosk/src/lib/api.ts` (`getSetupOptions` ~364, `SetupOptions` ~345)
- Test: `kiosk/src/lib/api.test.ts` (or the existing file covering `getSetupOptions`)

**Interfaces:**
- Consumes: Task 3 parameter. Produces: `getSetupOptions()` requests `/kiosk/setup-options?surface=kiosk_web`; `SetupOptions.developer_only_included?: boolean`.

- [ ] **Step 1: Write the failing test** `getSetupOptions asks as kiosk_web` — the mocked fetch was called with a URL ending `/kiosk/setup-options?surface=kiosk_web`.
- [ ] **Step 2: Run it and see it fail** — `cd kiosk && npx vitest run src/lib/api.test.ts`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the kiosk suite and build** — `cd kiosk && npm test && npm run build`; expected: pass. `webScanTypes` stays as it is.
- [ ] **Step 5: Commit** — `git add kiosk/src/lib && git commit -m "feat(kiosk): ask for setup options as Kiosk web"`

---

### Task 8: Android says it is Kiosk app

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/api/OkHttpKioskApi.kt:332-333`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/api/OkHttpKioskApiEndpointsTest.kt:33`

- [ ] **Step 1: Change the test's assertion** to `assertEquals("/kiosk/setup-options?surface=kiosk_app", h.server.takeRequest().path)`.
- [ ] **Step 2: Run it and see it fail** — `cd Android_Kiosk_App && ./gradlew testPlayDebugUnitTest --tests '*OkHttpKioskApiEndpointsTest*'`
- [ ] **Step 3: Implement** (append the query to the URL built by `apiUrl`).
- [ ] **Step 4: Run** `./gradlew testPlayDebugUnitTest assembleDebug`; expected: pass (see memory note on Robolectric full-suite flakes: rerun a failing class alone before treating it as real).
- [ ] **Step 5: Commit** — `git commit -m "feat(android): ask for setup options as Kiosk app"` with the two files.

---

### Task 9: iOS says it is Kiosk app

**Files:**
- Modify: `IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/Data/Api/URLSessionKioskApi.swift:256-257`
- Test: `IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa KioskTests/Data/URLSessionKioskApiEndpointsTests.swift:25`

- [ ] **Step 1: Change the test's expectation** to `optsReq.path == "/kiosk/setup-options?surface=kiosk_app"` (check how the test server reports `path`: with or without the query; assert on the query if they are split).
- [ ] **Step 2: Run it and see it fail** — `cd "IOS_Kiosk_App/ServerSherpa Kiosk" && xcodebuild test -project "ServerSherpa Kiosk.xcodeproj" -scheme "ServerSherpa Kiosk" -destination 'platform=iOS Simulator,name=iPhone 16 Pro' -only-testing:"ServerSherpa KioskTests/URLSessionKioskApiEndpointsTests"`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run the same command**; expected: pass.
- [ ] **Step 5: Commit** — `git commit -m "feat(ios): ask for setup options as Kiosk app"` with the two files.

---

### Task 10: Admin › Variables edits and shows availability

**Files:**
- Modify: `portal/src/lib/api.ts` (`StatusValue` ~2102)
- Modify: `portal/src/lib/variables.ts` (`StatusForm` ~145, `statusFormFromValue` ~218, `statusCreatePayload` ~231, `statusUpdatePayload` ~247)
- Modify: `portal/src/components/variables/StatusEditModal.tsx` (~240-255)
- Modify: `portal/src/pages/Variables.tsx` (`STATUS_CSV_COLUMNS` ~122, `is_active` cell ~216)
- Test: `portal/src/components/variables/StatusEditModal.test.tsx`, `portal/src/lib/variables.test.ts`, a Variables page test if one exists

**Interfaces:**
- Consumes: Task 2 API fields and error codes.
- Produces:
  - `type AvailabilityValue = 'yes' | 'no' | 'dev'`; `interface Availability { portal: AvailabilityValue; kiosk_web: AvailabilityValue; kiosk_app: AvailabilityValue }`; `StatusValue.availability: Availability | null`.
  - `StatusForm.availability: Availability`. Asset rows: the update payload sends `availability` when any setting changed and never sends `is_active`; create sends `availability` for `record_type === 'asset'`. Other record types: unchanged behavior.
  - `AVAILABILITY_LABEL = { yes: 'Yes', no: 'No', dev: 'Developers only' }`, `SURFACE_LABEL = { portal: 'Portal', kiosk_web: 'Kiosk web', kiosk_app: 'Kiosk app' }` in `lib/variables.ts`.

- [ ] **Step 1: Write the failing tests**
  - `variables.test.ts`: `statusUpdatePayload sends availability, never is_active, for asset rows`; `statusCreatePayload includes availability for asset only`; `statusFormFromValue defaults availability from is_active when null`.
  - `StatusEditModal.test.tsx`: `asset status shows three segmented rows instead of the checkbox` (labels "Portal", "Kiosk web", "Kiosk app"; buttons "Yes", "No", "Developers only"; no "Available in pickers"); `site status keeps the checkbox`; `saving sends the chosen availability`; `use_availability and invalid_availability errors show messages`.
  - Variables list: `asset row Active cell shows the three settings` (e.g. text "Portal", "Web", "App" with Yes/Dev/No states); `site row keeps the Active chip`; CSV has columns "Portal", "Kiosk web", "Kiosk app" (empty for non-asset rows).

- [ ] **Step 2: Run them and see them fail** — `cd portal && npx vitest run src/lib/variables.test.ts src/components/variables/StatusEditModal.test.tsx`

- [ ] **Step 3: Implement.** Edit dialog uses the house segmented control (`<div className="segmented" role="group" aria-label=…>` with `aria-pressed` buttons, as in `components/NotesFilesPanel.tsx` `VisibilityPicker`), under an "Available in" label, keeping the "N records use this value. They keep their label and color." note. Map new error codes into `STATUS_ERRORS`: `invalid_availability` → "Each setting must be Yes, No or Developers only.", `use_availability` → "Set this status's availability with Portal, Kiosk web and Kiosk app.", `availability_not_supported` → "Only asset statuses have these settings.". List cell: three compact chips, `Portal ✓ · Web Dev · App ✕` style, using existing chip classes (`c-green` yes, `c-amber` dev, `tag` no).

- [ ] **Step 4: Run the portal suite and build** — `cd portal && npm test && npm run build`; expected: pass.

- [ ] **Step 5: Commit**

```bash
git add portal/src/lib/api.ts portal/src/lib/variables.ts portal/src/lib/variables.test.ts portal/src/components/variables portal/src/pages/Variables.tsx
git commit -m "feat(portal): edit and show asset status availability in Variables"
```

---

### Task 11: Portal pickers ask for the right surface

**Files:**
- Modify: `portal/src/lib/api.ts` (`listAssetStatuses` ~2361)
- Modify: `portal/src/pages/Assets.tsx` (~150, ~163, ~454, ~466), `portal/src/pages/AssetDetail.tsx` (~63, ~185), `portal/src/pages/InitiativeDetail.tsx` (~495, ~444, ~863, ~1381), `portal/src/pages/MoveAssetDetail.tsx` (~67, ~215), `portal/src/pages/Warehouse.tsx` (~235, ~615), `portal/src/components/assets/AssetBulkRowDetails.tsx:35`, `portal/src/components/notifications/WatchAssetModal.tsx:129`, `portal/src/components/hardware/DeviceEditModal.tsx` (~139-155), `portal/src/pages/hardware/KioskDetail.tsx` (~112), `portal/src/components/hardware/kiosk/CheckpointsCard.tsx:18`
- Modify: `loadtest/tests/e2e/make_move.py:145-148`
- Test: the existing tests next to each changed component (`AssetEditModal.test.tsx`, `AssetEditDialog.test.tsx`, page tests that mock `listAssetStatuses`)

**Interfaces:**
- Consumes: Task 2 `surface` parameter; Task 10 types.
- Produces: `type PickerSurface = 'portal' | 'kiosk_web' | 'kiosk_app' | 'any'`; `listAssetStatuses(surface?: PickerSurface)` → `/status-values?record_type=asset[&surface=…]`; `surfaceForSubType(subType: string | null | undefined): 'kiosk_web' | 'kiosk_app' | undefined` in `lib/api.ts` (or a small helper module), same mapping as the API.

Who asks for what:

| Caller | Surface |
|---|---|
| Asset edit dialog lists (Assets, AssetDetail, Warehouse), `AssetEditDialog` `moveStatuses` (InitiativeDetail, MoveAssetDetail), `AssetBulkRowDetails` | `portal` |
| Assets list status filter, InitiativeDetail status filter (~444), WatchAssetModal | `any` |
| Home, MoveDashboard, InitiativeDetail progress/donut (~400, ~863) | none (unchanged) |
| DeviceEditModal scan type, KioskDetail → CheckpointsCard | `surfaceForSubType(sub_type)`; when undefined, fetch both kiosk lists and keep statuses present in both |

Pages that today share one list between an edit picker and a filter or progress keep two lists.

- [ ] **Step 1: Write the failing tests**
  - `listAssetStatuses passes the surface` (api test with mocked `apiFetch`).
  - `AssetEditModal` / `AssetEditDialog`: `keeps the current status that is not offered` — the asset's status is missing from `statuses`; the select still shows it, saving without touching status sends no `status` change (extend the existing inactive-status test if one exists).
  - Assets page: `edit dialog asks portal, filter asks any` — two `listAssetStatuses` calls with `'portal'` and `'any'`.
  - `AssetBulkRowDetails` no longer filters `is_active` itself and asks `'portal'`.
  - `WatchAssetModal asks any`.
  - `DeviceEditModal` with sub type android asks `'kiosk_app'`; with web asks `'kiosk_web'`.
  - `KioskDetail` loads statuses with the kiosk's surface instead of the developer-only full listing.

- [ ] **Step 2: Run them and see them fail** — `cd portal && npx vitest run <the changed test files>`

- [ ] **Step 3: Implement.** Update `loadtest/tests/e2e/make_move.py` to PATCH `{"availability": {"portal": "yes", "kiosk_web": "yes", "kiosk_app": "yes"}}` instead of `{"is_active": True}`.

- [ ] **Step 4: Run the portal suite and build** — `cd portal && npm test && npm run build`; and `cd loadtest && .venv/bin/pytest -q tests --ignore=tests/e2e` if a venv exists. Expected: pass.

- [ ] **Step 5: Commit**

```bash
git add portal/src loadtest/tests/e2e/make_move.py
git commit -m "feat(portal): asset status pickers ask for their surface"
```

---

### Final check (after all tasks)

- [ ] Run the API files touched in Tasks 1-5 together, the portal suite + build, the kiosk suite + build, the edge suite, Android `testPlayDebugUnitTest`, and the iOS endpoints tests. All foreground.
- [ ] Live check on the dev stack: in Admin › Variables set one asset status to Portal: No, Kiosk web: Yes, Kiosk app: Developers only; confirm the asset edit dialog hides it, the Assets filter shows it, the web kiosk's Kiosk Setup offers it, and the Variables row shows the three settings. Screenshot for the hand-off.
- [ ] Trackers: if this maps to a parity sheet row or Harbor Master card, follow `.claude/parity-sheet.md` after merge.
