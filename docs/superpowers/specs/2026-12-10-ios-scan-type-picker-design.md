# Scan type picker on the Scanning page (iOS) — design

Date: 2026-12-10. Short design, from main f6a318bcc. It ports the Android picker
(`2026-12-09-scan-type-picker-design.md`, merged as f6a318bcc) to the iOS kiosk app. That spec's
copy, behavior and states are binding here. This document only adds what is particular to iOS.
Jimmy approved it on 2026-12-10. His answers are marked as his; the rest are my calls, and he can
overrule any of them.

## Intent

On the Scanning page, tapping the footer's Scan item opens a picker to change the scan type. The
change goes to the server first, as Kiosk Setup's own save does, and then to the iPad or iPhone.
A crew can change its checkpoint partway through a shift without running the whole Kiosk Setup
wizard.

## Decided by Jimmy

- **iOS is the next platform** after Android. The web kiosk is separate.
- **The footer stays as it is** (2026-12-10). The iOS footer scrolls sideways and still shows
  Mode and Version ahead of Move and Site. An iPad shows Scan without scrolling. On an upright
  iPhone, Scan starts at or past the right edge, and a crew swipes the footer to reach it. Jimmy
  checked an iPad and chose to leave the footer's order alone ("A").
- From the Android round, still binding: Scanning page only, server first, reuse Kiosk Setup's
  save, no server change, and a dialog in the middle of the screen.

## Approaches

- **Picked: a card drawn by the shell, centered over a dimmed screen, on iPad and iPhone.**
- **Not picked: iOS's sheet**, which is how the app's other Android dialogs were ported (the Face
  ID offer, Test labels). It is centered on an iPad, but on an iPhone it slides up from the
  bottom, the option Jimmy turned down for Android.
- **Not picked: `.alert` and `.confirmationDialog`.** They can't show the color dots, the loading
  line, Retry, "Saving…" or the save error. A confirmation dialog is also a bottom sheet on an
  iPhone.

## What it does on iOS

- **The footer.** `footerItems(…)` takes a new flag that is true when the route on top is
  `.scan`. With the flag on, and only when the footer has a Scan item (a regular kiosk's setup),
  the Scan item's value ends in " ▾" and the whole item is one button. The footer's height
  doesn't change. With the flag off, the item is plain text as today. A Time Clock station has no
  Scan item, so nothing changes for it. The footer's order is unchanged.
- **The card** opens over the whole shell (top bar, page and footer):
  - Rounded corners, colors from `kioskPalette`, so it follows light and dark.
  - Titled "Scan type".
  - It loads `GET /kiosk/setup-options` `scan_types` each time it opens:
    - While loading: "Loading scan types…".
    - If the load fails: a red "Couldn't load the scan types." and a Retry button.
  - **The rows:** one per type, at least 48 pt tall, with the color dot and the label. The
    current type has a ✓ in the accent color.
  - The list scrolls inside the card. **Cancel** sits under the list and never scrolls away.
  - **Closing it:** tapping the dimmed screen closes the card, as Cancel does. Tapping the current
    type also closes it, with no call.
  - **Accessibility:** the card is marked modal for VoiceOver.
- **Picking another type** calls `POST /kiosk/setup` with the serial, the saved move, the saved
  site and the new scan status.
  - **While saving:** that row reads "Saving…". Every row, Cancel and the dimmed-screen tap do
    nothing until the answer comes. The top bar's "‹ Home" sits under the card, so it can't be
    tapped either.
  - **On success:** the saved setup takes the move, site, site role, scan type and label from the
    answer. Its label kind and station type stay the same. The setup state isn't touched, and no
    move data is downloaded again. The card closes. The footer and the Scanning page's header
    show the new type, since both read the saved setup.
  - **On failure:** the old type stays. A red "Couldn't change the scan type ({code}). Try
    again." shows above the list, and the rows and Cancel work again.
- **A save outlives the card.** The call and the write run in a task the card doesn't cancel.
  If the card or the Scanning page goes away mid-call, the iPad still saves what the server
  accepted. A setup cleared meanwhile (a portal Clear Setup) stays cleared: with no saved setup,
  nothing is written.
- **The card follows the page.** If the route on top stops being `.scan` (for example a Clear
  Setup redirect), the card closes. A save already sent finishes on its own.
- **The keyboard.** While the card is open:
  - The scan box stops taking focus back and lets go of it, so an iPhone's keyboard goes down.
  - When the card closes, the box takes focus back.
  - A hardware scanner's scan while the card is open isn't recorded, as while the camera is open.
- **Scans** take the scan type in force when they're made: `ScanViewModel` already reads the saved
  setup at each scan. Queued and unsent scans keep the type they were made with.

## Structure (my calls)

- `UI/Screens/Scan/ScanTypePickerModel.swift`: an `@MainActor @Observable` model holding the same
  state as Android's `ScanTypePickerUi`: options, load error, current, saving and save error, plus
  `done` (a save landed, or the current type was picked: the card closes). It has `open()`,
  `load()` and `pick(_:)`. The shell makes a new model each time the card opens.
  A load that a newer load replaced never lands.
- `UI/Screens/Scan/ScanTypeDialog.swift`: the card.
- `KioskShell` decides whether the picker shows, hosts the card as an overlay, and passes
  `scanTypePickerOpen` in the environment. `ScanScreen` reads it and gives
  `keepFocus: !camera && !pickerOpen`.
- `FakeKioskApi` gets a `submitSetupGate`, so a test can hold a save in flight.

## Not in this round

- Moving the footer's Scan item on an iPhone (Jimmy: leave the footer as it is).
- Applying a scan type changed in the portal. iOS ignores the check-in's `scan_status`, as
  Android does today.
- The web kiosk.

## Done means

- Unit tests:
  - The model: load, load failure and Retry, picking the current type, picking another type
    with success, failure keeping the old type, a second pick while saving is ignored, a setup
    cleared mid-call isn't written back, a save finishes after the model is let go, and reopening
    after a failure starts clean.
  - The footer: Scan gets " ▾" and is tappable only with the Scanning flag, and a Time Clock
    station has no Scan item.
  - A scan after a change is queued with the new type.
- The full iOS unit suite passes.
- Checked in the simulator against the dev API, on iPad and iPhone, light and dark:
  - Tap Scan and change the type.
  - The footer and header update, and a scan carries the new type.
  - The portal's kiosk page shows the new scan type.
