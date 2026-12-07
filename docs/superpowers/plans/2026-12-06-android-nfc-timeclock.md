# Android NFC Time Clock tap and Write NFC card — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Tapping an NFC badge card on the Android Time Clock acts as a badge QR scan, and admins can write a worker's badge to a card from the Rolodex worker page.

**Architecture:** A pure card-format layer (`core/nfc`) encodes the badge UUID as one NDEF Text record and classifies what a card holds. A hardware seam (`input/nfc`: `NfcCards`, `NfcCard`, `AndroidNfcCards`, `NfcReaderEffect`) holds reader mode while a composable is on screen and the activity is resumed; tests swap in a fake through `AppContainer`. The Time Clock screen forwards a card's text to a new `TimeclockFlowViewModel.onCard`, which reuses `onScan`. A small state machine (`NfcCardWriter`) drives the Rolodex dialog.

**Tech Stack:** Kotlin, Jetpack Compose, android.nfc (`NfcAdapter` reader mode, `Ndef`, `NdefFormatable`, `MifareUltralight`), Room, Robolectric + Compose UI tests.

**Spec:** `docs/superpowers/specs/2026-12-06-android-nfc-timeclock-design.md`

## Global Constraints

- Android kiosk app only (`Android_Kiosk_App/`). No change to iOS, the web kiosk, the portal or the API.
- Run Gradle from `Android_Kiosk_App/`. One test class: `./gradlew :app:testPlayDebugUnitTest --tests '<fqcn>'`. Build check: `./gradlew :app:assembleDebug`.
- Card format: one NDEF Text record, language `"en"`, UTF-8, the badge UUID trimmed and lowercased. No Android Application Record.
- Reader-mode flags: `FLAG_READER_NFC_A or FLAG_READER_NFC_B or FLAG_READER_NFC_F or FLAG_READER_NFC_V or FLAG_READER_NO_PLATFORM_SOUNDS`.
- Never lock a card (`makeReadOnly` is never called). Format only a tag that is `NdefFormatable` **and** `MifareUltralight`.
- The app never turns NFC on or changes any device setting; "Open NFC settings" only starts `Settings.ACTION_NFC_SETTINGS`.
- NFC reads never go onto the shared `ScanBus`.
- The Welcome copy ("Scan Your QR Code" / "Scan your code with the reader") is unchanged.
- All new copy is the spec's or this plan's exact strings, American English. Dialogs have rounded corners (`RoundedCornerShape(16.dp)`, as `PickerDialog`).
- Never edit or reflow a line ending in `// INTERNET-TEST`.
- Commits end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never stage `local.properties`, `.kotlin/`, `.superpowers/` or build outputs.
- Phones without NFC (`NfcState.ABSENT`) look and behave exactly as today.

## Review Focus

1. **The station paused or the key missing:** a tap on a paused Welcome must do nothing (the scan bus already obeys `takesInput`; the NFC route must too). Test in Task 3.
2. **NFC switched on from the quick-settings shade while the screen stays resumed:** reader mode must start without a pause/resume. Test in Task 2 (state flow flips to ON → `start` called).
3. **A card tapped twice fast, or held while the lookup is in flight:** must not start a second lookup (`looking` guard). Test in Task 3.
4. **The admin confirms Overwrite, then taps a different card:** that card is checked afresh, never written blind. Test in Task 4.
5. **A card already holding this worker's badge, even a locked one:** reported as done, never "locked". Test in Task 4.

---

### Task 1: Card format and content

**Files:**
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/core/nfc/BadgeCard.kt`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/core/nfc/BadgeCardTest.kt` (Robolectric runner, `@Config(sdk = [34])`: `NdefRecord` is a framework class)

**Interfaces:**
- Produces:
  - `sealed interface CardContent { data object Empty; data class Text(val value: String); data object Other; data object Unsupported }` (each a `CardContent`)
  - `fun badgeMessage(badgeUid: String): NdefMessage`
  - `fun badgeText(message: NdefMessage?): String?` — the first well-known Text record's text, trimmed; null when none or malformed.
  - `fun cardContent(message: NdefMessage?): CardContent` — null message or every record `TNF_EMPTY` → `Empty`; a Text record → `Text(badgeText)`; anything else → `Other`. (`Unsupported` is produced only by Task 2's adapter.)
  - `const val BADGE_BYTES: Int` = `badgeMessage(<36-char uuid>).byteArrayLength` (the space a badge needs).

- [ ] **Step 1: Write the failing tests** in `BadgeCardTest`:
  - `badgeMessageIsOneEnglishTextRecordInLowercase`: `badgeMessage("  6F1C…-UPPER  ")` has 1 record, `tnf == TNF_WELL_KNOWN`, `type` equals `NdefRecord.RTD_TEXT`, and `badgeText(it) == "6f1c…-upper"`; the payload's status byte is `0x02` (UTF-8, language length 2) followed by `"en"`.
  - `noApplicationRecord`: no record has `TNF_EXTERNAL_TYPE` with type `"android.com:pkg"`.
  - `badgeTextReadsUtf16Text`: a hand-built Text payload with status bit 7 set and UTF-16 text decodes.
  - `badgeTextIsNullForMalformedOrMissingText`: language length larger than the payload → null; a URI record only → null; null message → null.
  - `cardContentClassifies`: null → `Empty`; one `TNF_EMPTY` record → `Empty`; badge message → `Text(uuid)`; `NdefRecord.createUri("https://example.com")` → `Other`; a URI record then a Text record → `Text`.
  - `badgeBytesFitsAnNtag213`: `BADGE_BYTES` in `1..137` (NTAG213's 144-byte area less TLV overhead).
- [ ] **Step 2: Run** `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.core.nfc.BadgeCardTest'` — expect compilation failure.
- [ ] **Step 3: Implement** `BadgeCard.kt`. Build the record with `NdefRecord.createTextRecord("en", uuid)`; decode by hand (status byte: bit 7 = UTF-16, bits 0–5 = language length).
- [ ] **Step 4: Run the test class** — expect PASS.
- [ ] **Step 5: Commit** `feat(android): NFC badge card format`.

---

### Task 2: The NFC seam, reader mode and the container

**Files:**
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/input/nfc/NfcCards.kt` (interface + types)
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/input/nfc/AndroidNfcCards.kt` (the real adapter)
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/input/nfc/NfcReaderEffect.kt`
- Modify: `Android_Kiosk_App/app/src/main/AndroidManifest.xml` (after the camera feature lines)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/AppContainer.kt` (constructor override + `val nfc`)
- Modify: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/TestContainer.kt` (param `nfc: NfcCards = FakeNfcCards()`)
- Create: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/input/nfc/FakeNfcCards.kt`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/input/nfc/NfcReaderEffectTest.kt`

**Interfaces:**
- Consumes: Task 1's `CardContent`, `cardContent`, `badgeText`.
- Produces:
  - `enum class NfcState { ABSENT, OFF, ON }`
  - `interface NfcCard { val id: String /* hardware UID, hex */; val content: CardContent; val writable: Boolean; val capacity: Int /* max NDEF bytes; -1 when unknown (a blank NTAG not yet formatted) */; fun write(message: NdefMessage): Boolean /* blocking; true only when written AND read back byte-equal */ }`
  - `interface NfcCards { val state: StateFlow<NfcState>; fun refresh(); fun start(activity: Activity, onCard: (NfcCard) -> Unit); fun stop(activity: Activity) }` — `onCard` runs on the NFC binder thread.
  - `@Composable fun NfcReaderEffect(cards: NfcCards, onCard: (NfcCard) -> Unit)` — while composed: on every `ON_RESUME` calls `cards.refresh()`; while the lifecycle is at least RESUMED and `state == ON`, reader mode is started; it is stopped on `ON_PAUSE`, when the state leaves `ON`, and on dispose. The activity comes from `LocalActivity.current`.
  - `AppContainer(nfcOverride: NfcCards? = null)` and `val nfc: NfcCards = nfcOverride ?: AndroidNfcCards(app)`.
  - Test fake `class FakeNfcCards(initial: NfcState = NfcState.ABSENT) : NfcCards` with `fun set(state: NfcState)`, `val starts: Int`, `val stops: Int`, `val reading: Boolean`, `fun tap(card: NfcCard)` (invokes the current callback on the calling thread; throws if not reading), `var refreshes: Int`; and `class FakeNfcCard(override val id: String = "04A1", override val content: CardContent = CardContent.Empty, override val writable: Boolean = true, override val capacity: Int = 137, var writeResult: Boolean = true) : NfcCard` recording `val written: MutableList<NdefMessage>`.

- [ ] **Step 1: Write the failing tests** in `NfcReaderEffectTest` (Robolectric, `createAndroidComposeRule<ComponentActivity>()`):
  - `startsWhenOnAndResumed`: fake ON, compose `NfcReaderEffect(fake) {}` → `fake.reading` true, `starts == 1`.
  - `neverStartsWhenAbsentOrOff`: ABSENT → `starts == 0`; OFF → `starts == 0`.
  - `startsWhenNfcIsSwitchedOnWhileResumed`: OFF, compose, then `fake.set(ON)` → `reading` true.
  - `stopsWhenSwitchedOffAndOnDispose`: ON → `set(OFF)` → `reading` false; ON again, then remove the composable → `reading` false.
  - `pauseStopsAndResumeRestartsAndRefreshes`: move the activity to STARTED (`compose.activityRule.scenario.moveToState(Lifecycle.State.STARTED)`) → `reading` false; back to RESUMED → `reading` true and `refreshes` grew.
  - `aTapReachesTheCallback`: ON, `fake.tap(FakeNfcCard(content = CardContent.Text("x")))` → the callback received it.
- [ ] **Step 2: Run** `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.input.nfc.NfcReaderEffectTest'` — expect compilation failure.
- [ ] **Step 3: Implement** `NfcCards.kt`, `NfcReaderEffect.kt`, `FakeNfcCards.kt`, the `AppContainer` and `TestContainer` changes, and the manifest lines:
  ```xml
  <uses-permission android:name="android.permission.NFC" />
  <uses-feature android:name="android.hardware.nfc" android:required="false" />
  ```
- [ ] **Step 4: Implement `AndroidNfcCards(app: Application)`**, thin, no logic beyond mapping:
  - `NfcAdapter.getDefaultAdapter(app)` null → state `ABSENT` forever. Otherwise `ON`/`OFF` from `isEnabled`, kept current by `refresh()` and by a receiver for `NfcAdapter.ACTION_ADAPTER_STATE_CHANGED` registered once with `ContextCompat.registerReceiver(..., RECEIVER_NOT_EXPORTED)`.
  - `start`: `enableReaderMode(activity, callback, <Global Constraints flags>, null)`; `stop`: `disableReaderMode(activity)`. Both on the main thread; catch and log `IllegalStateException` / `UnsupportedOperationException`.
  - Tag → `NfcCard`: `id` = `tag.id` as uppercase hex. `Ndef.get(tag)` non-null → `content = cardContent(ndef.cachedNdefMessage)`, `writable = ndef.isWritable`, `capacity = ndef.maxSize`. Else `NdefFormatable.get(tag) != null && MifareUltralight.get(tag) != null` → `Empty`, writable, capacity −1. Else → `Unsupported`, not writable, capacity 0.
  - `write`: Ndef path `connect` → `writeNdefMessage` → `ndefMessage` read-back → compare `toByteArray()`; formatable path `connect` → `format(message)` → close → `Ndef.get(tag)` connect → read back → compare. Any exception → false. Always close.
- [ ] **Step 5: Run** the test class — expect PASS; then `./gradlew :app:assembleDebug` — expect BUILD SUCCESSFUL.
- [ ] **Step 6: Commit** `feat(android): NFC reader mode seam`.

---

### Task 3: The Time Clock takes a card tap

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/timeclock/flow/TimeclockFlowViewModel.kt` (beside `onScan`, ~line 256)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/timeclock/TimeclockFlowScreen.kt` (beside the scan-bus `LaunchedEffect`, ~line 89)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/timeclock/flow/TimeclockFlowViewModelTest.kt`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/timeclock/TimeclockFlowScreenTest.kt`

**Interfaces:**
- Consumes: Task 2's `NfcReaderEffect`, `container.nfc`, `FakeNfcCards`, `FakeNfcCard`; Task 1's `CardContent`.
- Produces: `fun TimeclockFlowViewModel.onCard(text: String?)` — same guards as `onScan` (ignored while `looking` or off Welcome / Enter Your Name); null or blank → `notFound(NOT_FOUND, clear = true)`; otherwise `onScan(text.trim())`.

- [ ] **Step 1: Write the failing VM tests** (existing rig, `JIMMY.badge_uid == "B-UID-1"`):
  - `aCardWithAKnownBadgeFindsThePerson`: `onCard("B-UID-1")` → step `CONFIRM`, person `p1`.
  - `aCardNobodyOwnsIsNotFound`: `onCard("nobody")` → step unchanged, `message == "We couldn't find that code."`.
  - `aCardWithNoBadgeIsNotFound`: `onCard(null)` → same message.
  - `aCardOffTheTypingStepsIsIgnored`: at `CONFIRM`, `onCard("B-UID-1")` → still `CONFIRM`, no new `status:` call.
  - `aSecondTapWhileLookingIsIgnored`: make `statusResult` suspend on a `CompletableDeferred`; `onCard("B-UID-1")`, `onCard("B-UID-1")` → `backend.calls.count { it.startsWith("status:") } == 1`.
- [ ] **Step 2: Run** `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.ui.screens.timeclock.flow.TimeclockFlowViewModelTest'` — expect the new tests to fail to compile.
- [ ] **Step 3: Implement `onCard`.**
- [ ] **Step 4: Write the failing screen tests** (extend `rig` to take `nfc: NfcCards` into `testContainer(nfc = …)` and a `paused: Boolean = false` passed to `TimeclockFlowScreen`):
  - `aCardTapSelectsThePerson`: `FakeNfcCards(NfcState.ON)`; `fake.tap(FakeNfcCard(content = CardContent.Text("B-UID-1")))`; idle the main looper and compose → "Is this you?" shown, person `p1`.
  - `aBlankCardIsNotFound`: tap `FakeNfcCard(content = CardContent.Empty)` → "We couldn't find that code." shown.
  - `aPausedStationIgnoresTaps`: `mode = TcMode.STATION`, `paused = true`, tap a known badge → step stays `WELCOME`, no message.
  - `readerModeIsHeldOnlyWhileTheTimeClockIsShown`: `fake.reading` true while composed; false after the content is removed.
  - `noNfcChangesNothing`: `FakeNfcCards()` (ABSENT) → `starts == 0`.
- [ ] **Step 5: Wire the screen**: `NfcReaderEffect(container.nfc) { card -> val text = (card.content as? CardContent.Text)?.value; mainExecutor.execute { if (takesInput) vm.onCard(text) } }`, where `mainExecutor = ContextCompat.getMainExecutor(LocalContext.current)` and `takesInput` is the screen's existing `rememberUpdatedState`. Read `card.content` on the binder thread; call the VM only on the main thread.
- [ ] **Step 6: Run** both test classes — expect PASS.
- [ ] **Step 7: Commit** `feat(android): a badge card tap on the Time Clock`.

---

### Task 4: The card writer

**Files:**
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/NfcCardWriter.kt`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/rolodex/NfcCardWriterTest.kt` (Robolectric for `NdefMessage`)

**Interfaces:**
- Consumes: Task 1's `badgeMessage`, `BADGE_BYTES`, `CardContent`; Task 2's `NfcCard`, `NfcState`; `ScanSoundKind`.
- Produces:
  - `enum class WriteStep { NFC_OFF, WAITING, CONFIRM, HOLD_AGAIN, WRITING, DONE }`
  - `data class WriteUi(val step: WriteStep, val text: String, val error: String? = null)`
  - `class NfcCardWriter(workerName: String, badgeUid: String, owners: Map<String, String> /* lowercased badge → display name */, nfc: NfcState, sound: (ScanSoundKind) -> Unit = {})` with `val state: StateFlow<WriteUi>`, `fun onNfc(state: NfcState)`, `@Synchronized fun onCard(card: NfcCard)` (binder thread; may write), `fun confirm()`.

**Exact copy** (`<W>` = worker's display name, `<O>` = the owner's):

| Step / case | `text` | `error` |
|---|---|---|
| WAITING | `Hold a blank NFC card to the back of the phone.` | — |
| NFC_OFF | `NFC is turned off on this phone.` | — |
| CONFIRM, another worker's badge | `This card is <O>'s badge. Write <W>'s badge over it?` | — |
| CONFIRM, anything else on it | `This card already has other data on it. Replace it with <W>'s badge?` | — |
| HOLD_AGAIN | `Hold the same card to the phone again.` | — |
| WRITING | `Writing… hold the card still.` | — |
| DONE, written | `Card written. Tapping it on the Time Clock now finds <W>.` | — |
| DONE, already | `This card is already <W>'s badge.` | — |
| WAITING + unsupported | WAITING text | `This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card.` |
| WAITING + locked | WAITING text | `This card is locked and can't be written.` |
| WAITING + too small | WAITING text | `This card is too small for a badge.` |
| WAITING + write failed | WAITING text | `Couldn't write the card. Hold it still against the phone and try again.` |

**Decision order in `onCard`** (only in WAITING or HOLD_AGAIN; ignored otherwise):
1. In HOLD_AGAIN with `card.id` equal to the armed id → write (step 7).
2. Any other card in HOLD_AGAIN → disarm and evaluate it from step 3 as a fresh tap.
3. `Unsupported` → error.
4. `Text(v)` with `v.equals(badgeUid, ignoreCase = true)` → DONE "already", sound GOOD, no write.
5. `!writable` → locked error. `capacity in 0 until BADGE_BYTES` → too small error.
6. `Text(v)` owned by someone in `owners` → CONFIRM (other worker); `Text` not owned, or `Other` → CONFIRM (other data). Arm `card.id`. `Empty` → write.
7. Write: step WRITING, `card.write(badgeMessage(badgeUid))`; true → DONE written, sound GOOD; false → WAITING + write-failed error, sound NOT_FOUND.
Every error sets WAITING with the error and plays NOT_FOUND. `confirm()` in CONFIRM → HOLD_AGAIN. `onNfc(OFF)` → NFC_OFF from any step but DONE and WRITING; `onNfc(ON)` from NFC_OFF → WAITING.

- [ ] **Step 1: Write the failing tests**, one per row of the decision order plus: `blankCardIsWritten` (one message written, equal to `badgeMessage(badge)`), `blankFormatableCardWithUnknownCapacityIsWritten` (capacity −1), `lockedCardWithThisBadgeIsAlreadyDone`, `anotherWorkersCardAsksWithTheirName`, `foreignDataAsks`, `confirmThenSameCardWrites`, `confirmThenDifferentBlankCardIsWrittenAfterAFreshCheck`, `confirmThenDifferentForeignCardAsksAgain`, `writeFailureStaysOpenWithTheError`, `tapsDuringConfirmAreIgnored`, `nfcOffAndBackOn`, `soundsPlayed` (GOOD on done, NOT_FOUND on each error).
- [ ] **Step 2: Run** `./gradlew :app:testPlayDebugUnitTest --tests 'com.serversherpa.kiosk.ui.screens.rolodex.NfcCardWriterTest'` — expect compilation failure.
- [ ] **Step 3: Implement** `NfcCardWriter.kt`.
- [ ] **Step 4: Run** — expect PASS.
- [ ] **Step 5: Commit** `feat(android): NFC card writer`.

---

### Task 5: Write NFC card on the Rolodex worker page

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/RolodexViewModel.kt` (`RolodexUi`, `select`, `openCreated`, `refresh`)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/WorkerPage.kt` (`WorkerView` header and reason line)
- Create: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/NfcWriteDialog.kt`
- Create: `docs/android-nfc-hardware-script.md`
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/rolodex/RolodexViewModelTest.kt`, `WorkerPageTest.kt`, new `NfcWriteDialogTest.kt`

**Interfaces:**
- Consumes: Task 2's `container.nfc`, `NfcReaderEffect`, fakes; Task 4's `NfcCardWriter`, `WriteStep`, `WriteUi`.
- Produces:
  - `RolodexUi.badgeUid: String?` — the selected worker's badge from `db.people().get(id)?.badgeUid`, read on `select`, `openCreated` and `refresh`; null when unknown.
  - `@Composable internal fun NfcWriteDialog(workerName: String, badgeUid: String, onDismiss: () -> Unit)` — reads `owners` from `LocalAppContainer.current.db.people().all()` (badge lowercased → displayName) before creating the writer.
- Copy: button `Write NFC card` (testTag `worker-nfc`); disabled reason `This worker's badge isn't on this phone yet. Sync from Kiosk Setup, then try again.`; dialog title `WRITE NFC CARD` (the PickerDialog label style), then the worker's name, then `WriteUi.text` and `error`; buttons `Cancel` (every step but DONE), `Overwrite` (CONFIRM, calls `confirm()`), `Open NFC settings` (NFC_OFF, starts `Settings.ACTION_NFC_SETTINGS`), `Done` (DONE, dismisses). Test tags `nfc-write-dialog`, `nfc-write-text`, `nfc-write-error`, `nfc-write-overwrite`, `nfc-write-settings`, `nfc-write-done`.

- [ ] **Step 1: Write the failing tests:**
  - RolodexViewModelTest `selectReadsTheBadgeFromThePeopleTable` (insert a `PersonEntity` with `badgeUid = "b-1"`, select → `badgeUid == "b-1"`), `aNewWorkerHasNoBadgeYet` (created via `openCreated` path → null).
  - WorkerPageTest `noNfcNoButton` (default fake ABSENT → no `worker-nfc`), `nfcShowsTheButtonBesideEdit` (ON + badge → enabled, both layouts), `nfcOffStillShowsTheButton` (OFF → shown, enabled), `noBadgeDisablesTheButtonAndSaysWhy` (the reason text shown), `offlineStillWrites` (offline page → enabled), `notGatedOnEdit` (`can_edit = false` → enabled).
  - NfcWriteDialogTest: `waitingThenBlankCardWritten` (tap `FakeNfcCard(Empty)` → "Card written. Tapping it on the Time Clock now finds <W>." and `Done`), `overwriteFlow` (owner card → `Overwrite` shown → click → "Hold the same card to the phone again." → same-id tap → written), `nfcOffShowsSettingsButton` (OFF → `nfc-write-settings` shown; clicking starts an intent with action `Settings.ACTION_NFC_SETTINGS`, checked via `shadowOf(activity).nextStartedActivity`), `cancelStopsReaderMode` (Cancel → dialog gone, `fake.reading` false), and rounded corners (the dialog surface uses `RoundedCornerShape(16.dp)`, as `PickerDialog`).
- [ ] **Step 2: Run** the three classes — expect failures.
- [ ] **Step 3: Implement** `RolodexUi.badgeUid`, the button (MiniButton, left of Edit, 8 dp gap, shown when `container.nfc.state != ABSENT`, enabled when `badgeUid != null`), the reason line (same style as the Edit reason line, shown only when the button is shown and disabled), and `NfcWriteDialog` (a `Dialog` like `PickerDialog`; `NfcReaderEffect(container.nfc, writer::onCard)` for as long as the dialog is open (the writer ignores taps outside WAITING and HOLD_AGAIN; dropping reader mode mid-dialog would let the system hand a card still on the phone to another app); collects `container.nfc.state` into `writer.onNfc`; plays sounds through `container.sound::play`).
- [ ] **Step 4: Run** the three classes — expect PASS.
- [ ] **Step 5: Write** `docs/android-nfc-hardware-script.md`: numbered steps for the Pixel with blank NTAG21x cards, each with its expected result: write a card; Done; tap it on the Timeclock tile → Is this you? with photo → Clock In; same on a Time Clock station; overwrite with confirm; tap a card of another worker in the writer (asks with name); tap a bank card and a blank card on the Time Clock (red not found, no Wallet); NFC off → the dialog's message and settings button, back with NFC on → waiting; NFC toggled from the shade while the Time Clock is open; a tap on Home or Scanning behaves as before. Launch only with `adb shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n com.serversherpa.kiosk/.MainActivity`.
- [ ] **Step 6: Run the full suite** `./gradlew :app:testPlayDebugUnitTest` in the foreground — expect 0 failures (known load flakes: rerun the failing class alone before treating it as real).
- [ ] **Step 7: Commit** `feat(android): Write NFC card in the Rolodex`.

### Task 6: Write NFC card without Kiosk Setup

Added 2026-12-06 after the hardware check began: spec section "Revision: no Kiosk Setup needed". The Rolodex tile shows before Kiosk Setup, so Write NFC card must not depend on the people list only Kiosk Setup's sync fills.

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/RolodexViewModel.kt` (`RolodexUi`, `readBadge`, `refresh`)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/WorkerPage.kt` (reason line copy; hands the owners to the dialog)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/NfcWriteDialog.kt` (owners come in as a parameter; it no longer reads the database)
- Modify: `docs/android-nfc-hardware-script.md` ("Before you start" and Block 1)
- Test: `RolodexViewModelTest.kt`, `WorkerPageTest.kt`, `NfcWriteDialogTest.kt`

**Interfaces:**
- Consumes: `KioskApi.syncPeople(): KioskPeopleSync` (GET /kiosk/sync/people; `KioskPersonRow.id`, `.display_name`, `.badge_uid`), `FakeKioskApi.syncPeople()` (records `"syncPeople"` in `calls`), the existing `read { }` helper (`ROLODEX_READ_TIMEOUT_MS`).
- Produces:
  - `RolodexUi.badgeOwners: Map<String, String> = emptyMap()` — each known badge, trimmed and lowercased, to its worker's display name; lands in the same state update as `badgeUid`/`badgeFor`, and is cleared wherever they are cleared.
  - `@Composable internal fun NfcWriteDialog(workerName: String, badgeUid: String, owners: Map<String, String>, onDismiss: () -> Unit)` — the writer is made once per dialog from these owners; reader mode starts at once (no database read, no wait).
- Rules for `readBadge(personId)`:
  1. The phone's people table first: `db.people().get(personId)?.badgeUid`, trimmed, non-empty. A row with no badge (a worker just made with + New is upserted that way) counts as not on the phone. When found, owners = every badge in the people table (as today's `badgeOwners`), and the server is not called.
  2. Otherwise the server's people list (`read { api.syncPeople() }`), held in memory for this view model only. Badge = that list's row for `personId`; owners = people-table owners + server-list owners (the server's name wins on the same badge).
  3. The server list is read at most once per view model: later selects reuse it, and selects that need it while it is on its way share the same read. It is read again when the held list doesn't have the worker (a worker made since), and when `refresh()` runs (refresh drops the held list).
  4. A failed or timed-out server read lands `badgeUid = null` with `badgeFor = personId` (the reason line), and the next select or refresh tries again.
  5. The server list is never written to the people table (the move sync owns it), nor to the Rolodex list cache.
  6. Results land only while that worker is still the one open (as today).
- Copy: the reason line becomes `This worker's badge isn't on this phone yet. Connect to the internet, then try again.` — nothing else changes.

- [ ] **Step 1: Write the failing tests:**
  - RolodexViewModelTest: `badgeFromThePeopleTableNeedsNoServer` (people row with badge → `badgeUid`, `badgeOwners` from the table, `"syncPeople"` not in `api.calls`); `badgeFromTheServerWithoutKioskSetup` (empty people table; the fake's people list has the worker with a badge and a second worker → `badgeUid` is the server's, `badgeOwners` names both); `aNewWorkerGetsTheirBadgeFromTheServer` (replaces `aNewWorkerHasNoBadgeYet`: create via + New, the server list has the new id → `badgeUid` set); `theServerListIsReadOncePerVisit` (select two workers missing from the table → one `"syncPeople"`); `refreshReadsTheServerListAgain`; `aWorkerMissingFromTheHeldListReadsItAgain`; `offlineWithoutTheBadgeLandsNoBadge` (the fake's `syncPeople` throws `ApiError(0, "network")` → `badgeUid == null`, `badgeFor == id`); `theServerListIsNeverCopiedIntoThePeopleTable` (after a server read for a worker the phone has no row for, `db.people().all()` is unchanged).
  - WorkerPageTest: `noBadge` copy updated to the new reason line; `noKioskSetupStillWrites` (empty people table, online fake with the worker's badge → `worker-nfc` enabled, no reason line).
  - NfcWriteDialogTest: existing tests pass `owners` directly; `anotherWorkersCardIsNamedFromTheOwnersGiven` (empty people table, owners map names the card's badge → the "This card is <Name>'s badge." question).
- [ ] **Step 2: Run** the three classes — expect failures.
- [ ] **Step 3: Implement** the rules above. WorkerPage captures the badge and the owners together when the dialog opens, so a refresh while it is open doesn't remake the writer. Update the KDoc on `readBadge`, `refresh`, `NfcWriteDialog` and `WorkerView` to say where the badge comes from.
- [ ] **Step 4: Run** the three classes — expect PASS.
- [ ] **Step 5: Update** `docs/android-nfc-hardware-script.md`: "Before you start" says Block 1 runs signed in as an admin on a phone with no Kiosk Setup (it proves Write NFC card needs none), and Kiosk Setup on the test move plus "Sync now" happens between Block 1 and Block 2; Block 1 step 1 notes the button may stay disabled, with no reason line, for a moment while the badge is read from the server. Block 4 then runs on the set-up phone, so the people-table path is covered too.
- [ ] **Step 6: Run the full suite** `./gradlew :app:testPlayDebugUnitTest` in the foreground — expect 0 failures (known load flakes: rerun the failing class alone before treating it as real), and `./gradlew :app:assemblePlayDebug`.
- [ ] **Step 7: Commit** `feat(android): Write NFC card needs no Kiosk Setup`.

---

## Tasks 7-9: last-minute workers

Added 2026-12-06 from the hardware check: spec section "Revision: last-minute workers". Jimmy chose three fixes: the kiosk list has every worker (Task 7, API), the Rolodex keeps the badge (Task 8), the Time Clock refreshes (Task 9). Task 7 changes the API, which the Global Constraints above otherwise rule out; Tasks 8 and 9 stay Android only and work on today's dev server.

API tests: `cd api && PYTHONPATH=$PWD/src SS_TEST_DB=serversherpa_test_nfc .venv/bin/pytest <files> -q` (`api/.venv` and `.env` are symlinks to the main checkout; without `PYTHONPATH` the run tests the main checkout's code).

### Task 7: The kiosks' people list has every worker

**Files:**
- Modify: `api/src/serversherpa/api/routes/kiosk.py` (`_people_body`, ~1141-1161, and the docstrings of the two routes that use it if they describe who is listed)
- Test: `api/tests/test_kiosk_sync_api.py`, `api/tests/test_kiosk_station_timeclock.py`

**Interfaces:**
- Consumes: `PersonRole` (`db/models.py:263`: `person_id`, `role`, `revoked_at`), `worker_edits.visible_workers_query` (`api/worker_edits.py:74`) as the Rolodex's definition of a worker.
- Produces: `GET /kiosk/sync/people` and `GET /kiosk/station/sync/people` list, besides today's people, every non-archived person who is not a move's kiosk identity and holds at least one worker `PersonRole` with `revoked_at IS NULL`, once each, with `is_worker = true`. `is_worker` = has a `WorkerProfile` **or** an active worker role. No schema change.

- [ ] **Step 1: Write the failing tests**

In `test_kiosk_sync_api.py`, `test_people_sync_lists_every_active_worker_role`: seed (with `PersonRole(person_id=…, role="worker")`):
- `role_only`: worker role only, `rfid_tag="R-RFID-5"`, no profile, no account → listed once; `is_worker is True`, `has_account is False`, `badge_uid == str(role_only.badge_uid)`, `rfid_tag == "R-RFID-5"`.
- `two_roles`: two active worker roles (one with a `partner_id`, one without, or two plain grants), plus a `WorkerProfile` and a `UserAccount` → exactly one entry; `is_worker is True`, `has_account is True`.
- `revoked`: worker role with `revoked_at=datetime.now(UTC)`, no profile, no account → not listed.
- `archived_role`: worker role, `archived_at` set → not listed.
- `move_identity`: worker role, `source=move_password_service.KIOSK_MOVE_SOURCE` → not listed.
- Assert `len([p for p in body["people"] if p["id"] == str(two_roles.id)]) == 1`.

In `test_kiosk_station_timeclock.py`, `test_station_sync_people_lists_a_worker_role_only_person`: a person with only an active worker role appears in `/kiosk/station/sync/people` on a Time Clock station key with `is_worker` true.

The existing `test_people_sync_lists_workers_and_account_holders` stays as is (its contact has no worker role and stays out).

- [ ] **Step 2: Run them and see them fail** (the role-only person is missing).

- [ ] **Step 3: Implement in `_people_body`**

An `exists()` subquery on `PersonRole` (`person_id == Person.id`, `role == "worker"`, `revoked_at IS NULL`), used in the `where` (`profile | account | worker_role`) and in the `is_worker` column (`profile | worker_role`). Not a join on `person_roles`: a person with several grants must appear once.

- [ ] **Step 4: Run** `test_kiosk_sync_api.py test_kiosk_station_timeclock.py test_kiosk_station_scans.py test_kiosk_timeclock_api.py test_kiosk_rolodex_api.py test_move_password_api.py test_move_password_lock.py test_kiosk_client_assets.py` — all pass.

- [ ] **Step 5: Commit** `feat(api): the kiosks' people list has everyone with an active worker role`.

### Task 8: A worker saved in the Rolodex keeps their badge on the phone

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/rolodex/RolodexViewModel.kt` (`upsertWorker` ~163, `save` ~407, `openCreated` ~463, `readBadge` ~311)
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/data/db/Daos.kt` (people DAO)
- Test: `Android_Kiosk_App/app/src/test/java/com/serversherpa/kiosk/ui/screens/rolodex/RolodexViewModelTest.kt`

**Interfaces:**
- Consumes: the Rolodex's server people list from Task 6 (`lastPeople`, `serverPeople`, `KioskPersonRow.badge_uid`, `.rfid_tag`).
- Produces:
  - `internal suspend fun KioskDatabase.upsertWorker(d: RolodexDetail, server: KioskPersonRow? = null)`: `rfidTag = old?.rfidTag ?: server?.rfid_tag`, `badgeUid = old?.badgeUid ?: server?.badge_uid` (blank counts as missing). `save()` passes the worker's row from the last good server list when there is one (no new read).
  - People DAO: `suspend fun fillBadge(id: String, badgeUid: String?, rfidTag: String?)` = `UPDATE people SET badge_uid = COALESCE(badge_uid, :badgeUid), rfid_tag = COALESCE(rfid_tag, :rfidTag) WHERE id = :id`. Updates an existing row only; never inserts.
  - `readBadge`: when the phone's row has no badge and the server's list gives this worker a badge, it calls `fillBadge` for that worker (failures ignored, as `upsertWorker`'s are). This is how a worker made with + New gets their badge on the phone: `openCreated` writes the row, then `readBadge` reads the server and fills it.

- [ ] **Step 1: Write the failing tests** in `RolodexViewModelTest`:
  - `aNewWorkerGetsTheServersBadgeOnThePhone`: + New creates `p-new`; the fake server list has `p-new` with badge `b-new` and RFID tag `R-NEW` → after idle, `db.people().get("p-new")` has `badgeUid == "b-new"` and `rfidTag == "R-NEW"`.
  - `anEditedWorkerNotOnThePhoneGetsTheServersBadge`: the phone's table lacks `p1`; the server list has `p1` with a badge; select `p1`, edit, save → the row has that badge.
  - `anEditNeverReplacesABadgeThePhoneHas`: the phone row has badge `phone-b`, the server says `server-b` → after save, `phone-b`.
  - `openingAWorkerNeverAddsThemToThePhone`: select `p2`, not on the phone, server has `p2` with a badge → `db.people().get("p2") == null`.
  - `aNewWorkerOfflineIsSavedWithNoBadgeAsBefore`: the server list read fails → the row exists, `badgeUid == null`, no error shown.

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement** the interfaces above; update `upsertWorker`'s and `readBadge`'s KDoc.

- [ ] **Step 4: Run** `RolodexViewModelTest`, `WorkerPageTest`, `NfcWriteDialogTest`, `NewWorkerFlowTest`, `RolodexScreenTest` — all pass.

- [ ] **Step 5: Commit** `fix(android): a worker saved in the Rolodex keeps their badge on the phone`.

### Task 9: The Time Clock tile reads the server's people list

**Files:**
- Modify: `Android_Kiosk_App/app/src/main/java/com/serversherpa/kiosk/ui/screens/timeclock/flow/TimeclockFlowViewModel.kt` (`TcBackend`, `SessionTcBackend`, `loadPeople` ~202)
- Modify: `docs/android-nfc-hardware-script.md` (new block)
- Test: `.../timeclock/flow/SessionTcBackendTest.kt`, `.../timeclock/flow/TimeclockFlowViewModelTest.kt`

**Interfaces:**
- Consumes: `KioskApi.syncPeople(): KioskPeopleSync`; `toEntity()` (as `StationTcBackend` uses it).
- Produces:
  - `TcBackend.savedPeople(): List<KioskPersonRow>?` with a default body returning `null` ("no list to show while `people()` is on its way"). `SessionTcBackend` returns the people table. `StationTcBackend` keeps the default (unchanged).
  - `SessionTcBackend.people()`: `api.syncPeople()`, then the people table is replaced in one transaction (`deleteAll` + `insertAll`), returning the fresh list. Any failure other than cancellation (offline, 401/403, 5xx) returns the people table as it is and changes nothing.
  - `loadPeople()`: when no list is loaded yet and `savedPeople()` gives a non-empty list, that list is used at once (index, `rosterSize`); then `people()` replaces it. A fresh read that fails or times out after a saved list was shown leaves the state as the saved list set it (`peopleFailed` stays false). The existing `peopleRead` guard keeps an older read from landing over a newer one.

- [ ] **Step 1: Write the failing tests**
  - `SessionTcBackendTest.peopleReadTheServerAndReplaceThePhonesList`: table `[old]`, server `[a, b]` → returns `[a, b]`; table holds exactly `a, b`.
  - `SessionTcBackendTest.offlineOrRefusedKeepsThePhonesList`: server throws a network `ApiError`, then `ApiError(403, …)` → each returns `[old]`; table unchanged.
  - `SessionTcBackendTest.savedPeopleIsThePhonesListWithNoServerCall`: `"syncPeople"` not in the fake's `calls`.
  - Update `peopleComeFromTheLocalCopyAndTzRidesOnEveryStatusReadAndPunch` for the new rule (keep its `tz` assertions).
  - `TimeclockFlowViewModelTest.theSavedListIsSearchableWhileTheServerReadWaits`: saved `[Ann]`, `people()` suspended → typing "Ann" finds Ann; complete `people()` with `[Ann, Ben]` → typing "Ben" finds Ben.
  - `TimeclockFlowViewModelTest.aFailedServerReadAfterTheSavedListShowsNoError`: saved `[Ann]`, `people()` throws → `peopleFailed == false`, `rosterSize == 1`.
  - `TimeclockFlowViewModelTest.aCardForSomeoneOnlyTheServerHasIsFoundAfterReturningToEnterYourName`: saved `[Ann]`; `people()` gives `[Ann, Ben]` with Ben's badge; after the return to Enter Your Name, `onCard(benBadge)` finds Ben.

- [ ] **Step 2: Run them and see them fail.**

- [ ] **Step 3: Implement** the interfaces above; update the `TcBackend`/`SessionTcBackend` KDoc ("people from its local copy" no longer holds).

- [ ] **Step 4: Run** `SessionTcBackendTest`, `StationTcBackendTest`, `TimeclockFlowViewModelTest`, `TimeclockFlowTest`, then the full suite `./gradlew :app:testPlayDebugUnitTest` and `./gradlew :app:assembleDebug` — all pass.

- [ ] **Step 5: Add "Block 7. Last-minute workers" to the hardware script**, before "If at hand":
  1. Rolodex › + New: a test worker; Write NFC card for them on card 2; cut the server with the app's own Internet Test (Internet dial "100% Loss"); open the Timeclock tile; tap the card → "Can't reach the portal. Try again." (found in the phone's own table), not "We couldn't find that code."; Internet Test off, reopen the tile, tap the card → their name (Task 8; works on today's dev).
  2. With the Timeclock tile on Enter Your Name, change an existing worker's preferred name in the portal (not on the phone); on the phone, tap a worker's card, or type their name and tap it in the list, then tap "No, search again" on "Is this you?" so the tile comes back to Enter Your Name (or leave and reopen the tile); type the new name → found (Task 9; works on today's dev). Set the name back afterward.
  3. After the branch is merged into main (the dev API runs from main): in the portal, People › Users › "+ Add person" with only the Worker role (no login); leave the tile; Rolodex › their page → Write NFC card is on; write card 3 over worker A's badge (Overwrite); Home › Timeclock; tap card 3 → their name (Task 7).
  Never Reset app, Clear Setup or a move-password sign-in on a phone that is a Time Clock station (it deletes the fingerprint key).

- [ ] **Step 6: Commit** `fix(android): the Time Clock tile reads the server's people list each time it comes back to Enter Your Name`.
