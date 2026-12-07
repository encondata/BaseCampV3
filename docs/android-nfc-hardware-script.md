# Android kiosk: NFC badge cards hardware script

Run with Jimmy on his Pixel, on branch `android-nfc-timeclock`. One row per step: mark Pass or Fail, and write what was seen in Notes.

Source: the Testing section of `docs/superpowers/specs/2026-12-06-android-nfc-timeclock-design.md`. Text in "quotes" is screen text copied exactly from the app. `<A>` and `<B>` are the display names of the two test workers.

## Before you start

- A debug build of this branch on the Pixel. Kiosk Setup done on a test move, with the people list synced ("Sync now" or "Sync again" in Kiosk Setup). Signed in as an admin.
- Two test workers on that move, each with a photo and a badge: worker A and worker B. Neither is clocked in.
- Three blank NTAG213, NTAG215 or NTAG216 cards, labeled 1, 2 and 3 with a marker. A contactless bank card. Google Wallet set up on the Pixel, so a stray tap would show.
- For block 3, a second phone with NFC set up as a Time Clock station for the same move, or the Pixel itself set up that way after block 2.
- Launch the app only with the launcher's own intent: `adb shell am start -a android.intent.action.MAIN -c android.intent.category.LAUNCHER -n com.serversherpa.kiosk/.MainActivity`. Never run `adb shell monkey`: it turns the phone's auto-rotate on.
- NFC is turned off and on by hand only, from the quick settings shade or Android's NFC settings page. Nothing on the phone is changed through adb. Never change rotation or any other system setting.

## Block 1. Write a card (Rolodex)

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 1 | Home › Rolodex. Open worker A's page. | "Write NFC card" sits just left of "Edit" in the page header, on one line, and is enabled. No line about the badge below the header. |  | |
| 2 | Tap "Write NFC card". | A dialog with rounded corners: "WRITE NFC CARD", then `<A>`, then "Hold a blank NFC card to the back of the phone." and "Cancel". |  | |
| 3 | Hold card 1 to the back of the phone and keep it there. | "Writing… hold the card still." for a moment, then "Card written. Tapping it on the Time Clock now finds `<A>`." with "Done" (no "Cancel"). The app's good sound plays. No Android NFC sound, and no other app or Wallet opens. |  | |
| 4 | Tap "Done". | The dialog closes; worker A's page is as it was. |  | |
| 5 | Tap "Write NFC card" again and hold card 1. | "This card is already `<A>`'s badge." with "Done". |  | Nothing is written: the card already holds the badge. |
| 6 | Tap "Done", then "Write NFC card" again, and hold the bank card. | "This kind of card can't be used. Use a blank NTAG213, NTAG215 or NTAG216 card." under "Hold a blank NFC card to the back of the phone.", with the not-found sound. Wallet does not open. Tap "Cancel". |  | |

## Block 2. The Timeclock tile

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 7 | Home › Timeclock. Look at Welcome. | Unchanged: "Scan Your QR Code" with "Scan your code with the reader", and "Enter Your Name". |  | |
| 8 | On Welcome, tap card 1 to the back of the phone. | "Is this you?" with worker A's photo and name, and "Yes, that's me". |  | |
| 9 | Tap "Yes, that's me", then "Clock In". | Worker A is clocked in, as with a badge QR. |  | |
| 10 | Back on Welcome, tap "Enter Your Name", then tap card 1. | "Is this you?" for worker A. Tap "No, search again" to go back. |  | A card is taken on Welcome and on Enter Your Name only. |
| 11 | On "Is this you?" for worker A (tap card 1 on Welcome), tap card 1 again. | Nothing changes, and no other app opens. Tap "No, search again". |  | |
| 12 | On Welcome, tap the bank card. | A red flash, the not-found sound and "We couldn't find that code.". Wallet does not open, and no payment sheet shows. |  | |
| 13 | On Welcome, tap blank card 2. | The same red flash, sound and "We couldn't find that code.". |  | |

## Block 3. A Time Clock station

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 14 | On the Time Clock station, signed out and resting on Welcome, tap card 1. | "Is this you?" with worker A's photo and name. |  | |
| 15 | Tap "Yes, that's me". | "Clock Out" is offered (worker A was clocked in at step 9). Clock out. |  | |
| 16 | On the station's Welcome, tap the bank card, then blank card 2. | Each gives the red flash, the not-found sound and "We couldn't find that code.". Wallet does not open. |  | |

## Block 4. Overwriting a card

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 17 | On the Pixel: Rolodex › worker B's page › "Write NFC card". Hold card 1 (worker A's). | "This card is `<A>`'s badge. Write `<B>`'s badge over it?" with "Cancel" and "Overwrite". Nothing is written yet. |  | |
| 18 | Take the card away. Tap "Overwrite". | "Hold the same card to the phone again." |  | |
| 19 | Hold card 1 again. | "Card written. Tapping it on the Time Clock now finds `<B>`." with "Done". Tap "Done". |  | |
| 20 | Home › Timeclock. On Welcome, tap card 1. | "Is this you?" for worker B, with B's photo. Tap "No, search again". |  | |

## Block 5. NFC turned off and on

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 21 | Turn NFC off from the quick settings shade. Rolodex › worker A's page. | "Write NFC card" still shows, enabled. |  | |
| 22 | Tap "Write NFC card". | "NFC is turned off on this phone." with "Cancel" and "Open NFC settings". |  | |
| 23 | Tap "Open NFC settings". | Android's own NFC settings page opens. The app has changed nothing. |  | |
| 24 | Turn NFC on there by hand, then press Back. | The dialog now reads "Hold a blank NFC card to the back of the phone.". Hold card 3 (blank): "Card written. Tapping it on the Time Clock now finds `<A>`.". Tap "Done". |  | |
| 25 | Home › Timeclock, on Welcome. Pull down the shade, turn NFC off, close the shade, and tap card 3. | Nothing happens. "Scan Your QR Code" and "Enter Your Name" still work. |  | |
| 26 | Pull down the shade, turn NFC on, close the shade, and tap card 3. | "Is this you?" for worker A. Tap "No, search again". |  | |

## Block 6. Everywhere else, as before

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 27 | With NFC on, on Home, tap card 3, then the bank card. | The same as the build before this branch: whatever Android does with a tag on its own (often nothing, or its own note that no app supports the tag), and Wallet as it usually behaves. The app records nothing. |  | |
| 28 | On Scanning, tap card 3, then the bank card. | The same as on Home. No scan row is added, and no "We couldn't find that code.". |  | NFC reads never go onto the scan path. |

## If at hand

| Step | Do | Expect | Pass/Fail | Notes |
|---|---|---|---|---|
| 29 | Rolodex › "+ New": create a test worker, then open their page. | "Write NFC card" shows but is off, with "This worker's badge isn't on this phone yet. Sync from Kiosk Setup, then try again." below the header. |  | Creates a worker on the test move. |
| 30 | Kiosk Setup › "Sync again", then back to that worker's page. | "Write NFC card" is on and the line about the badge is gone. |  | |
| 31 | On a phone without NFC (the MC2200): the Rolodex worker page, and the Timeclock tile. | No "Write NFC card" and no line about the badge. The Time Clock works by QR and name as before. |  | |
