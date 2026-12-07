# Clear setup on Kiosk Setup (Android) — design

Date: 2026-12-07. Short design: Jimmy said "dive in" (2026-12-07), so the calls below are mine,
made from the recon of main 4e6fbbd82, and he can overrule any of them.

## Intent

Jimmy: "on kiosk setup the ability to clear a kiosk setup without having to perform a full setup".

Today the Kiosk Setup summary offers only "Change setup" and "Go to home". "Change setup" runs the
whole wizard and ends in a new setup, never in "not set up", and a Regular setup needs an active
move. It is also the only way out that tells the server. Every other way (Settings › Developer ›
Reset app, the portal's Clear Setup, a move-password sign-in for another move) clears the phone
only, so the server keeps marking it a station (`devices.station_type`, plus the move, site and
scan type). While it does, push and "This is my phone" stay refused (`not_personal_device`), the
portal still shows the old setup, and on a server older than main 4e6fbbd82 the phone's next
sign-in page deletes its fingerprint key for good.

## What it does

- **A "Clear setup" button** on the Kiosk Setup summary (Regular and Time Clock alike), between
  "Change setup" and "Go to home". It shows only when a setup is saved (the summary).
- **A confirm dialog** first (Material `AlertDialog`, as Reset app's):
  - title "Clear setup?"
  - text "This kiosk goes back to not set up: its move, site and scan type are cleared, and a
    Time Clock station stops being one. Unsent scans, your sign-in and fingerprint sign-in stay."
  - buttons "Cancel" and "Clear setup" (red, as Reset app's).
- **Server first.** A new `POST /kiosk/setup/clear` clears the device row; only when it answers
  does the phone clear its own setup. If it fails (offline, an error, or an older server without
  the route), the phone changes nothing and shows "Couldn't clear the kiosk setup ({code}). Try
  again." The button reads "Clearing…" and is disabled while the call is in flight.
- **On success** the phone drops the station key, then the setup (`prefs.clearSetup()`: selection
  gone, state INCOMPLETE), dismisses any "An administrator cleared…" banner, turns the Internet
  Test off as a dropped setup does, and goes Home. Home's features then lead to Kiosk Setup
  through the setup gate, as after Reset app.

## Server: `POST /kiosk/setup/clear`

- Body `{serial}`. Auth `require_kiosk_data()` (as `POST /kiosk/setup`); a move-password session
  may clear only a setup on its own move (`_require_move(actor, device.current_initiative_id)`,
  so never a no-move Time Clock station). Unknown serial or a non-kiosk: 404 `device_not_found`.
  Not read-only exempt: read-only mode answers 423, as setup does.
- Writes, as the Regular branch of `POST /kiosk/setup` does for a former station:
  `station_keys.revoke(..., reason="setup_cleared")`; `station_type`, the `rfid_reader_*` fields
  and `rfid_paired_at` to None; `current_initiative_id`, `site_id`, `scan_status` to None;
  `updated_at`.
- Closes a pending portal Clear Setup (`setup_clear_*` to None, audited `setup_cleared` with
  `"source": "kiosk"`), so the next heartbeat doesn't apply it again with the admin banner.
- Audits `kiosk_setup_cleared` with the "from" values of every field it changed; nothing
  changed (already clear) is a quiet 200 with no audit.
- Leaves `personal_person_id`, fingerprint keys and `config` alone.
- Answers 200 `{device_id}`.

## My calls

- Android only in this round (where Jimmy hit it). The server route is platform-free.
- Who may press it: anyone who can open Kiosk Setup (as "Change setup").
- The person stays signed in. Unsent scans (outbox rows carry their own move), the fingerprint
  key, label and printer settings, environment and identity stay.
- Downloaded move data stays, as after the portal's Clear Setup (the setup gate keeps it unused;
  the next setup's sync replaces it).
- Lands on Home (as Reset app), not on the wizard's first step, which has no way Home.
- Same-round fix: `AppContainer.biometric`'s `stationKeyPresent` reads the station key with the
  raw API URL, but keys are stored under `KioskConfig.originOf(...)`, so the read deletes the key
  (on a phone holding a key with no saved setup) and the bare-key rule never fires. It reads by
  origin, as `StationStatus` does.

## Not in this

iOS, the web kiosk and the laptop (the route is ready for them; a laptop is always a station and
holds edge state); the portal's Clear Setup leaving the server's move, site and station type in
place (its ack can't simply clear them: a person may finish a new setup before the ack lands);
Settings › Developer › Reset app becoming server-aware.

## Testing

- API: a Time Clock station with its key cleared (type, key, move, site, scan type gone; the old
  key refused; audit); a Regular kiosk cleared; already clear is a quiet 200; move-password
  sessions (own move ok, another move or no move 403 `move_locked`); a pending portal clear
  closed; 404; 423 in read-only mode; personal assignment untouched, and the cleared phone's
  assigned person gets the fingerprint card again (it's no longer a shared station).
- Android: the button on both summaries; the dialog; Cancel changes nothing; success clears the
  key then the setup and goes Home; a failure (including an older server's 404) keeps the setup
  and shows the error; no double call on a double tap; the origin fix.
- Hardware, on the Pixel as a signed-in Time Clock station: Kiosk Setup › Clear setup › Clear
  setup → Home, no longer a station; the portal's device page shows no move, site or Time Clock;
  sign out → the sign-in page shows the fingerprint card as on a personal phone.
