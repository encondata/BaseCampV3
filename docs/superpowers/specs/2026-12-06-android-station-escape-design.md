# Android: leaving a Time Clock station signs in like anywhere else and opens the full Home

Date: 2026-12-06. Platform: the Android kiosk app (play and direct flavors) and the API's
biometric checks. iOS follows in its own round with the same design. The web kiosk is not touched.

## Why

On the NFC hardware check Jimmy set his Pixel up as a Time Clock station. To get back out he had
to type his username and password (his fingerprint wasn't offered), and once signed in, Home
showed only Time Clock, Kiosk Setup, Troubleshooting and Settings: no Rolodex. His words:

> "that is a severe bug as I had to enter a UN/PW to escape the timeclock screen and couldn't use
> my fingerprint. escaping from the timeclock screen should use the same full login methods
> available at initial login and should show full options. a user never would have figured this
> out and it would have caused downtime"

What the code does today:

- Signed out, a station rests on Welcome; Welcome's gear opens the ordinary sign-in screen
  (`StationWelcomeHost.kt:60`). That screen already offers every method the first sign-in has
  (password, Link with phone, Move password by QR or sled), plus "Back to the time clock" and a
  60 s return to Welcome. Fingerprint is the one missing.
- Fingerprint is blocked twice. The app: `BiometricSignIn.sharedStation()` is true for any saved
  station type or a stored station key, and stops the card, the sign-in, the enroll offer and
  Turn on (`BiometricSignIn.kt:133, 173-177, 238, 279-283, 348-356`). The server:
  `biometric.shared_station()` (`api/src/serversherpa/services/biometric.py:310-314`) refuses
  the card (404 `no_biometric`), the sign-in (403 `not_personal_device`) and enroll. The rule is
  from the fingerprint build's own review notes ("never personal, on any layer",
  `docs/superpowers/specs/2026-10-23-kiosk-biometric-sign-in-design.md:133, 178`), not from
  Jimmy, who decided only "personal devices only, set by an admin in the portal".
- Home on a station is `homeFeatures("timeclock")`, four fixed tiles for everyone
  (`core/features/Features.kt:52-53`). That list was the Time Clock station spec author's call,
  flagged for Jimmy (`2026-10-20-kiosk-timeclock-station-design.md:254-255`), never chosen by him.
- A Time Clock station never has a scan type and never runs the move sync; its setup may or may
  not name a move.
- Nothing returns a signed-in station to Welcome (`StationIdleReturn` runs only signed out), so a
  person who signs in and walks away leaves workers unable to clock in.
- A trap that exists today: Reset app, the portal's Clear Setup or a move-password sign-in clears
  the phone's station setup but not the server's station mark. At the next sign-in page the
  phone asks for its fingerprint card, the server answers `no_biometric`, and the phone deletes
  its fingerprint key for good (`BiometricSignIn.kt:245-252, 404-407`).

## What it does

### 1. Fingerprint on a Time Clock station's sign-in page

- The sign-in page reached from Welcome's gear shows the same fingerprint card as a first sign-in
  ("Sign in as <name>" with the photo), and the fingerprint prompt opens by itself, exactly as on
  a personal phone (Jimmy: "Same as first sign-in"). It is offered only for the person the phone
  is assigned to in the portal, as today; anyone who taps the gear sees that person's card.
- Server: a Time Clock station no longer counts as shared for the card challenge and the
  fingerprint sign-in. A new check next to `shared_station()`, true only for a shared device that
  is not a Time Clock station, guards `/challenge` and `/sign-in`. A Time Clock station always
  also holds a station key, so the check must allow `station_type == "timeclock"` with a
  `station_key_hash` present. Label, RFID and Dock stations, and a station key with no type, stay
  refused. `shared_station()` itself is unchanged, so everything else that uses it keeps its rule.
- App: the card and the sign-in are allowed on a Time Clock station; Label/RFID/Dock station
  types and a bare station key stay blocked.
- The 60 s return to Welcome keeps running while the fingerprint prompt is open, so a prompt that
  opened for someone who tapped the gear and walked away closes after 60 s and the station is back
  on Welcome, as today (leaving the page cancels the prompt). It pauses only while the server is
  answering a fingerprint that already matched, so a sign-in under way is never cut off.
- An older server can't delete the key: on a Time Clock station, a `no_biometric` or
  `not_personal_device` answer means "no card" or "not allowed here", and never deletes the
  phone's fingerprint key. This also closes today's key-loss trap for Time Clock stations once
  the server change is live.

### 2. The full Home after signing in on a Time Clock station

Jimmy chose "Full Home, 3 tiles explained":

- Home shows the Time Clock tile first, then every tile a regular kiosk shows, in the regular
  order: the Rolodex and Notifications for admins (before Troubleshooting, as today), then
  Troubleshooting and Settings. The regular "Timeclock" tile is left off: it would clock in on the
  signed-in person's own account, not the station's.
- Scanning, RFID Enroll and Label Printing show grayed out, with the line
  "This phone is a Time Clock station. Set it up as a regular kiosk to scan." A station never has
  a scan type and never runs the move sync (even when its setup names a move), so they can't work
  there. Their routes bounce the same way (SetupGate uses the same availability rule as Home).
  Printer Setup is the one exception: it shares Label Printing's route but stays open at a
  station when opened from Settings › Troubleshooting, as before this round, since a setup
  choice hides nothing in Settings and it needs no scan type (ruling R11, 2026-12-07).
- Asset Lookup, Containers and Trucks behave as on a regular kiosk. Containers and Trucks are
  placeholders today. Asset Lookup stays live: online it asks the server, which answers an admin
  with no move; a non-admin finds what any kiosk without that move would.
- The Time Clock tile works as today: it issues the station key if needed, signs the person out
  and returns the station to Welcome.

### 3. A signed-in station goes back to the time clock by itself

Jimmy: "Yes, after 5 minutes". While someone is signed in on a Time Clock station, 5 minutes with
no touch and no scan signs them out and returns the station to Welcome, the same as the Time Clock
tile does. Any touch or scan restarts the 5 minutes. Nothing is shown before it happens. If the
station key is missing and can't be issued at that moment (offline, or the portal refuses), the
person is signed out anyway: Welcome then shows its existing missing-key state and keeps trying,
rather than leaving someone's session open on the station.

The count outlives the screen (amended 2026-12-07, final review): it is kept by the app, not by
the screen, so a station whose screen is closed and opened again while someone is signed in
counts on from the last touch, key or scan, and signs the person out at once if the 5 minutes
have passed. When the app itself starts again (after a restart or the phone killing it), a Time
Clock station never resumes the session it finds: the person is signed out before anything is
shown, and if the server can't be reached the session is dropped on the phone. So a crash or a
restart during use at a station signs the person out, the safe way round; keeping it would mean
storing the count across restarts on the wall clock.

NFC cards count too (amended 2026-12-07): in the Rolodex's Write NFC card dialog, a card held to
the phone, a press of the dialog's buttons and Back restart the 5 minutes. The dialog is its own window,
so the station never sees a touch on it, and its cards go straight to the card writer rather than
through the scan path: the dialog notes both itself.

### 4. The portal's device page tells the truth

Today the portal's kiosk device page treats every station as "Shared station" that can't be a
personal device, and hides the fingerprint status and "Forget fingerprint". Once a Time Clock
station signs its assigned person in by fingerprint, that page must show the assignment and the
fingerprint status and offer "Forget fingerprint", as it does for a personal phone, so an admin
can cut fingerprint sign-in without clearing the phone. A new assignment on a phone that is
already a station is still refused (see My calls). The API's device detail gets a field for this;
`shared_station` keeps its meaning for push and assignment.

## Approaches considered

1. **Allow fingerprint sign-in on Time Clock stations only, server and app (chosen).** Meets
   Jimmy's words with the smallest change to the security rule: the phone must still be assigned
   in the portal to the person, enroll stays as it is (superseded 2026-12-07: see Revision), and
   the other station types keep the rule.
2. **Leave stations blocked; sign in by password, then offer fingerprint after leaving the
   station.** Doesn't meet "the same full login methods available at initial login".
3. **Drop the station rule for every station type.** Label, RFID and Dock stations are laptops
   with no fingerprint sign-in, so it changes nothing useful and widens the rule for nothing.

## My calls (Jimmy can overrule any)

- ~~**Enroll stays off at stations.**~~ Overruled by Jimmy on 2026-12-07: a Time Clock station
  offers "Turn on" to its assigned person after a password sign-in (see "Revision: Turn on at a
  Time Clock station" below). Label, RFID and Dock stations and a bare station key stay off.
- **The portal still refuses to assign a phone that is already a station** as someone's personal
  phone. A phone assigned first and then set up as a station (Jimmy's Pixel) works.
- **Push alerts stay off on stations** (delivery and registration unchanged).
- **Non-admins signed in at a station** get the same full Home, without the admin tiles.
- **Scans count as activity** for the 5 minutes, so a person using Asset Lookup with a sled isn't
  signed out mid-use.
- **The server change ships first.** The dev API runs from the main checkout, so it goes live on
  dev only when this branch is merged into main (Jimmy's OK). Until then the app's guard keeps the
  key safe and the card simply doesn't show at the station.

- **The portal change is part of this round** (the device page above), though the round is
  otherwise Android: without it an admin couldn't see or forget a fingerprint that now works.
- **A prompt nobody answers closes with the 60 s return**, as today, rather than pausing it.
- **Ruling R6 (2026-12-06): fingerprint at a Time Clock station is Jimmy's explicit choice**
  ("Same as first sign-in"). It still needs the portal's assignment to that person, a key made on
  that phone by that person's password sign-in, and a fingerprint the phone accepts. Residual
  risk: any fingerprint already enrolled in the phone's Android settings when the key is made can
  unlock it (true of a personal phone too; a fingerprint added later drops the key); the portal's
  Forget fingerprint cuts it off. Since 2026-12-07 it covers enroll there too (see Revision).

## Testing

- API (pytest): the card challenge and the sign-in work on a Time Clock station that holds a
  station key and is assigned to the person; enroll there is still refused (superseded
  2026-12-07: see Revision); Label/RFID stations and a bare station key are still refused;
  `test_kiosk_biometric_api.py:521-541` changes for the Time Clock case only. Push and the portal
  assignment tests are unchanged.
- Android (Robolectric): the card and the auto prompt on a Time Clock station's sign-in page; no
  card on a Label/RFID station or with a bare key; a `no_biometric` answer on a Time Clock
  station keeps the key; the 60 s return keeps running while the prompt is open and waits while
  a matched fingerprint is checked; Home's list and the three grayed tiles with their line; the
  routes bounce; the 5-minute signed-in return, reset by a touch and by a scan. Tests that pin
  today's behavior change: `FeaturesTest`, `StationModeTest.stationHomeShowsFourTiles`,
  `BiometricSignInTest`, `BiometricLoginTest`.
- Portal (vitest): a Time Clock station with an assignment and a key shows the fingerprint status
  and "Forget fingerprint"; Label/RFID stations still show "Shared station".
- Hardware, on the Pixel (assigned to Jimmy, with his fingerprint key): set up as a Time Clock
  station; tap the gear; the fingerprint prompt opens and signs him in; Home shows the full list
  with the three grayed tiles and the line; leave it for 5 minutes and it returns to Welcome.

## Spec lines this changes

- `2026-10-23-kiosk-biometric-sign-in-design.md:133, 178`: Time Clock stations may show the card
  and sign in; enroll (superseded 2026-12-07: see Revision) and the other station types unchanged.
- `2026-10-20-kiosk-timeclock-station-design.md:249-255, 558-562`: Home after signing in at a
  station, and the signed-in return.
- `2026-10-22-kiosk-rolodex-design.md:26`: station Homes now include the Rolodex for admins.

## Not in this

iOS (the same design in its own round, including its `.timeclock` tile-id clash), the web kiosk's
station tiles, enroll at stations other than a Time Clock one (see the revision below), push alerts
on stations, and hiding "Forget this device" at a signed-out station.

## Revision: Turn on at a Time Clock station (2026-12-07)

### Why

A Time Clock station's fingerprint key goes away whenever the person's password is changed or
reset (every password-setting path revokes their keys), and when a fingerprint is added in
Android's settings. With enroll off at stations, the only way back was to set the phone up as a
regular kiosk, sign in by password, accept the offer, and set Time Clock up again: the kind of
dead end Jimmy's "a user never would have figured this out" was about. Password sign-in from the
gear keeps working meanwhile.

Jimmy's choice (2026-12-07): "Offer Turn on at the station". After the assigned person signs in by
password at the station, they get the same fingerprint offer as on a regular phone. Other station
types and other people still can't.

### What it does

- **Server.** `/kiosk/biometric/enroll-challenge` and `/kiosk/biometric/enroll` accept a Time Clock
  station by the same rule as the card and the sign-in (`biometric.refuses_sign_in`): a Label, RFID
  or Dock station, or a station key with no type, is still refused with `not_personal_device`.
  Everything else enroll already requires stays: a kiosk password sign-in inside the 10-minute
  enroll window on this serial, not locked to a move, the phone assigned to this person in the
  portal, not a move identity, and the phone's platform. Push and the portal's assignment keep
  `shared_station()` unchanged.
- **App.** The offer after a password sign-in ("Use fingerprint or face…" with Turn on) and Turn on
  itself use the card's station rule: allowed on a Time Clock station, still blocked on any other
  station type and on a bare station key, and "not now" when the setup can't be read. Nothing else
  about the offer changes: it shows once after the password sign-in, only when the server's
  enroll-challenge answers (so only for the assigned person), and a live key already on the phone
  for that person is renewed by the sign-in rather than offered again. A key the server no longer
  has is offered again; on a Time Clock station it stays on the phone until Turn on replaces it,
  since a refusal there never deletes it (section 1).
- **At the station.** The person taps the gear, signs in by password, gets the offer, and turns it
  on. From then on the gear's sign-in page shows their card and opens the prompt by itself. The
  5-minute return and the Time Clock tile still sign them out, and close an open offer as they
  start; signing out closes it anywhere.
- **No new copy.** The offer, its messages and the README's steps reuse what a regular phone shows.

### Risk

The residual risk recorded as ruling R6 (My calls) applies to enrolling here too: any fingerprint
already enrolled in the phone's Android settings when the key is made can unlock it, as on a
personal phone; a fingerprint added later drops the key. The portal's Forget fingerprint cuts it
off.

### Testing

- API: on a Time Clock station set up through POST /kiosk/setup and given its station key,
  enroll-challenge and enroll work for the assigned person, and the new key then signs in; a Label,
  RFID or Dock station and a bare key are still refused; a Time Clock station assigned to someone
  else, or to nobody, refuses enroll.
- Android: the offer and Turn on on a Time Clock station; neither on a Label station or with a bare
  key; the offer sheet after a password sign-in at a station; a key the server refused stays at a
  station until Turn on replaces it; the Time Clock tile and the 5-minute return close an open
  offer as they start.
- Hardware, on the Pixel as a Time Clock station, once this revision's server change is live on
  the dev API (after Jimmy OKs its merge into main). Start with no live key: if Settings › This
  Kiosk shows fingerprint sign-in On, use Forget this device there, or Forget fingerprint on the
  portal's device page (a live key is renewed by the password sign-in, so no offer shows). Then:
  gear › password sign-in › the offer › Turn on › the Time Clock tile › gear › the card and the
  prompt sign him in.

### Not in this

iOS (its station round), and any change to push, the portal's assignment rule, or other station
types.
