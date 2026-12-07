# Clear setup on Kiosk Setup Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A "Clear setup" button on the Android Kiosk Setup summary puts the kiosk back to "not set up", on the server first and then on the phone, without running a new setup.

**Architecture:** A new `POST /kiosk/setup/clear` clears the device row (station type and key, move, site, scan type, any pending portal clear) the way a Regular re-setup clears a former station. The Android setup ViewModel calls it and, only on success, drops the station key and the saved setup and goes Home. A same-round fix makes the fingerprint check read the station key by origin.

**Tech Stack:** FastAPI + SQLAlchemy (pytest), Kotlin + Jetpack Compose (Robolectric).

**Spec:** `docs/superpowers/specs/2026-12-07-kiosk-setup-clear-design.md`

## Global Constraints

- Server first: the phone changes nothing unless `POST /kiosk/setup/clear` answered 2xx. Never fall back to a local-only clear (an older server answers 404 or 405: show the error, keep the setup).
- Copy, exactly: button "Clear setup"; while in flight "Clearing…"; dialog title "Clear setup?"; dialog text "This kiosk goes back to not set up: its move, site and scan type are cleared, and a Time Clock station stops being one. Unsent scans, your sign-in and fingerprint sign-in stay."; dialog buttons "Cancel" and "Clear setup" (red, `ChipTone.RED.text`, as Reset app's); error toast "Couldn't clear the kiosk setup ({code}). Try again." No other new copy.
- Kept on a clear: the sign-in, the outbox, the fingerprint key and `ss.kiosk.biometric`, label and printer settings, environment, identity, downloaded move data, `devices.personal_person_id`, fingerprint keys on the server, `devices.config`.
- The dialog is a Material `AlertDialog` (rounded corners); the summary's buttons must never sit off-screen on a 360 dp-wide phone (MC2200).
- American English. Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.env`, `.venv`, `.superpowers`, `.kotlin`, `local.properties`, `node_modules`, build outputs or `api/src/serversherpa/_dev_reload.py`. Never edit or reflow a line ending in `// INTERNET-TEST`; a new line that calls the Internet Test ends in `// INTERNET-TEST`.

## Review Focus

- A clear while a portal Clear Setup is pending: the next heartbeat must not re-apply it with the "An administrator cleared…" banner (Task 1 closes it; Task 1 test).
- An older server (no route): Clear setup shows the error and the setup, station key and Time Clock behavior stay exactly as they were (Task 2 test).
- A double tap, or a tap while the call is in flight: one server call (Task 2 test).
- A signed-in Time Clock station cleared: afterwards the phone no longer acts as a station (no 5-minute return to Welcome, sign-out goes to the regular sign-in page), and its assigned person gets the fingerprint card as on a personal phone (Task 1 API test; Task 2 test on `rememberIsTimeclockStation`/`StationSignedInReturn` via the cleared prefs).
- A move-password session at a kiosk on another move, or at a no-move Time Clock station: refused (403 `move_locked`), setup kept (Task 1 test; Task 2 shows the error).

---

### Task 1: API — `POST /kiosk/setup/clear`

**Files:**
- Modify: `api/src/serversherpa/api/routes/kiosk.py` (new route after `kiosk_setup`, ~line 945)
- Modify: `api/src/serversherpa/api/schemas.py` (`KioskSetupClearIn`, `KioskSetupClearOut` beside `KioskSetupIn`/`KioskSetupOut`)
- Test: `api/tests/test_kiosk_setup_clear.py` (new); one test added to `api/tests/test_kiosk_biometric_api.py`

**Interfaces:**
- Produces: `POST /kiosk/setup/clear`, body `KioskSetupClearIn {serial: str (1..120)}`, 200 `KioskSetupClearOut {device_id: UUID}`; 404 `device_not_found`; 403 `move_locked`; 423 in read-only mode; auth `require_kiosk_data()`.

- [ ] **Step 1: Write the failing tests** in `api/tests/test_kiosk_setup_clear.py` (reuse the setup and station-key helpers of `test_kiosk_timeclock_setup.py` / `test_kiosk_setup_api.py`):
  - `test_clear_setup_resets_a_timeclock_station`: a kiosk set up through `POST /kiosk/setup` as `station_type="timeclock"` on a move, with a key from `POST /kiosk/station-key` → clear 200 `{"device_id": ...}`; the row has `station_type`, `station_key_hash`, `current_initiative_id`, `site_id`, `scan_status` all None; a station call with the old key (e.g. the Time Clock people read) answers 401; audits `station_key_revoke` (reason `setup_cleared`) and `kiosk_setup_cleared` whose changes hold the old values (`station_type: {"from": "timeclock", "to": None}`, and the move, site).
  - `test_clear_setup_resets_a_regular_kiosk`: Regular setup → clear → move, site, scan type None; `kiosk_setup_cleared` audited.
  - `test_clear_setup_on_a_clear_kiosk_is_a_quiet_200`: a registered kiosk never set up → 200, no `kiosk_setup_cleared` audit row.
  - `test_clear_setup_closes_a_pending_portal_clear`: `POST /devices/{id}/clear-setup` → kiosk clear → `setup_clear_id` None; a signed-in `POST /kiosk/heartbeat` reply has no `clear_setup`; audit `setup_cleared` with `"source": "kiosk"`.
  - `test_clear_setup_keeps_the_personal_assignment_and_config`: `personal_person_id` and `config` unchanged.
  - `test_move_password_session_clears_only_its_own_move`: move-password session for move A clears a kiosk on A (200); a kiosk on move B → 403 `move_locked`, row unchanged; a no-move Time Clock station → 403 `move_locked`.
  - `test_clear_setup_unknown_serial_is_404` and a non-kiosk device → 404 `device_not_found`.
  - `test_clear_setup_blocked_in_read_only_mode`: as `test_setup_blocked_in_read_only_mode` → 423, row unchanged.
  - In `test_kiosk_biometric_api.py`, `test_a_cleared_timeclock_station_is_a_personal_phone_again`: the Time Clock station setup used by `test_a_timeclock_station_enrolls_its_person`, then `POST /kiosk/setup/clear` → device detail `shared_station` false, and enroll-challenge for the assigned person answers 200.
- [ ] **Step 2: Run and see them fail:** `cd api && PYTHONPATH=$PWD/src SS_TEST_DB=serversherpa_test_setupclear .venv/bin/pytest tests/test_kiosk_setup_clear.py tests/test_kiosk_biometric_api.py -q` (expect 404/405 on the new route).
- [ ] **Step 3: Implement** `kiosk_setup_clear(body: KioskSetupClearIn, db, actor=require_kiosk_data()) -> KioskSetupClearOut` in `kiosk.py`:
  - Find the kiosk by serial (404 `device_not_found` as `kiosk_setup`); then `_require_move(actor, device.current_initiative_id)`.
  - `station_keys.revoke(db, device, actor_id=actor.person.id, reason="setup_cleared")`.
  - Set to None, recording `{"from": old, "to": None}` for each that was set: `station_type`, `rfid_reader_ip`, `rfid_reader_serial`, `rfid_reader_model`, `rfid_reader_versions`, `rfid_paired_at`, `current_initiative_id`, `site_id`, `scan_status` (stringify UUIDs as `kiosk_setup`'s `_stamp` does).
  - If `setup_clear_id` is set: null the three `setup_clear_*` fields and audit `setup_cleared` with `{"request_id": ..., "requested_by": ..., "source": "kiosk"}`.
  - If anything changed: `updated_at`, audit `kiosk_setup_cleared` with the changes. Commit. Docstring states it is not read-only exempt and what it leaves alone.
- [ ] **Step 4: Run** the two files, then `tests/test_kiosk_setup_api.py tests/test_kiosk_timeclock_setup.py tests/test_kiosk_station_key.py tests/test_kiosk_station_setup.py tests/test_devices_api.py tests/test_kiosk_biometric_api.py tests/test_kiosk_push_registration.py tests/test_station_key_eligibility.py` (same command). Expected: all pass.
- [ ] **Step 5: Commit** `feat(api): POST /kiosk/setup/clear clears a kiosk's setup and any station mark`.

### Task 2: Android — the Clear setup button; the station-key origin fix; docs

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/api/KioskApi.kt`, `.../data/api/OkHttpKioskApi.kt`, `.../core/model/Kiosk.kt` (the request body)
- Modify: `.../ui/screens/setup/KioskSetupViewModel.kt`, `.../ui/screens/setup/KioskSetupScreen.kt`
- Modify: `.../AppContainer.kt` (line ~208, `stationKeyPresent`)
- Modify: `Android_Kiosk_App/README.md` (the Kiosk Setup section: one bullet for Clear setup)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/FakeKioskApi.kt`, `.../ui/screens/setup/KioskSetupViewModelTest.kt`, `.../ui/screens/setup/KioskSetupScreenTest.kt`, and a test for the origin fix in `.../data/auth/BiometricLoginTest.kt` (or the class that builds the real `AppContainer`)

**Interfaces:**
- Consumes: Task 1's `POST /kiosk/setup/clear {serial}` → `{device_id}`.
- Produces: `KioskApi.clearSetup(serial: String)` (suspend, Unit); `KioskSetupIn`'s neighbor `KioskSetupClearIn(serial: String)`; `KioskSetupViewModel.clearSetup(onCleared: () -> Boolean)` (as built: `onCleared` goes Home when Kiosk Setup still shows and returns whether it did); `SetupUi.clearing: Boolean`, `SetupUi.clearError: String?`, `SetupUi.clearedSetup: KioskSetupSelection?` (as built); a new constructor parameter `onSetupCleared: suspend () -> Unit = {}`.

- [ ] **Step 1: Write the failing tests**
  - `KioskSetupViewModelTest.clearSetupClearsTheServerThenThePhone`: a saved Time Clock selection, COMPLETE, a station key in the fake `StationStatus` store, a pending setupClear notice → `clearSetup(onCleared)` → the fake API saw `clearSetup` with the identity's serial; then the key is gone, `prefs.setupSelection` is null, `setupState` INCOMPLETE, the notice dismissed, `onSetupCleared` and `onCleared` each called once.
  - `clearSetupFailureKeepsEverything`: the fake throws `ApiError(404, "not_found")` → selection, COMPLETE, the key all unchanged; `ui.clearError == "not_found"`, `ui.clearing` false, `onCleared` not called. Same for `ApiError(0, "network")` and `ApiError(403, "move_locked")`.
  - `clearSetupCallsTheServerOnce`: two `clearSetup` calls while the first is suspended (a fake that waits on a `CompletableDeferred`) → one `clearSetup` call.
  - `KioskSetupScreenTest.clearSetupShowsOnBothSummaries`: the Regular summary and the Time Clock summary each show "Change setup", "Clear setup" and "Go to home".
  - `clearSetupAsksFirstAndCancelKeepsTheSetup`: tap "Clear setup" → the dialog with "Clear setup?" and the exact text → "Cancel" → no API call, the summary still shows.
  - `clearSetupGoesHome`: confirm → the fake API is called and the nav lands on `Routes.HOME`; at a former Time Clock station the station-ness reads false afterwards (`rememberIsTimeclockStation` / the prefs' station type null).
  - `clearSetupErrorShowsAndKeepsTheSummary`: the fake fails with `ApiError(500, "unknown_error")` → "Couldn't clear the kiosk setup (unknown_error). Try again." and the summary stays.
  - Origin fix: with a key stored through `StationKeyStore.put(key, KioskConfig.originOf(apiUrl)!!)` and no saved setup, the real container's `biometric.offerEnroll()` (after a password sign-in on the fake API) is false and the key is still stored afterward.
- [ ] **Step 2: Run and see them fail:** `cd Android_Kiosk_App && export JAVA_HOME="$(ls -d /Applications/Android\ Studio*.app/Contents/jbr/Contents/Home | head -1)" && ./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.ui.screens.setup.*' --tests '<the origin-fix class>'`
- [ ] **Step 3: Implement**
  - API: `clearSetup(serial)` posts `KioskSetupClearIn` to `/kiosk/setup/clear` and ignores the body (`authed { ... }` as `submitSetup`).
  - ViewModel `clearSetup(onCleared)`: returns at once if `clearing`; sets `clearing = true, clearError = null`; calls the API with `identity.get().serial`; on success `station?.drop()`, then `clearedSetup = clearedSetup ?: selection.value`, `prefs.clearSetup()`, `prefs.dismissSetupClearNotice()`, `onSetupCleared()`, then `onCleared()`, keeping `clearing` true (as built, fae23ead2: the summary holds the dropped setup until the trip Home has taken the screen away, so the wizard never flashes during the crossfade; the collector skips `restartWizard()` while `clearedSetup` is set); on failure (rethrow `CancellationException`) `clearing = false, clearError = (e as? ApiError)?.code ?: "unknown_error"`. Order matters: the key goes before the selection.
  - Screen: the summary's button row gains `MiniButton(if (ui.clearing) "Clearing…" else "Clear setup", enabled = !ui.clearing)` between "Change setup" and "Go to home", in a row that wraps (e.g. `FlowRow`) on narrow screens; the `AlertDialog` per Global Constraints; confirm calls `vm.clearSetup { nav.navigate(Routes.HOME) { popUpTo(Routes.HOME) { inclusive = true } } }`; `ui.clearError` shows the error toast under the summary.
  - The ViewModel's construction in `KioskSetupScreen` passes `onSetupCleared = { container.internetTest.onSetupDropped() }, // INTERNET-TEST` on its own line.
  - `AppContainer`: `stationKeyPresent` reads `stationKeys.get(KioskConfig.originOf(config.apiUrlNow()) ?: config.apiUrlNow())` (as `StationStatus.credentials` does). As built it calls `station.credentials() != null`, which reads by origin the same way.
  - README: in Kiosk Setup, "Clear setup" — clears the setup on the server and the phone (move, site, scan type, Time Clock station and its key); keeps sign-in, unsent scans and fingerprint sign-in; ends on Home.
- [ ] **Step 4: Run** the setup classes and the origin-fix class, then `BiometricLoginTest`, `StationModeTest`, `StationSignedInReturnTest`, `GuardsTest`, then the full suite `./gradlew :app:testPlayDebugUnitTest` (known full-suite-only Robolectric flakes: rerun a failing class alone and report both runs). Also `./gradlew :app:compileDirectDebugKotlin`.
- [ ] **Step 5: Commit** `feat(android): Clear setup on Kiosk Setup clears the server, then the phone`.

### Implementation notes (final review fix wave)

- API: a kiosk already clear, with no portal Clear Setup pending, answers the quiet 200 before `_require_move`, so a move-password session's retry after a lost answer ends in 200 (a no-move Time Clock station still has its station mark, so a move session is still refused there). The row is read `FOR UPDATE`.
- Android: the server call and the phone's steps run in `withContext(NonCancellable)`, so leaving Kiosk Setup mid-call (the shell's Sign out, say) never leaves the server cleared and the phone not; `onCleared` runs only while the ViewModel lives (`ensureActive()`), goes Home only when `nav.currentDestination` is still Kiosk Setup, and when it isn't (Settings opened above) the ViewModel restarts the wizard instead of holding the summary. While `clearing`, "Change setup" and "Go to home" are disabled and Back is held (`BackHandler(enabled = ui.clearing) {}`). The confirm flag is remembered inside the summary branch, so a summary that goes with the dialog open forgets it.

## After the tasks

- Hardware check on the Pixel (after Jimmy OKs the merge, so the route is live on the dev API): as a signed-in Time Clock station, Kiosk Setup › "Clear setup" › "Clear setup" → Home; the phone is no longer a station; the portal's device page shows no move, site or Time Clock; sign out → the sign-in page shows the fingerprint card as on a personal phone. Then set it up as a Time Clock station again.
- iOS, the web kiosk and the laptop follow in their own rounds (spec "Not in this").
