# Kiosk Wi-Fi picker and network sign-in window: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Ubuntu kiosk's startup screen can choose and join Wi-Fi. A network's sign-in page opens in a separate window, which closes by itself once the network lets traffic through. The kiosk app's Network dialog and tray show the same sign-in state.

**Architecture:**
- **Helper:** the helper in `kiosk_session.py` reports NetworkManager's connectivity state.
- **Sign-in window:** it opens a second Chrome with a throw-away profile and `--app=<plain http address>`, and watches connectivity until it is `full`.
- **Kiosk window:** the watcher keeps the kiosk Chrome closed while the sign-in window is open, so the sign-in window is never hidden behind it.
- **Startup screen:** it gets a plain-JavaScript Wi-Fi dialog that uses the helper's existing endpoints.
- **Kiosk app:** it reads the new fields.

**Tech stack:** Python 3.10 stdlib (`kiosk_session.py`), pytest, plain HTML and JavaScript in `WAITING_HTML`, React and TypeScript with vitest (`kiosk/`), `nmcli`.

**Spec:** `docs/superpowers/specs/2026-12-16-kiosk-wifi-picker-signin-design.md`

## Global Constraints

- **`kiosk_session.py`:**
  - stdlib only;
  - Ubuntu 22.04's Python 3.10, so no 3.11+ syntax;
  - Linux only;
  - each new timing constant ends with `# assumption`, as the file's others do.
- **New helper endpoints:** under `/v1/`, behind the existing `_gate` (peer UID, Host, Origin, token). The `/v1/system` additions are additive.
- **The Wi-Fi password:** never logged, echoed back, or sent anywhere but `nmcli`'s stdin, as `join_wifi` does today.
- **Copy:** plain American English, written exactly as in this plan; 24-hour times.
- **Startup screen:**
  - follows `prefers-color-scheme`;
  - no default browser scrollbars;
  - rounded dialog corners;
  - action buttons never behind a scroll;
  - a visible control for each keyboard shortcut.
- **Esc on the startup screen:** with the Wi-Fi dialog open, Esc closes it (not during a join). Otherwise Esc opens or closes the PIN pad.
- **Forwarding:** the startup screen moves on to the kiosk when ready. Only an open PIN pad, or an open Wi-Fi dialog with a password typed, a join under way, or a sign-in request under way, holds it back.
- **Version skew:** a helper that sends no `connectivity` means no sign-in UI anywhere.
- **No new widgets** beyond those named in the spec: the **Choose Wi-Fi network** and **Open sign-in page** buttons, the Wi-Fi dialog, the sign-in notice, and the tray suffix.

## Rulings made while planning (from the spec's "left to the builder")

- **Stacking: the kiosk window closes while the sign-in window is open.**
  - Why: mutter's focus-stealing prevention stacks a new window that didn't get focus below the focused full-screen kiosk. It can't be verified here without a laptop.
  - The spec's fallback is to close the kiosk window, and Jimmy accepted the desktop showing behind the sign-in window.
  - Cost if wrong: the kiosk closes for the sign-in minute when it didn't have to. One branch in `watch` to change later.
- **No "bring the open one forward".** With the kiosk window closed while the
  sign-in window is open, nobody can press the button a second time. A second
  `POST /v1/wifi/signin` is a no-op `200`, and there is never more than one
  window.
- **The sign-in profile sits next to the kiosk profile:** `profile_dir(browser)` with `-signin` added to its name, not under `~/.local/state`.
  - Why: snap Chromium can't reach `~/.local/state`. `profile_dir` already solves that for the kiosk profile.
- **The startup screen reads the sign-in state from its 2 s `/v1/state` poll** (which carries `system`), not from a separate `/v1/system` read after a join. Same data, one code path.
- **A successful join also wakes the cloud check.** Then an open network moves on to the kiosk within about 2 s instead of up to 15 s. It's invisible otherwise.
- **`/v1/system`'s `connectivity`** is NetworkManager's last known state (`nmcli networking connectivity`, instant). While the sign-in window is open, the helper forces a fresh check (`… connectivity check`) every `SIGNIN_CHECK_S`.

## Review Focus

1. **A Wi-Fi name containing HTML** (anyone nearby can broadcast `<img onerror=…>`) must show as plain text on the startup screen. The page sets SSIDs with `textContent` only, never `innerHTML` (Task 3 pins it).
2. **The person closes the sign-in window by hand,** or Chrome for it crashes: the kiosk window comes back and the profile folder is removed (Task 2 test).
3. **A PIN exit or sign-out while the sign-in window is open:** the window closes and the desktop lock is restored in the existing order (Task 2 test).
4. **The kiosk closing for the sign-in window must not count as a "fast exit".** Five sign-ins in a row must not end the session through `ChromeKeepsClosing` (Task 2 test).
5. **An older helper without `connectivity`,** facing the new kiosk app or a startup page: no sign-in button, no suffix, nothing broken (Tasks 3 and 4 tests).

---

### Task 1: Helper reports connectivity, and a join wakes the cloud check

**Files:**
- Modify: `kiosk_laptop/installer/kiosk_session.py`:
  - constants near line 79;
  - `system_info` (~447);
  - `Session.__init__` and `check_loop` (~577–690);
  - `do_POST` `/v1/wifi/join` (~871).
- Test: `kiosk_laptop/installer/tests/test_kiosk_session.py`

**Interfaces:**
- Produces:
  - `CONNECTIVITY_STATES = ("full", "portal", "limited", "none", "unknown")`
  - `CONNECTIVITY_CHECK_TIMEOUT_S = 25  # assumption`
  - `connectivity(check: bool = False) -> str`: always one of `CONNECTIVITY_STATES`.
  - `system_info()` gains the key `"connectivity"` (`connectivity()`, not a forced check).
  - `Session.wake_check() -> None`: the check loop runs again at once.

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("rc,out,state", [
    (0, "full\n", "full"), (0, "portal\n", "portal"), (0, "limited\n", "limited"),
    (0, "none\n", "none"), (0, "unknown\n", "unknown"), (0, "sideways\n", "unknown"),
    (0, "", "unknown"), (1, "", "unknown"), (127, "", "unknown"), (124, "", "unknown"),
])
def test_connectivity_reads_networkmanagers_state(ks, monkeypatch, rc, out, state):
    tools = Tools(nmcli=lambda cmd, stdin: done(cmd, rc, out))
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.connectivity() == state
    assert tools.calls[-1][0] == ["nmcli", "networking", "connectivity"]
    assert ks.connectivity(check=True) == state
    assert tools.calls[-1][0] == ["nmcli", "networking", "connectivity", "check"]


def test_system_info_reports_connectivity(ks, monkeypatch, tmp_path):
    def answer(cmd, stdin):
        if cmd[:3] == ["nmcli", "networking", "connectivity"]:
            return done(cmd, 0, "portal\n")
        return nm(cmd, stdin)
    monkeypatch.setattr(ks, "run_cmd", Tools(nmcli=answer))
    monkeypatch.setattr(ks, "POWER_SUPPLY", tmp_path / "none")
    assert ks.system_info()["connectivity"] == "portal"


def test_a_successful_join_wakes_the_cloud_check(helper, ks, monkeypatch):
    session, port = helper
    monkeypatch.setattr(ks, "join_wifi", lambda ssid, pw: "wrong_password")
    call(port, "POST", "/v1/wifi/join", token=TOKEN, body={"ssid": "Lobby", "password": "x"})
    assert not session._wake.is_set()
    monkeypatch.setattr(ks, "join_wifi", lambda ssid, pw: "ok")
    assert call(port, "POST", "/v1/wifi/join", token=TOKEN, body={"ssid": "Lobby", "password": ""})[0] == 200
    assert session._wake.is_set()


def test_check_loop_runs_again_at_once_when_woken(ks, monkeypatch):
    monkeypatch.setattr(ks, "CLOUD_CHECK_S", 60)
    s = ks.Session(TOKEN, "http://cloud.test")
    runs = []
    monkeypatch.setattr(s, "check_once", lambda: runs.append(time.monotonic()))
    t = threading.Thread(target=s.check_loop, daemon=True)
    t.start()
    deadline = time.monotonic() + 2
    while len(runs) < 1 and time.monotonic() < deadline:
        time.sleep(0.01)
    s.wake_check()
    while len(runs) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert len(runs) == 2
    s.exit.set()
    s.wake_check()
    t.join(2)
    assert not t.is_alive()
```

Also update `test_wired_status_and_system_info`'s whole-dict assertion with `"connectivity": "unknown"`. Its `nm` stub fails the connectivity call.

- [ ] **Step 2: Run the tests and check that they fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_kiosk_session.py -k "connectivity or wakes or woken or system_info"`

Expected: FAIL with `AttributeError: … has no attribute 'connectivity'` / `'_wake'`.

- [ ] **Step 3: Implement**

- **`connectivity`:**
  - runs `["nmcli", "networking", "connectivity"] + (["check"] if check else [])` through `run_cmd`;
  - uses `timeout=CONNECTIVITY_CHECK_TIMEOUT_S` for a check and the default otherwise;
  - returns the first word of stdout when it's in `CONNECTIVITY_STATES` and rc is 0, else `"unknown"`.
- **`Session`:**
  - gets `self._wake = threading.Event()`;
  - `wake_check()` sets it;
  - `check_loop` becomes: `while not self.exit.is_set(): self.check_once(); self._wake.wait(CLOUD_CHECK_S); self._wake.clear()`.
- **The `/v1/wifi/join` "ok" branch** calls `self.session.wake_check()` after `forget_system()`.

- [ ] **Step 4: Run the whole session test file**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_kiosk_session.py`

Expected: all pass (baseline was 84 passed, 1 skipped).

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/installer/kiosk_session.py kiosk_laptop/installer/tests/test_kiosk_session.py
git commit -m "feat(kiosk-session): report NetworkManager connectivity; a Wi-Fi join wakes the cloud check"
```

---

### Task 2: The sign-in window

**Files:**
- Modify: `kiosk_laptop/installer/kiosk_session.py`:
  - constants;
  - a new section after `launch_chrome`;
  - `Session` (`browser`, sign-in state, `system()`);
  - `do_POST`;
  - `watch`, `run` and `main` (`stop-chrome`).
- Test: `kiosk_laptop/installer/tests/test_kiosk_session.py`

**Interfaces:**
- Consumes: `connectivity(check=True)`, `Session.wake_check()`, `Session.forget_system()` (Task 1); `profile_dir`, `stop_kiosk_chrome`, `close_chrome` (existing).
- Produces:
  - **Constants:**
    - `SIGNIN_START_URL = "http://connectivity-check.ubuntu.com/"`
    - `SIGNIN_CHECK_S = 3.0  # assumption`
    - `SIGNIN_FLAGS = ("--no-first-run", "--no-default-browser-check", "--noerrdialogs", "--password-store=basic", "--hide-crash-restore-bubble")`, with no `--kiosk`.
  - **Functions:**
    - `signin_profile_dir(browser: str) -> Path`: `profile_dir(browser)` with `-signin` added to its name.
    - `launch_signin(browser: str, profile: Path) -> subprocess.Popen`
  - **`Session`:**
    - `Session.browser: str` (set by `run`);
    - `Session.signin_open -> bool` (property);
    - `Session.open_signin(launch=launch_signin) -> bool`;
    - `Session.close_signin() -> None`.
  - **`GET /v1/system` and `/v1/state`'s `system`** gain `"signin_open": bool`. It's live, not cached.
  - **`POST /v1/wifi/signin`** with a JSON object body (`{}`) answers 200 `{"ok": true}`, or 422 `{"error": "failed"}` when the window can't start.

- [ ] **Step 1: Write the failing tests**

```python
def test_signin_profile_sits_next_to_the_kiosk_profile(ks, tmp_path):
    home = tmp_path / "home"
    assert ks.signin_profile_dir("google-chrome") == home / ".local" / "share" / "serversherpa-kiosk" / "chrome-signin"
    assert ks.signin_profile_dir("/snap/bin/chromium") == home / "snap" / "chromium" / "common" / "serversherpa-kiosk-signin"


def test_launch_signin_starts_an_app_window_on_a_fresh_profile(ks, monkeypatch, tmp_path):
    profile = tmp_path / "p-signin"
    (profile / "Default").mkdir(parents=True)
    (profile / "Default" / "Cookies").write_text("old")
    got = {}
    monkeypatch.setattr(ks.subprocess, "Popen", lambda args, **kw: got.update(args=args, kw=kw) or "proc")
    assert ks.launch_signin("/usr/bin/google-chrome", profile) == "proc"
    assert got["args"] == ["/usr/bin/google-chrome", *ks.SIGNIN_FLAGS, f"--user-data-dir={profile}",
                           "--app=http://connectivity-check.ubuntu.com/"]
    assert "--kiosk" not in got["args"] and got["kw"]["start_new_session"] is True
    assert profile.is_dir() and not (profile / "Default" / "Cookies").exists()


def test_open_signin_opens_one_window_and_reports_it(ks, monkeypatch):
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 60)
    monkeypatch.setattr(ks, "system_info", lambda: dict(SYS))
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    launched = []
    def launch(browser, profile):
        launched.append((browser, profile))
        return FakeProc(10**9)
    assert s.system()["signin_open"] is False
    assert s.open_signin(launch=launch) is True
    assert s.open_signin(launch=launch) is True
    assert launched == [("/usr/bin/google-chrome", ks.signin_profile_dir("/usr/bin/google-chrome"))]
    assert s.signin_open is True and s.system()["signin_open"] is True
    s.exit.set()


def test_open_signin_fails_without_a_browser_or_when_it_cant_start(ks):
    s = ks.Session(TOKEN, "http://cloud.test")
    assert s.open_signin(launch=lambda b, p: FakeProc(10**9)) is False      # no browser yet
    s.browser = "/usr/bin/google-chrome"
    def broken(b, p):
        raise FileNotFoundError(2, "No such file or directory")
    assert s.open_signin(launch=broken) is False
    assert s.signin_open is False


def _wait(cond, within=3.0):
    end = time.monotonic() + within
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(0.01)
    return False


def test_signin_closes_once_the_network_lets_traffic_through(ks, monkeypatch):
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 0.01)
    states = iter(["portal", "portal", "full"])
    checks = []
    def conn(check=False):
        checks.append(check)
        return next(states, "full")
    monkeypatch.setattr(ks, "connectivity", conn)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    profile = ks.signin_profile_dir(s.browser)
    proc = FakeProc(10**9)
    def launch(b, p):
        p.mkdir(parents=True, exist_ok=True)
        return proc
    assert s.open_signin(launch=launch)
    assert _wait(lambda: not s.signin_open)
    assert closed == [proc] and all(checks) and not profile.exists()
    assert s._wake.is_set()


def test_signin_ends_when_the_person_closes_the_window(ks, monkeypatch):
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 0.01)
    monkeypatch.setattr(ks, "connectivity", lambda check=False: "portal")
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    def launch(b, p):
        p.mkdir(parents=True, exist_ok=True)
        return FakeProc(3)
    assert s.open_signin(launch=launch)
    assert _wait(lambda: not s.signin_open)
    assert not ks.signin_profile_dir(s.browser).exists()


def test_signin_endpoint(helper, ks, monkeypatch):
    session, port = helper
    monkeypatch.setattr(session, "open_signin", lambda: True)
    status, _, raw = call(port, "POST", "/v1/wifi/signin", origin=KIOSK, token=TOKEN, body={})
    assert status == 200 and json.loads(raw) == {"ok": True}
    monkeypatch.setattr(session, "open_signin", lambda: False)
    status, _, raw = call(port, "POST", "/v1/wifi/signin", token=TOKEN, body={})
    assert status == 422 and json.loads(raw) == {"error": "failed"}
    assert call(port, "POST", "/v1/wifi/signin", origin=KIOSK, body={})[0] == 403
    assert call(port, "POST", "/v1/wifi/signin", origin="http://evil.test", token=TOKEN, body={})[0] == 403


def test_watch_keeps_the_kiosk_closed_while_the_signin_window_is_open(ks, monkeypatch):
    monkeypatch.setattr(ks, "WATCH_S", 0.01)
    monkeypatch.setattr(ks, "RELAUNCH_DELAY_S", 0.01)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    s = ks.Session(TOKEN, "http://cloud.test")
    s.waiting_url = "http://127.0.0.1:8092/waiting"
    launched = []
    def launch(browser, url):
        launched.append(url)
        if len(launched) > ks.FAST_EXIT_LIMIT + 1:
            s.exit.set()
        s._signin = FakeProc(10**9)          # a sign-in window opens while this kiosk window is up
        threading.Timer(0.05, lambda: setattr(s, "_signin", None)).start()   # …and closes again
        return FakeProc(10**9)
    ks.watch(s, "/usr/bin/google-chrome", launch=launch)   # never raises ChromeKeepsClosing
    assert len(launched) == ks.FAST_EXIT_LIMIT + 2
    assert set(launched) == {"http://127.0.0.1:8092/waiting"}
    assert len(closed) >= ks.FAST_EXIT_LIMIT + 1
```

Also update:
- **`test_run_order_lock_watch_close_restore`:** a `close_signin` step comes before Chrome's close in the recorded order. Record it with `monkeypatch.setattr(ks.Session, "close_signin", …)`.
- **`test_stop_chrome_cli_closes_the_kiosk_profile`:** it also expects `signin_profile_dir(b)` for each browser.
- **Every assertion that `/v1/system`'s or `/v1/state`'s `system` equals `SYS`:** it becomes `{**SYS, "signin_open": False}`.

- [ ] **Step 2: Run the tests and check that they fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_kiosk_session.py -k "signin or stop_chrome or run_order"`

Expected: FAIL with `AttributeError: … 'signin_profile_dir'` (and the others).

- [ ] **Step 3: Implement**

- **`launch_signin`:**
  - `stop_kiosk_chrome(profile)` (it works for any profile: a sign-in window left by a SIGKILLed session);
  - `shutil.rmtree(profile, ignore_errors=True)`, then `profile.mkdir(parents=True)`;
  - `subprocess.Popen([browser, *SIGNIN_FLAGS, f"--user-data-dir={profile}", f"--app={SIGNIN_START_URL}"], stdin/stdout/stderr=DEVNULL, start_new_session=True)`, in the user's own environment, like `launch_chrome`.
- **`Session.__init__`:** `self.browser = ""`, `self._signin: subprocess.Popen | None = None`, `self._signin_lock = threading.Lock()`. `signin_open` is `self._signin is not None`.
- **`open_signin`:**
  - under the lock: an open window (`_signin` not None) → `True` with no second launch;
  - no `browser` → `False`;
  - `launch(self.browser, signin_profile_dir(self.browser))`. On `OSError`: log `can't open the network sign-in window (<strerror>)` and return `False`.
  - On success: store the process, log `opened the network sign-in window`, start a daemon thread (`name="signin"`) running `_watch_signin(proc)`, return `True`.
- **`_watch_signin(proc)`:**
  - `while not self.exit.wait(SIGNIN_CHECK_S):` stop when `proc.poll() is not None` (log `the sign-in window was closed`);
  - or stop when `connectivity(check=True) == "full"` (log `the network lets traffic through; closing the sign-in window`);
  - then `self.close_signin()`.
- **`close_signin`:**
  - under the lock: nothing open → return;
  - otherwise `close_chrome(proc)`, `shutil.rmtree(signin_profile_dir(self.browser), ignore_errors=True)`, `self._signin = None`;
  - then, outside the lock, `self.forget_system()` and `self.wake_check()`.
- **`system()`:** returns `{**info, "signin_open": self.signin_open}`. It never mutates the cached dict.
- **`do_POST` `/v1/wifi/signin`:** the body is already checked to be a JSON object. `self._json(200, {"ok": True})` if `self.session.open_signin()`, else `self._json(422, {"error": "failed"})`.
- **`watch`:**
  - at the top of each turn, while `session.signin_open`, wait `WATCH_S` and loop, launching nothing;
  - inside the `proc.poll()` loop, when `session.signin_open` becomes true: `close_chrome(proc)` and mark the window as hidden;
  - a hidden window skips the fast-exit count (reset `fast = 0`), the relaunch delay and the "Chrome closed" log line. Log `closing the kiosk window while the sign-in window is open` once instead;
  - the next launch, after the sign-in ends, goes to `session.waiting_url` as usual.
- **`run`:** sets `session.browser = browser` before the helper thread starts. Its `finally` calls `session.close_signin()` before `close_chrome(session.chrome)`.
- **`main` `stop-chrome`:** for each browser (`argv[2]`, or `google-chrome` and `/snap/bin/chromium`), stops both `profile_dir(b)` and `signin_profile_dir(b)`, deduplicated as today.
- **Module docstring and the README's "How it works" list** (`kiosk_laptop/README.md` ~line 325) get one line each:

  > For a network with a sign-in page, the helper opens a separate Chrome window on a throw-away profile (`…/chrome-signin`). It closes the kiosk window until that window closes, and closes the window itself once NetworkManager reports full connectivity.

- [ ] **Step 4: Run the whole session test file**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_kiosk_session.py`

Expected: all pass.

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/installer/kiosk_session.py kiosk_laptop/installer/tests/test_kiosk_session.py kiosk_laptop/README.md
git commit -m "feat(kiosk-session): network sign-in window that closes itself once signed in"
```

---

### Task 3: The startup screen's Wi-Fi dialog and sign-in button

**Files:**
- Modify: `kiosk_laptop/installer/kiosk_session.py`: `WAITING_HTML` (~912–1035).
- Modify: `kiosk_laptop/README.md`: the "Kiosk lockdown (Linux)" bullet about the Connecting screen (~line 306).
- Test: `kiosk_laptop/installer/tests/test_kiosk_session.py`

**Interfaces:**
- Consumes:
  - `GET /v1/state` (`ready`, `cloud`, `last_attempt`, `system` with `network`, `wifi`, `connectivity`, `signin_open`);
  - `GET /v1/wifi` → `{networks: [{ssid, signal, secure, active}], wired: {connected, device} | null}`;
  - `POST /v1/wifi/join` `{ssid, password}` → 200, or 422 `{error}`;
  - `POST /v1/wifi/signin` `{}` (Task 2).
- Produces: a block of pure functions in the page script, between the lines `/* pure:start */` and `/* pure:end */`, with no DOM use inside it:
  - `networkText(sys) -> string`
  - `signinState(st) -> 'notice' | 'button' | null`
  - `signinNotice(sys) -> string`
  - `describe(n) -> string`
  - `wiredText(w) -> string`
  - `joinErrorText(code, ssid) -> string`
  - `mayForward(st, pinIsOpen, wifiHeld) -> boolean`

**The copy, exactly:**
- **Under the status lines:** a `.ghost` button `Choose Wi-Fi network` (`id="wifi-open"`), always shown. Next to it, a `.solid` button `Open sign-in page` (`id="signin-open"`), shown while `signinState(st)` isn't null. Below them, a status line `id="signin-msg"`, `role="status"`.
- **The status line:**
  - `Network: ` + `networkText`: `Wi-Fi: <ssid>`, `Wired network` or `No network`;
  - add ` (sign-in needed)` when `connectivity === 'portal'` and the network isn't `none`.
- **Dialog** (`id="wifi-scrim"`, card `role="dialog"`, `aria-label="Wi-Fi"`, the same `.card` look as the PIN pad, `border-radius: 16px`):
  - eyebrow `This laptop`, title `Wi-Fi`, hint `Pick a Wi-Fi network to join.`;
  - section labels `Wired` and `Wi-Fi`.
- **Wired line:** `Checking…` until the first list; `Couldn't read the wired status.` if that failed; then `No wired adapter`, `Connected (<device>)` or `Not connected (<device>)`.
- **List states:** `Looking for Wi-Fi networks…`, `Couldn't read the Wi-Fi networks. Trying again…`, `No Wi-Fi networks found.`
- **Each network** is a `<button type="button" role="radio" aria-checked>`. It shows the SSID, then `NN% signal · Secured|Open`, plus ` · Connected` for the network in use.
- **Foot, always visible:**
  - the password field (label `Password`, `type="password"`, `autocomplete="new-password"`, `spellcheck="false"`, `maxlength="128"`), shown only for a secured network that isn't connected;
  - the error line (`role="alert"`) and the notice line (`role="status"`);
  - the sign-in line: the notice `signinNotice(sys)` (`<ssid> needs you to sign in.`, or `This network needs you to sign in.`) for `'notice'`, plus an `Open sign-in page` button for both states;
  - buttons `Close` and `Join`; Join reads `Joining…` while busy.
- **After a join:** `Connected to <ssid>.` on success. Errors use the `NetworkModal.tsx` copy:
  - `Couldn't join <ssid>. Check the password and try again.`
  - `<ssid> needs a password.`
  - `<ssid> is out of range.`
  - `Couldn't reach the kiosk helper on this laptop. Try again.`
  - `Couldn't join <ssid>.`
- **Sign-in request:**
  - success: `Opening the sign-in page. The kiosk comes back once you're signed in or you close that window.`;
  - failure: `Couldn't open the sign-in page. Try again.`

**Rules:**
- **`signinState(st)`:**
  - `connectivity === 'portal'` → `'notice'`;
  - `'limited'` → `'button'`;
  - `'unknown'` while `system.network !== 'none'` and `!st.cloud` → `'button'`;
  - otherwise, including a missing `connectivity`, `null`.
- **The list** is read on open and again 15 s after each read settles, only while the dialog is open, never during a join. A read asked for during a read runs once after it.
- **Fetch timeouts** (an `AbortController`): `/v1/wifi` 25 s, `/v1/wifi/join` 65 s, `/v1/wifi/signin` 15 s. A network error maps to the code `unreachable`.
- **The password is cleared** after every join request, whatever the answer.
- **Every SSID and message is set with `textContent`.** The script never uses `innerHTML`.
- **The poll** forwards only when `mayForward(st, pinOpen(), wifiHeld())`. `wifiHeld` is true while the dialog is open and the password isn't empty, a join is under way, or a sign-in request is under way.
- **Esc:** with the dialog open, Esc closes it unless a join is under way. Otherwise Esc toggles the PIN pad as today.
- **Scrolling:** the dialog is at most `calc(100vh - 48px)` high. Only its body scrolls, with `scrollbar-width: thin; scrollbar-color: var(--paper-line) transparent` and matching `::-webkit-scrollbar` rules.

- [ ] **Step 1: Write the failing tests**

```python
def test_waiting_page_has_the_wifi_dialog_and_signin_button(helper):
    _, port = helper
    page = call(port, "GET", "/waiting")[2].decode()
    for want in ('id="wifi-open"', "Choose Wi-Fi network", 'id="wifi-scrim"', 'id="signin-open"',
                 "Open sign-in page", "/v1/wifi/join", "/v1/wifi/signin", 'maxlength="128"',
                 "Pick a Wi-Fi network to join.", "/* pure:start */", "/* pure:end */"):
        assert want in page
    assert "innerHTML" not in page and "insertAdjacentHTML" not in page and "outerHTML" not in page


NODE_CHECKS = r"""
const eq = (a, b) => { if (JSON.stringify(a) !== JSON.stringify(b)) throw new Error(JSON.stringify(a) + ' !== ' + JSON.stringify(b)); };
const W = (c) => ({ network: 'wifi', wifi: { ssid: 'Lobby', signal: 50 }, connectivity: c });
eq(networkText(W('portal')), 'Wi-Fi: Lobby (sign-in needed)');
eq(networkText(W('full')), 'Wi-Fi: Lobby');
eq(networkText({ network: 'wired', connectivity: 'portal' }), 'Wired network (sign-in needed)');
eq(networkText({ network: 'none', connectivity: 'portal' }), 'No network');
eq(networkText(null), 'No network');
eq(signinState({ cloud: false, system: W('portal') }), 'notice');
eq(signinState({ cloud: true, system: W('limited') }), 'button');
eq(signinState({ cloud: false, system: W('unknown') }), 'button');
eq(signinState({ cloud: true, system: W('unknown') }), null);
eq(signinState({ cloud: false, system: { network: 'none', connectivity: 'unknown' } }), null);
eq(signinState({ cloud: false, system: W('full') }), null);
eq(signinState({ cloud: false, system: { network: 'wifi', wifi: { ssid: 'Lobby', signal: 50 } } }), null);
eq(signinState(null), null);
eq(signinNotice(W('portal')), 'Lobby needs you to sign in.');
eq(signinNotice({ network: 'wired', connectivity: 'portal' }), 'This network needs you to sign in.');
eq(describe({ ssid: 'A', signal: 72, secure: true, active: true }), '72% signal · Secured · Connected');
eq(describe({ ssid: 'B', signal: 5, secure: false, active: false }), '5% signal · Open');
eq(wiredText(null), 'No wired adapter');
eq(wiredText({ connected: true, device: 'enp1' }), 'Connected (enp1)');
eq(wiredText({ connected: false, device: 'enp1' }), 'Not connected (enp1)');
eq(joinErrorText('wrong_password', 'Lobby'), "Couldn't join Lobby. Check the password and try again.");
eq(joinErrorText('password_required', 'Lobby'), 'Lobby needs a password.');
eq(joinErrorText('not_found', 'Lobby'), 'Lobby is out of range.');
eq(joinErrorText('unreachable', 'Lobby'), "Couldn't reach the kiosk helper on this laptop. Try again.");
eq(joinErrorText('failed', 'Lobby'), "Couldn't join Lobby.");
eq(mayForward({ ready: true }, false, false), true);
eq(mayForward({ ready: true }, true, false), false);
eq(mayForward({ ready: true }, false, true), false);
eq(mayForward({ ready: false }, false, false), false);
"""


def test_waiting_page_helpers(ks, tmp_path):
    node = shutil.which("node")
    if not node:
        pytest.skip("node isn't installed")
    page = ks.WAITING_HTML
    block = page[page.index("/* pure:start */"):page.index("/* pure:end */")]
    script = tmp_path / "check.js"
    script.write_text(block + "\n" + NODE_CHECKS, encoding="utf-8")
    r = subprocess.run([node, str(script)], capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
```

(Add `import shutil` at the top of the test file if it's missing.)

- [ ] **Step 2: Run the tests and check that they fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_kiosk_session.py -k "waiting_page"`

Expected: FAIL on the missing `id="wifi-open"` and the missing `/* pure:start */` (`ValueError: substring not found`).

- [ ] **Step 3: Implement the page in `WAITING_HTML`**

Markup, CSS and script follow the copy and rules above, reusing the page's existing tokens and classes (`.scrim`, `.card`, `.head`, `.eyebrow`, `.hint`, `.body`, `.err`, `.foot`, `.ghost`, `.solid`). The pure block holds only the seven functions listed under Interfaces. The DOM code reads the last `/v1/state` answer to render:
- the status suffix;
- the screen's sign-in button;
- the dialog's sign-in line.

Keep the PIN pad and its handlers as they are, apart from the Esc rule and the forward check.

- [ ] **Step 4: Run the whole session test file**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_kiosk_session.py`

Expected: all pass. The node test is not skipped on this Mac.

- [ ] **Step 5: Check the page by eye in a browser, light and dark**

Write the rendered page to the scratchpad and open it in the browser pane, with fetch stubbed to answer `/v1/state`, `/v1/wifi`, `/v1/wifi/join` and `/v1/wifi/signin`:

```bash
python3 -c "import importlib.util,sys;s=importlib.util.spec_from_file_location('k','kiosk_laptop/installer/kiosk_session.py');m=importlib.util.module_from_spec(s);s.loader.exec_module(m);open(sys.argv[1],'w').write(m.waiting_page('t'*43))" <scratchpad>/waiting.html
```

Prepend a `<script>` that replaces `window.fetch` with canned answers: two networks, one secured; `connectivity: 'portal'`.

Check:
- the buttons;
- the dialog with 12+ networks (only the body scrolls, the foot stays put, no default scrollbar);
- the sign-in line;
- Esc;
- light and dark.

Screenshot each state. Don't commit the stub.

- [ ] **Step 6: Update the README bullet and commit**

The README's "Connecting to ServerSherpa…" bullet gains:

> A **Choose Wi-Fi network** button on that screen lists the Wi-Fi networks and joins one. When the network has a sign-in page, an **Open sign-in page** button opens it in its own window. The kiosk window closes while that window is open and comes back once you're signed in or you close it.

```bash
git add kiosk_laptop/installer/kiosk_session.py kiosk_laptop/installer/tests/test_kiosk_session.py kiosk_laptop/README.md
git commit -m "feat(kiosk-session): Wi-Fi dialog and sign-in button on the startup screen"
```

---

### Task 4: The kiosk app's Network dialog and tray show the sign-in state

**Files:**
- Modify: `kiosk/src/lib/hostHelper.ts`
- Modify: `kiosk/src/components/lockdown/NetworkModal.tsx`
- Modify: `kiosk/src/components/lockdown/SystemTray.tsx`
- Modify: the kiosk stylesheet that holds `.kiosk-net-foot` (find it with `grep -rn "kiosk-net-foot" kiosk/src`).
- Test: `kiosk/src/components/lockdown/NetworkModal.test.tsx`, `kiosk/src/components/lockdown/SystemTray.test.tsx`
- Modify: `kiosk_laptop/README.md`: the tray bullet (~line 321).

**Interfaces:**
- Consumes: `/v1/system`'s `connectivity` and `signin_open` and `POST /v1/wifi/signin` (Tasks 1–2).
- Produces:
  - `export type Connectivity = 'full' | 'portal' | 'limited' | 'none' | 'unknown';`
  - `HostSystem` gains the optional `connectivity?: Connectivity` and `signin_open?: boolean`.
  - `export const openSignin = () => call<{ ok: true }>('/v1/wifi/signin', { method: 'POST', body: {} }, 15_000);`
  - `NetworkModal` props become `{ onClose, onChanged, connectivity?: Connectivity }`.

**Behavior and copy:**
- **`NetworkModal`, `connectivity === 'portal'`:** the foot's left column (`.kiosk-net-foot`) shows a notice line, `<connected network's ssid> needs you to sign in.` (or `This network needs you to sign in.`), plus an `Open sign-in page` button (`mini-btn`).
- **`connectivity === 'limited'`:** the button only.
- **Anything else, including `undefined`:** neither.
- **The button** calls `openSignin()` and is disabled while that request or a join runs. Success shows the note `Opening the sign-in page. The kiosk comes back once you're signed in or you close that window.` Failure shows the error `Couldn't open the sign-in page. Try again.`
- **`SystemTray`:**
  - when `system.connectivity === 'portal'` and `network !== 'none'`, the visible label, the `aria-label` (`Network: <label>`) and the `title` all end with ` (sign-in needed)`;
  - it passes `connectivity={system.connectivity}` to `NetworkModal`.

- [ ] **Step 1: Link the main checkout's `node_modules` into this worktree (never `npm install` here)**

```bash
ln -s /Users/jrh1812/Developer/BaseCampV3/kiosk/node_modules kiosk/node_modules
```

Run `cd kiosk && npx vitest run src/components/lockdown`. Expected: the existing lockdown tests pass. Don't commit the link: `node_modules` is git-ignored.

- [ ] **Step 2: Write the failing tests**

In `NetworkModal.test.tsx`, following its existing `hostHelper` mock, add `openSignin` to the mock:
- `'shows the sign-in notice and button when the network needs a sign-in'`:
  - connectivity `'portal'`, with an active network `CSG-Ops` in the list;
  - expects the text `CSG-Ops needs you to sign in.` and a button named `Open sign-in page`.
- `'offers only the button on limited connectivity'`: no `needs you to sign in` text; the button is there.
- `'shows no sign-in parts when the helper sends no connectivity'`: neither.
- `'opens the sign-in page'`: a click calls `openSignin` once and shows the success note text.
- `'says so when the sign-in page cannot open'`: `openSignin` rejects with `new HelperError('failed')` and shows `Couldn't open the sign-in page. Try again.`

In `SystemTray.test.tsx`:
- `'marks the network button when a sign-in is needed'`:
  - system `{ network: 'wifi', wifi: { ssid: 'Lobby', signal: 60 }, connectivity: 'portal', … }`;
  - the button's accessible name is `Network: Lobby (sign-in needed)` and its title ends with ` (sign-in needed)`.
- `'no mark without connectivity'`: the same system without `connectivity` → `Network: Lobby`.

- [ ] **Step 3: Run the tests and check that they fail**

Run: `cd kiosk && npx vitest run src/components/lockdown`

Expected: the new tests FAIL (no `Open sign-in page`, no suffix).

- [ ] **Step 4: Implement**, per the behavior above.

- [ ] **Step 5: Run the lockdown tests, the whole kiosk suite and the type check**

- Run: `cd kiosk && npx vitest run src/components/lockdown src/lib`. Expected: all pass.
- Run: `cd kiosk && npx tsc -b`. Expected: no errors.
- Run: `cd kiosk && npx vitest run`. Expected: all pass. A failure is only acceptable if the same test fails on main at `be360d5e7`; check it there before calling it pre-existing.

- [ ] **Step 6: Update the README and commit**

The README tray bullet becomes:

> The kiosk's top bar shows the battery and the Wi-Fi network. Tap the network to see the wired connection or join a Wi-Fi network. When the network asks you to sign in, the network button says so and the Network dialog offers **Open sign-in page**.

```bash
git add kiosk/src/lib/hostHelper.ts kiosk/src/components/lockdown kiosk/src/styles kiosk_laptop/README.md
git commit -m "feat(kiosk): Network dialog and tray show when the network needs a sign-in"
```

(Stage only the stylesheet you changed, wherever it lives.)

---

## After the tasks

- **Full installer suite:** `python3 -m pytest -q kiosk_laptop/installer/tests` (the baseline on main is 923 passed, 1 skipped, plus this plan's new tests).
- **Still owed on a real Ubuntu laptop** (in the final report, not built here):
  - join from the startup screen with no saved networks;
  - a sign-in network (a GL.iNet router's splash page);
  - the kiosk closing and coming back around the sign-in window;
  - polkit letting the desktop user join;
  - whether GNOME's own Hotspot Login also pops up.
