# Kiosk Wi-Fi picker on the startup screen, and network sign-in pages

Date: 2026-12-16. Ubuntu laptop kiosk only.

## Why

When a kiosk laptop boots somewhere with no Wi-Fi set up, the kiosk shows its
startup screen, "Connecting to ServerSherpa…", with `Network: No network`.
Nothing on that screen can fix it. The only way forward is Esc → PIN → the
desktop → GNOME Settings, then Start Kiosk again. Jimmy wants the person at the
laptop to pick and join a Wi-Fi network without leaving the kiosk, and to get
through a network's sign-in page (guest or hotel-style Wi-Fi that asks you to
sign in or accept terms after you join).

## What exists today

- **Helper:** `kiosk_laptop/installer/kiosk_session.py` runs at sign-in as the
  desktop user. Its helper on `127.0.0.1:8092`:
  - serves the startup screen (`/waiting`);
  - answers `GET /v1/system`, `GET /v1/wifi` (rescan and list) and
    `POST /v1/wifi/join`, all through `nmcli`.

  Every request is gated by peer UID, Host, Origin (the kiosk at
  `http://localhost:8090` or the helper's own origin) and, for `/v1/*`, the
  session token. See `docs/superpowers/specs/2026-11-11-kiosk-lockdown-design.md`.
- **Kiosk app:** has a **Network** dialog (`kiosk/src/components/lockdown/NetworkModal.tsx`),
  opened from the network button in the top-bar tray (`SystemTray.tsx`). It
  shows the wired status and the Wi-Fi list, with the password and **Join**
  pinned in the footer.
- **The gap:** the startup screen (`WAITING_HTML` in `kiosk_session.py`) shows
  before the kiosk app. It forwards to the kiosk only once the cloud has
  answered, so with no network the kiosk app, and its Network dialog, is never
  reached. The startup screen itself only shows the status and the Esc → PIN
  pad.

## Decisions

- **Jimmy:** a standard Wi-Fi picker at a minimum. The person sees the network
  names, signal, open or secured, types a password and joins.
- **Jimmy:** allow a network's sign-in page after joining.
- **Jimmy picked approach A:** the sign-in page opens in a separate window over
  the kiosk, with a close button in its title bar. It closes on its own once the
  network lets traffic through, and the kiosk carries on.
- **Jimmy picked lock level A for the sign-in window:** the same level as the
  kiosk today, a barrier and not a vault. The kiosk's PIN is the same on every
  laptop, and its own Chrome doesn't block developer tools.
  - While it's open, the sign-in window is an ordinary browser window. A
    determined person could use it to get out: a new browser window, the
    browser's settings, or a download's folder.
  - If Ubuntu won't put it in front of the full-screen kiosk, the kiosk window
    may close behind it, and the desktop's dock and top bar are clickable until
    it closes.
  - Lock level B was turned down as several times the work: the kiosk would have
    watched the window to close extra windows and block settings pages,
    developer tools and downloads, with a full-screen cover over the desktop.
- **My call, stated to Jimmy, not objected to:** the sign-in also goes into the
  kiosk app's existing Network dialog, because hotel-style networks often ask
  again after a day while the kiosk is already running.

## Goals

1. **Startup screen, Wi-Fi:**
   - The screen gets a visible **Choose Wi-Fi network** button under the status
     lines. It is always shown, not only when there's no network.
   - The button opens a **Wi-Fi** dialog that works like the kiosk app's Network
     dialog:
     - the wired status line;
     - the list of networks (name, `NN% signal · Secured/Open · Connected`);
     - pick one; the password box (secured networks only) and **Join** sit in a
       footer that never scrolls away;
     - the same error copy as `NetworkModal.tsx`;
     - the list is read again every 15 s (as the Network dialog does), never
       during a join.
   - An empty password uses a network the laptop already knows, as in the
     Network dialog.
2. **Sign-in needed:**
   - After a join, and whenever the laptop's connection needs a sign-in, the
     dialog shows `<network> needs you to sign in.` with an **Open sign-in page**
     button.
   - The startup screen's status line also says so:
     `Network: Wi-Fi: <name> (sign-in needed)`.
   - While a sign-in is needed, the startup screen also shows an
     **Open sign-in page** button next to **Choose Wi-Fi network**. A laptop
     that boots on a saved network that needs a sign-in then has a control
     right there.
3. **Sign-in window:**
   - **Open sign-in page** opens a separate browser window over the kiosk,
     showing the network's sign-in page.
   - It has a normal title bar with a close button.
   - It closes on its own once the network lets traffic through. The helper then
     checks the cloud at once instead of waiting for the next 15 s check, so the
     startup screen moves on.
4. **Kiosk app:**
   - The Network dialog shows the same sign-in notice and **Open sign-in page**
     button when the connection needs a sign-in.
   - The tray's network button shows that a sign-in is needed: its label and
     title get ` (sign-in needed)`.

## Non-goals

- Hidden networks (typing a network name that isn't in the list); the helper
  drops hidden SSIDs today.
- Company networks that ask for a username as well as a password
  (WPA-Enterprise / 802.1X).
- Forgetting a saved network, or choosing between saved ones.
- Proxy settings, and wired networks that need a sign-in through 802.1X.
- Windows and macOS laptops, and the Android and iOS apps.
- **Locking the sign-in window down** (lock level A, above). Not included:
  - closing extra windows or tabs it opens;
  - blocking its settings pages, developer tools or downloads;
  - Chrome policies;
  - a cover over the desktop behind it.
- **Switching off Ubuntu's own "Hotspot Login" window.** It may still pop up
  when the network asks for a sign-in. It's one more way to sign in, and the
  kiosk carries on either way.

## Anti-goals

- **No new way out while no sign-in window is open.** The Wi-Fi dialog itself
  gives no way to the desktop or a browser. While the sign-in window is open,
  that browser window is the accepted cost of lock level A, and so is the
  desktop behind it if the stacking fallback is used.
- **The kiosk never sits behind a window with no visible way to close it.**
- **The Wi-Fi password** is never logged, echoed back, or sent anywhere but
  `nmcli`'s stdin, as today.
- **Nothing on the startup screen stops it moving on to the kiosk** when the
  cloud answers, except an open dialog that the person is typing in. Today an
  open PIN pad does the same. If the Wi-Fi dialog is open with nothing typed,
  the screen moves on.

## Constraints

- **kiosk_session.py:** stdlib only, Ubuntu 22.04's Python 3.10, Linux only.
  The startup screen is plain HTML and JavaScript served by the helper; no
  React, no build step.
- **Security:** new helper endpoints live under `/v1/` with the same gate (peer
  UID, Host, Origin, token).
- **House UI rules:**
  - a visible on-screen control for every keyboard shortcut;
  - 24-hour times;
  - plain American English;
  - follows the system's light or dark theme;
  - no default browser scrollbars (the list scrolls inside the dialog with
    styled or hidden scrollbars, as the kiosk does);
  - rounded dialog corners;
  - action buttons never behind a scroll.
- **Esc on the startup screen:** with the Wi-Fi dialog open, Esc closes the
  dialog. Otherwise Esc opens or closes the PIN pad, as today.
- **Version skew:** the kiosk app ships in the image, and `kiosk_session.py`
  is on the host, refreshed nightly from the image, so for a while they can
  differ.
  - Every new helper field is additive.
  - The kiosk app shows no sign-in button when the helper doesn't report the
    new state.
  - An old kiosk app ignores the new fields.

## Approaches considered

- **A, picked:** a separate sign-in window over the kiosk, which closes itself
  once signed in. We control it and it always has a visible close. Cost: it's a
  real browser window, so a link on the sign-in page can go elsewhere while it's
  open.
- **B:** the kiosk window itself goes to the sign-in page, then comes back.
  Rejected: nothing of ours is on screen while the page is up (no back, no
  Esc → PIN), so a broken page strands the person.
- **C:** rely on Ubuntu's own "Hotspot Login" window. Rejected: it can open
  behind the full-screen kiosk, and we can't test or control it.
- **Showing the page inside our own screen (iframe):** rejected because most
  sign-in pages refuse to be framed, and their redirects and cookies break.

## How (the parts decided)

- **Detecting "needs a sign-in":**
  - Use NetworkManager's connectivity state, `nmcli networking connectivity check`,
    which reports `full`, `portal`, `limited`, `none` or `unknown`. Ubuntu
    Desktop ships NetworkManager's connectivity check switched on.
  - `portal` means a sign-in is needed.
  - **On the startup screen:** when the state is `limited`, or `unknown` while
    the laptop is connected and the cloud hasn't answered, still offer
    **Open sign-in page**, as a plain button without the notice. Some sign-in
    pages fool the check.
  - **In the kiosk app:**
    - the Network dialog shows the notice on `portal` and the plain button on
      `limited`;
    - `unknown` offers nothing there;
    - no new background cloud check is added (the helper stops checking the
      cloud once it has answered).
- **New helper data:**
  - `GET /v1/system` adds `"connectivity": "full" | "portal" | "limited" | "none" | "unknown"`
    and `"signin_open": bool`.
  - `POST /v1/wifi/join` answers as today; the page reads `/v1/system` after a
    successful join to learn whether a sign-in is needed.
  - **New `POST /v1/wifi/signin`:** opens the sign-in window, or brings the open
    one forward. There is never more than one.
- **The sign-in window:**
  - The helper starts a second Chrome (the same browser as the kiosk) with its
    own throw-away profile, created fresh each time under the helper's state
    folder and deleted after.
  - It runs `--app=<start URL>` in a normal window (not `--kiosk`), so it has a
    title bar with a close button.
  - The start URL must be plain `http://` so the network can redirect it to its
    sign-in page. NetworkManager's own check address
    (`http://connectivity-check.ubuntu.com/`) fits.
  - While it's open, the helper checks connectivity every few seconds. It closes
    the window when the state becomes `full`, then checks the cloud at once.
  - The window also closes when the person closes it, on a PIN exit, and when
    the session ends.
- **The kiosk app:**
  - `hostHelper.ts` gets the new field and a `openSignin()` call.
  - `NetworkModal.tsx` shows the notice and button.
  - `SystemTray.tsx` adds ` (sign-in needed)` to the network label when
    `connectivity` is `portal`.

## Left to the builder

- **Window stacking:** how to make sure the sign-in window shows above the
  full-screen kiosk window under GNOME (mutter), verified on a real laptop.
  - If mutter keeps it behind, the fallback is that the watcher closes the kiosk
    Chrome while the sign-in window is open and reopens it afterwards. Jimmy
    accepted that the desktop can be reached behind the window then (lock level
    A).
  - Either way, the startup screen or the kiosk must come back once the window
    closes.
- **How often to check while the window is open,** marked `# assumption` like
  the file's other timings.
- **How the startup screen's script is tested.** Today the Python tests check
  the served page; a small JavaScript test is welcome if it stays cheap.
- **The exact wording of any message the copy above doesn't fix,** in plain
  American English.

## Calls I made (for Jimmy to check)

- The **Choose Wi-Fi network** button is always on the startup screen, not only
  with no network, so a laptop on the wrong network can change it.
- While a sign-in is needed, the startup screen shows **Open sign-in page** next
  to that button.
- The sign-in window has no time limit of its own. It closes when the network
  lets traffic through, when the person closes it, or on a PIN exit.
- The sign-in is offered in both places: the startup screen and the kiosk app's
  Network dialog. The dialog shows the notice on `portal` and the plain button
  on `limited`.
- Ubuntu's own "Hotspot Login" window is left alone.

## Testing

- **Python** (`kiosk_laptop/installer/tests/test_kiosk_session.py`), with
  stubbed `nmcli` and browser:
  - the connectivity field;
  - the sign-in endpoint opening one window, bringing it forward, and closing it
    on `full`, on a PIN exit and at session end;
  - the throw-away profile removed afterwards;
  - the gate on the new endpoint;
  - the startup page's new elements and Esc rule.
- **Kiosk** (vitest): the Network dialog's notice and button, and the tray
  label, including a helper that doesn't send `connectivity`.
- **Real Ubuntu laptop, owed:**
  - join from the startup screen with no saved networks;
  - a network with a sign-in page; a GL.iNet router's splash page can stand in
    for one;
  - the window's stacking over the kiosk;
  - polkit letting the desktop user join (already listed as owed in the
    lockdown design).
