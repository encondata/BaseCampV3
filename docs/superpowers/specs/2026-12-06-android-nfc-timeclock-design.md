# Android: NFC badge tap on the Time Clock, and Write NFC card in the Rolodex

Date: 2026-12-06. Platform: the Android kiosk app's main build (play and direct flavors). iOS, the
web kiosk, the portal and the API are not touched.

## Why

Jimmy first asked for NFC sign-in. That was dropped: the badge UUID isn't a secret, kiosk sign-ins
skip two-factor, and a plain NFC tag can be copied. Identity alone is already what a badge QR does
on the Time Clock, so the tap moves there. His words: "move it to the timeclock so a tap acts to
enter a workers name and pull up the clock in clock out with worker avatar page". For writing the
cards he picked a Rolodex button ("rolodex button, go ahead").

## What it does

**Time Clock tap.** While the Time Clock is on screen (a signed-in kiosk's Timeclock tile, and the
signed-out Time Clock station), tapping an NFC card on the phone does exactly what scanning a badge
QR does today:

- It is taken on Welcome and on Enter Your Name only, and never while a lookup is in flight
  (`TimeclockFlowViewModel.onScan`'s existing rules).
- A card naming a person (matched by `matchPersonExact`, as a QR is) goes to "Is this you?" with the
  worker's photo, then Clock In / Clock Out.
- A card nobody owns, or a card with no ServerSherpa badge on it (a blank card, a bank card, a
  sticker with a link), gets the same red flash, not-found sound and "We couldn't find that code."
  as a stranger's QR.
- The app holds the phone's NFC in reader mode only while the Time Clock is on screen and the app is
  in front, so a tap there never opens Google Wallet or another app. Every other screen is
  unchanged.
- The Welcome copy ("Scan Your QR Code" / "Scan your code with the reader") is not changed. New
  "tap" wording only with Jimmy's OK.
- Nothing new shows when the phone has no NFC (the MC2200) or has NFC turned off: the Time Clock
  works by QR and name as today.

**Write NFC card (Rolodex).** The Rolodex is already admin-only. On a worker's page, a "Write NFC
card" button beside Edit opens a dialog that writes that worker's badge to a card:

- Shown only on phones with NFC hardware.
- Needs no Kiosk Setup (revised 2026-12-06, see "Revision: no Kiosk Setup needed" below). The
  badge comes from the phone's people list when the worker is on it, which works offline;
  otherwise from the server's people list, which needs only the signed-in admin.
- Disabled, with a line saying why, when neither has the worker's badge (offline, and the
  phone's people list doesn't have them): "This worker's badge isn't on this phone yet. Connect to
  the internet, then try again." Not gated on Edit's rules: writing a card changes nothing on the
  worker's record.
- The dialog walks through: hold a card to the phone; the card is checked; it is written and read
  back; "Card written" with Done. Cancel at any point.
- NFC turned off: the dialog says so and offers "Open NFC settings", which only opens the phone's
  own NFC settings page; the app never turns NFC on itself. When the admin comes back with NFC on,
  the dialog moves on to "Hold a card…".
- Before overwriting, it asks. A card that holds another worker's badge: "This card is <Name>'s
  badge. Write <Worker>'s badge over it?" A card that holds anything else: "This card already has
  other data on it. Replace it with <Worker>'s badge?" After Overwrite, the admin holds the same card
  again (checked by the card's hardware id) and it is written. A card that already holds this
  worker's badge is reported as done without writing.
- Never locks a card (it stays rewritable) and never formats anything but a blank NTAG/Ultralight
  card. Other card types are refused with a message.

## Revision: no Kiosk Setup needed (2026-12-06)

On the hardware check Jimmy found the gap: the Rolodex tile is always on (it shows before Kiosk
Setup), and it is where cards get written, but the first build took the badge only from the
people list that Kiosk Setup's sync fills. His words: "the rolodex is always visible and that is
where I can write a tag so lets make sure that that doesn't require a setup kiosk".

- The badge for the open worker comes from the phone's people list first (offline, as before).
  When the worker isn't on it, the Rolodex reads the server's people list (`GET
  /kiosk/sync/people`, the same list Kiosk Setup syncs). That endpoint needs only `kiosk:view`,
  not a move, so it works on a phone that was never set up. No API change.
- The server list is held in memory for the Rolodex visit only. It is never written to the
  phone's people table: that table belongs to the move sync, which replaces it as a whole.
- The same lists name a card's owner for the overwrite question ("This card is <Name>'s badge.
  Write <Worker>'s badge over it?"), so that question works without Kiosk Setup too.
- A worker just made with + New gets their badge from the server at once, instead of waiting
  for the next sync.
- The reason line under a disabled button changes from "Sync from Kiosk Setup, then try again."
  to "Connect to the internet, then try again." (my wording; Jimmy can change it).
- The Time Clock still needs Kiosk Setup: it clocks people in and out of a move.

## Revision: last-minute workers (2026-12-06)

During the hardware check Jimmy found: "if we get a last minute addition to a move worker list
but the worker isn't added to the move then we can't scan a card but I can type in the name".
Three things cause it. A person given only the worker role in the portal (no worker profile, no
login) is in the Rolodex but never in the kiosks' people list. A worker added or edited in the
phone's Rolodex goes into the phone's people table with no badge. And a signed-in kiosk's Time
Clock reads only the people list Kiosk Setup last synced. Typing a name can still find someone
whose card can't. Jimmy chose three fixes:

- **Kiosk list has every worker.** The kiosks' people list (`GET /kiosk/sync/people`, and the
  station's `GET /kiosk/station/sync/people`, which share one query) also lists everyone with an
  active worker role, as the Rolodex does, not only people with a worker profile or a login. Such
  a person comes with `is_worker: true`. Archived people and a move's hidden kiosk identity stay
  out, and each person appears once. This is a server change: it reaches the dev portal when the
  branch is merged into main.
- **Rolodex keeps the badge.** A worker added with + New or edited in the phone's Rolodex goes
  into the phone's people table with their badge and RFID tag, taken from the server's people
  list the Rolodex already reads, so their card works on the Time Clock at once, offline too.
  The Rolodex fills only that one worker's row, and never replaces a badge or tag the row already
  has. This amends the revision above: the server list is still never copied into the table as a
  whole.
- **Time Clock refreshes.** On a signed-in kiosk the Time Clock tile reads the server's people
  list when it opens and each time it comes back to Enter Your Name, and replaces the phone's people table
  with it, as a Time Clock station already does. The list the phone already has is used at once
  while the read is on its way. Offline, or when the read fails, the phone keeps its list and
  shows nothing new. A card, code or name that finds nobody (on the tile or a station) also
  starts a read when none is on its way, so trying again finds someone added since; the miss
  itself shows as before (my call, closing review; Jimmy can change it).

Not chosen: making the portal's Add person create a worker profile. iOS has the same Rolodex gap
and gets its own round.

## Approaches considered

1. **The person's existing `badge_uid` on the card, as an NDEF Text record (chosen).** The same
   UUID the badge QR carries, so the tap reuses the QR path end to end: no API change, no new
   field, works offline on a station. Copyable, but so is the QR, and the Time Clock only uses it to
   say who you are.
2. **A separate random card secret per person, stored on the server.** Only worth it for sign-in,
   which was dropped. Needs a migration, an API, sync changes and iOS work.
3. **NTAG 424 DNA cards with SUN (cryptographic, uncopyable).** Also a sign-in answer: costs more
   per card, needs key management on the server, and the Time Clock doesn't need it.

## My calls (Jimmy can overrule any)

- **Card format:** one NDEF Text record, language "en", UTF-8, holding the badge UUID in lowercase.
  No Android Application Record, so a tap on a phone without the app doesn't send anyone to the
  Play Store. Reading takes the first Text record's text and passes it to `onScan`.
- **Reader mode:** `NfcAdapter.enableReaderMode` with NFC-A, B, F and V, the platform's NFC sound
  off, while the screen is resumed; off on pause. The Time Clock plays its own good / not-found
  sounds and flashes, as for a QR. The writer plays the app's good sound on "Card written" and the
  not-found sound on a failure.
- **Time Clock route:** NFC reads go straight to the Time Clock view model's `onScan`, not onto the
  shared ScanBus, so no other screen can ever receive one.
- **Writer checks, in order:** card read-only → "This card is locked and can't be written."; too
  small → "This card is too small for a badge."; not NDEF and not a blank NTAG/Ultralight →
  "This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card."; the write or
  read-back fails or the card leaves the phone → "Couldn't write the card. Hold it still against the
  phone and try again." (the dialog stays open for another try).
- **Where the button sits:** a MiniButton "Write NFC card" left of Edit in the page header, on the
  phone layout and the tablet split view.

## Testing

- Unit tests (Robolectric, JVM): the Text record encode/decode; the writer's decision table (blank,
  same worker, other worker, foreign data, locked, too small, unsupported, write failure, read-back
  mismatch, confirm-then-same-card, confirm-then-different-card); the Time Clock forwarding a read
  to `onScan` only on Welcome and Enter Your Name; the button's shown / hidden / disabled states;
  the NFC-off dialog state. The phone's NFC hardware sits behind an interface so tests use a fake.
- Hardware, on Jimmy's Pixel with blank NTAG21x cards: write a card from the Rolodex; overwrite
  with confirm; tap it on the Time Clock tile and on a Time Clock station; tap a bank card and a
  blank card (red not found); NFC off then on; confirm a tap outside the Time Clock behaves as
  before.

## Not in this

iOS (Core NFC needs a different session model and an entitlement), the web kiosk (Web NFC is
Chrome-Android only), sign-in by card, reading the card's hardware UID as an identity, locking
cards, and RFID Enroll reading NFC.
