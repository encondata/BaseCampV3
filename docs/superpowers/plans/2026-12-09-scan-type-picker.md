# Scan type picker (Android) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the Android Scanning page, tapping the footer's Scan item opens a "Scan type" dialog. It saves the picked scan type to the server through Kiosk Setup's own `POST /kiosk/setup`, then saves it on the phone.

**Architecture:**
- `ScanTypePickerViewModel` loads the scan types (`GET /kiosk/setup-options`) and saves a pick (`POST /kiosk/setup` with the saved move and site). Only after the server answers does it write the phone's setup selection.
- `ScanTypeDialog` draws it.
- `KioskShell` gets a `scanTypePicker` flag, which only the Scanning route sets. It makes the footer's Scan item tappable (` ▾`), hosts the dialog, and tells the page through `LocalScanTypePickerOpen` so the scan box stops pulling focus.

**Tech Stack:** Kotlin, Jetpack Compose (Material 3), DataStore, Robolectric + Compose UI tests, `FakeKioskApi`.

**Spec:** `docs/superpowers/specs/2026-12-09-scan-type-picker-design.md`

## Global Constraints

- Android only. No server, iOS or web-kiosk change.
- Exact copy, nothing more:
  - Dialog title: "Scan type".
  - Button: "Cancel".
  - "Loading scan types…".
  - "Couldn't load the scan types." with a "Retry" button.
  - "Saving…".
  - "Couldn't change the scan type ({code}). Try again."
  - The footer value ends in " ▾".
  - The current type's mark is "✓".
- Every color comes from `LocalKioskColors` / `ChipTone`, so the screen follows light and dark. Modals have rounded corners, as Material's `AlertDialog` gives them. Cancel never scrolls out of view.
- Never edit or reflow a line ending in `// INTERNET-TEST`. Never name the Internet Test (anything containing "nettest") in a test outside `nettest/`.
- Never stage `local.properties`, `.kotlin/` or build outputs. Every commit ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Build and test from `Android_Kiosk_App`:
  - `export JAVA_HOME="$(ls -d /Applications/Android\ Studio*.app/Contents/jbr/Contents/Home | head -1)"`
  - `./gradlew :app:testPlayDebugUnitTest --tests '<class>'`
  - Run everything in the FOREGROUND with a long timeout. Never background a Gradle run.
- Compose tests:
  - Wait for a node with `compose.waitUntil { …fetchSemanticsNodes().isNotEmpty() }` before asserting on it. DataStore values land a frame late.
  - Use `createComposeRule(StandardTestDispatcher())` when a test depends on a flow changed off the main thread. See the "Robolectric flakes" causes in `KioskShellTest` and `StationModeTest`.

## Review Focus

1. **The screen goes mid-save.** A tapped push alert pops the Scanning entry, which clears the ViewModel. The server may already have the new type, so the phone must still save it: the call and the prefs write run under `NonCancellable` (Task 1 test `aPickFinishesOnThePhoneWhenTheScreenGoesMidCall`).
2. **The setup is dropped mid-save** (a portal Clear Setup lands). The answer must not bring the setup back (Task 1 test `aSetupDroppedMidCallIsNotWrittenBack`).
3. **A long list on a small phone:**
   - 12 types at 320 dp: Cancel stays on screen, and the last row can be scrolled to (Task 2 test `cancelStaysVisibleWithTwelveTypesOnA320dpPhone`).
4. **Two quick taps on two rows** make one call (Task 1 test `aSecondPickWhileSavingIsIgnored`).
5. **Reopening the dialog after a failure** starts clean: no old error, the list loaded again (Task 1 test `openStartsCleanAfterAFailure`).

---

### Task 1: ScanTypePickerViewModel

**Files:**
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/scan/ScanTypePickerViewModel.kt`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/scan/ScanTypePickerViewModelTest.kt`

**Interfaces:**
- Consumes (existing):
  - `KioskApi.setupOptions(): SetupOptions`, whose `scan_types: List<SetupOptionScanType(key, label, color)>` is used.
  - `KioskApi.submitSetup(KioskSetupIn): KioskSetupResult`.
  - `KioskPrefs.setupSelection: Flow<KioskSetupSelection?>` and `KioskPrefs.setSetupSelection(KioskSetupSelection?)`.
  - `Identity.get().serial`.
  - `ApiError.code`.
- Produces:
  ```kotlin
  data class ScanTypePickerUi(
      val options: List<SetupOptionScanType>? = null, // null while loading
      val loadError: Boolean = false,
      val current: String? = null,                    // the saved setup's scanStatus, read by open()
      val saving: String? = null,                     // the key being saved
      val saveError: String? = null,                  // the last save's error code
      val saved: Boolean = false,                     // a save landed: the dialog closes
  )
  class ScanTypePickerViewModel(
      api: KioskApi, prefs: KioskPrefs, identity: Identity, scopeOverride: CoroutineScope? = null,
  ) : ViewModel() {
      val state: StateFlow<ScanTypePickerUi>
      fun open()               // reset to a fresh ScanTypePickerUi, read `current`, then load()
      fun load()               // options = null, loadError = false, then setupOptions()
      fun pick(key: String)
  }
  ```

Rules for `pick(key)`:
- It does nothing while `saving != null`.
- It does nothing when the saved selection is null or lacks `initiativeId` or `siteId`. (Choosing the current type is handled by the dialog, which closes without calling `pick`.)
- It sets `saving = key` and `saveError = null`. Then, inside `withContext(NonCancellable)`:
  1. Call `submitSetup(KioskSetupIn(serial, sel.initiativeId, sel.siteId, key))`.
  2. Re-read `prefs.setupSelection.first()`. If it is null now, write nothing.
  3. Otherwise write `now.copy(initiativeId = r.initiative_id, initiativeName = r.initiative_name, siteId = r.site_id, siteName = r.site_name, siteRole = r.site_role, scanStatus = r.scan_status, scanLabel = r.scan_status_label)`. This keeps `labelKind` and `stationType`.
- On success: `saving = null`, `saved = true`.
- On failure: `saving = null`, `saveError = (e as? ApiError)?.code ?: "unknown_error"`. Rethrow `CancellationException`.
- It never touches `setupState` and never runs a sync.

- [ ] **Step 1: Write the failing tests.** Use Robolectric `@Config(sdk = [34])`, with prefs built as in `KioskSetupViewModelTest` and the scope `backgroundScope`.
  - `FakeKioskApi.submitSetupResult` is not a suspend lambda, and `calls` records a call only after it returns. The three mid-call tests therefore use `object : FakeKioskApi() { override suspend fun submitSetup(body: KioskSetupIn) = run { bodies += body; gate.await() } }`, with `gate = CompletableDeferred<KioskSetupResult>()`. They count `bodies`. Seed the selection as `KioskSetupSelection("i1", "Move A", "s2", "Dest", "destination", "pre_stage", "Pre-stage", labelKind = "front")`. Use two types: `SetupOptionScanType("pre_stage", "Pre-stage", "#abc")` and `SetupOptionScanType("loaded", "Loaded", "#0a0")`.
  - `openLoadsTheTypesAndMarksTheCurrentOne`: after `open()` and settling, `options!!.map { it.key } == listOf("pre_stage", "loaded")` and `current == "pre_stage"`.
  - `aLoadFailureShowsAndRetryLoadsAgain`: when `setupOptionsResult` throws, `loadError == true`. After the fake is fixed, `load()` gives `loadError == false` and two options.
  - `pickingAnotherTypeSavesItOnTheServerThenOnThePhone`:
    - The body is `KioskSetupIn("<serial>", "i1", "s2", "loaded")`, with `station_type == null`.
    - The selection then has `scanStatus == "loaded"`, `scanLabel == "Loaded"`, `labelKind == "front"` and `siteName == "Dest"`.
    - `saved == true` and `saving == null`.
    - `"syncAssets" !in api.calls`.
  - `aFailedSaveKeepsTheOldTypeAndShowsTheCode`: `submitSetupResult` throws `ApiError(422, "bad_initiative")`. Afterwards the selection's `scanStatus == "pre_stage"`, `saveError == "bad_initiative"`, `saving == null` and `saved == false`.
  - `aSecondPickWhileSavingIsIgnored`: with the gated fake, call `pick("loaded")`, then `pick("pre_stage")`. `bodies.size == 1` and `saving == "loaded"`.
  - `aPickFinishesOnThePhoneWhenTheScreenGoesMidCall`:
    - The VM runs on its own `CoroutineScope(Job() + coroutineContext[ContinuationInterceptor]!!)`, with the gated fake.
    - Call `pick("loaded")`, cancel that scope, then complete the deferred.
    - The selection's `scanStatus == "loaded"`.
  - `aSetupDroppedMidCallIsNotWrittenBack`: with the gated fake, call `pick("loaded")`, then `prefs.setSetupSelection(null)`, then complete it. The selection stays null.
  - `openStartsCleanAfterAFailure`: after a failed pick, `open()` gives `saveError == null`, `saved == false` and `options` reloaded, and `setupOptions` was called twice.

- [ ] **Step 2: Run** `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.ui.screens.scan.ScanTypePickerViewModelTest'`. Expected: it fails to compile (`ScanTypePickerViewModel` is unresolved).

- [ ] **Step 3: Implement `ScanTypePickerViewModel`** as in Interfaces. Use `scopeOverride ?: viewModelScope`, as `KioskSetupViewModel` does.

- [ ] **Step 4: Run the same command.** Expected: 8 tests pass.

- [ ] **Step 5: Commit** `feat(android): ScanTypePickerViewModel saves a picked scan type through Kiosk Setup's save, server first`.

### Task 2: ScanTypeDialog

**Files:**
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/scan/ScanTypeDialog.kt`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/scan/ScanTypeDialogTest.kt`

**Interfaces:**
- Consumes:
  - `ScanTypePickerViewModel` / `ScanTypePickerUi` (Task 1).
  - `kioskViewModel { … }`.
  - `LocalAppContainer` (`api`, `prefs`, `identity`).
  - `parseCssColor(css: String): Color` (public, in `ui/screens/setup/KioskSetupScreen.kt`).
  - `KioskToast(text, error = true)` and `MiniButton`.
- Produces:
  ```kotlin
  /** True while the shell's scan type dialog is open; the Scanning page's scan box stops reclaiming focus. */
  val LocalScanTypePickerOpen: ProvidableCompositionLocal<Boolean> = compositionLocalOf { false }
  @Composable fun ScanTypeDialog(onDismiss: () -> Unit)
  ```
  Test tags:
  - `scan-type-row-<key>` on each row.
  - `scan-type-list` on the scrolling column.

Behavior:
- `LaunchedEffect(Unit) { vm.open() }`.
- `LaunchedEffect(ui.saved) { if (ui.saved) onDismiss() }`.
- The dialog is a Material 3 `AlertDialog`:
  - `title`: "Scan type".
  - `confirmButton`: a `TextButton` "Cancel" that calls `onDismiss`, enabled while `saving == null`.
  - No `dismissButton`.
  - `onDismissRequest` is ignored while saving.
- `text` holds one `Column(Modifier.verticalScroll(…).testTag("scan-type-list"))`:
  1. The save error toast, when there is one.
  2. While `options == null && !loadError`: "Loading scan types…".
  3. On `loadError`: the load error toast plus `MiniButton("Retry") { vm.load() }`.
  4. Otherwise one row per option:
     - `Row(Modifier.fillMaxWidth().heightIn(min = 48.dp).clickable(enabled = saving == null))`.
     - A 14 dp `CircleShape` dot in `parseCssColor(color)`.
     - The label, or "Saving…" on the row being saved, with `weight(1f)`.
     - "✓" in `c.accent` on `current`'s row.
     - A tap on `current` calls `onDismiss()`. Any other tap calls `vm.pick(key)`.

- [ ] **Step 1: Write the failing compose tests.**
  - Setup:
    - `@Config(sdk = [34], qualifiers = "w360dp-h640dp")`.
    - A `testContainer(api = FakeKioskApi().apply { … })` with the Task 1 selection.
    - Host `KioskTheme { ScanTypeDialog(onDismiss = { dismissed++ }) }` under `LocalAppContainer`.
  - `showsTheTypesWithACheckOnTheCurrentOne`: "Scan type", "Pre-stage" and "Loaded" are shown, and the `scan-type-row-pre_stage` subtree contains "✓".
  - `tappingTheCurrentTypeClosesWithNoCall`: a click on `scan-type-row-pre_stage` gives `dismissed == 1` and `"submitSetup" !in api.calls`.
  - `tappingAnotherTypeSavesThenCloses`: a click on `scan-type-row-loaded` leads (waitUntil) to `dismissed == 1` and the stored selection `scanLabel == "Loaded"`.
  - `aFailedSaveShowsTheCodeAndStaysOpen`: a `bad_site` failure shows "Couldn't change the scan type (bad_site). Try again." and leaves `dismissed == 0`.
  - `aLoadFailureShowsRetry`: shows "Couldn't load the scan types.", then a click on "Retry" after the fake is fixed shows "Loaded".
  - `cancelStaysVisibleWithTwelveTypesOnA320dpPhone`:
    - `@Config(qualifiers = "w320dp-h533dp")` with 12 options.
    - "Cancel" `assertIsDisplayed()`.
    - The 12th row `performScrollTo()`, then `assertIsDisplayed()`.

- [ ] **Step 2: Run** `--tests 'com.serversherpa.kiosk.ui.screens.scan.ScanTypeDialogTest'`. Expected: it fails to compile.

- [ ] **Step 3: Implement `ScanTypeDialog` and `LocalScanTypePickerOpen`.**

- [ ] **Step 4: Run the same command.** Expected: 6 tests pass.

- [ ] **Step 5: Commit** `feat(android): the Scan type dialog lists Kiosk Setup's scan types and saves a pick`.

### Task 3: The footer's Scan item opens the dialog on the Scanning page only

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/shell/KioskShell.kt` (signature at :76; footer at :164-174; `FootItem` at :228-234)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/KioskApp.kt` (`gated` at :196-201; the SCAN route at :92)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/scan/ScanScreen.kt:107` (`keepFocus`)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/shell/KioskShellTest.kt` and `…/ui/screens/scan/ScanViewModelTest.kt`

**Interfaces:**
- Consumes: `ScanTypeDialog(onDismiss)` and `LocalScanTypePickerOpen` (Task 2).
- Produces:
  - `fun KioskShell(nav: NavHostController, scroll: Boolean = true, scanTypePicker: Boolean = false, content: @Composable () -> Unit)`.
  - `gated(…, scanTypePicker: Boolean = false, …)`, which passes the flag to `KioskShell`.
  - The SCAN route: `gated(nav, Routes.SCAN, FeatureId.SCAN, scanTypePicker = true) { ScanScreen(nav) }`.

Behavior:
- `FootItem` gains `modifier: Modifier = Modifier`.
- With `scanTypePicker` true and `s.scanLabel != null`:
  - The Scan item is `FootItem("Scan", "$label ▾", modifier = Modifier.testTag("foot-scan").clickable(role = Role.Button) { pickerOpen = true })`.
  - The footer's padding and height are unchanged.
- Otherwise it is exactly today's `FootItem("Scan", label)`.
- The shell keeps `var pickerOpen by remember { mutableStateOf(false) }`, wraps `content()` in `CompositionLocalProvider(LocalScanTypePickerOpen provides pickerOpen)`, and shows `if (pickerOpen) ScanTypeDialog(onDismiss = { pickerOpen = false })` beside the sign-out dialog.
- `ScanScreen` sets `keepFocus = !camera && !LocalScanTypePickerOpen.current`.

- [ ] **Step 1: Write the failing tests.**
  - In `KioskShellTest`:
    - `theScanItemIsPlainTextWithoutThePicker`: with the existing selection (`"pre_stage", "Pre-stage"`) and `KioskShell(nav)`, the text is "Pre-stage", no node contains "▾", and no `foot-scan` tag exists.
    - `onTheScanningPageTheScanItemOpensTheScanTypeDialog`:
      - `KioskShell(nav, scanTypePicker = true)` with `api = FakeKioskApi()` returning the two Task 1 types.
      - "Pre-stage ▾" is shown.
      - A click on `foot-scan` shows "Scan type" and "Loaded".
      - "Cancel" closes it.
    - `aTimeClockStationHasNoScanItemToTap`: with `KioskSetupSelection("i", "Move A", "s", "Dock 4", "source", stationType = "timeclock")` and `scanTypePicker = true`, no `foot-scan` exists and there is no "SCAN" label.
  - In `ScanViewModelTest`:
    - `aScanAfterTheScanTypeChangesIsQueuedWithTheNewType`.
    - It follows `matchedScanQueuesAndFlashesUnmatchedIsNoMatch`'s rig: `prefs.setSetupSelection(sel.copy(scanStatus = "loaded", scanLabel = "Loaded"))`, settle, `vm.onScan(<a roster value>)`, settle.
    - The newest outbox row's `scanStatus == "loaded"`.

- [ ] **Step 2: Run** `--tests 'com.serversherpa.kiosk.ui.shell.KioskShellTest' --tests 'com.serversherpa.kiosk.ui.screens.scan.ScanViewModelTest'`. Expected: the new shell tests fail to compile (no `scanTypePicker` parameter). The ScanViewModel test may already pass, since it pins today's behavior.

- [ ] **Step 3: Implement the shell, `gated` and `ScanScreen` changes** as in Behavior.

- [ ] **Step 4: Run the same command, plus `ScanScreenTest`.** Expected: all pass.

- [ ] **Step 5: Commit** `feat(android): on the Scanning page the footer's Scan item opens the Scan type dialog`.

### Task 4: Whole-branch verification (the controller, not a subagent)

- [ ] **Step 1: Run the full suite in the foreground,** `./gradlew :app:testPlayDebugUnitTest`. Expected: BUILD SUCCESSFUL with 0 failures. Rerun any one-off failure on its own class and record it.
- [ ] **Step 2: Build and install.**
  - `./gradlew :app:assemblePlayDebug`
  - `~/Library/Android/sdk/platform-tools/adb -s 57241FDCQ004XG install -r app/build/outputs/apk/play/debug/app-play-debug.apk`
  - Open the app only with `adb shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n com.serversherpa.kiosk/.MainActivity`. Never run `monkey` and never change a device setting.
- [ ] **Step 3: On the Pixel** (dev API through `https://api.dev.serversherpa.com`):
  1. Open Scanning. The footer reads `SCAN <type> ▾`.
  2. Tap it, pick another type, and see the footer and header change.
  3. Scan an asset.
  4. In the dev DB or the portal, the new `processed_scans`/raw scan carries the new status, and the device row's `scan_status` is the new key.
  5. On another page (Home, Enroll), the Scan item has no ▾.
