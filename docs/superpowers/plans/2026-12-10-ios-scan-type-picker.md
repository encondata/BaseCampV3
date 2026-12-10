# Scan type picker (iOS) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On the iOS Scanning page, tapping the footer's Scan item opens a centered "Scan type" card. The card saves the picked scan type to the server through Kiosk Setup's own `POST /kiosk/setup`, then saves it on the device.

**Architecture:**
- `ScanTypePickerModel` (`@MainActor @Observable`) loads the scan types (`GET /kiosk/setup-options`) and saves a pick, server first. A save runs in a task the card doesn't cancel.
- `ScanTypeDialog` draws the card.
- `KioskShell` does four things:
  - Decides whether the Scanning page is on top (`path.last == .scan`).
  - Makes the footer's Scan item a button there.
  - Hosts the card as an overlay over the whole shell.
  - Tells the page through the `scanTypePickerOpen` environment value, so the scan box lets go of focus.

**Tech Stack:** Swift 5 mode, SwiftUI, Observation, iOS 18.0 minimum, Swift Testing, `FakeKioskApi`. No third-party dependencies.

**Spec:** `docs/superpowers/specs/2026-12-10-ios-scan-type-picker-design.md`. It ports `docs/superpowers/specs/2026-12-09-scan-type-picker-design.md` (Android), whose copy and behavior are binding. Read both. The Android code is the reference:
- `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/scan/ScanTypePickerViewModel.kt`
- `ScanTypeDialog.kt`
- `ui/shell/KioskShell.kt`

## Global Constraints

- iOS only. No server, Android or web-kiosk change.
- Exact copy, nothing more:
  - Card title: "Scan type".
  - Button: "Cancel".
  - "Loading scan types…".
  - "Couldn't load the scan types." with a "Retry" button.
  - "Saving…".
  - "Couldn't change the scan type ({code}). Try again."
  - The footer value ends in " ▾".
  - The current type's mark is "✓".
  - American English. No other words are added anywhere.
- Every color comes from `@Environment(\.kioskPalette)` or `ChipTone`, so the card follows light and dark. The card has rounded corners (`RoundedRectangle(cornerRadius: 16)`). Cancel is never inside the scrolling list.
- Paths below are relative to `IOS_Kiosk_App/ServerSherpa Kiosk/`. The app target is `ServerSherpa Kiosk/` and tests are in `ServerSherpa KioskTests/`.
  - Both use synchronized folders, so new files join the target by themselves. Never edit `project.pbxproj`.
  - File basenames must be unique across the target.
- `SWIFT_DEFAULT_ACTOR_ISOLATION` is `nonisolated`: mark UI state `@MainActor` explicitly.
- Build and test from `IOS_Kiosk_App/ServerSherpa Kiosk`, in the FOREGROUND with a long timeout (10 min), never in the background:
  - `export DEVELOPER_DIR=/Applications/Xcode.app/Contents/Developer`
  - One suite: `xcodebuild test -scheme "ServerSherpa Kiosk" -destination 'platform=iOS Simulator,name=iPad Air 11-inch (M3),OS=18.5' -derivedDataPath ../.derived -only-testing:"ServerSherpa KioskTests/<SuiteName>" 2>&1 | tail -40`
  - Whole unit suite: the same command with `-only-testing:"ServerSherpa KioskTests"`.
  - Phone build: `xcodebuild build -scheme "ServerSherpa Kiosk" -destination 'platform=iOS Simulator,name=iPhone 16,OS=18.5' -derivedDataPath ../.derived 2>&1 | tail -5`
- Tests never touch the live API or Keychain. Use `FakeKioskApi`, `KioskPrefs(defaults: freshDefaults())` and `Identity(prefs:secrets: MemorySecretStore())`, as `KioskSetupViewModelTests` does.
- Commit only the files the task names. Every commit message ends with:

  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`

## Review Focus

1. **The card or page goes away mid-save.** Examples: a Clear Setup redirect pops Scanning, or someone signs out. The server may already have the new type, so the device must still save it. The save task must not depend on the model or the view staying alive (Task 1 test `aSaveFinishesAfterTheModelIsLetGo`).
2. **The setup is cleared mid-save** (a portal Clear Setup). The answer must not bring the setup back (Task 1 test `aSetupClearedMidCallIsNotWrittenBack`).
3. **Two quick taps on two rows** make one call (Task 1 test `aSecondPickWhileSavingIsIgnored`).
4. **A slow first load answers after a Retry.** The older answer must never replace the newer list (Task 1 test `aSupersededLoadNeverLands`).
5. **A long list on a short screen at a large text size.** Cancel stays on screen and the last row can be scrolled to: on an iPhone 16 in landscape at the largest accessibility text size, and on an iPad. This is checked in Task 4 with screenshots, because no unit test can see SwiftUI layout here.

---

### Task 1: ScanTypePickerModel

**Files:**
- Create: `ServerSherpa Kiosk/UI/Screens/Scan/ScanTypePickerModel.swift`
- Modify: `ServerSherpa KioskTests/Support/FakeKioskApi.swift`. Add two optional gates. With both nil, behavior is unchanged.
- Test: `ServerSherpa KioskTests/UI/ScanTypePickerModelTests.swift`

**Interfaces:**
- Consumes (existing):
  - `KioskApi.setupOptions() async throws -> SetupOptions`, using `.scanTypes: [SetupOptionScanType(key, label, color)]`.
  - `KioskApi.submitSetup(_ body: KioskSetupIn) async throws -> KioskSetupResult`. The result's fields are all optional: `initiativeId`, `initiativeName`, `siteId`, `siteName`, `siteRole`, `scanStatus`, `scanStatusLabel`.
  - `KioskPrefs.setupSelection: KioskSetupSelection?`. It is synchronous, main-actor, observable, and persisted in `didSet`.
  - `Identity.current.serial`.
  - `ApiError.code`.
- Produces:
  ```swift
  @MainActor @Observable
  final class ScanTypePickerModel {
      /// nil while loading.
      private(set) var options: [SetupOptionScanType]?
      private(set) var loadError: Bool
      /// The saved setup's scan type, read by open().
      private(set) var current: String?
      /// The key being saved.
      private(set) var saving: String?
      /// The last failed save's API error code ("unknown_error" for a non-ApiError).
      private(set) var saveError: String?
      /// The card closes: a save landed, or the current type was picked.
      private(set) var done: Bool
      init(api: KioskApi, prefs: KioskPrefs, identity: Identity)
      /// Resets every field, reads current from prefs, then load().
      func open()
      /// options = nil, loadError = false, then setupOptions(). A newer load supersedes an older one.
      func load()
      /// Ignored while saving.
      /// - The current key: done = true, with no call.
      /// - Otherwise: the server first, then prefs.
      func pick(_ key: String)
  }
  ```
- `FakeKioskApi` additions:
  ```swift
  var setupOptionsGate: (@Sendable () async -> Void)?
  var submitSetupGate: (@Sendable () async -> Void)?
  ```
  - `setupOptions()` awaits `setupOptionsGate` after `record`, before answering.
  - `submitSetup(_:)` awaits `submitSetupGate` after recording, before answering.
  - The existing `submitSetupBodies` (or whatever it currently exposes for `_submitSetupBodies`) is how a test reads the sent body.

- [ ] **Step 1: Write the failing tests** in `ScanTypePickerModelTests.swift`:
  - The suite is `@MainActor struct ScanTypePickerModelTests`. Its fixtures are built the way `KioskSetupViewModelTests` builds them:
    - A saved setup `KioskSetupSelection(initiativeId: "i1", initiativeName: "Move A", siteId: "s1", siteName: "Dock 4", siteRole: "source", scanStatus: "pre_stage", scanLabel: "Pre-stage", labelKind: "front")`.
    - Options with two scan types: `pre_stage`/"Pre-stage"/"#abc" and `packed`/"Packed"/"#0a0".
    - An `acceptSetup()` helper that answers `KioskSetupResult(deviceId: "d", initiativeId: $0.initiativeId, initiativeName: "Move A", siteId: $0.siteId, siteName: "Dock 4", siteRole: "source", scanStatus: $0.scanStatus, scanStatusLabel: "Packed")`.
  - Use `waitUntil { … }` from `FakeKioskApi.swift` for anything async.
  - Gates are hand-made with `AsyncStream`/continuations held in the test.
  - The tests:
    - `openReadsTheCurrentTypeAndLoadsTheList`: after `open()`:
      - At once: `current == "pre_stage"`, `options == nil`, `!loadError`.
      - Then: `options?.map(\.key) == ["pre_stage", "packed"]` and `api.calls == ["setupOptions"]`.
    - `aFailedLoadShowsTheErrorAndRetryLoadsAgain`:
      - `setupOptionsResult` throws `ApiError(status: 0, code: "network")`, then `open()`. Wait for `loadError == true` with `options == nil`.
      - Then the result answers, and `load()` runs.
      - At once: `!loadError`, `options == nil`. Then `options?.count == 2`, with two `setupOptions` calls in all.
    - `aSupersededLoadNeverLands`:
      - The first `setupOptions` call is held by `setupOptionsGate`, answering list A (`pre_stage` only). The second answers list B (both types) at once. Use a call counter inside the closures.
      - Call `open()`, then `load()`, and wait for `options?.count == 2`.
      - Release the first gate and give it time: `try await Task.sleep(for: .milliseconds(50))`.
      - Still `options?.count == 2`.
    - `pickingTheCurrentTypeClosesWithNoCall`: `open()`, `pick("pre_stage")`. Then `done`, `saving == nil`, and `!api.calls.contains("submitSetup")`.
    - `pickingAnotherTypeSavesServerFirstThenTheDevice`:
      - `acceptSetup()` with `submitSetupGate` held. `open()`, then `pick("packed")`.
      - While held: `saving == "packed"`, `prefs.setupSelection?.scanStatus == "pre_stage"`, `!done`.
      - The sent body is `KioskSetupIn(serial: identity.current.serial, initiativeId: "i1", siteId: "s1", scanStatus: "packed")`, with `stationType` nil.
      - Release the gate. Then: `done`, `saving == nil`, and `prefs.setupSelection` has `scanStatus == "packed"`, `scanLabel == "Packed"` and `labelKind == "front"` (kept).
      - Also `initiativeId == "i1"`, `siteId == "s1"`, `prefs.setupState` unchanged, and `!api.calls.contains("syncAssets")`.
    - `aFailedSaveKeepsTheOldTypeAndShowsTheCode`:
      - `submitSetupResult` throws `ApiError(status: 410, code: "bad_initiative")`, then `open()` and `pick("packed")`.
      - Wait for `saveError == "bad_initiative"`. Then `saving == nil`, `!done`, and `prefs.setupSelection?.scanStatus == "pre_stage"`.
      - Then `acceptSetup()` and `pick("packed")` works: wait for `done`, and `saveError == nil` once saving starts.
    - `aNonApiErrorReadsUnknownError`: throwing `URLError(.timedOut)` gives `saveError == "unknown_error"`.
    - `aSecondPickWhileSavingIsIgnored`:
      - The gate is held. `pick("packed")`, then `pick("pre_stage")`.
      - Exactly one `submitSetup` call, and `saving == "packed"`.
    - `aSetupClearedMidCallIsNotWrittenBack`:
      - The gate is held, then `pick("packed")`. Set `prefs.setupSelection = nil` and release the gate.
      - Wait for `done`. `prefs.setupSelection == nil`.
    - `aSaveFinishesAfterTheModelIsLetGo`:
      - Use `var model: ScanTypePickerModel? = …`, `open()` and `pick("packed")` with the gate held, then `model = nil`.
      - Release the gate. Wait for `prefs.setupSelection?.scanStatus == "packed"`.
    - `openStartsCleanAfterAFailure`:
      - A failed save first. Then `submitSetupResult` answers and `open()` runs again.
      - At once: `saveError == nil`, `options == nil`, `!done`, `current == "pre_stage"`.
      - Then: `options?.count == 2`.
    - `aScanAfterAChangeIsQueuedWithTheNewType`:
      - Seed one asset into an in-memory `KioskStore`.
      - Build `ScanViewModel` and `Outbox` exactly as `ScanViewModelTests.makeVM`/`makeOutbox` do, sharing this suite's `prefs` and `api`. Call `loadRoster()`.
      - Pick `packed` and wait for `done`.
      - `await vm.onScan("A-1")`. Then `outbox.snapshot.rows[0].scanStatus == "packed"`.

- [ ] **Step 2: Run the suite to verify it fails**

  Run the one-suite command with `ScanTypePickerModelTests`.
  Expected: a build failure: `cannot find 'ScanTypePickerModel' in scope` (and the gates are missing).

- [ ] **Step 3: Add the two gates to `FakeKioskApi`, and implement `ScanTypePickerModel`**
  - **load():** a generation counter. Each `load()` bumps it, and its task applies its answer, success or failure, only if the generation is still its own.
  - **pick():**
    - Returns early while `saving != nil`. For `key == current` it sets `done` and returns.
    - Reads `prefs.setupSelection` at once. With no selection, or an empty `initiativeId` or `siteId`, it does nothing.
    - Otherwise it sets `saving = key` and `saveError = nil`. Then it starts `Task { @MainActor [weak self, api, prefs] in … }`. The body is built before the task, from `identity.current.serial` and the selection.
  - **The save task:**
    - After the answer, it writes through `prefs` (not `self`).
    - It re-reads `prefs.setupSelection` and writes only if it is still non-nil. It copies that current value, setting `initiativeId`, `initiativeName`, `siteId`, `siteName`, `siteRole`, `scanStatus` and `scanLabel` from the answer, each falling back to the current value when the answer's is nil.
    - It keeps `labelKind` and `stationType`. It never touches `setupState` and never syncs.
    - Then `self?.saving = nil` and `self?.done = true`.
    - On a throw: `self?.saving = nil` and `self?.saveError = (error as? ApiError)?.code ?? "unknown_error"`.
  - Doc comments follow the file style elsewhere: name the Android counterpart, and say why the task outlives the card.

- [ ] **Step 4: Run the suite to verify it passes**

  Run the one-suite command with `ScanTypePickerModelTests`, then again with `KioskSetupViewModelTests`, since the fake changed.
  Expected: both `** TEST SUCCEEDED **`.

- [ ] **Step 5: Commit**

  ```bash
  git add "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/UI/Screens/Scan/ScanTypePickerModel.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa KioskTests/UI/ScanTypePickerModelTests.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa KioskTests/Support/FakeKioskApi.swift"
  git commit -m "feat(ios): ScanTypePickerModel saves a picked scan type through Kiosk Setup's save, server first"
  ```

---

### Task 2: The footer's Scan item becomes a button on the Scanning page

**Files:**
- Modify: `ServerSherpa Kiosk/UI/Shell/KioskShell.swift`:
  - `FooterItem`
  - `footerItems(…)`
  - a new `scanTypePickerAvailable(path:)`
  - `ShellFooterLine`
- Test: `ServerSherpa KioskTests/UI/ShellModelTests.swift`

**Interfaces:**
- Produces:
  ```swift
  struct FooterItem: Equatable {   // existing fields, plus:
      /// The Scanning page's Scan item: a button that opens the Scan type card.
      var opensScanTypes = false
  }
  // `scanPicker` is new and defaults to false. Every existing caller and test is unchanged.
  @MainActor func footerItems(selection: KioskSetupSelection?, sync: SyncStatus, devMode: Bool, version: String,
                              kioskMove: KioskMove? = nil, scanPicker: Bool = false) -> [FooterItem]
  /// The Scan type card is offered only while the Scanning page is on top.
  func scanTypePickerAvailable(path: [Route]) -> Bool
  struct ShellFooterLine: View {
      let items: [FooterItem]
      /// Tapping an item with opensScanTypes. nil draws every item as text.
      var onScanTypes: (() -> Void)? = nil
  }
  ```

- [ ] **Step 1: Write the failing tests** in `ShellModelTests`, using its existing `selection` (scan label "Pre-stage"):
  - `theScanningPageMakesScanAButton`:
    - With `scanPicker: true`, the Scan item has `value == "Pre-stage ▾"` and `opensScanTypes == true`.
    - Every other item has `opensScanTypes == false`.
    - The labels are still `["Mode", "Version", "Move", "Site", "Scan", "Data Sync"]`, the order unchanged.
  - `scanIsPlainTextElsewhere`: without `scanPicker` (the default), the Scan item reads `"Pre-stage"` and `opensScanTypes == false`.
  - `aTimeClockStationHasNoScanItemEvenOnScanning`: build a selection with `KioskSetupSelection.timeclock(initiativeId: "i", initiativeName: "Move A", siteId: "s", siteName: "Dock 4", siteRole: "source")`, with `scanPicker: true`. No item is labeled "Scan", and none has `opensScanTypes`.
  - `thePickerIsOfferedOnlyOnScanning`:
    - `scanTypePickerAvailable(path: [.scan])` is true.
    - It is false for each of `[]`, `[.setup]`, `[.enroll]`, `[.lookup]` and `[.scan, .settings(nil)]`.

- [ ] **Step 2: Run to verify it fails**

  Run the one-suite command with `ShellModelTests`.
  Expected: a build failure: `extra argument 'scanPicker'`, or `cannot find 'scanTypePickerAvailable'`.

- [ ] **Step 3: Implement**
  - `footerItems` appends `" ▾"` to the Scan item's value and sets `opensScanTypes` when `scanPicker` is on. The flag adds no item and changes no order.
  - `scanTypePickerAvailable` is `path.last == .scan`.
  - `ShellFooterLine.footItem` draws an item with `opensScanTypes` and a non-nil `onScanTypes` as a `Button(action: onScanTypes)` with `.buttonStyle(.plain)`:
    - The label is the same `HStack` as a value item.
    - `.contentShape(Rectangle().inset(by: -10))` makes the hit area taller than the text without changing the footer's height.
    - `.accessibilityIdentifier("foot-scan")`.
  - Every other item renders exactly as today.

- [ ] **Step 4: Run to verify it passes**

  Run the one-suite command with `ShellModelTests`.
  Expected: `** TEST SUCCEEDED **`.

- [ ] **Step 5: Commit**

  ```bash
  git add "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/UI/Shell/KioskShell.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa KioskTests/UI/ShellModelTests.swift"
  git commit -m "feat(ios): on the Scanning page the footer's Scan item is a button ending in ▾"
  ```

---

### Task 3: The Scan type card, hosted by the shell

**Files:**
- Create: `ServerSherpa Kiosk/UI/Screens/Scan/ScanTypeDialog.swift`. It holds the card view and the `scanTypePickerOpen` environment value.
- Modify:
  - `ServerSherpa Kiosk/UI/Shell/KioskShell.swift`: opens and hosts the card, and sets the environment.
  - `ServerSherpa Kiosk/UI/Screens/Scan/ScanScreen.swift`: `keepFocus`.
  - `ServerSherpa Kiosk/UI/Components/ScanInput.swift`: adds `FirstResponder.resign()`.
- Test: `ServerSherpa KioskTests/UI/ScanTypeDialogTests.swift`

**Interfaces:**
- Consumes:
  - From Task 1: `ScanTypePickerModel` (`options`, `loadError`, `current`, `saving`, `saveError`, `done`, `open()`, `load()`, `pick(_:)`).
  - From Task 2: `scanTypePickerAvailable(path:)`, `footerItems(…, scanPicker:)`, `ShellFooterLine(items:onScanTypes:)`.
  - Existing:
    - `Color(cssHex:)` (in `KioskSetupScreen.swift`).
    - `KioskToast(text:error:)`.
    - `SecondaryButton(_:enabled:action:)`.
    - `KioskType.headline`, `KioskType.bodyLarge` and `KioskType.bodyMedium`.
    - The palette's `paper`, `paperLine`, `text`, `textMute` and `accent`.
- Produces:
  ```swift
  extension EnvironmentValues {
      /// True while the shell's Scan type card is open: the Scanning page's scan box lets go of focus.
      @Entry var scanTypePickerOpen = false
  }
  /// The save-error line, exact copy.
  func scanTypeSaveErrorText(_ code: String) -> String  // "Couldn't change the scan type (\(code)). Try again."
  struct ScanTypeDialog: View {
      let model: ScanTypePickerModel
      let onClose: () -> Void
  }
  extension FirstResponder { static func resign() }   // inside the existing @MainActor enum
  ```

- [ ] **Step 1: Write the failing tests** in `ScanTypeDialogTests.swift` (`@MainActor struct`):
  - `theSaveErrorLineIsExact`: `scanTypeSaveErrorText("bad_site") == "Couldn't change the scan type (bad_site). Try again."`
  - `theCardRendersInEveryState`:
    - Put `ScanTypeDialog(model:onClose:)` in a `UIHostingController`, in a `UIWindow` of 852 × 393 (an iPhone 16 on its side). Use `.environment(\.kioskPalette, .dark)` and then `.light`, as `TimeclockFlowViewTests` hosts a view.
    - Drive the model through loading, a load error, 12 loaded types (a `FakeKioskApi` whose `setupOptionsResult` answers 12 types) and saving (with the gate held).
    - Call `layoutIfNeeded()` in each state. Expect no crash, and `onClose` never called.
    - This is a smoke test. Layout is checked in Task 4.
  - `theCardClosesWhenASaveLands`:
    - Host the card with an `onClose` that counts. Pick `packed` with `acceptSetup()`.
    - `await waitUntil { closes == 1 }`. It closes through the view's `.onChange(of: model.done)`, so the window must be key and visible with the run loop turning, as in `TimeclockFlowViewTests`.

- [ ] **Step 2: Run to verify it fails**

  Run the one-suite command with `ScanTypeDialogTests`.
  Expected: a build failure: `cannot find 'ScanTypeDialog' in scope`.

- [ ] **Step 3: Implement `ScanTypeDialog`**

  A `ZStack` filling the screen:
  - **The scrim:**
    - `Color.black.opacity(0.4).ignoresSafeArea()`.
    - On tap it calls `onClose()` only when `model.saving == nil`.
    - Hidden from accessibility.
  - **The card:**
    - `VStack(alignment: .leading, spacing: 12)`, holding:
      - The title "Scan type" (`KioskType.headline`, `palette.text`).
      - `KioskToast(text: model.saveError.map(scanTypeSaveErrorText), error: true)`, above the list.
      - The list.
      - Cancel, right-aligned below the list: `SecondaryButton("Cancel", enabled: model.saving == nil) { onClose() }`.
    - Padded 20, `.frame(maxWidth: 420)`, on `palette.paper` with `RoundedRectangle(cornerRadius: 16)` and a `palette.paperLine` stroke, padded 24 from the screen's edges.
    - `.accessibilityAddTraits(.isModal)`.
  - **The list** hugs a short list and scrolls a long one: `ViewThatFits(in: .vertical) { rows; ScrollView { rows } }`, so Cancel never scrolls away. It holds one of:
    - While loading (`options == nil && !loadError`): "Loading scan types…" in `palette.textMute`.
    - After a failed load: `KioskToast(text: "Couldn't load the scan types.", error: true)` and `SecondaryButton("Retry") { model.load() }`.
    - Otherwise one row per option:
      - A `Button` with `.buttonStyle(.plain)`, `minHeight: 48` and the full width as the content shape.
      - Its label: a 14 pt `Circle` filled with `Color(cssHex:)`, then the text (`"Saving…"` when `model.saving == key`, otherwise the label, in `KioskType.bodyLarge`), then a spacer and `Text("✓").foregroundStyle(palette.accent)` on the current key.
      - Its action: `model.pick(key)`.
      - `.disabled(model.saving != nil)` and `.accessibilityIdentifier("scan-type-row-\(key)")`.
  - On `.onAppear`: `FirstResponder.resign()`.
  - `.onChange(of: model.done) { _, done in if done { onClose() } }`.

- [ ] **Step 4: Implement the shell and page wiring**
  - **`KioskShell`:**
    - `@State private var scanTypePicker: ScanTypePickerModel?`, where non-nil means open.
    - `footerItems(…, scanPicker: scanTypePickerAvailable(path: path))`.
    - The footer's `ShellFooterLine(items:onScanTypes:)` opens the card:
      - It makes `ScanTypePickerModel(api: container.api, prefs: prefs, identity: identity)` and calls `open()`.
      - `container` comes from `@Environment(\.container)`, as `ScanScreen` reads it.
    - `content()` gets `.environment(\.scanTypePickerOpen, scanTypePicker != nil)`.
    - The outer `VStack` gets `.overlay { if let m = scanTypePicker { ScanTypeDialog(model: m) { scanTypePicker = nil } } }`, so the card covers the top bar and the footer too.
    - `.onChange(of: path) { _, p in if !scanTypePickerAvailable(path: p) { scanTypePicker = nil } }`.
  - **`ScanScreen`:** in `ScanBody`, read `@Environment(\.scanTypePickerOpen) private var pickerOpen` and pass `keepFocus: !camera && !pickerOpen`.
  - **`FirstResponder.resign()`:** `UIApplication.shared.sendAction(#selector(UIResponder.resignFirstResponder), to: nil, from: nil, for: nil)`.

- [ ] **Step 5: Run to verify it passes**
  - Run the one-suite command with `ScanTypeDialogTests`, then `ShellModelTests` and `FocusAndBackTests`.
  - Then the phone build.
  - Expected: `** TEST SUCCEEDED **` three times and `** BUILD SUCCEEDED **`.

- [ ] **Step 6: Commit**

  ```bash
  git add "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/UI/Screens/Scan/ScanTypeDialog.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/UI/Shell/KioskShell.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/UI/Screens/Scan/ScanScreen.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa Kiosk/UI/Components/ScanInput.swift" "IOS_Kiosk_App/ServerSherpa Kiosk/ServerSherpa KioskTests/UI/ScanTypeDialogTests.swift"
  git commit -m "feat(ios): on the Scanning page the footer's Scan item opens the Scan type card"
  ```

---

### Task 4: Whole suite and simulator check

Run by the controller, not by a subagent. No code changes, unless the check finds a defect, which goes back through a fix task.

- [ ] **Step 1:** Run the whole unit suite (the command in Global Constraints).
  Expected: `** TEST SUCCEEDED **`. A failure gets `superpowers:systematic-debugging` before any fix.
- [ ] **Step 2:** Run the phone build. Expected: `** BUILD SUCCEEDED **`.
- [ ] **Step 3:** In the simulator, against the dev API, signed in by Jimmy, with a regular kiosk setup:
  - Open Scanning. Check that the footer reads `SCAN <type> ▾` and that other pages show plain `SCAN <type>`.
  - Tap it, check the card, and pick another type. Check that the footer and the page header update.
  - Scan an asset. Check that the portal's scan and the portal's kiosk page show the new type.
  - Keep screenshots of:
    - iPad, light and dark.
    - iPhone 16, portrait and landscape.
    - iPhone 16 landscape at the largest accessibility text size, showing Cancel visible and the list scrolling.
  - Never change the device's network settings to make a save fail. The unit tests cover failure.
