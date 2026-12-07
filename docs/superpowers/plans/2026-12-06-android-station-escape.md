# Android: Time Clock station sign-in and full Home — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On an Android Time Clock station, the sign-in page behind Welcome's gear offers fingerprint like a first sign-in, signing in opens the full Home (three scan tiles grayed with a line), a signed-in station returns to Welcome after 5 quiet minutes, and the portal's device page shows and can forget that fingerprint.

**Architecture:** The server gets one new check beside `biometric.shared_station()` that refuses fingerprint card/sign-in only for shared devices that are not Time Clock stations, plus one device-detail field. The app splits its single "shared station" gate into an enroll gate (unchanged) and a sign-in gate (Time Clock allowed), keeps the key on a Time Clock station whatever an older server says, pauses the 60 s return only while a matched fingerprint is being checked, builds the station Home from the regular list, and adds a 5-minute signed-in return beside the NavHost. The portal reads the new field.

**Tech Stack:** FastAPI + SQLAlchemy (pytest on real Postgres); Kotlin + Jetpack Compose (Robolectric JVM tests); React + TypeScript (vitest).

**Spec:** `docs/superpowers/specs/2026-12-06-android-station-escape-design.md`

## Global Constraints

- Android only (play and direct flavors), plus the API and the portal's kiosk device page. No iOS, no web kiosk (`kiosk/`) changes.
- Grayed-tile line, exact: `This phone is a Time Clock station. Set it up as a regular kiosk to scan.`
- Grayed on a Time Clock station: Scanning (`SCAN`), RFID Enroll (`ENROLL`), Label Printing (`LABELS`). Asset Lookup, Containers, Trucks follow the regular setup rule.
- Station Home order: Time Clock tile, then the regular Home list in its order (admins: Rolodex and Notifications right before Troubleshooting), Troubleshooting, Settings. The regular `Timeclock` tile (`FeatureId.TIMECLOCK`) is never on a station Home.
- Signed-in return: 5 minutes (`300_000` ms) with no touch and no scan; any touch or scan restarts it; nothing is shown first; it signs out even when the station key can't be issued.
- Signed-out return on the sign-in page stays 60 s (`TIMECLOCK_RETURN_MS`); it keeps running while the fingerprint prompt is open and pauses only while the server checks a fingerprint that already matched.
- Fingerprint enroll ("Turn on", the enroll offer) stays off on every station. Only signing in with an existing key is allowed, and only on a Time Clock station.
- Label, RFID and Dock stations, and a station key with no station type, stay refused for the card and the sign-in, on the server and in the app.
- `biometric.shared_station()` and every caller other than `/kiosk/biometric/challenge` and `/kiosk/biometric/sign-in` keep their behavior (enroll, push, portal assignment, device-detail `shared_station`).
- On a Time Clock station the app never deletes its fingerprint key because of a `no_biometric` or `not_personal_device` answer.
- No new user-facing copy beyond the grayed-tile line. Reuse existing messages.
- American English; times 24-hour.
- Never commit `.env`, `.venv`, `.superpowers`, `.kotlin`, `local.properties`, `node_modules`, build outputs or `api/src/serversherpa/_dev_reload.py`. Never edit or reflow a line ending in `// INTERNET-TEST`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Run every test command in the foreground with a long timeout (600000 ms); never background a suite.

## How to run things (this worktree)

- API: `cd api && PYTHONPATH=$PWD/src SS_TEST_DB=serversherpa_test_station .venv/bin/pytest <files> -q` (`api/.venv` and `.env` are symlinks to the main checkout; the venv's editable install points at the main checkout's code, so without `PYTHONPATH` the run tests main, not this worktree; conftest creates and migrates the test DB).
- Android: `cd Android_Kiosk_App && export JAVA_HOME="$(ls -d /Applications/Android\ Studio*.app/Contents/jbr/Contents/Home | head -1)" && ./gradlew :app:testPlayDebugUnitTest --tests '<pattern>'`; the full suite is `./gradlew :app:testPlayDebugUnitTest`.
- Portal: once, `ln -s /Users/jrh1812/Developer/BaseCampV3/portal/node_modules portal/node_modules` (never `npm install` in a worktree); then `cd portal && npx vitest run <files>`.

## Review Focus

- A fingerprint prompt still open when the 60 s return fires must close (leaving the page cancels it); it must not stay up over Welcome. → Task 3 test `anUnansweredPromptReturnsToWelcomeAndClosesThePrompt`.
- A matched fingerprint whose server check is slow (over 60 s since the last touch) must finish signing in, not be cut off by the return. → Task 3 test `theReturnWaitsWhileAMatchedFingerprintIsChecked`.
- The 5-minute return's sign-out must run to the end (refresh cookie cleared, Rolodex cache cleared) even though signing out disposes the composable that started it. → Task 5 test `theReturnFinishesSigningOut`.
- A sled or HID scanner (a keyboard to Android) used on Asset Lookup must keep the session open. → Task 5 tests `aScanRestartsTheCount` and `aHardwareKeyWithNothingFocusedRestartsTheCount`.
- A regular kiosk, or a signed-out station, never runs the 5-minute return; a regular kiosk still drops a key the server no longer has. → Task 5 test `aRegularKioskNeverReturns`; Task 2 test `aRegularKioskStillDropsAKeyTheServerNoLongerHas`.

---

### Task 1: Server — Time Clock stations may use fingerprint sign-in; device detail says so

**Files:**
- Modify: `api/src/serversherpa/services/biometric.py` (beside `shared_station`, ~line 310)
- Modify: `api/src/serversherpa/api/routes/kiosk_biometric.py:207-233` (`/challenge`), `:242-290` (`/sign-in`)
- Modify: `api/src/serversherpa/api/routes/devices.py:653` (device detail), `api/src/serversherpa/api/schemas.py:3738-3740`
- Modify: `docs/superpowers/specs/2026-10-23-kiosk-biometric-sign-in-design.md` lines 133 and 178 (append that a Time Clock station may show the card and sign in its assigned person; enroll and the other station types unchanged; point to the 2026-12-06 station spec)
- Test: `api/tests/test_kiosk_biometric_api.py`, `api/tests/test_biometric_admin_api.py`

**Interfaces:**
- Produces: `biometric.timeclock_station(device: Device) -> bool` (`device.station_type == "timeclock"`), `biometric.refuses_sign_in(device: Device) -> bool` (`shared_station(device) and not timeclock_station(device)`), and the device-detail field `fingerprint_station: bool` (= `timeclock_station(d)`), which the portal (Task 6) reads.

- [ ] **Step 1: Write the failing tests**

In `test_kiosk_biometric_api.py`, take `{"station_type": "timeclock"}` out of `test_shared_stations_are_never_personal`'s parameters (keep label, rfid and the bare `station_key_hash`; add `{"station_type": "dock"}` if `dock` is a station type the server accepts) and add:

```python
async def test_a_timeclock_station_signs_its_person_in_by_fingerprint(client, db, seeded_user, attest):
    hdrs, _, key_id, key = await _enrolled(db, client, attest)
    nonce = (await _enroll_challenge(client, hdrs)).json()["nonce"]
    db.expire_all()
    await db.execute(update(Device).where(Device.serial == SERIAL)
                     .values(station_type="timeclock", station_key_hash="ab" * 32))
    await db.commit()
    assert _code(await _enroll_challenge(client, hdrs)) == "not_personal_device"   # enroll still off
    assert _code(await _enroll(client, hdrs, nonce=nonce)) == "not_personal_device"
    card = await _challenge(client)
    assert card.status_code == 200
    r = await _sign_in(client, key_id, card.json()["challenge"], _sign(key, card.json()["challenge"]))
    assert r.status_code == 200

async def test_a_timeclock_station_still_needs_the_assignment(client, db, seeded_user, attest):
    # station_type timeclock + key, personal_person_id cleared -> /challenge 404 no_biometric
```

In `test_biometric_admin_api.py`, extend `test_device_detail_says_whether_it_is_a_shared_station` (keep its `shared_station` assertion as is) with `assert body["fingerprint_station"] is (station == "timeclock")`.

- [ ] **Step 2: Run them and see them fail**

Run: `cd api && SS_TEST_DB=serversherpa_test_station .venv/bin/pytest tests/test_kiosk_biometric_api.py tests/test_biometric_admin_api.py -q`
Expected: the two new tests and the extended detail test FAIL (404 `no_biometric`, missing key `fingerprint_station`).

- [ ] **Step 3: Implement**

Add the two functions to `biometric.py`. In `kiosk_biometric.py`, `/challenge` and `/sign-in` test `biometric.refuses_sign_in(device)` where they test `_shared_station(device)` today; enroll keeps `_shared_station`. Update both docstrings (challenge: "or is a shared station other than a Time Clock station"). Add `"fingerprint_station": biometric.timeclock_station(d)` to the detail dict and `fingerprint_station: bool = False` to the detail schema with a one-line comment. Update the two lines of the biometric spec.

- [ ] **Step 4: Run the biometric, push and device tests**

Run: `cd api && SS_TEST_DB=serversherpa_test_station .venv/bin/pytest tests/test_kiosk_biometric_api.py tests/test_biometric_admin_api.py tests/test_kiosk_push_registration.py tests/test_notification_push_decide.py -q`
Expected: all pass; `test_personal_put_refuses_shared_stations` and the push station tests unchanged.

- [ ] **Step 5: Commit**

```bash
git add api/src/serversherpa/services/biometric.py api/src/serversherpa/api/routes/kiosk_biometric.py api/src/serversherpa/api/routes/devices.py api/src/serversherpa/api/schemas.py api/tests/test_kiosk_biometric_api.py api/tests/test_biometric_admin_api.py docs/superpowers/specs/2026-10-23-kiosk-biometric-sign-in-design.md
git commit -m "feat(api): a Time Clock station signs its assigned person in by fingerprint"
```

---

### Task 2: App — the fingerprint card and sign-in on a Time Clock station; the key is never dropped there

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/auth/BiometricSignIn.kt` (`cardOrNull` ~238, `signInLocked` ~279, `sharedStation` ~348, `signInFailure` ~380)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/auth/BiometricSignInTest.kt`, `.../ui/screens/login/BiometricLoginTest.kt` (one rename)

**Interfaces:**
- Consumes: Task 1's server behavior (the tests use the fake API, so no runtime dependency).
- Produces: `BiometricSignIn.card()` returns a card and `signIn()` signs in on a Time Clock station; no public signature changes.

- [ ] **Step 1: Write the failing tests**

Replace `timeClockAndStationDevicesNeverOfferOrShowTheCard` with:

- `stationsNeverOfferOrEnroll`: for `KioskSetupSelection(stationType = "timeclock")`, `"label"` and a bare station key (`r.stationKey = true`, no setup): `offerEnroll()` is false and `enroll(ok)` is `EnrollOutcome.Unsupported`; `"bioEnrollChallenge"` never called.
- `aTimeClockStationShowsTheCardAndSignsIn`: enrolled, signed out, setup timeclock and `r.stationKey = true`; `card()` is not null; `signIn(ok)` is `BiometricOutcome.SignedIn`.
- `otherStationsAndABareKeyShowNoCard`: label, rfid, dock setups and a bare key: `card()` null, `signIn(ok)` is `NotAllowed(BIOMETRIC_REMOVED_MESSAGE, REMOVED)`, `"bioChallenge"` never called, key and `prefs.biometric` kept.
- `aTimeClockStationKeepsItsKeyWhateverTheServerSays`: timeclock setup; `bioChallengeResult` throws `no_biometric` → `card()` null, key kept; `bioSignIn` throws `not_personal_device` and then `no_biometric` → each `NotAllowed(BIOMETRIC_REMOVED_MESSAGE, REMOVED)`, `r.keys.hasKey` true and `prefs.biometric.first()` not null.
- `aRegularKioskStillDropsAKeyTheServerNoLongerHas`: no setup; `no_biometric` on the card → key and enrollment gone (today's behavior, pinned).

Keep `anUnreadableStationLookupShowsNoCardAndKeepsTheKey` as is.

In `BiometricLoginTest`, rename `noCardForMoveLockedOrTimeClockStation` to `noCardOnALabelStation` and set `stationType = "label"` (same assertions), so the suite stays green; Task 3 adds the Time Clock page test.

- [ ] **Step 2: Run them and see them fail**

Run: `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.data.auth.BiometricSignInTest'`
Expected: the Time Clock tests FAIL (no card, key dropped).

- [ ] **Step 3: Implement**

- `private suspend fun signInBlocked(): Boolean?` — false on a Time Clock station (`stationType == TIMECLOCK_STATION`, station key not consulted); true for any other station type or a station key with no type; false on a plain kiosk; null when prefs or the secure store throw. `cardOrNull` and `signInLocked` use it where they use `sharedStation()` today.
- `private suspend fun keepsKeyOnRefusal(): Boolean` — true on a Time Clock station, and true when it can't be read (keeping a key is the safe side). `cardOrNull`'s `no_biometric` branch and `signInFailure`'s `no_biometric`/`not_personal_device` branch skip `dropLocal()` when it is true; the outcome is unchanged (`NotAllowed(BIOMETRIC_REMOVED_MESSAGE, REMOVED)`). `signInFailure` becomes `suspend` if it isn't.
- `sharedStation()` stays as is for `decideOffer` and `enrollLocked`; its KDoc says it gates enroll only.
- `Probe.GONE` and the `key_id` mismatch still drop the key everywhere.

- [ ] **Step 4: Run the class and the login tests**

Run: `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.data.auth.*' --tests 'com.serversherpa.kiosk.ui.screens.login.*'`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/auth/BiometricSignIn.kt Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/auth/BiometricSignInTest.kt Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/login/BiometricLoginTest.kt
git commit -m "feat(android): fingerprint sign-in on a Time Clock station keeps its key"
```

---

### Task 3: App — the station sign-in page: auto prompt, and the 60 s return pauses only for a matched fingerprint

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/StationIdleReturn.kt`
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/login/LoginViewModel.kt` (`LoginUi`, `signInWithBiometric` ~205-230)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/login/LoginScreen.kt:97`
- Modify: the spec's Testing line "the 60 s return waits while the prompt is open" → "the 60 s return keeps running while the prompt is open and waits while a matched fingerprint is checked" (it contradicts §1 and My calls)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/login/BiometricLoginTest.kt`, `.../ui/guards/GuardsTest.kt`

**Interfaces:**
- Consumes: Task 2 (a Time Clock station's card loads).
- Produces: `StationIdleReturn(nav, restartKey: Any? = null, paused: Boolean = false, content)`; `LoginUi.bioChecking: Boolean` (true from the moment the prompt returns a signature until that sign-in's outcome is handled, whatever it is).

- [ ] **Step 1: Write the failing tests**

In `BiometricLoginTest`:
- `aTimeClockStationShowsTheCardAndPromptsByItself`: enrolled phone, setup timeclock with a station key; show Login; "Sign in as Tina T" shows; `prompter.calls == 1` with no tap; the fake signs in; the nav lands on `Routes.HOME` and auth is `Authed`.
- `theReturnWaitsWhileAMatchedFingerprintIsChecked`: station; prompter returns a signature at once; the fake API's `bioSignIn` waits on a `CompletableDeferred`; `compose.mainClock.advanceTimeBy(TIMECLOCK_RETURN_MS + 5_000)` → still on Login; complete the deferred → signed in.
- `anUnansweredPromptReturnsToWelcomeAndClosesThePrompt`: station; prompter suspends until canceled and records the cancel; advance `TIMECLOCK_RETURN_MS + 1_000` → route is `Routes.HOME`, the prompter saw the cancel.

In `GuardsTest`: `stationIdleReturnHoldsWhilePausedAndRestartsAfter` (paused for 2 minutes → no navigation; unpaused → navigates `TIMECLOCK_RETURN_MS` later, not sooner).

- [ ] **Step 2: Run them and see them fail**

Run: `./gradlew :app:testPlayDebugUnitTest --tests '*BiometricLoginTest' --tests '*GuardsTest'`
Expected: FAIL (no `paused` parameter; return fires during the server check).

- [ ] **Step 3: Implement**

- `StationIdleReturn`: `LaunchedEffect(active, paused, touched, restartKey) { if (active && !paused) { delay(TIMECLOCK_RETURN_MS); nav.navigate(Routes.HOME) { popUpTo(0) } } }`; update its KDoc.
- `LoginViewModel.signInWithBiometric`: wrap the prompter so a non-null signature sets `bioChecking = true`; every outcome branch sets it back to false (with `bioBusy`).
- `LoginScreen`: `StationIdleReturn(nav, restartKey = …, paused = ui.bioChecking)`.
- If the prompt is not canceled when Login leaves (the test shows it), make leaving cancel it; `BiometricPrompting.kt:123` already cancels on coroutine cancellation, so check which scope `signInWithBiometric` runs in.

- [ ] **Step 4: Run the login and guard tests**

Run: `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.ui.screens.login.*' --tests '*GuardsTest' --tests '*StationModeTest'`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/StationIdleReturn.kt Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/login/ Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/ docs/superpowers/specs/2026-12-06-android-station-escape-design.md
git commit -m "feat(android): fingerprint prompt at a Time Clock station's sign-in; the return waits for a matched print"
```

---

### Task 4: App — the full Home on a Time Clock station, three scan tiles grayed with their line

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/core/features/Features.kt:48-66`
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/home/HomeScreen.kt:42-46, 76, 90-101`
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/SetupGate.kt`
- Modify: `docs/superpowers/specs/2026-10-20-kiosk-timeclock-station-design.md:249-255` (the station's Home after sign-in now follows the 2026-12-06 spec) and `docs/superpowers/specs/2026-10-22-kiosk-rolodex-design.md:26` (station Homes include the Rolodex for admins)
- Test: `.../core/features/FeaturesTest.kt`, `.../ui/StationModeTest.kt`, `.../ui/screens/home/HomeScreenTest.kt`, `.../ui/guards/GuardsTest.kt`

**Interfaces:**
- Produces: `const val STATION_SCAN_LINE = "This phone is a Time Clock station. Set it up as a regular kiosk to scan."`; `fun stationBlocks(feature: KioskFeature, stationType: String?): Boolean` (Time Clock station and `SCAN`, `ENROLL` or `LABELS`); `featureAvailable(feature, setupState, devMode = false, stationType: String? = null)`; `homeFeatures(stationType, isAdmin)` as below.

- [ ] **Step 1: Write the failing tests**

`FeaturesTest` (replace `lookupIsNotOnATimeClockStation`, `aTimeClockStationHomeHasFourTiles`, `aTimeClockStationHomeNeverHasTheRolodex`, `timeclock_station_home_unchanged`):

```kotlin
@Test fun aTimeClockStationHomeIsTheTimeClockThenTheRegularList() {
    assertEquals(
        listOf(TIMECLOCK_STATION, SETUP, SCAN, ENROLL, CONTAINERS, TRUCKS, LOOKUP, LABELS, TROUBLESHOOTING, SETTINGS),
        homeFeatures("timeclock").map { it.id })
}
@Test fun anAdminAtATimeClockStationGetsTheRolodexAndNotificationsBeforeTroubleshooting() {
    assertEquals(
        listOf(TIMECLOCK_STATION, SETUP, SCAN, ENROLL, CONTAINERS, TRUCKS, LOOKUP, LABELS, ROLODEX, NOTIFICATIONS, TROUBLESHOOTING, SETTINGS),
        homeFeatures("timeclock", isAdmin = true).map { it.id })
}
@Test fun aTimeClockStationBlocksOnlyScanningEnrollAndLabels()   // stationBlocks true for exactly those three; false on a regular kiosk
@Test fun blockedTilesStayBlockedWithSetupComplete()              // featureAvailable(SCAN, COMPLETE, stationType = "timeclock") false; LOOKUP true
@Test fun developerModeOpensEverythingEvenAtAStation()            // devMode = true -> SCAN available (dev mode keeps its "all features" meaning)
```

`StationModeTest.stationHomeShowsFourTiles` → `stationHomeShowsTheFullList`: signed in at a station with setup COMPLETE: `tile-TIMECLOCK_STATION` first, `tile-TIMECLOCK` absent, `tile-SCAN`/`tile-ENROLL`/`tile-LABELS` not enabled and each shows `STATION_SCAN_LINE`, `tile-LOOKUP` enabled, `tile-ROLODEX` present for an admin. Fix the other `StationModeTest` and `HomeScreenTest` assertions that pinned the four-tile Home.

`GuardsTest`: `aStationBouncesScanningEnrollAndLabelsHome` (navigate to `Routes.SCAN`, `Routes.ENROLL`, `Routes.LABELS_PRINT` at a COMPLETE station → back on `Routes.HOME`); `aStationOpensAssetLookup`.

- [ ] **Step 2: Run them and see them fail**

Run: `./gradlew :app:testPlayDebugUnitTest --tests '*FeaturesTest' --tests '*StationModeTest' --tests '*HomeScreenTest' --tests '*GuardsTest'`
Expected: FAIL.

- [ ] **Step 3: Implement**

- `homeFeatures`: `"timeclock"` → `listOf(TIMECLOCK_STATION_FEATURE) + regular(isAdmin).filter { it.id != FeatureId.TIMECLOCK }`, where `regular` is today's non-station branch. Rewrite its KDoc (Jimmy chose this list on 2026-12-06).
- `featureAvailable(...)` = `devMode || (!stationBlocks(feature, stationType) && (feature.alwaysAvailable || setupState.isComplete))`.
- `HomeScreen`: pass `stationType` to `featureAvailable`; the locked line is `STATION_SCAN_LINE` when `stationBlocks(f, stationType)`, else today's lines. Update the file KDoc.
- `SetupGate`: read the station type from `prefs.setupSelection` (wait until read, as it waits for the state today) and pass it to `featureAvailable`; the bounce is today's.

- [ ] **Step 4: Run the Android suite**

Run: `./gradlew :app:testPlayDebugUnitTest`
Expected: PASS (known full-suite-only Robolectric flakes: rerun the failing class alone and report both runs).

- [ ] **Step 5: Commit**

```bash
git add Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/core/features/Features.kt Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/home/HomeScreen.kt Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/SetupGate.kt Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ docs/superpowers/specs/2026-10-20-kiosk-timeclock-station-design.md docs/superpowers/specs/2026-10-22-kiosk-rolodex-design.md
git commit -m "feat(android): a Time Clock station's Home is the full list, scan tiles grayed with a line"
```

---

### Task 5: App — a signed-in Time Clock station returns to Welcome after 5 quiet minutes

**Files:**
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/StationSignedInReturn.kt`
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/KioskApp.kt:62-118` (root `Box`, beside `SledEffects`)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/AppContainer.kt:497-505`
- Modify: `docs/superpowers/specs/2026-10-20-kiosk-timeclock-station-design.md:558-562` (the signed-in return)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/guards/StationSignedInReturnTest.kt`

**Interfaces:**
- Consumes: `container.scanBus.events`, `container.rfid.bursts`, `container.auth.state`, `container.prefs.setupSelection`, KioskApp's `lastTouch`.
- Produces: `const val STATION_SIGNED_IN_RETURN_MS = 300_000L`; `@Composable fun StationSignedInReturn(nav: NavHostController, lastTouch: Long)` (amended 2026-12-07, R13: `lastKey` became the container's `lastInput`); `suspend fun AppContainer.returnStationToTimeclock()`.

Activity that restarts the count: a finger down in the app's window (the existing `lastTouch`), a `ScanBus` event (sled and camera), an RFID burst, and a hardware key event (HID scanners type as a keyboard: count it with `onPreviewKeyEvent` on KioskApp's root `Box`, returning false). Touches inside a pop-up window (pickers, confirmations, camera sheets) are not seen, the same as the display's idle timer; pop-ups are short, and the ledger records this as a ruling. Amended 2026-12-07 (R13): a root `onPreviewKeyEvent` sees a key only while something has focus, so `MainActivity.dispatchKeyEvent` notes every key down on the container (`noteKey` → `lastInput`) and still returns `super.dispatchKeyEvent(event)`; typing on the system keyboard sends no key at all, so the shared text fields call `LocalStationActivity` on each change, which KioskApp provides at the root (`noteTyping` → `lastInput`; StationIdleReturn's pages pass it on).

- [ ] **Step 1: Write the failing tests**

`StationSignedInReturnTest` (Robolectric compose, fake container as in `StationModeTest`, `compose.mainClock`):
- `fiveQuietMinutesSignOutAndShowWelcome`: signed in at a station on Home; advance `STATION_SIGNED_IN_RETURN_MS` → auth `Anon`, route `Routes.HOME`, Welcome shown.
- `aTouchRestartsTheCount`: touch at 4 minutes; at 5 minutes still signed in; signed out 5 minutes after the touch.
- `aScanRestartsTheCount`: `container.scanBus.publish(...)` at 4 minutes; same expectations.
- `aHardwareKeyWithNothingFocusedRestartsTheCount`: a key at 4 minutes, noted through `noteKey` as `MainActivity.dispatchKeyEvent` notes it, with nothing focused; same expectations (amended 2026-12-07, R13).
- `itReturnsFromAnyScreen`: on `Routes.ROLODEX` and on `Routes.settings("this-kiosk")` → after 5 minutes, signed out on `Routes.HOME`.
- `aMissingKeyIsFetchedFirst` / `aKeyThatCantBeHadStillSignsOut`: no station credentials; issuing succeeds → key stored, then signed out; issuing throws → signed out anyway.
- `theReturnFinishesSigningOut`: after the return, the refresh cookie and the Rolodex cache are cleared.
- `aRegularKioskNeverReturns` and `aSignedOutStationIsLeftToTheOneMinuteReturn`: nothing happens after 10 minutes.
- The screen off counts (amended 2026-12-07): screen-on time moves both `ShadowSystemClock` and `compose.mainClock`; the phone asleep stops the activity (`activityRule.scenario.moveToState(CREATED)`), moves only `ShadowSystemClock`, and resumes it. `aStationThatSleptThroughTheFiveMinutesSignsOutAsItWakes`: 1 minute on, 20 asleep → Welcome on waking, with the mainClock barely moved, and one return only. `itSignsOutAsItWakesBeforeAnyFrame`: the same with `mainClock.autoAdvance = false` → signed out with no frame run, so a touch can't beat it. `aStationWokenInTimeCountsTheTimeAsleep`: 1 minute on, 2 asleep → still signed in; signed out 5 minutes after signing in, not a second before.

- [ ] **Step 2: Run them and see them fail**

Run: `./gradlew :app:testPlayDebugUnitTest --tests '*StationSignedInReturnTest'`
Expected: FAIL (no such composable).

- [ ] **Step 3: Implement**

- `AppContainer.returnStationToTimeclock()`: if `station.credentials() == null`, try `issueStationKey()` and ignore any failure except cancellation; then `logout()`. KDoc: the Time Clock tile's work, except that a key that can't be had never keeps anyone signed in (Welcome shows its missing-key state). `startTimeclock()` is unchanged. Amended 2026-12-07 (R13): the two run one at a time through one container `Mutex` (the second finds nobody signed in and does nothing more); touches are held while an attempt runs (`stationReturnsUnderWay`: an empty layer over KioskApp, nothing shown, let go in a `finally`); a failed attempt is logged and tried again every 30 s while someone is still signed in at a Time Clock station.
- `StationSignedInReturn`: active when the saved station type is `TIMECLOCK_STATION` and auth is `Authed`. The 5 minutes are real time, the screen off included (amended 2026-12-07): a station's screen goes off at the system timeout and the phone sleeps, and a plain `delay` stands still while it does. So the last activity is stamped on `SystemClock.elapsedRealtime` (sleep included): signing in, a new `lastTouch`, and each scan or RFID burst as it arrives; keys and typed text are the container's `lastInput` (amended 2026-12-07, R13). The effect waits only what's left (`STATION_SIGNED_IN_RETURN_MS` minus the time since the last activity) and checks again after each wait. On the activity's `ON_START`/`ON_RESUME` the count is checked at once: past due, the return runs then, before a waking touch could restart it; not yet, the wait is worked out again. One return per stretch of quiet. The return does `nav.navigate(Routes.HOME) { popUpTo(0) }` and starts `returnStationToTimeclock()` on the container's application scope (not the effect's), so signing out runs to the end after the effect is gone. Amended 2026-12-07 (final review): the count lives in the container (`StationSignedInCount`: the session counted, by identity, its stamp and the last return), not the composition, so an activity that finishes while someone is signed in and opens again counts on from the last activity, and signs out in its first frame when the 5 minutes are past; and `AppContainer.start` never adopts a restored session at a Time Clock station (signed out while auth is still Loading, dropped on the phone if that fails), since the count ends with the process.
- `KioskApp`: `StationSignedInReturn(nav, lastTouch.longValue)` beside `SledEffects`, `LocalStationActivity` provided at the root, and the hold layer last in the root `Box` (amended 2026-12-07, R13: the `lastKey` state and its `onPreviewKeyEvent` are gone).

- [ ] **Step 4: Run the Android suite**

Run: `./gradlew :app:testPlayDebugUnitTest`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/StationSignedInReturn.kt Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/KioskApp.kt Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/AppContainer.kt Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/guards/StationSignedInReturnTest.kt docs/superpowers/specs/2026-10-20-kiosk-timeclock-station-design.md
git commit -m "feat(android): a signed-in Time Clock station returns to Welcome after 5 quiet minutes"
```

---

### Task 6: Portal — the device page shows and forgets a Time Clock station's fingerprint

**Files:**
- Modify: `portal/src/lib/api.ts:5602` (`DeviceDetail`), `portal/src/lib/biometric.ts`
- Modify: `portal/src/components/hardware/kiosk/KioskOverviewTab.tsx:37-117` (`PersonalDevice`)
- Test: `portal/src/lib/biometric.test.ts`, `portal/src/pages/hardware/KioskDetail.test.tsx`

**Interfaces:**
- Consumes: Task 1's `fingerprint_station: bool` on GET `/devices/{id}`.
- Produces: `DeviceDetail.fingerprint_station?: boolean`; `export function fingerprintAtStation(d: Pick<DeviceDetail, 'fingerprint_station'>): boolean`.

On a Time Clock station with an assigned person, the Personal device row shows the person, the fingerprint status chip and (for `canEdit` with a live or expired key) "Forget fingerprint", plus Clear. It shows no "Change…" and no Push line, and no "Shared station" line. With no person it reads as today ("Shared station — can't be a personal device", no buttons). Other stations are unchanged.

- [ ] **Step 1: Write the failing tests**

`biometric.test.ts`: `fingerprintAtStation` is true only for `fingerprint_station: true` (false for false/undefined).

`KioskDetail.test.tsx`:
- `a Time Clock station with its person shows the fingerprint status and Forget fingerprint, but no Change…`: `station_type: 'timeclock'`, `shared_station: true`, `fingerprint_station: true`, a person, a live key → the row has the person, `Fingerprint on · renews by …`, buttons exactly `['Clear', 'Forget fingerprint']`, no "Shared station" text, no "Push:" text. Clicking Forget fingerprint calls `forgetDeviceBiometric('k1')`.
- `a Time Clock station with no person still says it cannot be a personal device`.
- The existing RFID and station-key tests stay as they are.

- [ ] **Step 2: Run them and see them fail**

Run: `cd portal && npx vitest run src/lib/biometric.test.ts src/pages/hardware/KioskDetail.test.tsx`
Expected: FAIL.

- [ ] **Step 3: Implement**

Add the field and the function. In `PersonalDevice`, `const stationPrint = shared && person != null && fingerprintAtStation(d)`; the chip and Forget fingerprint show when `person && (!shared || stationPrint)`; the shared line shows when `shared && !stationPrint`; Change…, Clear and the Push line keep their conditions. Update the component's KDoc and the `SHARED_STATION_LINE` comment.

- [ ] **Step 4: Run the portal tests and the build**

Run: `cd portal && npx vitest run src/lib src/pages/hardware src/components/hardware && npx tsc -b --noEmit`
Expected: PASS, no type errors.

- [ ] **Step 5: Commit**

```bash
git add portal/src/lib/api.ts portal/src/lib/biometric.ts portal/src/lib/biometric.test.ts portal/src/components/hardware/kiosk/KioskOverviewTab.tsx portal/src/pages/hardware/KioskDetail.test.tsx
git commit -m "feat(portal): a Time Clock station's device page shows and forgets its fingerprint"
```

---

## After the tasks

- Hardware check on the Pixel (Jimmy's, assigned to him in the portal): Task 1 is live on the dev API since this round merged into main; Turn on at the station needs the 2026-12-07 revision's server change (`2026-12-07-android-station-enroll.md`) live on the dev API, after Jimmy OKs its merge into main. Update 2026-12-07: enroll is no longer off at a Time Clock station, so a key that's missing or was dropped (a password change or reset, a fingerprint added in Android, or the portal's Forget fingerprint) is turned on again at the station itself. Start with no live key: if Settings › This Kiosk shows fingerprint sign-in On, use Forget this device there, or Forget fingerprint on the portal's device page (a live key is renewed by the password sign-in, so no offer shows). Steps: set up as a Time Clock station; tap the gear → sign in by password → the offer → Turn on → the Time Clock tile; tap the gear → the card's prompt opens by itself and signs him in; Home shows the full list with the three grayed tiles and the line; leave it 5 minutes → Welcome.
- iOS follows in its own round (spec "Not in this").
