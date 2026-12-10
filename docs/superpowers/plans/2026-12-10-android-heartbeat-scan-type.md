# Android Heartbeat Scan Type Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Android kiosk applies the heartbeat reply's `scan_status` to its saved setup, so a scan type changed in the portal reaches the phone.

**Architecture:** `HeartbeatResult` gains the two optional fields the server already sends. `Heartbeat.beat()` notes the saved selection before sending, and after the reply (under the existing `replies` lock, after the epoch check and the Clear Setup) writes the new type with one `KioskPrefs.updateSetupSelection` edit, only if the saved selection is unchanged since the beat went out.

**Tech Stack:** Kotlin, kotlinx.serialization, kotlinx.coroutines, Jetpack DataStore (Preferences), JUnit 4 + kotlinx-coroutines-test.

**Spec:** `docs/superpowers/specs/2026-12-10-android-heartbeat-scan-type-design.md`

## Global Constraints

- American English in comments, test names and the commit message.
- No server, iOS or web kiosk change. No new copy, notice or widget.
- Queued offline scans are not touched.
- Never edit or reflow a line ending in `// INTERNET-TEST`. Never name the Internet Test (anything containing "nettest") in a test outside `nettest/`.
- Never stage `local.properties`, `.kotlin/` or build outputs. Every commit ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Build and test from `Android_Kiosk_App`:
  - `export JAVA_HOME="$(ls -d /Applications/Android\ Studio*.app/Contents/jbr/Contents/Home | head -1)"`
  - `./gradlew :app:testPlayDebugUnitTest --tests '<class>'`
  - Run Gradle in the FOREGROUND with a long timeout. Never background a Gradle run.

## Review Focus

1. **A beat in flight while the picker saves.** The reply carries the old type and must not overwrite the new one (test `aSelectionChangedWhileABeatIsInFlightIsNotOverwritten`).
2. **A Clear Setup and a scan type in one reply.** The setup stays cleared, and the Clear Setup is still announced (test `aClearSetupAndAScanTypeInOneReplyLeaveTheSetupCleared`).
3. **An environment switch mid-beat.** The old server's scan type is never written (test `aReplyAfterStopAndDropRepliesWritesNoScanType`).
4. **A Time Clock station, or a session the server doesn't sync.** The reply's `scan_status` is null; nothing changes (test `aNullOrBlankScanTypeChangesNothing`).
5. **An older server with no `scan_status` in its reply.** It still decodes (the fields default to null) and nothing changes (same test, null case).

---

### Task 1: Apply the heartbeat's scan type to the saved setup

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/core/model/Kiosk.kt` (`HeartbeatResult`, about line 34)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/heartbeat/Heartbeat.kt` (`beat()` and the class comment)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/heartbeat/HeartbeatTest.kt`

**Interfaces:**
- Consumes: `KioskPrefs.setupSelection: Flow<KioskSetupSelection?>`; `KioskPrefs.updateSetupSelection(transform: (KioskSetupSelection) -> KioskSetupSelection)` (one DataStore edit; writes nothing when no selection is saved); `KioskSetupSelection` is a data class (structural `==`).
- Produces: `HeartbeatResult(..., clear_setup: String? = null, scan_status: String? = null, scan_status_label: String? = null)`. The new fields go last, with defaults, so existing positional and named constructions still compile.

- [ ] **Step 1: Write the failing tests** in `HeartbeatTest`, using the existing `harness(...)`, `settle()` and `FakeKioskApi.heartbeatResult`. A shared fixture, e.g. `KioskSetupSelection("m1", "Move 1", "s1", "Site 1", "source", "staged", "Staged", labelKind = "front")`.
  - `aDifferentScanTypeFromTheServerUpdatesTheSavedSetup`: saved `staged`/`Staged`; reply `scan_status = "loaded"`, `scan_status_label = "Loaded"`; after `hb.now()`, the saved selection equals the fixture with `scanStatus = "loaded"`, `scanLabel = "Loaded"` (every other field, `labelKind` included, kept).
  - `aMissingOrBlankLabelFallsBackToTheKey`: reply `scan_status = "loaded"`, `scan_status_label = null` → saved `scanLabel == "loaded"`; again with label `""` → `"loaded"`.
  - `aNullOrBlankScanTypeChangesNothing`: reply `scan_status = null` → saved selection equals the fixture; again with `""` and `"  "` → unchanged.
  - `theSameScanTypeChangesNothing`: reply `staged`/`Staged` → selection equals the fixture.
  - `noSavedSetupStaysEmpty`: nothing saved; reply `loaded`/`Loaded` → `prefs.setupSelection.first()` is null.
  - `aSelectionChangedWhileABeatIsInFlightIsNotOverwritten`: gate the fake's `heartbeat` on a `CompletableDeferred` (as `aReplyArrivingAfterStopAndDropRepliesWritesNothing` does). Save the fixture (`staged`), launch `hb.now()` in `backgroundScope`, `settle()` (the beat is waiting), then `prefs.updateSetupSelection { it.copy(scanStatus = "loaded", scanLabel = "Loaded") }` (the picker's save), complete the gate with the reply `staged`/`Staged`, `settle()`. Assert the saved selection's `scanStatus == "loaded"` and `scanLabel == "Loaded"`. Then a plain `hb.now()` whose reply is `loaded`/`Loaded` leaves it `loaded` (sanity: the next beat agrees).
  - `aReplyAfterStopAndDropRepliesWritesNoScanType`: gated beat as above with reply `loaded`/`Loaded`; `hb.stopAndDropReplies()` before completing the gate; saved selection still equals the fixture.
  - `aClearSetupAndAScanTypeInOneReplyLeaveTheSetupCleared`: save the fixture and `SetupState.COMPLETE`; reply `clear_setup = "c1"`, `scan_status = "loaded"`; collect `hb.setupCleared` into a list; after `hb.now()`: `prefs.setupSelection.first()` is null, `prefs.setupState.first() == SetupState.INCOMPLETE`, and the events list is `listOf("c1")`.

- [ ] **Step 2: Run them to see them fail**

Run: `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.data.heartbeat.HeartbeatTest'`
Expected: compile failure (`HeartbeatResult` has no `scan_status` parameter).

- [ ] **Step 3: Add the two fields to `HeartbeatResult`** in `Kiosk.kt`, after `clear_setup`, each `String? = null`, with a short doc comment: the server's scan type for this kiosk (null when it has none, or the session doesn't sync), and its label (null for a key missing from the vocabulary).

- [ ] **Step 4: Apply the scan type in `Heartbeat.beat()`**
  - Inside the existing `try`, before `api.heartbeat(...)`: `val sentSelection = prefs.setupSelection.first()`.
  - Inside `replies.withLock { … }`, after `_registration.value = …` (so the epoch check and the Clear Setup run first, and registration is set even if this fails): call a private `suspend fun applyScanType(sentSelection: KioskSetupSelection?, status: String?, rawLabel: String?)`, wrapped so a non-cancellation exception is swallowed (rethrow `CancellationException`). A failure here must never lose `applied`, so the Clear Setup announcement and its re-beat still happen.
  - `applyScanType`: return if `status` is null or blank. `label = rawLabel?.takeIf { it.isNotBlank() } ?: status`. Then `prefs.updateSetupSelection { now -> if (now != sentSelection || (now.scanStatus == status && now.scanLabel == label)) now else now.copy(scanStatus = status, scanLabel = label) }`. Comment the guard in one line: a selection changed since the beat went out was saved server first, so this reply may predate it; the next beat brings the server's value.
  - Add one sentence to the class comment: the reply's scan type is written into the saved setup when it differs, unless the setup changed while the beat was out.

- [ ] **Step 5: Run the class to see it pass**

Run: `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.data.heartbeat.HeartbeatTest'`
Expected: BUILD SUCCESSFUL, every HeartbeatTest test passes (the existing ones included).

- [ ] **Step 6: Commit**

```bash
git add Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/core/model/Kiosk.kt \
  Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/heartbeat/Heartbeat.kt \
  Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/data/heartbeat/HeartbeatTest.kt
git commit -m "feat(android): the heartbeat's scan type updates the saved setup, so a type changed in the portal reaches the phone"
```

### Task 2: Whole-branch verification (the controller, not a subagent)

- [ ] **Step 1: Full suite in the foreground,** `./gradlew :app:testPlayDebugUnitTest`. Expected: BUILD SUCCESSFUL, 0 failures. Rerun any one-off failure on its own class and record it.
- [ ] **Step 2: Build and install.**
  - `./gradlew :app:assemblePlayDebug`
  - `~/Library/Android/sdk/platform-tools/adb -s 57241FDCQ004XG install -r app/build/outputs/apk/play/debug/app-play-debug.apk`
  - Open the app only with `adb shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n com.serversherpa.kiosk/.MainActivity`. Never run `monkey`; never change a device setting.
- [ ] **Step 3: On the Pixel** (dev API), with the app on Scanning:
  1. Note the footer's `SCAN <type> ▾` and the device row's `scan_status`.
  2. Change the scan type on the server as the portal does: `PATCH /devices/{id}/scan-type` with a dev admin login, to another type from the kiosk's options.
  3. Within a minute (or at once after bringing the app to the front, which beats immediately) the footer reads the new type. Screenshot it.
  4. Change it back the same way and see the footer follow.
