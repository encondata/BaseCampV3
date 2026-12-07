# Android kiosk: NFC badge cards hardware script

Run with Jimmy on his Pixel, on `main` (`android-nfc-timeclock` and `android-station-escape` are both merged). One row per step: mark Pass or Fail, and write what was seen in Notes.

Source: the Testing section of `docs/superpowers/specs/2026-12-06-android-nfc-timeclock-design.md`, and its "Revision: last-minute workers" (Block 7). Text in "quotes" is screen text copied exactly from the app. `<A>` and `<B>` are the display names of the two test workers.

## Before you start

- A debug build of this branch on the Pixel, signed in with a login that has the developer role as well as admin (step 31 uses Settings › Developer, which shows only for the developer role), set up as a "Regular kiosk" on the test move with the people list synced: Home › Kiosk Setup › "Regular kiosk", pick the test move and finish, then "Sync now" (or "Sync again").
- If the Pixel is a Time Clock station, leave it only through Kiosk Setup › "Change setup" › "Regular kiosk" on an active move, or, once `kiosk-setup-clear` is merged, Kiosk Setup › "Clear setup" (no move needed; it tells the server). While the phone is a station, never use "Reset app", the portal's Clear Setup or a move-password sign-in: the server still marks the phone a station, and at the next sign-in page the phone then deletes its fingerprint key for good.
- Where the server's people list is checked: block 1 reads the badge from the phone's people list. The Timeclock tile reads the server's list when it opens and each time it comes back to Enter Your Name (step 32); a card, code or name that finds nobody starts a read too, so trying again finds someone added since. A worker made with "+ New" is on the phone at once, with their badge from the server (steps 31 and 34). On a phone that was never set up, if one is at hand, steps 1 to 3 read it from the server's list too.
- Two test workers on the test move, each with a photo and a badge: worker A and worker B. Neither is clocked in.
- Three blank NTAG213, NTAG215 or NTAG216 cards, labeled 1, 2 and 3 with a marker. A contactless bank card.
- If at hand, for step 37: a factory-blank MIFARE Ultralight EV1 or Ultralight C card that has never been written or formatted, labeled 4. These come without NDEF formatting, unlike NTAG213/215/216 cards, which come NDEF-formatted from the factory.
- For block 3, a second phone with NFC set up as a Time Clock station for the same move, or the Pixel itself set up that way after block 2.
- Launch the app only with the launcher's own intent: `adb shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n com.serversherpa.kiosk/.MainActivity`. Never run `adb shell monkey`: it turns the phone's auto-rotate on.
- NFC is turned off and on by hand only, from the quick settings shade or Android's NFC settings page. Nothing on the phone is changed through adb. Never change rotation or any other system setting.
- In the "Write NFC card" dialog, take the card away from the phone before tapping "Done" or "Cancel". Once the dialog closes, a card still on the phone is Android's own to handle (see step 4).

## Block 1. Write a card (Rolodex)

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 1 | Home › Rolodex. Open worker A's page. | "Write NFC card" sits just left of "Edit" in the page header, on one line, and is enabled. No line about the badge below the header. |  | On a phone that was never set up, the badge is read from the server: the button may stay off, with no line about the badge, for a moment first. |
| 2 | Tap "Write NFC card". | A dialog with rounded corners: "WRITE NFC CARD", then `<A>`, then "Hold a blank NFC card to the back of the phone." and "Cancel". |  | |
| 3 | Hold card 1 to the back of the phone and keep it there. | "Writing… hold the card still." may only flicker, or not show at all (the write takes a fraction of a second): not seeing it is not a fail. Then "Card written. Tapping it on the Time Clock now finds `<A>`." with "Done" (no "Cancel"). The app's good sound plays. No Android NFC sound, and no other app or Wallet opens. |  | |
| 4 | Take card 1 away from the phone, then tap "Done". | The dialog closes; worker A's page is as it was. A card left on the phone after the dialog closes is handled by Android itself (its own sound or note, or nothing): that is expected, not a fail. |  | |
| 5 | Tap "Write NFC card" again and hold card 1. | "This card is already `<A>`'s badge." with "Done". |  | Nothing is written: the card already holds the badge. |
| 6 | Take card 1 away and tap "Done", then "Write NFC card" again, and hold the bank card. | "This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card." under "Hold a blank NFC card to the back of the phone.", with the app's not-found sound. No Android NFC sound and no Android tag message (such as "No supported app for this NFC tag"); no other app opens. Take the bank card away, then tap "Cancel". A card left on the phone after the dialog closes is Android's own, as in step 4: expected, not a fail. |  | |

The Pixel is already set up as a "Regular kiosk" on the test move (Before you start). Blocks 2 to 7 run on it, so block 4 also covers badges read from the phone's own people list.

## Block 2. The Timeclock tile

The tile has no Welcome: Home › Timeclock opens straight on Enter Your Name, and a card is taken there. Every way out of the tile (Done, a long idle, Back on Enter Your Name) goes Home, so open it again with Home › Timeclock. Welcome is on the Time Clock station only (block 3).

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 7 | Home › Timeclock. | "Enter Your Name" with "Start typing your name…" in the box. No "Welcome!" and no "Scan Your QR Code". |  | The Welcome copy is checked on the station (step 14). |
| 8 | On Enter Your Name, tap card 1 to the back of the phone. | "Is this you?" with worker A's photo and name, and "Yes, that's me". |  | |
| 9 | Tap "Yes, that's me", then "Clock In". | Worker A is clocked in, as with a badge QR: "Do you need a new badge?" shows. Tap "My badge works", then "Done" on "You're All Set!". The tile goes Home. |  | |
| 10 | Home › Timeclock again, then tap card 1 on Enter Your Name. | "Is this you?" for worker A. Tap "No, search again": back on "Enter Your Name". |  | On the tile a card is taken on Enter Your Name only. |
| 11 | On "Is this you?" for worker A (tap card 1 on Enter Your Name), tap card 1 again. | Nothing changes, and no other app opens. Tap "No, search again". |  | |
| 12 | On Enter Your Name, tap the bank card. | A red flash, the app's not-found sound and "We couldn't find that code.". No Android NFC sound and no Android tag message (such as "No supported app for this NFC tag"); no other app opens. |  | |
| 13 | On Enter Your Name, tap blank card 2. | The same red flash, sound and "We couldn't find that code.". No Android NFC sound and no Android tag message (such as "No supported app for this NFC tag"); no other app opens. |  | |

## Block 3. A Time Clock station

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 14 | On the Time Clock station, signed out and resting on Welcome, look at Welcome. | Unchanged: "Welcome!", "Scan Your QR Code" with "Scan your code with the reader", and "Enter Your Name" with "Type your name on screen". No new wording about tapping a card. |  | This branch does not change the Welcome copy. |
| 15 | On Welcome, tap card 1. | "Is this you?" with worker A's photo and name. |  | |
| 16 | Tap "Yes, that's me". | "Clock Out" is offered (worker A was clocked in at step 9). Clock out. After "Done" on "You're All Set!", the station is back on Welcome. |  | |
| 17 | On the station's Welcome, tap the bank card, then blank card 2. | Each gives the red flash, the app's not-found sound and "We couldn't find that code.". No Android NFC sound and no Android tag message (such as "No supported app for this NFC tag"); no other app opens. |  | |
| 18 | On Welcome, tap "Enter Your Name", then tap card 1. | "Is this you?" for worker A. Tap "No, search again": back on "Enter Your Name". |  | On the station a card is taken on Welcome and on Enter Your Name only. |

If the Pixel was the station: on Welcome tap the gear and sign in with the admin and developer login (Before you start), then Home › Kiosk Setup › "Change setup", set it back up as a "Regular kiosk" on the test move, and sync the people list ("Sync now" or "Sync again"). Stay signed in with it. A station's Home has no Timeclock tile and its Scanning is grayed, which blocks 4 to 7 need (the Rolodex is there for admins).

## Block 4. Overwriting a card

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 19 | On the Pixel: Rolodex › worker B's page › "Write NFC card". Hold card 1 (worker A's). | "This card is `<A>`'s badge. Write `<B>`'s badge over it?" with "Cancel" and "Overwrite". Nothing is written yet. |  | |
| 20 | Take the card away. Tap "Overwrite". | "Hold the same card to the phone again." |  | |
| 21 | Hold card 1 again. | "Card written. Tapping it on the Time Clock now finds `<B>`." with "Done". Take the card away, then tap "Done". A card left on the phone after the dialog closes is Android's own, as in step 4: expected, not a fail. |  | |
| 22 | Home › Timeclock, then tap card 1 on Enter Your Name. | "Is this you?" for worker B, with B's photo. Tap "No, search again". |  | |

## Block 5. NFC turned off and on

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 23 | Turn NFC off from the quick settings shade. Rolodex › worker A's page. | "Write NFC card" still shows, enabled. |  | |
| 24 | Tap "Write NFC card". | "NFC is turned off on this phone." with "Cancel" and "Open NFC settings". |  | |
| 25 | Tap "Open NFC settings". | Android's own NFC settings page opens. The app has changed nothing. |  | |
| 26 | Turn NFC on there by hand, then press Back. | The dialog now reads "Hold a blank NFC card to the back of the phone.". Hold card 3 (blank): "Card written. Tapping it on the Time Clock now finds `<A>`.". Take the card away, then tap "Done". A card left on the phone after the dialog closes is Android's own, as in step 4: expected, not a fail. |  | |
| 27 | Home › Timeclock (Enter Your Name). Pull down the shade, turn NFC off, close the shade, and tap card 3. Then type the first letters of `<A>` in the box, tap the camera button at the right end of the box, tap "Close", and clear the box. | The card does nothing: no "Is this you?", no flash, no sound. The typed letters list worker A, and the camera opens and closes as before. |  | On the tile the QR way in is the camera button in the name box; there is no "Scan Your QR Code" card. |
| 28 | Pull down the shade, turn NFC on, close the shade, and tap card 3. | "Is this you?" for worker A. Tap "No, search again". |  | |

## Block 6. Everywhere else, as before

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 29 | With NFC on, on Home, tap card 3, then the bank card. | The same as the build before this branch: whatever Android does with a tag on its own (often nothing, or its own note that no app supports the tag), and Wallet as it usually behaves. The app records nothing. |  | |
| 30 | On Scanning, tap card 3, then the bank card. | The same as on Home. No scan row is added, and no "We couldn't find that code.". |  | NFC reads never go onto the scan path. |

## Block 7. Last-minute workers

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 31 | Rolodex › "+ New": a test worker (no photo is fine). On their page tap "Write NFC card" (it may stay off for a moment first) and hold card 2. Take it away, tap "Done". Then cut the server with the app's own Internet Test: Home › Settings › Developer, with "Developer mode" on, turn "Internet Test" on and set its Internet dial to "100% Loss". Home › Timeclock, tap card 2. Then Back (the tile goes Home), turn "Internet Test" off in Settings › Developer, Home › Timeclock, and tap card 2 again. | "Card written. Tapping it on the Time Clock now finds `<name>`." With the server cut: the red flash and, within about 10 seconds, "Can't reach the portal. Try again.", not "We couldn't find that code.". With Internet Test off: "Is this you?" with their name. Tap "No, search again". |  | Task 8; works on today's dev. With the server cut the tile can't read the server's list, so only the badge the Rolodex put in the phone's people table finds the card ("at once, offline too"); "Can't reach the portal" means it was found, and only the status read failed. Internet Test is the app's own setting, not a phone setting. Card 2 is blank before this step. |
| 32 | With the Timeclock tile on Enter Your Name, change an existing worker's preferred name in the portal (not on the phone). On the phone, tap a worker's card, or type their name and tap it in the list, then tap "No, search again" on "Is this you?" so the tile comes back to Enter Your Name (or leave and reopen the tile). Type the new name. | The worker is found under the new name. |  | Task 9; works on today's dev. Set the name back afterward. |
| 33 | After the branch is merged into main (the dev API runs from main): in the portal, People › Users › "+ Add person" with only the Worker role and no login. On the phone, leave the Timeclock tile if it is open (Back). Rolodex › their page. Tap "Write NFC card" and hold card 3 (worker A's). Take it away, tap "Overwrite" and hold it again. Take it away, tap "Done". Then Home › Timeclock and tap card 3. | "Write NFC card" is on, with no line about the badge (it may stay off for a moment first). "This card is `<A>`'s badge. Write `<name>`'s badge over it?", then "Card written. Tapping it on the Time Clock now finds `<name>`.". On the tile: "Is this you?" with their name. Tap "No, search again". |  | Task 7. Before Task 7 the Rolodex said "This worker's badge isn't on this phone yet. Connect to the internet, then try again." for this person, and the tile couldn't find their card. A tap in the first moment after the tile opens can still miss while its read is on its way: tap again. Or, on their portal page (People › Workers), tap "Print QR" and scan it with the camera button in the tile's name box. Leave Pass/Fail blank until the merge. |

Never use "Reset app", the portal's Clear Setup or a move-password sign-in on a phone that is a Time Clock station (it deletes the fingerprint key).

## If at hand

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 34 | Rolodex › "+ New": another test worker, then open their page. | "Write NFC card" is on, with no line about the badge below the header: the new worker's badge comes from the server at once, with no sync. It may stay off, with no line about the badge, for a moment first. |  | Step 31 checks the tile finds a + New worker's card; this checks the Rolodex page of another, whose badge comes from the server. |
| 35 | Kiosk Setup › "Sync again", then back to that worker's page. | "Write NFC card" is still on, with no line about the badge. |  | A full sync keeps the worker's badge. |
| 36 | On a phone without NFC (the MC2200): the Rolodex worker page, and the Timeclock tile. | No "Write NFC card" and no line about the badge. The Time Clock works by QR and name as before. |  | |
| 37 | On the Pixel: Rolodex › worker A's page › "Write NFC card". Hold card 4 (the factory-blank MIFARE Ultralight EV1 or Ultralight C) and keep it there. Then take it away, tap "Done", go Home › Timeclock and tap card 4 on Enter Your Name. | "Card written. Tapping it on the Time Clock now finds `<A>`." with "Done", and the app's good sound. On the Timeclock tile: "Is this you?" for worker A. Tap "No, search again". |  | The only step that formats a card and reads it back through its pages: cards 1 to 3 come NDEF-formatted, so they never take that path. "Couldn't write the card. Hold it still against the phone and try again." here is a Fail, even if holding it again then says "This card is already `<A>`'s badge.". |
