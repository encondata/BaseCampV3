"""kiosk_session.py (Linux kiosk lockdown): the GNOME lock, system info and
Wi-Fi join (Task 2); the helper server and the watcher (Task 3). Every tool
goes through run_cmd, which these tests replace."""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

SESSION_PY = Path(__file__).resolve().parents[1] / "kiosk_session.py"
SIGNIN_THREAD_STOP_S = 10.0


def load(name="kiosk_session_under_test"):
    spec = importlib.util.spec_from_file_location(name, SESSION_PY)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def signin_threads() -> list:
    """The sign-in window's threads still running: its watcher ("signin"),
    its probe ("signin-probe") and the check after a window closed by hand
    ("signin-recheck")."""
    return [t for t in threading.enumerate() if t.name.startswith("signin")]


@pytest.fixture
def ks(tmp_path, monkeypatch):
    """The module, loaded fresh, with HOME and the state folder in tmp_path.
    It asks for monkeypatch, so its teardown runs first: every Session the
    test made is stopped and its sign-in threads have ended while the test's
    fakes (close_chrome, connectivity, …) and HOME are still in place. A
    failed assertion half-way through a sign-in test can't leave a thread
    that later probes the real network or clears the real HOME's profile."""
    (tmp_path / "home").mkdir()
    (tmp_path / "kiosk").mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("KIOSK_DIR", str(tmp_path / "kiosk"))
    mod = load()
    # Never the real edge: by default its /config.js says the lockdown is there.
    mod.fetch_text = lambda url, timeout=5: CAPABLE_JS
    sessions = []
    made = mod.Session.__init__

    def tracked(self, *args, **kwargs):
        made(self, *args, **kwargs)
        sessions.append(self)
    mod.Session.__init__ = tracked
    yield mod
    for s in sessions:
        s.stop()
    end = time.monotonic() + SIGNIN_THREAD_STOP_S
    for t in signin_threads():
        t.join(max(0.0, end - time.monotonic()))
    left = [t.name for t in signin_threads()]
    assert not left, f"sign-in threads still running after the test: {left}"


CAPABLE_JS = ('window.__KIOSK_CONFIG__ = { apiUrl: window.location.origin, portalUrl: "https://p.test", '
              '"mode": "laptop", "lanAccess": false, "hostOs": "linux", '
              '"identity": {"serial": "K-1", "name": "Kiosk 1"} };\n')
OLD_JS = ('window.__KIOSK_CONFIG__ = { apiUrl: window.location.origin, portalUrl: "https://p.test", '
          '"mode": "laptop", "lanAccess": false, "identity": {"serial": "K-1", "name": "Kiosk 1"} };\n')


def done(cmd, rc=0, out="", err=""):
    return subprocess.CompletedProcess(cmd, rc, out, err)


class Tools:
    """run_cmd's stand-in: a gsettings store ((schema, key) -> printed value),
    an nmcli answer function, and every call with its stdin."""

    def __init__(self, values=None, nmcli=None):
        self.values = dict(values or {})
        self.fail = set()
        self.down = False          # gsettings itself failing (D-Bus not ready, timeout)
        self.nmcli = nmcli or (lambda cmd, stdin: done(cmd, 1))
        self.calls = []
        self.timeouts = []         # each call's timeout, in step with calls

    def __call__(self, cmd, *, stdin=None, timeout=10):
        self.calls.append((list(cmd), stdin))
        self.timeouts.append(timeout)
        if cmd[0] == "gsettings":
            verb, schema, key = cmd[1], cmd[2], cmd[3]
            if self.down:
                return done(cmd, 1, err="error: Cannot autolaunch D-Bus without X11 $DISPLAY")
            if (schema, key) not in self.values:
                return done(cmd, 1, err="No such key")
            if verb == "get":
                return done(cmd, 0, self.values[(schema, key)] + "\n")
            if (schema, key) in self.fail:
                return done(cmd, 1, err="write failed")
            self.values[(schema, key)] = cmd[4] if verb == "set" else "DEFAULT"
            return done(cmd)
        if cmd[0] == "nmcli":
            return self.nmcli(cmd, stdin)
        return done(cmd, 127)


GNOME = {
    ("org.gnome.mutter", "overlay-key"): "'Super_L'",
    ("org.gnome.desktop.wm.keybindings", "switch-applications"): "['<Super>Tab', '<Alt>Tab']",
    ("org.gnome.desktop.interface", "enable-hot-corners"): "true",
    ("org.gnome.desktop.wm.preferences", "num-workspaces"): "4",
    ("org.gnome.mutter", "dynamic-workspaces"): "true",
    ("org.gnome.desktop.wm.keybindings", "switch-to-workspace-left"): "['<Super>Page_Up']",
}


# ── desktop lock ──────────────────────────────────────────────────────
def test_lock_keys_cover_the_four_groups(ks):
    keys = {(s, k): v for s, k, v in ks.LOCK_KEYS}
    assert keys[("org.gnome.mutter", "overlay-key")] == "''"
    assert keys[("org.gnome.shell.keybindings", "toggle-overview")] == "@as []"
    assert keys[("org.gnome.desktop.wm.keybindings", "switch-applications")] == "@as []"
    assert keys[("org.gnome.desktop.wm.keybindings", "switch-windows-backward")] == "@as []"
    assert keys[("org.gnome.desktop.interface", "enable-hot-corners")] == "false"
    assert keys[("org.gnome.desktop.wm.preferences", "num-workspaces")] == "1"
    assert keys[("org.gnome.desktop.wm.keybindings", "switch-to-workspace-12")] == "@as []"
    assert keys[("org.gnome.desktop.wm.keybindings", "move-to-workspace-last")] == "@as []"
    # Alt+F2 and Ctrl+Alt+T are real escapes, so they are locked too (spec §8)
    assert keys[("org.gnome.desktop.wm.keybindings", "panel-run-dialog")] == "@as []"
    assert keys[("org.gnome.settings-daemon.plugins.media-keys", "terminal")] == "@as []"


def test_lock_saves_first_then_locks_and_restore_puts_everything_back(ks, monkeypatch):
    tools = Tools(GNOME)
    order = []
    real_write = ks.write_saved
    monkeypatch.setattr(ks, "write_saved", lambda items: (order.append("saved"), real_write(items)))
    monkeypatch.setattr(ks, "run_cmd", lambda cmd, **kw: (order.append(cmd[1]), tools(cmd, **kw))[1])
    assert ks.lock_desktop() == len(GNOME)
    assert order.index("saved") < order.index("set")          # on disk before anything changes
    assert tools.values[("org.gnome.mutter", "overlay-key")] == "''"
    assert tools.values[("org.gnome.desktop.interface", "enable-hot-corners")] == "false"
    lock = ks.state_dir() / "desktop-lock.json"
    assert oct(lock.stat().st_mode & 0o777) == "0o600"
    assert ks.restore_desktop() is True
    assert tools.values == GNOME
    assert not lock.exists()


def test_relock_after_a_crash_keeps_the_originals(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    ks.lock_desktop()
    ks.lock_desktop()                                          # next sign-in, file still there
    assert ks.restore_desktop() is True
    assert tools.values == GNOME


def test_a_value_already_locked_is_reset_to_the_default(ks, monkeypatch):
    tools = Tools({**GNOME, ("org.gnome.mutter", "overlay-key"): "''"})   # a lost file left it locked
    monkeypatch.setattr(ks, "run_cmd", tools)
    ks.lock_desktop()
    saved = json.loads((ks.state_dir() / "desktop-lock.json").read_text())["saved"]
    assert {"schema": "org.gnome.mutter", "key": "overlay-key", "value": None} in saved
    ks.restore_desktop()
    assert tools.values[("org.gnome.mutter", "overlay-key")] == "DEFAULT"


def test_keys_missing_on_this_desktop_are_skipped(ks, monkeypatch):
    tools = Tools({("org.gnome.mutter", "overlay-key"): "'Super_L'"})
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.lock_desktop() == 1
    sets = [c for c, _ in tools.calls if c[1] == "set"]
    assert sets == [["gsettings", "set", "org.gnome.mutter", "overlay-key", "''"]]


def test_a_key_that_fails_to_restore_stays_for_next_time(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    ks.lock_desktop()
    tools.fail.add(("org.gnome.mutter", "overlay-key"))
    assert ks.restore_desktop() is False
    left = json.loads((ks.state_dir() / "desktop-lock.json").read_text())["saved"]
    assert left == [{"schema": "org.gnome.mutter", "key": "overlay-key", "value": "'Super_L'"}]
    tools.fail.clear()
    assert ks.restore_desktop() is True and tools.values == GNOME


def test_nothing_is_locked_when_the_originals_cant_be_saved(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    def refuse(items):
        raise OSError("read-only")
    monkeypatch.setattr(ks, "write_saved", refuse)
    assert ks.lock_desktop() == 0
    assert tools.values == GNOME


def test_restore_without_a_file_and_nothing_locked_changes_nothing(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.restore_desktop() is True
    assert tools.values == GNOME
    assert [c for c, _ in tools.calls if c[1] != "get"] == []


LOCKED = {
    ("org.gnome.mutter", "overlay-key"): "''",                                   # locked
    ("org.gnome.desktop.interface", "enable-hot-corners"): "false",              # locked
    ("org.gnome.desktop.wm.preferences", "num-workspaces"): "4",                 # not the locked value
    ("org.gnome.desktop.wm.keybindings", "switch-applications"): "@as []",       # locked
}


def test_restore_without_a_file_resets_the_keys_still_locked(ks, monkeypatch):
    tools = Tools(LOCKED)
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.restore_desktop() is True
    resets = sorted((c[2], c[3]) for c, _ in tools.calls if c[1] == "reset")
    assert resets == sorted([("org.gnome.mutter", "overlay-key"), ("org.gnome.desktop.interface", "enable-hot-corners"),
                             ("org.gnome.desktop.wm.keybindings", "switch-applications")])
    assert tools.values[("org.gnome.desktop.wm.preferences", "num-workspaces")] == "4"
    assert [c for c, _ in tools.calls if c[1] == "set"] == []


def test_a_corrupt_file_is_kept_aside_and_the_locked_keys_reset(ks, monkeypatch):
    tools = Tools(LOCKED)
    monkeypatch.setattr(ks, "run_cmd", tools)
    lock = ks.state_dir() / "desktop-lock.json"
    lock.parent.mkdir(parents=True)
    lock.write_text('{"version": 1, "saved": [{"sch')
    assert ks.restore_desktop() is True
    assert tools.values[("org.gnome.mutter", "overlay-key")] == "DEFAULT"
    assert tools.values[("org.gnome.desktop.wm.preferences", "num-workspaces")] == "4"
    assert not lock.exists()
    assert (lock.parent / "desktop-lock.json.corrupt").read_text() == '{"version": 1, "saved": [{"sch'
    assert "corrupt" in (ks.state_dir() / "session.log").read_text()


def test_a_gsettings_outage_keeps_the_file(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    ks.lock_desktop()
    lock = ks.state_dir() / "desktop-lock.json"
    before = lock.read_text()
    tools.down = True
    assert ks.restore_desktop() is False
    assert json.loads(lock.read_text()) == json.loads(before)
    tools.down = False
    assert ks.restore_desktop() is True and tools.values == GNOME and not lock.exists()


def test_a_missing_schema_or_key_is_dropped_on_restore(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    ks.lock_desktop()
    del tools.values[("org.gnome.mutter", "overlay-key")]        # gone since: "No such key"
    assert ks.restore_desktop() is True
    assert not (ks.state_dir() / "desktop-lock.json").exists()


def test_without_a_file_an_outage_reports_failure(ks, monkeypatch):
    tools = Tools(LOCKED)
    tools.down = True
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.restore_desktop() is False


def test_relock_fills_in_keys_missing_from_a_partial_file(ks, monkeypatch):
    tools = Tools({**GNOME, ("org.gnome.desktop.interface", "enable-hot-corners"): "false"})
    monkeypatch.setattr(ks, "run_cmd", tools)
    lock = ks.state_dir() / "desktop-lock.json"
    lock.parent.mkdir(parents=True)
    partial = [{"schema": "org.gnome.mutter", "key": "overlay-key", "value": "'Super_L'"}]
    lock.write_text(json.dumps({"version": 1, "saved": partial}))
    tools.values[("org.gnome.mutter", "overlay-key")] = "''"     # locked by the crashed session
    order = []
    real_write = ks.write_saved
    monkeypatch.setattr(ks, "write_saved", lambda items: (order.append("saved"), real_write(items)))
    real_run = tools
    monkeypatch.setattr(ks, "run_cmd", lambda cmd, **kw: (order.append(cmd[1]), real_run(cmd, **kw))[1])
    assert ks.lock_desktop() == len(GNOME)
    assert order.index("saved") < order.index("set")
    saved = {(i["schema"], i["key"]): i["value"] for i in json.loads(lock.read_text())["saved"]}
    assert saved[("org.gnome.mutter", "overlay-key")] == "'Super_L'"            # never overwritten
    assert saved[("org.gnome.desktop.interface", "enable-hot-corners")] is None  # already locked
    assert saved[("org.gnome.desktop.wm.preferences", "num-workspaces")] == "4"
    assert len(saved) == len(GNOME)
    assert ks.restore_desktop() is True
    assert tools.values == {**GNOME, ("org.gnome.desktop.interface", "enable-hot-corners"): "DEFAULT"}


def test_relock_with_a_partial_file_that_cant_be_rewritten_locks_only_the_saved_keys(ks, monkeypatch):
    tools = Tools(GNOME)
    monkeypatch.setattr(ks, "run_cmd", tools)
    lock = ks.state_dir() / "desktop-lock.json"
    lock.parent.mkdir(parents=True)
    lock.write_text(json.dumps({"version": 1, "saved": [
        {"schema": "org.gnome.mutter", "key": "overlay-key", "value": "'Super_L'"}]}))
    def refuse(items):
        raise OSError("read-only")
    monkeypatch.setattr(ks, "write_saved", refuse)
    assert ks.lock_desktop() == 1
    assert [c for c, _ in tools.calls if c[1] == "set"] == [["gsettings", "set", "org.gnome.mutter", "overlay-key", "''"]]


def test_restore_cleanup_cli_removes_the_one_shot_entry_and_its_copy(tmp_path):
    home, state = tmp_path / "home", tmp_path / "state"
    auto = home / ".config" / "autostart"; auto.mkdir(parents=True)
    (auto / "serversherpa-kiosk-restore.desktop").write_text("[Desktop Entry]\n")
    (state / "serversherpa-kiosk").mkdir(parents=True)
    copy = state / "serversherpa-kiosk" / "kiosk_session.py"
    copy.write_text(SESSION_PY.read_text())
    (state / "serversherpa-kiosk" / "desktop-lock.json").write_text(
        json.dumps({"version": 1, "saved": [{"schema": "org.gnome.mutter", "key": "overlay-key", "value": "'Super_L'"}]}))
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "gsettings").write_text(
        '#!/bin/sh\necho "No such schema \u201c$3\u201d" >&2\nexit 1\n'); (bindir / "gsettings").chmod(0o755)
    env = {**os.environ, "HOME": str(home), "XDG_STATE_HOME": str(state), "PATH": f"{bindir}:/usr/bin:/bin"}
    r = subprocess.run([sys.executable, str(copy), "restore", "--cleanup"], env=env, capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
    assert not (auto / "serversherpa-kiosk-restore.desktop").exists() and not copy.exists()
    assert not (state / "serversherpa-kiosk" / "desktop-lock.json").exists()


def test_restore_cleanup_cli_keeps_everything_when_gsettings_fails(tmp_path):
    home, state = tmp_path / "home", tmp_path / "state"
    auto = home / ".config" / "autostart"; auto.mkdir(parents=True)
    entry = auto / "serversherpa-kiosk-restore.desktop"
    entry.write_text("[Desktop Entry]\n")
    (state / "serversherpa-kiosk").mkdir(parents=True)
    copy = state / "serversherpa-kiosk" / "kiosk_session.py"
    copy.write_text(SESSION_PY.read_text())
    lock = state / "serversherpa-kiosk" / "desktop-lock.json"
    lock.write_text(json.dumps({"version": 1, "saved": [
        {"schema": "org.gnome.mutter", "key": "overlay-key", "value": "'Super_L'"}]}))
    before = lock.read_text()
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "gsettings").write_text(
        "#!/bin/sh\necho 'error: Failed to connect to the D-Bus session bus' >&2\nexit 1\n")
    (bindir / "gsettings").chmod(0o755)
    env = {**os.environ, "HOME": str(home), "XDG_STATE_HOME": str(state), "PATH": f"{bindir}:/usr/bin:/bin"}
    r = subprocess.run([sys.executable, str(copy), "restore", "--cleanup"], env=env, capture_output=True, text=True)
    assert r.returncode != 0
    assert json.loads(lock.read_text()) == json.loads(before)
    assert entry.exists() and copy.exists()


def test_cleanup_restore_entry_survives_an_oserror(ks, monkeypatch):
    def boom(self, missing_ok=False):
        raise PermissionError("denied")
    with monkeypatch.context() as m:
        m.setattr(Path, "unlink", boom)
        ks.cleanup_restore_entry()                             # no exception
    assert "denied" in (ks.state_dir() / "session.log").read_text()


def test_tools_run_in_the_c_locale(ks, monkeypatch):
    seen = {}
    def fake_run(cmd, **kw):
        seen.update(kw)
        return done(cmd)
    monkeypatch.setenv("LANG", "de_DE.UTF-8")
    monkeypatch.setenv("LC_ALL", "de_DE.UTF-8")
    monkeypatch.setenv("LANGUAGE", "de")
    monkeypatch.setenv("KIOSK_MARKER", "kept")
    monkeypatch.setattr(ks.subprocess, "run", fake_run)
    ks.run_cmd(["nmcli", "device", "status"])
    env = seen["env"]
    assert env["LC_ALL"].split(".")[0] == "C"
    assert "LANGUAGE" not in env                               # gettext would still translate
    assert env["KIOSK_MARKER"] == "kept" and env["PATH"] == os.environ["PATH"]


# ── battery and network ───────────────────────────────────────────────
def supply(root, name, **files):
    d = root / name; d.mkdir(parents=True)
    for k, v in files.items():
        (d / k).write_text(f"{v}\n")


def test_battery_from_sysfs(ks, tmp_path):
    root = tmp_path / "ps"
    supply(root, "AC", type="Mains", online="1")
    supply(root, "hidpp_battery_0", type="Battery", scope="Device", capacity="12", status="Discharging")
    supply(root, "BAT0", type="Battery", capacity="87", status="Not charging")
    assert ks.battery(root) == {"percent": 87, "charging": True}
    (root / "AC" / "online").write_text("0\n")
    (root / "BAT0" / "status").write_text("Discharging\n")
    assert ks.battery(root) == {"percent": 87, "charging": False}
    assert ks.battery(tmp_path / "missing") is None


def test_battery_counts_a_usb_c_charger(ks, tmp_path):
    root = tmp_path / "ps"
    supply(root, "ucsi-source-psy-USBC000:001", type="USB", online="1")
    supply(root, "BAT0", type="Battery", capacity="64", status="Not charging")
    assert ks.battery(root) == {"percent": 64, "charging": True}
    (root / "ucsi-source-psy-USBC000:001" / "online").write_text("0\n")
    assert ks.battery(root) == {"percent": 64, "charging": False}


def test_nmcli_fields_unescape(ks):
    assert ks.nmcli_fields(r"*:Cafe\: Guest:72:WPA2") == ["*", "Cafe: Guest", "72", "WPA2"]
    assert ks.nmcli_fields(r" :back\\slash:5:") == [" ", "back\\slash", "5", ""]
    assert ks.nmcli_fields("*:trailing\\") == ["*", "trailing\\"]
    assert ks.nmcli_fields("\\") == ["\\"]


WIFI = "\n".join([
    " :CSG-Ops:40:WPA2", "*:CSG-Ops:72:WPA2", " ::80:WPA2", " :Guest:55:", " :Lobby:90:--",
]) + "\n"
DEVICES = "docker0:bridge:connected (externally)\nveth1a2:ethernet:unmanaged\nenp0s31f6:ethernet:connected\nwlp2s0:wifi:connected\n"


def nm(cmd, stdin):
    if cmd[:6] == ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY", "device", "wifi"]:
        return done(cmd, 0, WIFI)
    if cmd[:6] == ["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device", "status"]:
        return done(cmd, 0, DEVICES)
    return done(cmd, 1)


def test_wifi_networks_merge_bssids_drop_hidden_and_sort(ks, monkeypatch):
    tools = Tools(nmcli=nm)
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.wifi_networks() == [
        {"ssid": "CSG-Ops", "signal": 72, "secure": True, "active": True},
        {"ssid": "Lobby", "signal": 90, "secure": False, "active": False},
        {"ssid": "Guest", "signal": 55, "secure": False, "active": False},
    ]
    assert tools.calls[-1][0][-2:] == ["--rescan", "auto"]
    ks.wifi_networks(rescan=False)
    assert tools.calls[-1][0][-2:] == ["--rescan", "no"]


def test_the_connected_network_shows_the_in_use_access_points_signal(ks, monkeypatch):
    out = " :CSG-Ops:90:WPA2\n*:CSG-Ops:35:WPA2\n :CSG-Ops:60:WPA2\n :Lobby:50:--\n"
    monkeypatch.setattr(ks, "run_cmd", Tools(nmcli=lambda cmd, stdin: done(cmd, 0, out) if "wifi" in cmd else done(cmd, 1)))
    monkeypatch.setattr(ks, "POWER_SUPPLY", Path("/nonexistent-ps"))
    nets = ks.wifi_networks()
    assert nets[0] == {"ssid": "CSG-Ops", "signal": 35, "secure": True, "active": True}
    assert ks.system_info()["wifi"] == {"ssid": "CSG-Ops", "signal": 35}


def test_wired_status_and_system_info(ks, monkeypatch, tmp_path):
    monkeypatch.setattr(ks, "run_cmd", Tools(nmcli=nm))
    monkeypatch.setattr(ks, "POWER_SUPPLY", tmp_path / "none")
    assert ks.wired_status() == {"connected": True, "device": "enp0s31f6"}
    assert ks.system_info() == {"battery": None, "wifi": {"ssid": "CSG-Ops", "signal": 72},
                                "wired": {"connected": True, "device": "enp0s31f6"}, "network": "wifi",
                                "connectivity": "unknown"}
    monkeypatch.setattr(ks, "run_cmd", Tools(nmcli=lambda c, s: done(c, 1)))
    assert ks.system_info()["network"] == "none"


# ── Wi-Fi join ────────────────────────────────────────────────────────
def test_join_sends_the_password_on_stdin_only(ks, monkeypatch):
    tools = Tools(nmcli=lambda cmd, stdin: done(cmd, 0, "Device 'wlp2s0' successfully activated"))
    monkeypatch.setattr(ks, "run_cmd", tools)
    assert ks.join_wifi("CSG-Ops", "s3cret pass") == "ok"
    cmd, stdin = tools.calls[-1]
    assert cmd == ["nmcli", "--wait", "45", "--ask", "device", "wifi", "connect", "CSG-Ops"]
    assert stdin == "s3cret pass\n" and "s3cret pass" not in " ".join(cmd)
    assert ks.join_wifi("Guest", "") == "ok"
    assert tools.calls[-1] == (["nmcli", "--wait", "45", "device", "wifi", "connect", "Guest"], None)
    log = ks.state_dir() / "session.log"
    assert not log.exists() or "s3cret" not in log.read_text()


@pytest.mark.parametrize("err,password,code", [
    ("Error: Connection activation failed: Secrets were required, but not provided.", "x", "wrong_password"),
    ("Error: Connection activation failed: Secrets were required, but not provided.", "", "password_required"),
    ("Error: No network with SSID 'Nope' found.", "x", "not_found"),
    ("Error: something else", "x", "failed"),
])
def test_join_error_codes(ks, monkeypatch, err, password, code):
    monkeypatch.setattr(ks, "run_cmd", Tools(nmcli=lambda cmd, stdin: done(cmd, 4, "", err)))
    assert ks.join_wifi("Nope", password) == code


def test_join_input_checks(ks):
    assert ks.valid_ssid("CSG-Ops") and ks.valid_ssid("x" * 32)
    for bad in ("", "x" * 33, "a\nb", "a\x00", 5, None):
        assert not ks.valid_ssid(bad)
    assert ks.valid_password("") and ks.valid_password("p" * 128)
    for bad in ("p" * 129, "a\nb", "a\rb", None, 3):
        assert not ks.valid_password(bad)


# ── Start Kiosk icon ──────────────────────────────────────────────────
def test_start_icon_text(ks):
    t = ks.start_icon_text(Path("/opt/serversherpa-kiosk/launch.sh"))
    assert t.splitlines() == ["[Desktop Entry]", "Type=Application", "Name=Start Kiosk",
                              "Comment=Open the ServerSherpa kiosk", "Exec=/opt/serversherpa-kiosk/launch.sh",
                              "Icon=web-browser", "Terminal=false"]
    assert 'Exec="/opt/Server Sherpa/50%%/launch.sh"' in ks.start_icon_text(Path("/opt/Server Sherpa/50%/launch.sh"))


def test_ensure_start_icon_writes_marks_executable_and_trusted(ks, monkeypatch, tmp_path):
    tools = Tools()
    monkeypatch.setattr(ks, "run_cmd", tools)                  # xdg-user-dir missing: ~/Desktop
    ks.ensure_start_icon()
    f = tmp_path / "home" / "Desktop" / "serversherpa-start-kiosk.desktop"
    assert f.read_text() == ks.start_icon_text(ks.KIOSK_DIR / "launch.sh")
    assert f.stat().st_mode & 0o777 == 0o755
    assert (["gio", "set", str(f), "metadata::trusted", "true"], None) in tools.calls


# ── Task 3: helper server, waiting page, cloud check, watcher ─────────
import http.client
import socket

KIOSK = "http://localhost:8090"
TOKEN = "t" * 43
SYS = {"battery": None, "wifi": None, "wired": None, "network": "none"}


@pytest.fixture
def helper(ks, monkeypatch):
    monkeypatch.setattr(ks, "system_info", lambda: dict(SYS))
    # /proc/net/tcp isn't there on every test machine: the peer is "us"
    monkeypatch.setattr(ks, "peer_uid", lambda addr, port: os.getuid())
    session = ks.Session(TOKEN, "http://cloud.test")
    server = ks.HelperServer(session, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield session, server.server_port
    server.shutdown()
    server.server_close()


def call(port, method, path, *, host=None, origin=None, token=None, body=None, ctype="application/json"):
    headers = {"Host": host or f"127.0.0.1:{port}"}
    if origin:
        headers["Origin"] = origin
    if token:
        headers["X-Kiosk-Token"] = token
    data = None
    if body is not None:
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        headers["Content-Type"] = ctype
        headers["Content-Length"] = str(len(data))
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    conn.request(method, path, body=data, headers=headers)
    r = conn.getresponse()
    raw = r.read()
    hdrs = {k.lower(): v for k, v in r.getheaders()}
    conn.close()
    return r.status, hdrs, raw


def test_wrong_host_is_400(helper):
    _, port = helper
    for path in ("/waiting", "/v1/system"):
        assert call(port, "GET", path, host=f"evil.test:{port}", token=TOKEN)[0] == 400
        assert call(port, "GET", path, host=f"localhost:{port}", token=TOKEN)[0] == 400


def test_v1_needs_the_token_and_a_known_origin(helper):
    _, port = helper
    assert call(port, "GET", "/v1/system", origin=KIOSK)[0] == 403
    assert call(port, "GET", "/v1/system", origin=KIOSK, token="x" * 43)[0] == 403
    assert call(port, "GET", "/v1/system", origin="http://evil.test", token=TOKEN)[0] == 403
    assert call(port, "GET", "/v1/system", origin="http://10.10.48.57:8090", token=TOKEN)[0] == 403
    status, hdrs, raw = call(port, "GET", "/v1/system", origin=KIOSK, token=TOKEN)
    assert status == 200 and json.loads(raw) == {**SYS, "signin_open": False}
    assert hdrs["access-control-allow-origin"] == KIOSK
    status, hdrs, _ = call(port, "GET", "/v1/system", origin=f"http://127.0.0.1:{port}", token=TOKEN)
    assert status == 200 and "access-control-allow-origin" not in hdrs   # same origin: no CORS


def test_preflight_only_for_the_kiosk(helper):
    _, port = helper
    status, hdrs, _ = call(port, "OPTIONS", "/v1/exit", origin=KIOSK)
    assert status == 204
    assert hdrs["access-control-allow-origin"] == KIOSK
    assert "X-Kiosk-Token" in hdrs["access-control-allow-headers"]
    assert hdrs["access-control-allow-private-network"] == "true"
    assert call(port, "OPTIONS", "/v1/exit", origin="http://evil.test")[0] == 403


def test_waiting_page(helper):
    _, port = helper
    status, hdrs, raw = call(port, "GET", "/waiting")
    page = raw.decode()
    assert status == 200 and hdrs["content-type"].startswith("text/html")
    assert "Connecting to ServerSherpa" in page and TOKEN in page and '"http://localhost:8090"' in page
    assert "frame-ancestors 'none'" in hdrs["content-security-policy"] and hdrs["x-frame-options"] == "DENY"
    assert "access-control-allow-origin" not in hdrs
    assert call(port, "GET", "/waiting", origin="http://evil.test")[0] == 403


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


def test_state_is_ready_once_cloud_and_edge_answer(helper, ks, monkeypatch):
    session, port = helper
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: True)
    out = json.loads(call(port, "GET", "/v1/state", token=TOKEN)[2])
    assert out == {"ready": False, "cloud": False, "last_attempt": None, "system": {**SYS, "signin_open": False}}
    session.cloud_ok = session.edge_ok = True
    session.last_attempt_ms = 1762851900000
    out = json.loads(call(port, "GET", "/v1/state", token=TOKEN)[2])
    assert out["ready"] is True and out["last_attempt"] == 1762851900000


def test_exit_needs_the_pin(helper):
    session, port = helper
    status, _, raw = call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body={"pin": "CSG"})
    assert status == 403 and json.loads(raw) == {"error": "wrong_pin"} and not session.exit.is_set()
    status, _, raw = call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body={"pin": "csg"})
    # the answer goes out first, then the session is told to exit
    assert status == 200 and json.loads(raw) == {"ok": True} and session.exit.wait(2)


def test_post_body_rules(helper):
    session, port = helper
    assert call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body=b"pin=csg", ctype="text/plain")[0] == 400
    assert call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body=b"[1]")[0] == 400
    assert call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body={"pin": "x" * 5000})[0] == 400
    assert not session.exit.is_set()


def test_join_maps_codes_and_never_logs_the_password(helper, ks, monkeypatch):
    _, port = helper
    codes = iter(["wrong_password", "ok"])
    monkeypatch.setattr(ks, "join_wifi", lambda ssid, password: next(codes))
    body = {"ssid": "CSG-Ops", "password": "hunter2-secret"}
    status, _, raw = call(port, "POST", "/v1/wifi/join", origin=KIOSK, token=TOKEN, body=body)
    assert status == 422 and json.loads(raw) == {"error": "wrong_password"}
    status, _, raw = call(port, "POST", "/v1/wifi/join", origin=KIOSK, token=TOKEN, body=body)
    assert status == 200 and json.loads(raw) == {"ok": True}
    assert call(port, "POST", "/v1/wifi/join", origin=KIOSK, token=TOKEN, body={"ssid": "", "password": ""})[0] == 400
    log = ks.state_dir() / "session.log"
    assert "hunter2" not in log.read_text() and TOKEN not in log.read_text()


def test_check_once_tries_the_cloud_until_it_answers_then_only_the_edge(ks, monkeypatch):
    answers = {"http://cloud.test/system/status": [False, True], ks.EDGE_IDENTITY_URL: [True, True, True]}
    seen = []
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: (seen.append(url), answers[url].pop(0))[1])
    s = ks.Session(TOKEN, "http://cloud.test")
    s.check_once()
    assert not s.ready and s.last_attempt_ms is not None
    s.check_once()
    assert s.ready
    s.check_once()
    assert seen.count("http://cloud.test/system/status") == 2 and seen.count(ks.EDGE_IDENTITY_URL) == 3


class FakeProc:
    # Above Linux's PID_MAX_LIMIT (2**22): never a real process group, should
    # a real close_chrome ever reach one.
    PID = 2**30

    def __init__(self, life):
        self.life, self.returncode, self.pid = life, None, FakeProc.PID

    def poll(self):
        if self.life <= 0:
            self.returncode = 0
            return 0
        self.life -= 1
        return None


def test_watch_reopens_chrome_until_exit(ks, monkeypatch):
    monkeypatch.setattr(ks, "WATCH_S", 0.01)
    monkeypatch.setattr(ks, "RELAUNCH_DELAY_S", 0.01)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    s = ks.Session(TOKEN, "http://cloud.test")
    s.waiting_url = "http://127.0.0.1:8092/waiting"
    launched = []

    def launch(browser, url):
        launched.append((browser, url))
        if len(launched) == 3:
            s.exit.set()
        return FakeProc(2)
    ks.watch(s, "/usr/bin/google-chrome", launch=launch)
    assert launched == [("/usr/bin/google-chrome", "http://127.0.0.1:8092/waiting")] * 3
    assert closed == [s.chrome]


def test_launch_chrome_flags_and_profile(ks, monkeypatch, tmp_path):
    got = {}
    monkeypatch.setattr(ks.subprocess, "Popen", lambda args, **kw: got.update(args=args, kw=kw) or "proc")
    assert ks.launch_chrome("/usr/bin/google-chrome", "http://127.0.0.1:8092/waiting") == "proc"
    profile = tmp_path / "home" / ".local" / "share" / "serversherpa-kiosk" / "chrome"
    assert got["args"] == ["/usr/bin/google-chrome", *ks.CHROME_FLAGS, f"--user-data-dir={profile}",
                           "http://127.0.0.1:8092/waiting"]
    assert "--kiosk" in ks.CHROME_FLAGS and got["kw"]["start_new_session"] is True
    assert profile.is_dir()
    assert ks.profile_dir("/snap/bin/chromium") == tmp_path / "home" / "snap" / "chromium" / "common" / "serversherpa-kiosk"


def test_run_order_lock_watch_close_restore(ks, monkeypatch):
    events = []
    monkeypatch.setattr(ks, "HELPER_PORT", 0)
    monkeypatch.setattr(ks.signal, "signal", lambda *a: None)
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: False)
    monkeypatch.setattr(ks, "ensure_start_icon", lambda: events.append("icon"))
    monkeypatch.setattr(ks, "lock_desktop", lambda: events.append("lock") or 1)
    monkeypatch.setattr(ks, "restore_desktop", lambda: events.append("restore") or True)
    monkeypatch.setattr(ks, "close_chrome", lambda p: events.append("close"))
    monkeypatch.setattr(ks.Session, "close_signin", lambda self: events.append("close_signin"))

    def fake_watch(session, browser):
        events.append("watch")
        assert session.waiting_url.endswith("/waiting")
        assert session.browser == "/usr/bin/google-chrome"
        session.exit.set()
    monkeypatch.setattr(ks, "watch", fake_watch)
    assert ks.run("/usr/bin/google-chrome") == 0
    assert events == ["icon", "lock", "watch", "close_signin", "close", "restore"]


def test_a_second_session_exits_quietly_when_the_port_is_taken(ks, monkeypatch):
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen()
    try:
        monkeypatch.setattr(ks, "HELPER_PORT", blocker.getsockname()[1])
        monkeypatch.setattr(ks, "lock_desktop", lambda: pytest.fail("a second session must not lock"))
        monkeypatch.setattr(ks, "stop_kiosk_chrome",
                            lambda p: pytest.fail("a second session must not touch the first one's windows"))
        assert ks.run("/usr/bin/google-chrome") == 0
    finally:
        blocker.close()


def test_chrome_keeps_the_users_language(ks, monkeypatch):
    """Chrome starts with the user's own environment, not tool_env's C
    locale, so its UI stays in the laptop's language."""
    monkeypatch.setenv("LANGUAGE", "nl:en")
    monkeypatch.setenv("LANG", "nl_NL.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    got = {}
    monkeypatch.setattr(ks.subprocess, "Popen", lambda args, **kw: got.update(kw=kw) or "proc")
    monkeypatch.setattr(ks, "run_cmd", lambda *a, **k: pytest.fail("Chrome must not go through run_cmd"))
    ks.launch_chrome("/usr/bin/google-chrome", "http://127.0.0.1:8092/waiting")
    env = got["kw"].get("env")
    env = os.environ if env is None else env      # None: Popen inherits the user's environment
    assert env.get("LANGUAGE") == "nl:en" and env.get("LANG") == "nl_NL.UTF-8"
    assert "LC_ALL" not in env


# ── Task 3, fix round 1 ───────────────────────────────────────────────
import signal

TCP_HEAD = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"


def v4hex(ip):
    """An IPv4 address as /proc/net/tcp prints it (a native-order u32)."""
    return "%08X" % int.from_bytes(socket.inet_aton(ip), sys.byteorder)


def v6hex(ip):
    raw = socket.inet_pton(socket.AF_INET6, ip)
    return "".join("%08X" % int.from_bytes(raw[i:i + 4], sys.byteorder) for i in range(0, 16, 4))


def tcp_row(n, local, remote, uid):
    return (f"{n:4d}: {local} {remote} 01 00000000:00000000 00:00000000 00000000 {uid:5d}        0 "
            f"{4000 + n} 1 0000000000000000 20 4 30 10 -1\n")


def fake_proc_net(tmp_path, tcp=(), tcp6=()):
    root = tmp_path / "proc"
    (root / "net").mkdir(parents=True)
    (root / "net" / "tcp").write_text(TCP_HEAD + "".join(tcp))
    (root / "net" / "tcp6").write_text(TCP_HEAD + "".join(tcp6))
    return root


def test_peer_uid_ipv4(ks, tmp_path):
    lo = v4hex("127.0.0.1")
    root = fake_proc_net(tmp_path, tcp=[
        tcp_row(0, f"{lo}:1F9C", "00000000:0000", 1000),        # the helper listening (8092)
        tcp_row(1, f"{lo}:1F9C", f"{lo}:D431", 1000),           # the helper's side of it
        tcp_row(2, f"{lo}:D431", f"{lo}:1F90", 0),              # same port, to 8080: not ours
        tcp_row(3, f"{lo}:D431", f"{lo}:1F9C", 1001),           # the client (54321 -> 8092)
    ])
    assert ks.peer_uid(("127.0.0.1", 54321), 8092, proc_root=str(root)) == 1001


def test_peer_uid_ipv4_mapped_ipv6(ks, tmp_path):
    mapped = v6hex("::ffff:127.0.0.1")
    root = fake_proc_net(tmp_path, tcp6=[tcp_row(0, f"{mapped}:D431", f"{mapped}:1F9C", 1002)])
    assert ks.peer_uid(("127.0.0.1", 54321), 8092, proc_root=str(root)) == 1002
    assert ks.peer_uid(("::ffff:127.0.0.1", 54321, 0, 0), 8092, proc_root=str(root)) == 1002


def test_peer_uid_not_found_is_none(ks, tmp_path):
    lo = v4hex("127.0.0.1")
    root = fake_proc_net(tmp_path, tcp=[tcp_row(0, f"{lo}:D432", f"{lo}:1F9C", 1000), "garbage line\n"])
    assert ks.peer_uid(("127.0.0.1", 54321), 8092, proc_root=str(root)) is None
    assert ks.peer_uid(("127.0.0.1", 54321), 8092, proc_root=str(tmp_path / "nothing")) is None


@pytest.mark.skipif(not Path("/proc/net/tcp").exists(), reason="Linux /proc only")
def test_peer_uid_finds_a_real_connection(ks):
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen()
    cli = socket.create_connection(srv.getsockname())
    try:
        conn, addr = srv.accept()
        assert ks.peer_uid(addr, srv.getsockname()[1]) == os.getuid()
        conn.close()
    finally:
        cli.close()
        srv.close()


@pytest.mark.parametrize("uid", [None, "other"])
def test_only_the_session_users_processes_get_an_answer(helper, ks, monkeypatch, uid):
    _, port = helper
    seen = []
    other = os.getuid() + 1

    def fake(addr, server_port):
        seen.append((addr, server_port))
        return other if uid == "other" else None
    monkeypatch.setattr(ks, "peer_uid", fake)
    status, _, raw = call(port, "GET", "/waiting")
    assert status == 403 and TOKEN.encode() not in raw
    assert call(port, "GET", "/v1/state", token=TOKEN)[0] == 403
    assert call(port, "OPTIONS", "/v1/exit", origin=KIOSK)[0] == 403
    assert call(port, "POST", "/v1/exit", token=TOKEN, body={"pin": "csg"})[0] == 403
    assert not helper[0].exit.is_set()
    assert seen and seen[0][0][0] == "127.0.0.1" and seen[0][1] == port
    text = (ks.state_dir() / "session.log").read_text()
    assert "helper: refused" in text and TOKEN not in text


def test_state_checks_the_edge_live_and_caches_it_briefly(ks, monkeypatch):
    probes = []
    answer = [False]
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: (probes.append((url, timeout)), answer[0])[1])
    s = ks.Session(TOKEN, "http://cloud.test")
    assert s.ready_now() is False and probes == []          # no cloud yet: no edge probe
    s.cloud_ok = s.edge_ok = True                           # the last 15 s check said yes
    assert s.ready_now() is False                           # the edge is down now
    assert probes == [(ks.EDGE_IDENTITY_URL, ks.EDGE_LIVE_TIMEOUT_S)] and ks.EDGE_LIVE_TIMEOUT_S <= 3
    answer[0] = True
    assert s.ready_now() is False and len(probes) == 1      # cached
    assert ks.EDGE_CACHE_S <= 2
    monkeypatch.setattr(ks, "EDGE_CACHE_S", 0)
    assert s.ready_now() is True and len(probes) == 2


def test_state_endpoint_uses_the_live_edge(helper, ks, monkeypatch):
    session, port = helper
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: False)
    session.cloud_ok = session.edge_ok = True
    out = json.loads(call(port, "GET", "/v1/state", token=TOKEN)[2])
    assert out["ready"] is False and out["cloud"] is True


def test_system_serves_the_cached_value_while_a_refresh_runs(ks, monkeypatch):
    gate = threading.Event()
    started = threading.Event()
    n = [0]

    def info():
        n[0] += 1
        if n[0] == 2:
            started.set()
            gate.wait(5)
        return {"n": n[0]}
    monkeypatch.setattr(ks, "system_info", info)
    s = ks.Session(TOKEN, "http://cloud.test")
    assert s.system() == {"n": 1, "signin_open": False}
    monkeypatch.setattr(ks, "SYSTEM_CACHE_S", 0)
    out = []
    t = threading.Thread(target=lambda: out.append(s.system()))
    t.start()
    assert started.wait(2)
    t0 = time.monotonic()
    assert s.system() == {"n": 1, "signin_open": False}     # stale, but not blocked
    s.cloud_ok = True
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: True)
    assert s.ready_now() is True                            # the edge probe doesn't wait either
    assert time.monotonic() - t0 < 1
    gate.set()
    t.join(5)
    assert out == [{"n": 2, "signin_open": False}]
    monkeypatch.setattr(ks, "SYSTEM_CACHE_S", 60)
    assert s.system() == {"n": 2, "signin_open": False}


def test_system_first_callers_share_one_refresh(ks, monkeypatch):
    gate = threading.Event()
    calls = []
    monkeypatch.setattr(ks, "system_info", lambda: (calls.append(1), gate.wait(5), {"ok": 1})[2])
    s = ks.Session(TOKEN, "http://cloud.test")
    out = []
    threads = [threading.Thread(target=lambda: out.append(s.system())) for _ in range(3)]
    for t in threads:
        t.start()
    time.sleep(0.1)
    gate.set()
    for t in threads:
        t.join(5)
    assert out == [{"ok": 1, "signin_open": False}] * 3 and len(calls) == 1


def test_forget_system_drops_a_refresh_already_running(ks, monkeypatch):
    gate = threading.Event()
    started = threading.Event()
    n = [0]

    def info():
        n[0] += 1
        if n[0] == 1:
            started.set()
            gate.wait(5)
        return {"n": n[0]}
    monkeypatch.setattr(ks, "system_info", info)
    s = ks.Session(TOKEN, "http://cloud.test")
    t = threading.Thread(target=s.system)
    t.start()
    assert started.wait(2)
    s.forget_system()                     # a Wi-Fi join just finished
    gate.set()
    t.join(5)
    assert s.system() == {"n": 2, "signin_open": False}   # the pre-join answer wasn't kept


def test_options_needs_the_right_host_and_a_v1_path(helper):
    _, port = helper
    assert call(port, "OPTIONS", "/v1/exit", origin=KIOSK, host=f"localhost:{port}")[0] == 403
    assert call(port, "OPTIONS", "/waiting", origin=KIOSK)[0] == 403
    assert call(port, "OPTIONS", "/", origin=KIOSK)[0] == 403


def test_post_body_size_edge(helper):
    session, port = helper
    ok = json.dumps({"pin": "x" * (4096 - 11)}).encode()
    big = json.dumps({"pin": "x" * (4097 - 11)}).encode()
    assert len(ok) == 4096 and len(big) == 4097
    status, _, raw = call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body=ok)
    assert status == 403 and json.loads(raw) == {"error": "wrong_pin"}     # read and judged
    status, _, raw = call(port, "POST", "/v1/exit", origin=KIOSK, token=TOKEN, body=big)
    assert status == 400 and json.loads(raw) == {"error": "bad_request"}
    assert not session.exit.is_set()


def test_wifi_endpoint_shape(helper, ks, monkeypatch):
    _, port = helper
    nets = [{"ssid": "CSG-Ops", "signal": 80, "secure": True, "active": True},
            {"ssid": "Guest", "signal": 40, "secure": False, "active": False}]
    rescans = []
    monkeypatch.setattr(ks, "wifi_networks", lambda rescan=True: rescans.append(rescan) or nets)
    monkeypatch.setattr(ks, "wired_status", lambda: {"connected": False, "device": "enp0s31f6"})
    status, hdrs, raw = call(port, "GET", "/v1/wifi", origin=KIOSK, token=TOKEN)
    assert status == 200 and hdrs["content-type"] == "application/json"
    assert json.loads(raw) == {"networks": nets, "wired": {"connected": False, "device": "enp0s31f6"}}
    assert rescans == [True]
    monkeypatch.setattr(ks, "wired_status", lambda: None)
    assert json.loads(call(port, "GET", "/v1/wifi", token=TOKEN)[2])["wired"] is None


# A leftover kiosk Chrome (the helper was SIGKILLed; Chrome lived on in its own session)
def fake_procs(tmp_path, procs):
    root = tmp_path / "procs"
    root.mkdir(exist_ok=True)
    (root / "self").mkdir(exist_ok=True)
    for pid, args in procs.items():
        d = root / str(pid)
        d.mkdir()
        (d / "cmdline").write_bytes(b"\0".join(a.encode() for a in args) + b"\0")
    return root


def test_kiosk_chrome_pids_match_only_the_kiosk_profile(ks, tmp_path):
    prof = "/home/kiosk/.local/share/serversherpa-kiosk/chrome"
    root = fake_procs(tmp_path, {
        101: ["/opt/google/chrome/chrome", "--kiosk", f"--user-data-dir={prof}", "http://x"],
        102: ["/opt/google/chrome/chrome", "--user-data-dir=/home/kiosk/.config/google-chrome"],
        103: ["/opt/google/chrome/chrome", "--user-data-dir", prof],
        104: ["/opt/google/chrome/chrome", f"--user-data-dir={prof}-2"],
        105: ["/opt/google/chrome/chrome"],                   # the user's everyday Chrome
        os.getpid(): ["python3", f"--user-data-dir={prof}"],  # never this process
    })
    assert ks.kiosk_chrome_pids(Path(prof), proc_root=str(root)) == [101, 103]
    assert ks.kiosk_chrome_pids(Path(prof), proc_root=str(tmp_path / "none")) == []


def test_stop_kiosk_chrome_terms_then_kills_only_the_kiosk_ones(ks, tmp_path, monkeypatch):
    import shutil
    monkeypatch.setattr(ks, "CHROME_STOP_S", 0.2)
    prof = "/p/kiosk"
    root = fake_procs(tmp_path, {201: ["chrome", f"--user-data-dir={prof}"],
                                 202: ["chrome", f"--user-data-dir={prof}", "--type=renderer"],
                                 203: ["chrome", "--user-data-dir=/p/everyday"]})
    sent = []

    def kill(pid, sig):
        sent.append((pid, sig))
        if pid == 201 or sig == signal.SIGKILL:      # 202 ignores SIGTERM
            shutil.rmtree(root / str(pid))
    ks.stop_kiosk_chrome(Path(prof), proc_root=str(root), kill=kill)
    assert sent == [(201, signal.SIGTERM), (202, signal.SIGTERM), (202, signal.SIGKILL)]
    assert (root / "203").exists()
    assert "left over" in (ks.state_dir() / "session.log").read_text()


def test_stop_kiosk_chrome_with_none_left_does_nothing(ks, tmp_path):
    root = fake_procs(tmp_path, {301: ["chrome", "--user-data-dir=/p/everyday"]})
    ks.stop_kiosk_chrome(Path("/p/kiosk"), proc_root=str(root), kill=lambda *a: pytest.fail("no kill"))


def test_launch_chrome_stops_a_leftover_first(ks, monkeypatch, tmp_path):
    order = []
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: order.append(("stop", profile)))
    monkeypatch.setattr(ks.subprocess, "Popen", lambda args, **kw: order.append(("popen",)) or "proc")
    ks.launch_chrome("/usr/bin/google-chrome", "http://127.0.0.1:8092/waiting")
    assert order == [("stop", ks.profile_dir("/usr/bin/google-chrome")), ("popen",)]


# A missing browser: the session ends (desktop back), never locked with no Chrome
def test_watch_names_a_missing_browser_and_gives_up(ks):
    s = ks.Session(TOKEN, "http://cloud.test")

    def launch(browser, url):
        raise FileNotFoundError(2, "No such file or directory", browser)
    with pytest.raises(FileNotFoundError):
        ks.watch(s, "/usr/bin/google-chrome", launch=launch)
    text = (ks.state_dir() / "session.log").read_text()
    assert "can't start the browser /usr/bin/google-chrome" in text


@pytest.mark.parametrize("kind", ["missing", "not_executable"])
def test_run_with_a_browser_that_cant_start_restores_and_fails(ks, monkeypatch, tmp_path, kind):
    events = []
    monkeypatch.setattr(ks, "HELPER_PORT", 0)
    monkeypatch.setattr(ks.signal, "signal", lambda *a: None)
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: False)
    monkeypatch.setattr(ks, "ensure_start_icon", lambda: None)
    monkeypatch.setattr(ks, "lock_desktop", lambda: events.append("lock") or 1)
    monkeypatch.setattr(ks, "restore_desktop", lambda: events.append("restore") or True)
    browser = tmp_path / "chrome"
    if kind == "not_executable":
        browser.write_text("#!/bin/sh\n")
        browser.chmod(0o644)
    assert ks.run(str(browser)) == 1
    assert events == ["lock", "restore"]
    assert f"can't start the browser {browser}" in (ks.state_dir() / "session.log").read_text()


# close_chrome on real processes
def _spawn(code):
    p = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=True)
    line = p.stdout.readline().strip()
    return p, line


def _gone(pid, within=3.0):
    end = time.monotonic() + within
    while time.monotonic() < end:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.02)
    return False


def test_close_chrome_terms_the_whole_group(ks):
    p, child = _spawn("import subprocess, sys, time\n"
                      "c = subprocess.Popen(['sleep', '30']); print(c.pid, flush=True); time.sleep(30)")
    ks.close_chrome(p)
    assert p.returncode == -signal.SIGTERM
    assert _gone(int(child))


def test_close_chrome_kills_after_the_grace(ks, monkeypatch):
    monkeypatch.setattr(ks, "CHROME_STOP_S", 0.3)
    p, _ = _spawn("import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                  "print('ready', flush=True)\ntime.sleep(30)")
    t0 = time.monotonic()
    ks.close_chrome(p)
    assert p.returncode == -signal.SIGKILL and time.monotonic() - t0 < 3


def test_close_chrome_on_a_process_already_gone(ks, monkeypatch):
    p = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    p.wait(5)
    monkeypatch.setattr(ks.os, "killpg", lambda *a: pytest.fail("no signal to an exited process"))
    ks.close_chrome(p)
    ks.close_chrome(None)

    class Vanished:          # poll() hasn't seen it yet, but the group is gone
        pid = 999999

        def poll(self):
            return None
    monkeypatch.setattr(ks.os, "killpg", lambda pid, sig: (_ for _ in ()).throw(ProcessLookupError()))
    ks.close_chrome(Vanished())


RUN_SCRIPT = """
import importlib.util, sys
spec = importlib.util.spec_from_file_location("ks", sys.argv[1])
ks = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ks)
ks.HELPER_PORT = 0
ks.url_answers = lambda url, timeout=5: False
ks.ensure_start_icon = lambda: None
def mark(m):
    with open(sys.argv[2], "a") as f:
        f.write(m + "\\n")
ks.lock_desktop = lambda: mark("lock") or 1
ks.restore_desktop = lambda: mark("restore") or True
sys.exit(ks.main(["run", "--browser", sys.argv[3]]))
"""


def test_sigterm_to_run_closes_chrome_and_restores(ks, tmp_path):
    marks = tmp_path / "marks"
    browser = tmp_path / "chrome"
    browser.write_text(f'#!/bin/sh\necho "chrome $$" >> "{marks}"\nexec sleep 30\n')
    browser.chmod(0o755)
    err = tmp_path / "stderr"
    with err.open("w") as errf:
        p = subprocess.Popen([sys.executable, "-c", RUN_SCRIPT, str(SESSION_PY), str(marks), str(browser)],
                             stderr=errf)
    try:
        # Generous: shared CI runners can be slow to start Python.
        end = time.monotonic() + 30
        while time.monotonic() < end and p.poll() is None and "chrome" not in (marks.read_text() if marks.exists() else ""):
            time.sleep(0.05)
        log = ks.state_dir() / "session.log"
        assert marks.exists(), (f"rc={p.poll()} stderr={err.read_text()!r} "
                                f"log={log.read_text() if log.exists() else ''!r}")
        lines = marks.read_text().split()
        assert lines[:2] == ["lock", "chrome"]
        chrome_pid = int(lines[2])
        p.send_signal(signal.SIGTERM)
        assert p.wait(10) == 0
    finally:
        if p.poll() is None:
            p.kill()
    assert marks.read_text().splitlines()[-1] == "restore"
    assert _gone(chrome_pid)
    assert "kiosk session ended" in (ks.state_dir() / "session.log").read_text()


# ── Final fix round: lockdown capability, watcher backoff, stop-chrome ──
def test_lockdown_support_reads_the_hostos_key(ks):
    assert ks.lockdown_support(CAPABLE_JS) is True
    assert ks.lockdown_support(OLD_JS) is False               # an old kiosk app: no key at all
    # the key is there but host-network.json isn't written yet: not confirmed, not refused
    assert ks.lockdown_support(CAPABLE_JS.replace('"linux"', "null")) is None


def _capability_session(ks, monkeypatch, config):
    """A session whose cloud has answered and whose edge answers; config is
    what /config.js returns (a list, popped per fetch)."""
    fetched = []
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: True)
    monkeypatch.setattr(ks, "fetch_text", lambda url, timeout=5: (fetched.append(url), config.pop(0))[1])
    monkeypatch.setattr(ks, "EDGE_CACHE_S", 0)
    s = ks.Session(TOKEN, "http://cloud.test")
    s.cloud_ok = True
    return s, fetched


def test_marker_present_means_ready_to_forward(ks, monkeypatch):
    s, fetched = _capability_session(ks, monkeypatch, [CAPABLE_JS])
    assert s.ready_now() is True and s.lockdown is True
    assert fetched == [ks.EDGE_CONFIG_URL] and not s.exit.is_set()
    assert s.ready_now() is True and len(fetched) == 1        # cached while the edge stays up


def test_no_forward_until_the_capability_is_confirmed(ks, monkeypatch):
    s, fetched = _capability_session(ks, monkeypatch, [None, CAPABLE_JS.replace('"linux"', "null"), CAPABLE_JS])
    s.edge_ok = True
    assert s.ready is False                                   # the edge alone isn't enough
    assert s.ready_now() is False                             # config.js didn't answer
    assert s.ready_now() is False                             # hostOs still null
    assert s.ready_now() is True and len(fetched) == 3
    assert not s.exit.is_set() and not s.no_lockdown


def test_marker_absent_ends_the_session(ks, monkeypatch):
    s, _ = _capability_session(ks, monkeypatch, [OLD_JS])
    assert s.ready_now() is False
    assert s.no_lockdown is True and s.exit.is_set()
    assert "no Esc" in (ks.state_dir() / "session.log").read_text()


def test_the_capability_is_checked_again_after_the_edge_comes_back(ks, monkeypatch):
    up = [True]
    s, fetched = _capability_session(ks, monkeypatch, [CAPABLE_JS, OLD_JS])
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: up[0])
    assert s.ready_now() is True
    up[0] = False
    assert s.ready_now() is False and s.lockdown is None      # the edge went down: forgotten
    up[0] = True
    assert s.ready_now() is False and s.no_lockdown is True   # an update swapped in an old app
    assert len(fetched) == 2


def test_the_15s_check_re_reads_the_capability(ks, monkeypatch):
    """A restart faster than the probes is still caught: check_once reads
    /config.js every time; a refusal there ends the session too."""
    s, fetched = _capability_session(ks, monkeypatch, [CAPABLE_JS, CAPABLE_JS, OLD_JS])
    s.check_once()
    assert s.ready and s.lockdown is True
    s.check_once()
    assert s.ready and len(fetched) == 2
    s.check_once()
    assert s.no_lockdown and s.exit.is_set()


def test_state_endpoint_waits_for_the_capability(helper, ks, monkeypatch):
    session, port = helper
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: True)
    monkeypatch.setattr(ks, "fetch_text", lambda url, timeout=5: None)
    session.cloud_ok = True
    out = json.loads(call(port, "GET", "/v1/state", token=TOKEN)[2])
    assert out["ready"] is False


def test_run_without_lockdown_support_stops_closes_restores_and_exits_3(ks, monkeypatch):
    """The exit path, in order: the log line, the watcher stops, Chrome
    closes, the desktop comes back; then the distinct exit code."""
    events = []
    monkeypatch.setattr(ks, "HELPER_PORT", 0)
    monkeypatch.setattr(ks, "WATCH_S", 0.01)
    monkeypatch.setattr(ks.signal, "signal", lambda *a: None)
    chrome_up = threading.Event()        # the check answers once Chrome is open (no race)
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: chrome_up.wait(5))
    monkeypatch.setattr(ks, "fetch_text", lambda url, timeout=5: OLD_JS)
    monkeypatch.setattr(ks, "ensure_start_icon", lambda: None)
    monkeypatch.setattr(ks, "lock_desktop", lambda: events.append("lock") or 1)
    monkeypatch.setattr(ks, "restore_desktop", lambda: events.append("restore") or True)
    real_log = ks.log
    monkeypatch.setattr(ks, "log", lambda m: (events.append("log: no lockdown") if "no Esc" in m else None,
                                              real_log(m)))

    class Chrome(FakeProc):
        def poll(self):
            return None              # stays open until it is closed
    real_watch = ks.watch

    def watch(session, browser):
        real_watch(session, browser, launch=lambda b, u: (events.append("chrome"), chrome_up.set(), Chrome(0))[2])
        events.append("watcher stopped")
    monkeypatch.setattr(ks, "watch", watch)
    monkeypatch.setattr(ks, "close_chrome", lambda p: events.append("close") if p is not None else None)
    rc = ks.run("/usr/bin/google-chrome")
    assert rc == ks.RC_NO_LOCKDOWN == 3
    # the watcher's loop stops and closes Chrome; run's own close finds it closed
    assert events == ["lock", "chrome", "log: no lockdown", "close", "watcher stopped", "close", "restore"]


def test_watch_gives_up_after_five_fast_exits(ks, monkeypatch):
    monkeypatch.setattr(ks, "WATCH_S", 0.001)
    monkeypatch.setattr(ks, "RELAUNCH_DELAY_S", 0.001)
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    s = ks.Session(TOKEN, "http://cloud.test")
    launched = []
    with pytest.raises(ks.ChromeKeepsClosing):
        ks.watch(s, "/usr/bin/google-chrome", launch=lambda b, u: launched.append(1) or FakeProc(0))
    assert len(launched) == ks.FAST_EXIT_LIMIT == 5 and ks.FAST_EXIT_S == 10
    assert "closed 5 times within 10 s" in (ks.state_dir() / "session.log").read_text()


def test_watch_a_slow_exit_resets_the_count(ks, monkeypatch):
    monkeypatch.setattr(ks, "WATCH_S", 0.001)
    monkeypatch.setattr(ks, "RELAUNCH_DELAY_S", 0.001)
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    clock = [0.0]
    monkeypatch.setattr(ks.time, "monotonic", lambda: clock[0])
    s = ks.Session(TOKEN, "http://cloud.test")
    n = [0]

    class Proc(FakeProc):
        def __init__(self, up_s):
            super().__init__(0)
            self.up_s = up_s

        def poll(self):
            clock[0] += self.up_s              # it stayed open this long
            return super().poll()

    def launch(b, u):
        n[0] += 1
        if n[0] == 9:
            s.exit.set()
        return Proc(30 if n[0] == 4 else 1)    # the 4th one stayed up 30 s
    ks.watch(s, "/usr/bin/google-chrome", launch=launch)
    assert n[0] == 9                             # never 5 fast ones in a row


def test_run_ends_with_1_when_chrome_keeps_closing(ks, monkeypatch):
    events = []
    monkeypatch.setattr(ks, "HELPER_PORT", 0)
    monkeypatch.setattr(ks.signal, "signal", lambda *a: None)
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: False)
    monkeypatch.setattr(ks, "ensure_start_icon", lambda: None)
    monkeypatch.setattr(ks, "lock_desktop", lambda: events.append("lock") or 1)
    monkeypatch.setattr(ks, "restore_desktop", lambda: events.append("restore") or True)

    def watch(session, browser):
        raise ks.ChromeKeepsClosing()
    monkeypatch.setattr(ks, "watch", watch)
    assert ks.run("/usr/bin/google-chrome") == 1
    assert events == ["lock", "restore"]


def test_stop_chrome_cli_closes_the_kiosk_profile(ks, monkeypatch):
    seen = []
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: seen.append(profile))
    assert ks.main(["stop-chrome", "--browser", "/usr/bin/google-chrome"]) == 0
    assert seen == [ks.profile_dir("/usr/bin/google-chrome"), ks.signin_profile_dir("/usr/bin/google-chrome")]
    seen.clear()
    assert ks.main(["stop-chrome"]) == 0           # no browser known: both kiosk profiles and both sign-in ones
    assert sorted(seen) == sorted({ks.profile_dir(b) for b in ("/usr/bin/google-chrome", "/snap/bin/chromium")}
                                  | {ks.signin_profile_dir(b) for b in ("/usr/bin/google-chrome", "/snap/bin/chromium")})
    assert ks.main(["stop-chrome", "--browser"]) == 2


def test_helper_server_never_does_a_reverse_dns_lookup(ks, monkeypatch):
    # HTTPServer's own server_bind calls socket.getfqdn, which hangs offline.
    def boom(*a, **k):
        raise AssertionError("getfqdn called")
    monkeypatch.setattr(ks.socket, "getfqdn", boom)
    server = ks.HelperServer(ks.Session(TOKEN, "http://cloud.test"), port=0)
    try:
        assert server.server_port > 0
        assert server.host_header == f"127.0.0.1:{server.server_port}"
    finally:
        server.server_close()


# ── Connectivity + join wakes the check ───────────────────────────────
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
    assert tools.timeouts[-1] == 10                 # run_cmd's default: the last known state is instant
    assert ks.connectivity(check=True) == state
    assert tools.calls[-1][0] == ["nmcli", "networking", "connectivity", "check"]
    assert tools.timeouts[-1] == ks.CONNECTIVITY_CHECK_TIMEOUT_S == 25   # a fresh probe gets longer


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


# ── The network sign-in window ────────────────────────────────────────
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
    # it covers the desktop, so a sign-in page isn't lost behind it (its title bar can still close it)
    assert "--start-maximized" in got["args"]
    assert profile.is_dir() and not (profile / "Default" / "Cookies").exists()


def test_open_signin_opens_one_window_and_reports_it(ks, monkeypatch):
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 60)
    monkeypatch.setattr(ks, "system_info", lambda: dict(SYS))
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)     # never a real signal to FakeProc's pid
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)
    monkeypatch.setattr(ks, "connectivity", lambda check=False: "portal")
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    launched = []
    def launch(browser, profile):
        launched.append((browser, profile))
        return FakeProc(10**9)
    assert s.system()["signin_open"] is False
    assert s.open_signin(launch=launch) is True
    try:
        assert s.open_signin(launch=launch) is True
        assert launched == [("/usr/bin/google-chrome", ks.signin_profile_dir("/usr/bin/google-chrome"))]
        assert s.signin_open is True and s.system()["signin_open"] is True
    finally:
        s.stop()                                   # whatever failed above, the watcher ends here
        assert _wait(lambda: not s.signin_open)    # …before the fixture's HOME and fakes go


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
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    states = iter(["portal", "portal", "full"])
    checks = []
    opens = []
    def conn(check=False):
        checks.append(check)
        opens.append(s.signin_open)
        return next(states, "full")
    monkeypatch.setattr(ks, "connectivity", conn)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)   # no /proc scan
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    profile = ks.signin_profile_dir(s.browser)
    proc = FakeProc(10**9)
    def launch(b, p):
        p.mkdir(parents=True, exist_ok=True)
        return proc
    assert s.open_signin(launch=launch)
    assert _wait(lambda: not s.signin_open)
    assert _wait(lambda: not signin_threads())
    assert closed == [proc] and checks == [True, True, True] and not profile.exists()   # no check after full
    assert opens == [True, True, True]         # open through both portal answers
    assert s._wake.wait(1)                     # set just after signin_open goes False


def test_signin_ends_when_the_person_closes_the_window(ks, monkeypatch):
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 0.01)
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    monkeypatch.setattr(ks, "connectivity", lambda check=False: "portal")
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)   # no /proc scan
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


def test_stop_ends_the_check_loop_at_once(ks, monkeypatch):
    """The session's exit (PIN, signal, no lockdown) also wakes the check
    loop, so it doesn't sleep out its CLOUD_CHECK_S."""
    monkeypatch.setattr(ks, "CLOUD_CHECK_S", 60)
    s = ks.Session(TOKEN, "http://cloud.test")
    ran = threading.Event()
    monkeypatch.setattr(s, "check_once", ran.set)
    t = threading.Thread(target=s.check_loop, daemon=True)
    t.start()
    assert ran.wait(2)
    t0 = time.monotonic()
    s.stop()
    t.join(1)
    assert not t.is_alive() and s.exit.is_set() and time.monotonic() - t0 < 1


def test_the_signin_window_closes_when_the_session_exits(ks, monkeypatch):
    """A PIN exit or a sign-out while the sign-in window is open closes it
    (run's finally then finds nothing open)."""
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 60)
    checks = []
    monkeypatch.setattr(ks, "connectivity", lambda check=False: checks.append(check) or "portal")
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)   # no /proc scan
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    proc = FakeProc(10**9)
    assert s.open_signin(launch=lambda b, p: proc)
    s.stop()
    assert _wait(lambda: not s.signin_open, within=1.0)
    assert _wait(lambda: not signin_threads())
    assert closed == [proc] and checks == []        # no check after exit
    assert s.open_signin(launch=lambda b, p: pytest.fail("no new window once the session exits")) is False


# ── Sign-in window, fix round 1 ───────────────────────────────────────
def test_a_window_closed_by_hand_is_noticed_while_a_probe_is_still_running(ks, monkeypatch):
    """NetworkManager's probe can take up to 25 s on a network that drops
    traffic; the window's own check doesn't wait for it."""
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 0.01)
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    probing, release = threading.Event(), threading.Event()
    calls = []
    def conn(check=False):
        calls.append((threading.current_thread().name, check))
        probing.set()
        release.wait(5)                       # the probe hangs
        return "portal"
    monkeypatch.setattr(ks, "connectivity", conn)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)   # no /proc scan
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    proc = FakeProc(10**9)
    try:
        assert s.open_signin(launch=lambda b, p: proc)
        assert probing.wait(2)
        proc.life = 0                         # the person closes the window
        assert _wait(lambda: not s.signin_open, within=1.0)
        assert not release.is_set() and closed == [proc]   # the probe is still running
    finally:
        release.set()
    assert _wait(lambda: not signin_threads())
    # its window is gone: that probe was the last; the one call after it is
    # the fresh check made because the window was closed by hand
    assert calls == [("signin-probe", True), ("signin-recheck", True)]
    assert closed == [proc]


def test_system_adds_signin_open_without_changing_the_cache(ks, monkeypatch):
    monkeypatch.setattr(ks, "system_info", lambda: dict(SYS))
    s = ks.Session(TOKEN, "http://cloud.test")
    s._signin = FakeProc(10**9)
    assert s.system()["signin_open"] is True
    assert "signin_open" not in s._system[1]
    s._signin = None
    assert s.system()["signin_open"] is False      # live, while the rest is cached


def test_the_signin_watcher_always_ends_by_closing_the_window(ks, monkeypatch):
    """An unexpected error in the window's watcher still closes it, so the
    kiosk isn't kept closed for the rest of the session."""
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 60)
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)   # no /proc scan

    class Broken(FakeProc):
        def poll(self):
            raise OSError(12, "Cannot allocate memory")
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    proc = Broken(10**9)
    assert s.open_signin(launch=lambda b, p: proc)
    assert _wait(lambda: not s.signin_open)
    assert closed == [proc]
    assert "Cannot allocate memory" in (ks.state_dir() / "session.log").read_text()
    s.stop()


def test_a_probe_that_cant_run_counts_as_not_signed_in_yet(ks, monkeypatch):
    """nmcli failing to start (an OSError past run_cmd) neither closes the
    window nor stops the probing: the next probe that says full closes it."""
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 0.01)
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    answers = [OSError(11, "Resource temporarily unavailable"), "portal", "full"]
    opens = []
    def conn(check=False):
        opens.append(s.signin_open)
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(ks, "connectivity", conn)
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)   # no /proc scan
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    proc = FakeProc(10**9)
    assert s.open_signin(launch=lambda b, p: proc)
    assert _wait(lambda: not s.signin_open)
    assert opens == [True, True, True] and answers == [] and closed == [proc]
    assert "Resource temporarily unavailable" in (ks.state_dir() / "session.log").read_text()


def test_close_signin_also_closes_stragglers_on_the_signin_profile(ks, monkeypatch):
    """The launched PID gone isn't enough: anything still on the sign-in
    profile is closed before the profile goes and the kiosk comes back."""
    order = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: order.append("close"))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: order.append(("stop", profile, profile.exists())))
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    profile = ks.signin_profile_dir(s.browser)
    (profile / "Default").mkdir(parents=True)
    s._signin = FakeProc(10**9)
    s.close_signin()
    # the window, then what's left on its profile (still there), then the profile
    assert order == ["close", ("stop", profile, True)] and not profile.exists() and not s.signin_open


def test_run_clears_a_signin_window_left_by_an_earlier_session(ks, monkeypatch):
    """A sign-in window from a SIGKILLed session would sit behind the new
    kiosk, its sign-in cookies on disk: closed and removed before the
    watcher starts."""
    events = []
    monkeypatch.setattr(ks, "HELPER_PORT", 0)
    monkeypatch.setattr(ks.signal, "signal", lambda *a: None)
    monkeypatch.setattr(ks, "url_answers", lambda url, timeout=5: False)
    monkeypatch.setattr(ks, "ensure_start_icon", lambda: None)
    monkeypatch.setattr(ks, "lock_desktop", lambda: 1)
    monkeypatch.setattr(ks, "restore_desktop", lambda: True)
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: events.append(("stop", profile, profile.exists())))
    browser = "/usr/bin/google-chrome"
    left = ks.signin_profile_dir(browser)
    (left / "Default").mkdir(parents=True)
    (left / "Default" / "Cookies").write_text("portal session")

    def fake_watch(session, b):
        events.append(("watch", left.exists()))
        session.exit.set()
    monkeypatch.setattr(ks, "watch", fake_watch)
    assert ks.run(browser) == 0
    assert events == [("stop", left, True), ("watch", False)]


# ── Final review fix wave ─────────────────────────────────────────────
def test_a_window_closed_by_hand_has_networkmanager_check_again(ks, monkeypatch):
    """R-N1: closed by hand before a probe saw "full", NetworkManager's
    cached state can say "portal" for minutes. After the kiosk is back, a
    thread of its own asks for a fresh check, then the system info is read
    afresh and the cloud checked again."""
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 60)       # no window probe here
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)
    checking, release = threading.Event(), threading.Event()
    seen = []
    def conn(check=False):
        seen.append((threading.current_thread().name, check, s.signin_open))
        s._system = (time.monotonic(), {"connectivity": "portal"})   # a /v1/system read cached meanwhile
        s._wake.clear()
        checking.set()
        release.wait(5)
        return "full"
    monkeypatch.setattr(ks, "connectivity", conn)
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    proc = FakeProc(10**9)
    try:
        assert s.open_signin(launch=lambda b, p: proc)
        proc.life = 0                                  # the person closes the window
        assert checking.wait(2)
        assert not s.signin_open                       # the kiosk is back while the check runs
        assert s._system is not None and not s._wake.is_set()
    finally:
        release.set()
    assert _wait(lambda: s._system is None and s._wake.is_set())
    assert seen == [("signin-recheck", True, False)]


def test_open_signin_closes_the_window_when_its_watcher_cant_start(ks, monkeypatch):
    """H-F3: a window with no watcher would never be noticed closing, and
    the kiosk would stay closed for the rest of the session. It closes, the
    profile goes and the endpoint answers 422."""
    closed = []
    monkeypatch.setattr(ks, "close_chrome", lambda p: closed.append(p))
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)

    class NoSigninThread(threading.Thread):
        def start(self):
            if self.name == "signin":
                raise RuntimeError("can't start new thread")
            super().start()
    monkeypatch.setattr(ks.threading, "Thread", NoSigninThread)
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    profile = ks.signin_profile_dir(s.browser)
    proc = FakeProc(10**9)
    def launch(b, p):
        p.mkdir(parents=True, exist_ok=True)
        return proc
    assert s.open_signin(launch=launch) is False
    assert closed == [proc] and not s.signin_open and not profile.exists()
    assert "can't start new thread" in (ks.state_dir() / "session.log").read_text()


def test_the_signin_probe_survives_any_error_and_logs_a_run_of_failures_once(ks, monkeypatch):
    """R-L6 + R-L9: any exception (odd nmcli output too) counts as not
    signed in yet; only the first failure in a row is logged, and again
    after a probe that ran."""
    monkeypatch.setattr(ks, "SIGNIN_CHECK_S", 0.01)
    monkeypatch.setattr(ks, "SIGNIN_POLL_S", 0.01)
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda profile: None)
    answers = [OSError(11, "Resource temporarily unavailable"), OSError(11, "Resource temporarily unavailable"),
               UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte"), "portal",
               ValueError("odd nmcli output"), "full"]
    def conn(check=False):
        a = answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a
    monkeypatch.setattr(ks, "connectivity", conn)
    s = ks.Session(TOKEN, "http://cloud.test")
    s.browser = "/usr/bin/google-chrome"
    assert s.open_signin(launch=lambda b, p: FakeProc(10**9))
    assert _wait(lambda: not s.signin_open)             # closed by the "full" at the end
    assert answers == []
    lines = [ln for ln in (ks.state_dir() / "session.log").read_text().splitlines()
             if "the network check couldn't run" in ln]
    assert len(lines) == 2
    assert "Resource temporarily unavailable" in lines[0] and "odd nmcli output" in lines[1]


def test_a_leftover_chrome_is_logged_with_its_profile(ks, tmp_path):
    """R-L7: the same cleanup closes a leftover sign-in window; the log
    names the profile it found it on."""
    prof = "/p/serversherpa-kiosk-signin"
    root = fake_procs(tmp_path, {401: ["chrome", f"--user-data-dir={prof}"]})
    ks.stop_kiosk_chrome(Path(prof), proc_root=str(root), kill=lambda pid, sig: shutil.rmtree(root / str(pid)))
    log = (ks.state_dir() / "session.log").read_text()
    assert f"a Chrome was left over on {prof} (1 process); closing it" in log
    assert "kiosk Chrome" not in log


def test_the_kiosk_window_comes_back_without_the_relaunch_delay_after_a_signin(ks, monkeypatch):
    """R-L5: a kiosk window closed for the sign-in window isn't a crash; it
    comes back as soon as the sign-in window is gone."""
    monkeypatch.setattr(ks, "WATCH_S", 0.01)
    monkeypatch.setattr(ks, "RELAUNCH_DELAY_S", 60)
    monkeypatch.setattr(ks, "close_chrome", lambda p: None)
    s = ks.Session(TOKEN, "http://cloud.test")
    s.waiting_url = "http://127.0.0.1:8092/waiting"
    launched = []
    def launch(browser, url):
        launched.append(time.monotonic())
        if len(launched) == 1:
            s._signin = FakeProc(10**9)         # a sign-in window opens while the kiosk window is up
            threading.Timer(0.05, lambda: setattr(s, "_signin", None)).start()   # …and closes
        else:
            s.exit.set()
        return FakeProc(10**9)
    t0 = time.monotonic()
    ks.watch(s, "/usr/bin/google-chrome", launch=launch)
    assert len(launched) == 2 and launched[1] - t0 < 5


def test_launch_signin_closes_what_is_left_on_the_profile_before_removing_it(ks, monkeypatch, tmp_path):
    """R-L5: a Chrome still on the sign-in profile is closed while the
    profile is still there, then the profile goes, then the window opens."""
    profile = tmp_path / "p-signin"
    (profile / "Default").mkdir(parents=True)
    order = []
    monkeypatch.setattr(ks, "stop_kiosk_chrome", lambda p: order.append(("stop", p, (p / "Default").exists())))
    monkeypatch.setattr(ks.subprocess, "Popen",
                        lambda args, **kw: order.append(("popen", profile.is_dir(), (profile / "Default").exists()))
                        or "proc")
    assert ks.launch_signin("/usr/bin/google-chrome", profile) == "proc"
    assert order == [("stop", profile, True), ("popen", True, False)]


# The startup page's CSS, read as text (no layout engine here).
def css_rule(page, selector):
    import re
    m = re.search(r"(?m)^" + re.escape(selector) + r"\s*\{([^}]*)\}", page)
    return m.group(1) if m else None


def test_startup_page_failure_note_is_red(ks):
    """R-L10: #signin-msg is a .hint; the red must outrank .hint's muted
    color, not tie with it and lose on order."""
    page = ks.WAITING_HTML
    assert "var(--c-red)" in (css_rule(page, ".hint.bad") or "")
    assert css_rule(page, ".bad") is None


def test_startup_page_wifi_footer_wraps_a_long_name(ks):
    """R-L16: a 32-character name with no spaces wraps inside the notice
    instead of pushing it past the card's edge."""
    page = ks.WAITING_HTML
    foot = css_rule(page, ".foot-info") or ""
    assert "min-width: 0" in foot and "overflow-wrap: anywhere" in foot
    assert "min-width: 0" in (css_rule(page, ".signin-line .hint") or "")


# The startup page in jsdom (the kiosk app's copy). fetch is a stand-in:
# /v1/state and /v1/wifi answer at once; any POST waits until the scenario
# lets it answer (held[path]()). Nothing reaches a network.
KIOSK_JSDOM = SESSION_PY.parents[2] / "kiosk" / "node_modules" / "jsdom"
PAGE_HARNESS = r"""
const { JSDOM } = require(process.argv[2]);
const html = require('fs').readFileSync(process.argv[3], 'utf8');
const sent = [];
const held = {};
const STATE = { ready: false, cloud: false, last_attempt: null,
  system: { battery: null, wired: null, network: 'wifi', wifi: { ssid: 'Lobby', signal: 40 },
            connectivity: 'limited', signin_open: false } };
const NETS = { wired: null, networks: [
  { ssid: 'Lobby', signal: 40, secure: false, active: false },
  { ssid: 'Warehouse', signal: 51, secure: true, active: false } ] };
const answer = (body) => ({ ok: true, status: 200, json: async () => body });
const dom = new JSDOM(html, { url: 'http://127.0.0.1:8092/waiting', runScripts: 'dangerously',
  beforeParse(w) {
    w.fetch = (path, opts = {}) => {
      sent.push((opts.method || 'GET') + ' ' + path);
      if (path === '/v1/state') return Promise.resolve(answer(STATE));
      if (path === '/v1/wifi') return Promise.resolve(answer(NETS));
      return new Promise((resolve) => { held[path] = () => resolve(answer({ ok: true })); });
    };
  } });
const w = dom.window, d = w.document, $ = (id) => d.getElementById(id);
const settle = async () => { for (let i = 0; i < 10; i++) await new Promise((r) => setImmediate(r)); };
const check = (cond, what) => { if (!cond) throw new Error(what); };
const key = (k) => d.dispatchEvent(new w.KeyboardEvent('keydown', { key: k, bubbles: true }));
const net = (ssid) => Array.from($('wifi-list').children).find((b) => b.querySelector('.net-name').textContent === ssid);
(async () => {
  try {
    await settle();
__SCENARIO__
  } catch (e) {
    console.error(e && e.stack ? e.stack : String(e));
    process.exitCode = 1;
  } finally {
    w.close();
  }
})();
"""


def run_page(ks, tmp_path, scenario):
    node = shutil.which("node")
    if not node or not KIOSK_JSDOM.is_dir():
        pytest.skip("node or the kiosk app's jsdom isn't installed")
    page = tmp_path / "waiting.html"
    page.write_text(ks.waiting_page(TOKEN), encoding="utf-8")
    script = tmp_path / "page.js"
    script.write_text(PAGE_HARNESS.replace("__SCENARIO__", scenario), encoding="utf-8")
    r = subprocess.run([node, str(script), str(KIOSK_JSDOM), str(page)], capture_output=True, text=True,
                       timeout=60)
    assert r.returncode == 0, r.stderr


def test_startup_page_join_waits_for_a_signin_request(ks, tmp_path):
    """R-L11: as in the kiosk app's Network dialog, Join is off (and a
    submit does nothing) while the sign-in request runs."""
    run_page(ks, tmp_path, r"""
    $('wifi-open').click();
    await settle();
    net('Lobby').click();
    check(!$('wifi-join').disabled, 'Join is on once a network is picked');
    $('wifi-signin-open').click();
    await settle();
    check(held['/v1/wifi/signin'], 'the sign-in request is under way');
    check($('wifi-join').disabled, 'Join is off while the sign-in request runs');
    $('wifi-form').dispatchEvent(new w.Event('submit', { cancelable: true }));
    await settle();
    check(!sent.includes('POST /v1/wifi/join'), 'no join during the sign-in request');
    held['/v1/wifi/signin']();
    await settle();
    check(!$('wifi-join').disabled, 'Join is on again once it answers');
""")


def test_startup_page_picking_the_selected_network_keeps_the_password(ks, tmp_path):
    """R-L19: picking the network that is already picked changes nothing."""
    run_page(ks, tmp_path, r"""
    $('wifi-open').click();
    await settle();
    net('Warehouse').click();
    $('wifi-pass').value = 'typed';
    net('Warehouse').click();
    check($('wifi-pass').value === 'typed', 'the typed password stays');
    check(net('Warehouse').getAttribute('aria-checked') === 'true', 'still picked');
    net('Lobby').click();
    check($('wifi-pass').value === '', 'another network clears it');
""")


def test_startup_page_pin_pad_keeps_tab_out_of_the_screen(ks, tmp_path):
    """R-L17: the screen behind the PIN pad is inert while it is open, as
    behind the Wi-Fi dialog; closing either frees it."""
    run_page(ks, tmp_path, r"""
    const main = d.querySelector('main');
    key('Escape');
    check($('pin-scrim').classList.contains('open'), 'Esc opens the PIN pad');
    check(main.inert === true, 'the screen is inert behind the PIN pad');
    key('Escape');
    check(!$('pin-scrim').classList.contains('open') && main.inert === false, 'Esc closes it; the screen is back');
    key('Escape');
    $('pin-cancel').click();
    check(main.inert === false, 'Cancel frees it too');
    $('wifi-open').click();
    await settle();
    check(main.inert === true, 'the screen is inert behind the Wi-Fi dialog');
    key('Escape');
    check(!$('wifi-scrim').classList.contains('open') && main.inert === false, 'Esc closes the Wi-Fi dialog');
""")
