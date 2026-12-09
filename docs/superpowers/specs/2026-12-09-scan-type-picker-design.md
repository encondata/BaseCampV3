# Scan type picker on the Scanning page (Android) — design

Date: 2026-12-09. Short design, from main dc8b0507b. Jimmy's answers are marked as his; the rest
are my calls, and he can overrule any of them.

## Intent

Jimmy: "I'd like to expand and add a scan type selector to the scanning page. if we press the scan
at the bottom of the screen then we open a selector to change the scan type".

Today the scan type changes only through Kiosk Setup's "Change setup": kiosk type, move, site,
scan type, labels, and then a fresh download of the move's data. My reading of the why (not his
words): a crew's checkpoint changes partway through a shift, and the whole wizard is too much for
that.

## Decided by Jimmy (2026-12-09)

- **Android first.** iOS and the web kiosk get it later, each in its own round.
- **Scanning page only.** Elsewhere the footer's Scan item stays plain text, as today.
- **Server first, like Kiosk Setup.** The phone changes its scan type only once the server has it,
  so the portal's kiosk page shows the new type at once. With no connection, an error shows and
  the old type stays.
- **Reuse Kiosk Setup's save.** No server change.
- **A dialog in the middle of the screen.**

## Approaches

- Server save. **Picked: reuse `POST /kiosk/setup`**, sending the saved move and site with the new
  scan type. It works with every server already running and validates exactly as Kiosk Setup
  does. The cost: the kiosk's audit history records it as `kiosk_setup`, not as a scan type
  change. Not picked: a new scan-type-only route (like the portal's
  `PATCH /devices/{id}/scan-type`). Its history would be cleaner, but it needs an API change, tests
  and a deploy first, and an older server would refuse it.
- Picker. **Picked: a dialog in the middle of the screen.** Not picked: a sheet sliding up from the
  footer, or Kiosk Setup opened at its scan-type step (that leaves the Scanning page and then
  asks the labels question too).

## What it does

- **The footer.** On the Scanning page, when the footer shows Scan (a regular kiosk's setup with
  a scan type), the Scan item is tappable and its value ends in " ▾": `SCAN Packed ▾`. The whole
  item is the tap target; the footer's height doesn't change. On every other page it is plain
  text with no ▾, as today.
- **The dialog** (Material `AlertDialog`, rounded corners, follows light/dark), titled
  "Scan type":
  - It loads the list from `GET /kiosk/setup-options` (`scan_types`: every active asset status,
    in Kiosk Setup's order, with its color) each time it opens. While loading it reads
    "Loading scan types…". If the load fails it shows a red "Couldn't load the scan types." with
    Retry, as Kiosk Setup does.
  - One compact row per type, at least 48 dp tall: the color dot and the label. The current type's
    row is marked with a ✓ in the accent color. The list scrolls inside the dialog, and the
    dialog's **Cancel** button never scrolls away.
  - Tapping the current type closes the dialog with no call.
  - Tapping another type saves it. That row reads "Saving…". Every row and Cancel are disabled,
    and Back and a tap outside do nothing. The call is `POST /kiosk/setup` with
    `{serial, initiative_id, site_id}` from the saved setup and the new `scan_status`.
    - **On success** the phone saves the setup from the answer: move, site, site role, the scan
      type and its label. The label kind is kept. The dialog closes, and the footer and the page
      header show the new type. No move data is downloaded again (same move).
    - **On failure** the old type stays. The dialog stays open with a red "Couldn't change the scan
      type ({code}). Try again.", and the rows and Cancel work again.
- **Scans.** Each scan takes the type in force when it is taken. Queued and unsent scans keep the
  type they were taken with. A scan that arrives while the dialog is open (DataWedge, the sled)
  records the current type until the save lands. While the dialog is open, the scan box stops
  pulling focus back to itself, as it already does while the camera is open.

## My calls

- **Time Clock station:** its setup has no scan type, so its footer has no Scan item. There is
  nothing to tap and nothing changes.
- **Move-password session:** works like any other sign-in. The server already lets that session
  set up its own move with any scan type.
- **Who:** anyone signed in on the Scanning page, the same people who can run Kiosk Setup.
- **Error codes:** whatever the server answers is shown as `{code}`, with no special cases. These
  include `bad_initiative` (the move has ended), `bad_site` (the site is no longer on the move),
  `bad_scan_status` and `forbidden`. Kiosk Setup remains the way to fix a stale setup.
- **An RFID sweep running during the change:** its tags take the type in force when the sweep ends
  (the scanning page already reads the setup at that point).
- **Copy** is limited to the dialog's title and button, its loading, error and Saving… lines, and
  the ▾. Nothing else is added.

## Not in this round

- iOS and the web kiosk (Jimmy: later).
- Android applying a scan type changed in the portal. The server sends `scan_status` on every
  check-in and the web kiosk applies it; the Android app ignores it today. This is a separate
  follow-up.

## Done means

- Unit tests:
  - The picker's state: load, load failure and Retry, picking the current type, picking another
    with success, failure keeping the old type, and Cancel.
  - The Scan item is tappable only on the Scanning page.
  - A scan after a change is queued with the new type.
- The full Android unit suite passes.
- Checked on Jimmy's Pixel against the dev API:
  - Tap Scan in the footer and change the type.
  - Scan an asset. The portal's scan shows the new status, and the portal's kiosk page shows the
    new scan type.
  - The unit tests cover a failed save. The phone's settings, such as airplane mode, are never
    changed to cause one.
