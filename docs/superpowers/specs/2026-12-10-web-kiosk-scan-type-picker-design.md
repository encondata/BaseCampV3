# Scan type picker on the web kiosk's Scanning page — design

Date: 2026-12-10. Short design, from main f6a318bcc. It brings the Android picker
(`2026-12-09-scan-type-picker-design.md`, merged as f6a318bcc) to the web kiosk. Jimmy's answers
are marked as his; the rest are my calls, which he approved without review ("go with your picks").

## Intent

Jimmy (2026-12-09): "if we press the scan at the bottom of the screen then we open a selector to
change the scan type". A crew's checkpoint changes partway through a shift, and Kiosk Setup's
whole wizard (plus a fresh download of the move) is too much for that.

## What the web kiosk does today

- The scan type changes in two places only:
  - Kiosk Setup, which also downloads the move again.
  - The portal's kiosk page. The kiosk takes the heartbeat's `scan_status` at its next check-in
    (every 60 s) and writes it into its saved setup (`lib/kioskConfig.ts` `applyScanType`).
- The footer reads `SCAN <type>` on every page (`layout/KioskShell.tsx`), and the Scanning page's
  title is the scan type's label.
- A laptop is different. No laptop station type has a Scanning tile, and on a laptop
  `POST /kiosk/setup` re-downloads the move and renews the station key. Without `station_type` in
  the body, the portal also turns the laptop back into a plain kiosk and drops its reader.

## Decided by Jimmy

- **Web kiosk only** (2026-12-10). A laptop's footer stays as it is, so a Label Station (laptop
  only) never gets the picker.
- From the Android round (2026-12-09), these carry over:
  - Scanning page only.
  - Server first, through Kiosk Setup's own save (`POST /kiosk/setup`), with no server change.
  - A dialog in the middle of the screen.

## Approaches

- Save. **Picked: reuse `POST /kiosk/setup`** with the saved move and site and the new key, as on
  Android. Not picked: the portal's `PATCH /devices/{id}/scan-type`, which needs
  `scanning_hardware` change and a super admin, so it is closed to the kiosk's own users.
- Picker. **Picked: the kiosk's own modal** (`.modal-scrim` / `.modal-card`, as in
  `ClearSetupModal`), sized to a short list. Not picked: a popover from the footer, which Jimmy
  ruled out on Android.

## What it does

- **The footer.** The Scan item becomes a button reading `SCAN <type> ▾` in three cases at once:
  - The page is the Scanning page (`/scan`).
  - The kiosk is a web kiosk (not a laptop).
  - The saved setup has a scan type.

  The whole item is the target, and the footer's height doesn't change. Everywhere else it stays
  plain text with no ▾.
- **No scan type, no Scan item.** A setup without a scan type (a laptop Time Clock station)
  leaves the Scan item out. Today it shows an empty `SCAN`.
- **The dialog**, titled "Scan type": rounded corners, follows light and dark, with **Cancel** in
  a footer that never scrolls.
  - **Loading.** Each opening loads `GET /kiosk/setup-options`. While loading it reads
    "Loading scan types…".
  - **Load failure.** It shows a red "Couldn't load the scan types." and a Retry button.
  - **The list.** Exactly the list web Kiosk Setup's Scan type step offers: every scan type except
    Active and any with "RFID" in its label, in the server's order.
  - **Rows.** One row per type, at least 48 px tall: the color dot, the label, and a ✓ in the
    accent color on the current type. Only the list scrolls.
  - **The current type.** Tapping it closes the dialog with no call.
  - **Saving.** Tapping another type saves it:
    - The tapped row reads "Saving…".
    - Every row and Cancel are disabled, and Escape and a click outside do nothing.
    - The call is `POST /kiosk/setup` with `{serial, initiative_id, site_id}` from the saved
      setup and the new `scan_status`.
  - **On success**, the kiosk writes the answer's move, site, site role, scan type and label into
    the saved setup and keeps everything else (label printing settings included).
    - A setup cleared in the meantime stays cleared.
    - The dialog closes, and the footer and the page title show the new type.
    - No move data is downloaded again.
  - **On failure**, the old type stays.
    - The dialog stays open with a red "Couldn't change the scan type ({code}). Try again." above
      the list.
    - The rows and Cancel work again.
  - **Closing.** Cancel, Escape and a click outside close it when nothing is saving.
- **Focus and scans.** A barcode scanner on the web acts as a keyboard.
  - When the dialog opens it takes focus itself, not a row or Cancel, so a scanner's Enter can't
    pick a type or close it.
  - A scan taken while the dialog is open is lost. Android records it with the old type instead.
  - The Scanning page's focus reclaimer already stands down while a dialog is open
    (`dialogOpen()`).
  - When the dialog closes, focus goes back to the scan box.
- **Scans afterward** take the type in force when they are taken. Queued and unsent scans keep
  the type they were taken with.

## My calls

- **The scan type list** is shared code: one helper decides the web list, used by both Kiosk Setup
  and the picker, so the two never drift apart.
- **The ✓.** If the current type isn't in the list (say the portal set an RFID type), no row shows
  a ✓, and any pick saves normally.
- **Error codes** are shown as the server sends them, with no special cases.
  - A refused local write shows as `storage_error`.
  - A network failure is `network`, from `apiFetch`.
- **The heartbeat race is left as is.** A check-in sent just before a save can land after it and
  put the old type back until the next check-in. Kiosk Setup's own save has the same gap today.
- **No close ✕ in the header.** As on Android, Cancel is the only button.
- **No new copy.** No eyebrow or description line is added: the copy is limited to the title,
  Cancel, Retry, the loading, error and Saving… lines, and the ▾.
- **A save outlives the dialog.** A save in flight finishes and writes the setup even if the
  dialog's page unmounts. The server already has the new type at that point.

## Not in this round

- The laptop (Jimmy: web only).
- iOS has its own session.

## Done means

- Kiosk web unit tests cover:
  - The list filter.
  - The save, including success, failure keeping the old type, and a setup cleared in the meantime.
  - The dialog's states: load, load failure and Retry, picking the current type, picking another
    with success and with failure, Cancel and Escape, and nothing closing while saving.
  - The footer: a button only on `/scan` on a web kiosk, plain elsewhere and on a laptop, and no
    Scan item without a scan type.
  - Focus back on the scan box after the dialog closes.
  - A scan after a change queued with the new type.
- The full kiosk suite (`npm test` in `kiosk/`) passes, and `tsc -b` is clean.
- The portal's CSS guardrails pass (rounded scrollbars, modal corners).
- Checked in the browser against the dev API:
  - Open the picker from the footer and change the type.
  - The footer and title update, and the portal's kiosk page shows the new type.
  - Both light and dark.
