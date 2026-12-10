# Android: the heartbeat's scan type reaches the phone (design)

Date: 2026-12-10. Status: approved by Jimmy. Size: a small change.

## Intent

The Android Scanning page's scan type picker (main f6a318bcc) changes the kiosk's
scan type server first. The other direction is missing: a scan type changed in the
portal (Devices › kiosk › scan type), or on another client, never reaches the
phone, because Android ignores the heartbeat reply's `scan_status`. The web kiosk
already applies it (`kiosk/src/lib/kioskConfig.ts`, `applyScanType`). This change
makes Android do the same, so the footer's `SCAN <type> ▾` and new scans follow the
server.

## Goals

- A heartbeat reply whose `scan_status` differs from the saved setup's scan type
  updates the saved selection's `scanStatus` and `scanLabel`.
- The footer and the Scanning page follow on their own (they already read the saved
  selection live).

## Non-goals

- No server change. The reply already carries `scan_status` and
  `scan_status_label` (`api/src/serversherpa/api/routes/kiosk.py`, `_scan_fields`).
- No iOS or web kiosk change.
- No notice, toast or other new copy or widget when the type changes.
- Scans already queued offline are not touched.

## Anti-goals

- A reply from a beat sent before a change made on the phone must never put the
  old type back.
- A reply must never write a setup back after a Clear Setup.
- A reply from the old server after an environment switch must never write.

## Jimmy's calls (2026-12-10)

- **Queued offline scans keep their type.** Each queued scan already stores the
  scan type it was scanned with and sends that, so nothing changes in the outbox.
  Only scans taken after the change use the new type.
- **Guard against a stale reply.** The phone notes the saved selection when a beat
  is sent and applies the reply's scan type only if the saved selection is still the
  same when the reply lands. If it changed (the picker, or Kiosk Setup, saved
  meanwhile), the reply's scan type is ignored and the next beat (within a minute)
  brings the server's value. This is sound because the phone saves server first:
  any local change finished before the beat went out was already on the server
  when the beat was answered.

## Approaches

1. **Apply it in `Heartbeat.beat()`, where the reply is handled (chosen).** That
   code already holds the `replies` lock, drops a reply from before an environment
   switch (the `epoch` check) and applies Clear Setup in a fixed order.
2. A separate poller for the device's scan type: duplicates the heartbeat's request
   and its stale-reply and environment-switch handling. Rejected.
3. Apply it on the Scanning page: misses a change that arrives while another page is
   open, and the Scanning page has no reply to read. Rejected.

## Design

- `core/model/Kiosk.kt`: `HeartbeatResult` gains `scan_status: String? = null` and
  `scan_status_label: String? = null`, at the end, with defaults, so older servers
  and existing callers still work.
- `data/heartbeat/Heartbeat.kt`, `beat()`:
  - Before sending, read the saved selection (`prefs.setupSelection.first()`).
  - In the reply handling, under `replies` and after the epoch check, after the
    Clear Setup is applied: if `scan_status` is present and not blank, run one
    `prefs.updateSetupSelection { … }` edit. The transform returns the selection
    unchanged when it differs from the one read before sending (the guard) or when
    the type and label already match; otherwise it returns a copy with
    `scanStatus = scan_status` and `scanLabel = scan_status_label` (blank or missing
    label: the key stands in, as on the web).
  - With no saved selection (never set up, or cleared by this same reply)
    `updateSetupSelection` writes nothing.
  - A failure writing the scan type never stops the rest of the reply (registration,
    the Clear Setup announcement and its re-beat): it is caught on its own, and the
    next beat tries again.
  - The class comment mentions the scan type.

## Left to the builder

- Exact placement inside the locked block and the helper's name, as long as the
  order above holds (epoch check, Clear Setup, then scan type) and a failure there
  can't skip the Clear Setup announcement.
- Tests in `HeartbeatTest`: a different type applies (other fields kept); the same
  type, a null and a blank `scan_status` change nothing; a missing label falls back
  to the key; no saved setup stays empty; a selection changed while a beat is in
  flight is not overwritten; a reply after `stopAndDropReplies` writes no scan type;
  a Clear Setup and a scan type in one reply leave the setup cleared.

## Done

- The full Android unit suite passes.
- On the Pixel: the scan type changed on the server (`PATCH /devices/{id}/scan-type`
  with a dev login, as the portal does) shows in the Scanning page footer within a
  minute. The app is launched with `am start` (never `monkey`); no device settings
  change.
