# Station and NFC seams Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Close the two gaps that appear only with both the station-escape and the NFC Time Clock branches on main: NFC card taps in the Write NFC card dialog count as activity for a signed-in Time Clock station's 5-minute return, and the NFC hardware script says what the merged app does.

**Architecture:** The Write NFC card dialog (NFC branch) calls the station's activity hook (`LocalStationActivity`, station branch) on each card the reader hands in and on each of its buttons, exactly as the app's shared text fields do. Docs list NFC taps beside scans.

**Tech Stack:** Kotlin, Jetpack Compose, Robolectric.

**Spec:** `docs/superpowers/specs/2026-12-06-android-station-escape-design.md` (§3 and its "Scans count as activity" call) and `docs/superpowers/specs/2026-12-06-android-nfc-timeclock-design.md`. Jimmy approved fixing both gaps on main (2026-12-07).

## Global Constraints

- No new user-facing copy. Never edit or reflow a line ending in `// INTERNET-TEST`.
- Cards come on the NFC thread; `LocalStationActivity`'s callers may write Compose snapshot state, so a card's activity call is posted to the main thread.
- American English. Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never commit `.env`, `.venv`, `.superpowers`, `.kotlin`, `local.properties`, `node_modules` or build outputs.

## Review Focus

- A card held on the phone through a long Write NFC card session (locked card, wrong type, Overwrite, hold again) at a signed-in Time Clock station: the person is not signed out while cards keep coming.
- The dialog's buttons (Cancel, Open NFC settings, Overwrite, Done) are in their own window: each press counts.
- A regular kiosk and a signed-out station are unchanged (the hook is a no-op where nothing provides it).

---

### Task 1: NFC card taps count as station activity; the NFC script matches the merged app

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/NfcWriteDialog.kt`
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/guards/StationSignedInReturn.kt` (KDoc activity list), `.../ui/guards/StationIdleReturn.kt` (the `LocalStationActivity` KDoc, if it lists callers)
- Modify: `Android_Kiosk_App/README.md` (Time Clock station: "5 minutes with no touch, key or scan"), `docs/superpowers/specs/2026-12-06-android-station-escape-design.md` (§3: NFC card taps in the Write NFC card dialog count, dated 2026-12-07)
- Modify: `docs/android-nfc-hardware-script.md` (header line 3; the paragraph after step 18)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/guards/StationSignedInReturnTest.kt`

**Interfaces:**
- Consumes: `LocalStationActivity: ProvidableCompositionLocal<() -> Unit>` (StationIdleReturn.kt; provided at the root by KioskApp while signed in, bumping the container's `lastInput`); `NfcReaderEffect(nfc) { card -> }` (cards on the NFC thread); the test container's `FakeNfcCards`.
- Produces: nothing new.

- [ ] **Step 1: Write the failing tests** in `StationSignedInReturnTest`:
  - `aCardInTheWriteNfcCardDialogRestartsTheCount`: signed in at a Time Clock station, open a worker's Rolodex page and its Write NFC card dialog; at 4 minutes the fake NFC reader hands in a card; at 5 minutes still signed in; 5 minutes after the card, signed out on Welcome.
  - `aButtonInTheWriteNfcCardDialogRestartsTheCount`: same, with a dialog button pressed at 4 minutes (Cancel is enough) instead of a card.
- [ ] **Step 2: Run them and see them fail** (`--tests 'com.serversherpa.kiosk.ui.guards.StationSignedInReturnTest'`).
- [ ] **Step 3: Implement** in `NfcWriteDialog`: read `LocalStationActivity.current` once; in the reader callback, after `writer.onCard(it)`, post the activity call to the main thread; wrap each button's `onClick` so it calls the activity first. Update the KDocs, README line and spec §3 to list NFC card taps (and the Write NFC card dialog's buttons) as activity.
- [ ] **Step 4: Fix the script.** Line 3: the script runs on `main` (both branches are merged). The paragraph after step 18: a station's Home has no Timeclock tile and its Scanning is grayed, which blocks 4 to 7 need (the Rolodex is there for admins). Change nothing else.
- [ ] **Step 5: Run** `StationSignedInReturnTest`, `NfcWriteDialogTest`, `GuardsTest`, then the full suite `./gradlew :app:testPlayDebugUnitTest` (known full-suite-only Robolectric flakes: rerun a failing class alone and report both runs).
- [ ] **Step 6: Commit** `fix(android): NFC card taps in Write NFC card count as activity at a signed-in Time Clock station`.
