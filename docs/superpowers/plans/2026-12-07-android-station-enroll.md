# Turn on at a Time Clock station Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Time Clock station offers "Turn on" (fingerprint enroll) to its assigned person after a password sign-in, as a regular phone does; other station types and a bare station key stay refused.

**Architecture:** Enroll moves from the shared-station rule to the rule the card and the sign-in already use: on the server, `_enrollable_device` refuses by `biometric.refuses_sign_in` instead of `shared_station`; in the app, `BiometricSignIn`'s offer and enroll ask `signInBlocked()` instead of `sharedStation()`. Push and the portal's assignment keep `shared_station()`.

**Tech Stack:** FastAPI + SQLAlchemy (pytest), Kotlin + Compose (Robolectric).

**Spec:** `docs/superpowers/specs/2026-12-06-android-station-escape-design.md`, section "Revision: Turn on at a Time Clock station (2026-12-07)" (Jimmy's choice, 2026-12-07), with the rest of that spec for context.

## Global Constraints

- Enroll is allowed on a Time Clock station only (`station_type == "timeclock"`, which always holds a station key). Label, RFID and Dock stations and a station key with no type answer `not_personal_device`, as today.
- Every other enroll requirement is unchanged: kiosk password session inside `biometric.ENROLL_WINDOW` on this serial, not move-locked, the phone assigned to this person, not a move identity, the platform family.
- `biometric.shared_station()` and its callers for push and the portal's assignment are unchanged.
- No new user-facing copy: the offer sheet, its messages and outcomes are the existing ones.
- American English. Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.env`, `.venv`, `.superpowers`, `.kotlin`, `local.properties`, `node_modules`, build outputs or `api/src/serversherpa/_dev_reload.py`. Never edit or reflow a line ending in `// INTERNET-TEST`.

## Review Focus

- A Time Clock station assigned to someone else, or to nobody: enroll still refused (the assignment check, not the station rule, carries it).
- A station whose type changes between enroll-challenge and enroll (a Kiosk Setup in between): the enroll call re-checks the device under its row lock.
- An enroll offer open when the 5-minute return or the Time Clock tile signs the person out: it closes, and no key is left half-made on the server.
- A setup that can't be read on the phone: no offer, Turn on fails as today ("not now").
- An older server (one that still refuses enroll at stations): the offer simply doesn't show (enroll-challenge answers `not_personal_device`), and nothing is deleted.

---

### Task 1: API — enroll at a Time Clock station

**Files:**
- Modify: `api/src/serversherpa/api/routes/kiosk_biometric.py` (`_enrollable_device`; drop `_shared_station` if nothing else uses it)
- Modify: `api/src/serversherpa/services/biometric.py` (docstrings of `shared_station`, `timeclock_station`, `refuses_sign_in`: enroll now follows `refuses_sign_in`)
- Test: `api/tests/test_kiosk_biometric_api.py`

**Interfaces:**
- Consumes: `biometric.refuses_sign_in(device) -> bool` (true for a shared station other than a Time Clock one).
- Produces: `/kiosk/biometric/enroll-challenge` and `/enroll` succeed on a Time Clock station for its assigned person.

- [ ] **Step 1: Write the failing tests**
  - Change `test_a_timeclock_station_signs_its_person_in_by_fingerprint`: enroll-challenge on the Time Clock station now answers 200 (drop the two "enroll still off" asserts; keep the card and sign-in asserts).
  - `test_a_timeclock_station_enrolls_its_person`: a phone set up as a Time Clock station through `POST /kiosk/setup` and `POST /kiosk/station-key` (as `test_a_phone_set_up_as_a_timeclock_station_keeps_its_fingerprint` does), with a fresh password session: enroll-challenge 200, enroll 200 with a new key id; the new key's card challenge and sign-in then work (200).
  - `test_a_timeclock_station_refuses_enroll_for_anyone_else`: the Time Clock station assigned to another person, then to nobody → enroll-challenge 403 `not_personal_device` both times.
  - `test_shared_stations_are_never_personal` stays as it is (label, rfid, dock, bare key refuse enroll, card and sign-in).
- [ ] **Step 2: Run them and see them fail:** `cd api && PYTHONPATH=$PWD/src SS_TEST_DB=serversherpa_test_enroll .venv/bin/pytest tests/test_kiosk_biometric_api.py -q`
- [ ] **Step 3: Implement:** in `_enrollable_device`, replace `_shared_station(device)` with `biometric.refuses_sign_in(device)`; update the three docstrings.
- [ ] **Step 4: Run** `tests/test_kiosk_biometric_api.py tests/test_kiosk_biometric_ios_api.py tests/test_biometric_admin_api.py tests/test_biometric_revocation.py tests/test_kiosk_push_registration.py tests/test_notification_push_decide.py tests/test_devices_api.py tests/test_kiosk_station_timeclock.py tests/test_station_key_eligibility.py` (same command). Expected: all pass.
- [ ] **Step 5: Commit** `feat(api): a Time Clock station enrolls its assigned person's fingerprint`.

### Task 2: App — the offer and Turn on at a Time Clock station; docs

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/auth/BiometricSignIn.kt` (`decideOffer`, `enrollLocked`, the class and `offerEnroll` KDocs; drop `sharedStation()` once unused)
- Modify: `Android_Kiosk_App/README.md` (Sign-in: Who it's for, Turning it on, and the dropped-key line written in the final review)
- Modify: `docs/superpowers/plans/2026-12-06-android-station-escape.md` ("After the tasks" hardware check: add the Turn on steps)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/auth/BiometricSignInTest.kt`, `.../ui/screens/login/EnrollOfferSheetTest.kt`

**Interfaces:**
- Consumes: `signInBlocked(): Boolean?` (false on a Time Clock station, true on another station type or a bare key, null when it can't be told); Task 1's server behavior (the test fakes answer enroll-challenge).
- Produces: nothing new.

- [ ] **Step 1: Write the failing tests**
  - `BiometricSignInTest.stationsNeverOfferOrEnroll` becomes `onlyATimeClockStationOffersAndEnrolls`: on `stationType = "timeclock"` (with a station key) `offerEnroll()` is true and `enroll(ok)` is `EnrollOutcome.Enrolled`; on `"label"` and on a bare station key with no setup, `offerEnroll()` is false and `enroll(ok)` is `Unsupported`, with no `bioEnrollChallenge` call for those two.
  - `BiometricSignInTest.anUnreadableSetupNeverOffers`: with the rig's `setupUnreadable`, `offerEnroll()` is false and `enroll(ok)` is `Failed(BIOMETRIC_ENROLL_FAILED_MESSAGE)`.
  - `EnrollOfferSheetTest.noOfferAfterAMovePasswordOrOnATimeClockStation` becomes `noOfferAfterAMovePassword` (its move-password half unchanged), and a new `aTimeClockStationOffersTurnOnAfterAPasswordSignIn`: Time Clock setup, password sign-in → the offer text shows and Turn on enrolls; and `aLabelStationNeverOffers` (label setup → no offer, no `bioEnrollChallenge`).
- [ ] **Step 2: Run them and see them fail:** `cd Android_Kiosk_App && export JAVA_HOME="$(ls -d /Applications/Android\ Studio*.app/Contents/jbr/Contents/Home | head -1)" && ./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.data.auth.BiometricSignInTest' --tests 'com.serversherpa.kiosk.ui.screens.login.EnrollOfferSheetTest'`
- [ ] **Step 3: Implement:** `decideOffer` returns false when `signInBlocked() != false`; `enrollLocked` maps `signInBlocked()` true → `Unsupported`, null → `Failed(BIOMETRIC_ENROLL_FAILED_MESSAGE)`; remove `sharedStation()`; update the KDocs (the class KDoc's "never enrolls" line, `offerEnroll`'s "never on a shared station"). Update the README's Sign-in bullets and the station plan's hardware check with the spec revision's station steps.
- [ ] **Step 4: Run** the two classes, then `BiometricLoginTest`, `StationModeTest`, `StationSignedInReturnTest`, then the full suite `./gradlew :app:testPlayDebugUnitTest` (known full-suite-only Robolectric flakes: rerun a failing class alone and report both runs).
- [ ] **Step 5: Commit** `feat(android): a Time Clock station offers Turn on to its assigned person`.
