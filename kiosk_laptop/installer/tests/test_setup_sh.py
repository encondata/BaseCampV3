import os
import signal
import subprocess
import time

import pytest

from conftest import ALL_ROWS_OK, SYS_OK

PROD = ("https://api.serversherpa.com", "https://portal.serversherpa.com")
DEV = ("https://api.dev.serversherpa.com", "https://portal.dev.serversherpa.com")


def write_config(tmp_path, api, portal, channel, data_dir=""):
    (tmp_path / "opt" / "config.env").write_text(
        f"EDGE_CLOUD_API_URL={api}\nEDGE_PORTAL_URL={portal}\nKIOSK_CHANNEL={channel}\n"
        f"KIOSK_DATA_DIR={data_dir}\nKIOSK_BROWSER=/usr/bin/google-chrome\nKIOSK_INSTALLER_REF=main\n")


@pytest.mark.parametrize("env,api,portal,channel,label", [
    ("prod", *PROD, "stable", "Prod"), ("rc", *PROD, "beta", "RC"),
    ("dev", *DEV, "beta", "Dev"), ("edge", *DEV, "edge", "Edge"),
])
def test_environment_table(setup, env, api, portal, channel, label):
    out = setup(f'env_api {env}; echo; env_portal {env}; echo; env_channel {env}; echo; env_label {env}').stdout
    assert out.splitlines() == [api, portal, channel, label]


@pytest.mark.parametrize("api,portal,channel,want", [
    (*PROD, "stable", "prod"), (*PROD, "beta", "rc"), (*DEV, "beta", "dev"), (*DEV, "edge", "edge"),
    ("https://api.serversherpa.com/", "https://portal.serversherpa.com/", "stable", "prod"),
    (*PROD, "edge", "custom"), (*DEV, "stable", "custom"),
    ("http://10.0.0.5:8000", "", "stable", "custom"),
])
def test_detect_env(setup, api, portal, channel, want):
    assert setup(f'detect_env "{api}" "{portal}" {channel}').stdout == want


def test_current_env_reads_the_saved_config(setup, tmp_path):
    assert setup('load_saved_config; current_env').stdout == "none"
    write_config(tmp_path, *DEV, "edge")
    assert setup('load_saved_config; current_env').stdout == "edge"
    assert setup('load_saved_config; env_label custom').stdout == "Custom (keep current settings)"


@pytest.mark.parametrize("env,saved,want", [
    ("prod", "", "varlib/serversherpa-kiosk"), ("rc", "varlib/serversherpa-kiosk-dev", "varlib/serversherpa-kiosk"),
    ("dev", "varlib/serversherpa-kiosk", "varlib/serversherpa-kiosk-dev"), ("edge", "", "varlib/serversherpa-kiosk-dev"),
    ("prod", "varlib/serversherpa-kiosk-custom", "varlib/serversherpa-kiosk"),
])
def test_data_dir_for_follows_the_server_set(setup, tmp_path, env, saved, want):
    write_config(tmp_path, *PROD, "stable", f"{tmp_path}/{saved}" if saved else "")
    assert setup(f'load_saved_config; data_dir_for {env}').stdout == f"{tmp_path}/{want}"


@pytest.mark.parametrize("env", ["prod", "dev", "custom"])
def test_data_dir_for_keeps_a_custom_folder(setup, tmp_path, env):
    write_config(tmp_path, *PROD, "stable", "/srv/kiosk/")
    out = setup(f'load_saved_config; data_dir_for {env}').stdout
    assert out == ("" if env == "custom" else "/srv/kiosk")


def test_server_set_note(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    assert setup('load_saved_config; server_set_note prod dev').stdout == (
        "This laptop will use a separate dev kiosk. Its production kiosk data is kept for when you switch back.")
    assert setup('load_saved_config; server_set_note prod rc').stdout == ""
    write_config(tmp_path, *DEV, "edge")
    assert setup('load_saved_config; server_set_note edge prod').stdout == (
        "This laptop will use a separate production kiosk. Its dev kiosk data is kept for when you switch back.")
    assert setup('load_saved_config; server_set_note none dev').stdout == ""
    write_config(tmp_path, *DEV, "edge", "/srv/kiosk")
    assert setup('load_saved_config; server_set_note edge prod').stdout == ""


@pytest.mark.parametrize("v,ok", [("22.04", True), ("22.10", True), ("24.04", True), ("26.04", True),
                                  ("20.04", False), ("", False), ("22", False), ("2x.04", False)])
def test_ubuntu_version_ok(setup, v, ok):
    assert setup(f'ubuntu_version_ok "{v}" && echo y || echo n').stdout.strip() == ("y" if ok else "n")


def test_check_ubuntu_problem_copy(setup, tmp_path):
    (tmp_path / "os-release").write_text('ID=debian\nVERSION_ID="12"\n')
    out = setup('check_ubuntu; row_state ubuntu; echo; row_note ubuntu').stdout.splitlines()
    assert out == ["fix", "This setup supports Ubuntu 22.04 and newer."]


NOT_ROOT = 'is_root() { return 1; }; '   # the tests must not depend on CI's user


def test_check_admin(setup):
    assert setup(NOT_ROOT + 'check_admin; row_state admin').stdout == "ok"
    out = setup(NOT_ROOT + 'KIOSK_SETUP_YES=1; check_admin; row_state admin', env={"SUDO_FAIL": "1"}).stdout
    assert out == "fix"


# A sudo that has no cached credentials until `sudo -v` reads a password.
SUDO_ASKS = r'''#!/bin/sh
d="$(dirname "$0")/.."
echo "sudo $*" >> "$SUDO_LOG"
case "$1" in
  -v) printf '[sudo] password for kiosk: ' >&2; IFS= read -r pw || exit 1
      printf '%s' "$pw" > "$d/sudo.password"; touch "$d/sudo.cached"; exit 0 ;;
  -n) [ -f "$d/sudo.cached" ]; exit $? ;;
esac
exit 1
'''


def test_check_admin_asks_for_the_password_on_the_tty(setup, tmp_path):
    sudo = tmp_path / "bin" / "sudo"; sudo.write_text(SUDO_ASKS); sudo.chmod(0o755)
    r = setup(NOT_ROOT + 'check_admin; row_state admin; echo; row_note admin', tty="hunter2\n")
    assert r.stdout.splitlines() == ["ok", "sudo"]
    assert (tmp_path / "sudo.password").read_text() == "hunter2"
    out = (tmp_path / "tty.out").read_text()
    assert "Administrator rights are needed" in out and "[sudo] password for kiosk:" in out
    assert r.stderr == ""


def test_check_admin_without_a_tty_is_quiet(setup, tmp_path):
    gone = tmp_path / "no-such-dir" / "tty"
    r = setup(NOT_ROOT + 'check_admin; row_state admin', env={"SUDO_FAIL": "1", "KIOSK_TTY": str(gone),
                                                              "KIOSK_TTY_OUT": str(gone)})
    assert r.stdout == "fix"
    assert r.stderr == ""
    assert "sudo -v" not in (tmp_path / "sudo.log").read_text()


def test_check_disk_needs_10_gb(setup):
    assert setup('free_kib() { echo 10485760; }; check_disk; row_state disk').stdout == "ok"
    out = setup('free_kib() { echo 5242880; }; check_disk; row_state disk; echo; row_note disk').stdout.splitlines()
    assert out[0] == "fix" and "at least 10 GB" in out[1]


def test_check_internet_names_the_unreachable_hosts(setup):
    out = setup('net_ok() { [ "$1" != https://dl.google.com/ ]; }; check_internet; row_state internet; echo; '
                'row_note internet').stdout.splitlines()
    assert out[0] == "fix" and "dl.google.com" in out[1] and "download.docker.com" not in out[1]


def test_check_tools_lists_what_will_be_installed(setup):
    out = setup('have_cmd() { [ "$1" != gpg ]; }; pkg_installed() { return 1; }; check_tools; '
                'row_state tools; echo; row_note tools').stdout.splitlines()
    assert out == ["add", "will be installed: gpg ca-certificates"]


def test_engine_rows_fill_the_checklist_and_run_through_sudo_without_stdin(setup, tmp_path):
    (tmp_path / "engine.rows").write_text("row|docker|add|will be installed\nrow|kiosk|ok|running\n")
    write_config(tmp_path, *DEV, "edge")
    out = setup(NOT_ROOT + SYS_OK + 'load_saved_config; run_checks; for i in docker kiosk snapdocker; do '
                'printf "%s=%s;" "$(row_state $i)" "$(row_note $i)"; done').stdout
    assert out == "add=will be installed;ok=running (Edge);--=Not checked;"
    log = (tmp_path / "engine.log").read_text()
    assert log.startswith("check|--step check --yes|") and log.rstrip().endswith("stdin=0")
    assert "sudo -n env" in (tmp_path / "sudo.log").read_text()


def test_safe_ref_spells_out_its_characters(setup):
    assert setup('safe_ref release/1.2_a-b').stdout == "release/1.2_a-b"
    assert setup('safe_ref "a;b"').stdout == "main" and setup('safe_ref "a..b"').stdout == "main"
    from conftest import SETUP_SH
    assert "A-Z" not in SETUP_SH.read_text() and "a-z" not in SETUP_SH.read_text()


def test_set_engine_args(setup, tmp_path):
    out = setup('load_saved_config; set_engine_args dev; printf "%s\\n" "${ENGINE_ARGS[@]}" "$ENGINE_DATA_DIR"').stdout
    assert out.splitlines() == ["--api-url", DEV[0], "--portal-url", DEV[1], "--channel", "beta",
                                f"{tmp_path}/varlib/serversherpa-kiosk-dev"]
    write_config(tmp_path, *PROD, "stable", "/srv/kiosk")
    out = setup('load_saved_config; set_engine_args custom; printf "%s|%s" "${#ENGINE_ARGS[@]}" "$ENGINE_DATA_DIR"').stdout
    assert out == "0|"


def test_kiosk_note_uses_the_short_custom_label(setup, tmp_path):
    (tmp_path / "engine.rows").write_text("row|kiosk|ok|running\n")
    write_config(tmp_path, "http://10.0.0.5:8000", "", "stable")
    assert setup(SYS_OK + 'load_saved_config; run_checks; row_note kiosk').stdout == "running (Custom)"


@pytest.mark.parametrize("first_line,body", [
    ("#!/bin/sh", "echo hi"),                     # wrong shebang
    ("#!/usr/bin/env bash", "if then fi )"),      # fails bash -n
])
def test_fetch_engine_rejects_a_bad_download(setup, tmp_path, first_line, body):
    tmp = tmp_path / "tmpdir"; tmp.mkdir()
    # LOCAL_ENGINE='': these test the download, not the checkout's install.sh beside setup.sh.
    r = setup(f'LOCAL_ENGINE=; download() {{ printf "%s\\n%s\\n" "{first_line}" "{body}" > "$2"; }}; '
              'fetch_engine && echo got || echo rejected; echo "engine=$ENGINE"',
              env={"KIOSK_SETUP_ENGINE": "", "TMPDIR": str(tmp)})
    assert r.stdout.splitlines() == ["rejected", "engine="]
    assert list(tmp.iterdir()) == []


def test_fetch_engine_accepts_a_good_download(setup, tmp_path):
    tmp = tmp_path / "tmpdir"; tmp.mkdir()
    r = setup('LOCAL_ENGINE=; download() { printf "#!/usr/bin/env bash\\necho ok\\n" > "$2"; }; fetch_engine && echo "engine=$ENGINE"',
              env={"KIOSK_SETUP_ENGINE": "", "TMPDIR": str(tmp)})
    assert r.stdout.strip() == f"engine={next(tmp.iterdir())}"


@pytest.mark.parametrize("rc,ok", [(0, True), (8, True), (4, False)])
def test_net_ok_with_wget_counts_an_http_error_as_online(setup, rc, ok):
    out = setup(f'have_cmd() {{ [ "$1" != curl ]; }}; wget() {{ return {rc}; }}; net_ok https://x/ && echo y || echo n')
    assert out.stdout.strip() == ("y" if ok else "n")


# ── Task 6: screens ───────────────────────────────────────────────────

def wt_calls(tmp_path):
    f = tmp_path / "wt.log"
    return f.read_text().split("----\n")[:-1] if f.exists() else []


def test_checklist_shows_markers_and_continue(setup, tmp_path):
    (tmp_path / "engine.rows").write_text(ALL_ROWS_OK.replace("row|chrome|ok|fine", "row|chrome|add|will be installed"))
    r = setup(SYS_OK + 'ui_init; load_saved_config; checklist_screen; echo rc=$?', answers=["0"])
    assert "rc=0" in r.stdout
    call = wt_calls(tmp_path)[0]
    assert "--yesno" in call and "Continue" in call and "Quit" in call
    assert "[ OK ]  Ubuntu version" in call and "[ ADD ]  Google Chrome: will be installed" in call


def test_checklist_with_a_problem_offers_check_again_and_quit_only(setup, tmp_path):
    (tmp_path / "os-release").write_text('ID=fedora\nVERSION_ID="40"\n')
    r = setup(SYS_OK + 'ui_init; load_saved_config; checklist_screen; echo rc=$?', answers=["0", "1"])
    assert "rc=1" in r.stdout
    calls = wt_calls(tmp_path)
    assert len(calls) == 2   # Check again re-ran the checks, then Quit
    for c in calls:
        assert "Check again" in c and "Continue" not in c
        assert "[ FIX ]  Ubuntu version: This setup supports Ubuntu 22.04 and newer." in c


def test_offline_rows_are_not_checked_yet(setup, tmp_path):
    r = setup('free_kib() { echo 99999999; }; net_ok() { return 1; }; have_cmd() { :; }; pkg_installed() { :; }; '
              'ui_init; load_saved_config; checklist_screen; echo rc=$?', answers=["1"])
    assert "rc=1" in r.stdout
    call = wt_calls(tmp_path)[0]
    assert "[ FIX ]  Internet" in call and "[ -- ]  Docker Engine: Not checked" in call
    assert "Continue" not in call
    assert not (tmp_path / "engine.log").exists()


def test_picker_preselects_the_current_environment(setup, tmp_path):
    write_config(tmp_path, *DEV, "edge")
    r = setup('ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env; echo "chosen=$CHOSEN_ENV"',
              answers=["0 edge"])
    assert "chosen=edge" in r.stdout
    call = wt_calls(tmp_path)[0].splitlines()
    assert "--menu" in call and call[call.index("--default-item") + 1] == "edge"
    assert "custom" not in call
    assert "Edge  Dev servers, every build of main (edge) (current)" in call
    assert "Prod  Production servers, released versions (stable)" in call


def test_picker_offers_custom_only_for_a_custom_laptop_and_defaults_to_it(setup, tmp_path):
    write_config(tmp_path, "http://10.0.0.5:8000", "", "stable")
    setup('ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env', answers=["0 custom"])
    call = wt_calls(tmp_path)[0].splitlines()
    # The item text is "LABEL  DESCRIPTION", so the label starts its line.
    item = len(call) - 1 - call[::-1].index("custom")   # the menu's tag, after --default-item's
    assert call[item + 1] == "Custom (keep current settings)  http://10.0.0.5:8000, stable (current)"
    assert call[call.index("--default-item") + 1] == "custom"


def test_picker_defaults_to_prod_on_a_new_laptop(setup, tmp_path):
    setup('ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env', answers=["0 prod"])
    call = wt_calls(tmp_path)[0].splitlines()
    assert call[call.index("--default-item") + 1] == "prod"


def test_switching_server_sets_asks_with_the_note_and_back_returns_to_the_picker(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    r = setup('ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env; echo "chosen=$CHOSEN_ENV"',
              answers=["0 dev", "1", "0 rc"])
    assert "chosen=rc" in r.stdout
    calls = wt_calls(tmp_path)
    assert ("This laptop will use a separate dev kiosk. Its production kiosk data is kept for when you "
            "switch back.") in calls[1]
    assert "--menu" in calls[2]


def test_picker_cancel_returns_1(setup, tmp_path):
    r = setup('ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env; echo rc=$?', answers=["1"])
    assert "rc=1" in r.stdout


def test_api_check_failure_offers_try_again_pick_another_and_quit(setup, tmp_path):
    r = setup('ui_init; load_saved_config; CHOSEN_ENV=dev; api_ok() { echo "timed out"; return 1; }; '
              'api_check_screen; echo rc=$?', answers=["0 pick"])
    assert "rc=2" in r.stdout
    call = next(c for c in wt_calls(tmp_path) if "Try again" in c)
    for s in ("Try again", "Pick another environment", "Quit", "https://api.dev.serversherpa.com/system/status",
              "timed out"):
        assert s in call


def test_api_check_try_again_retries_and_quit_returns_1(setup, tmp_path):
    r = setup('ui_init; load_saved_config; CHOSEN_ENV=prod; api_ok() { echo "$1" >> "$WT_LOG.api"; echo no; return 1; }; '
              'api_check_screen; echo rc=$?', answers=["0 retry", "0 quit"])
    assert "rc=1" in r.stdout
    assert (tmp_path / "wt.log.api").read_text().splitlines() == ["https://api.serversherpa.com"] * 2


def test_api_check_passes_quietly(setup, tmp_path):
    r = setup('ui_init; load_saved_config; CHOSEN_ENV=prod; api_ok() { :; }; api_check_screen; echo rc=$?')
    assert "rc=0" in r.stdout
    assert all("--infobox" in c for c in wt_calls(tmp_path))
    assert "Checking that the Prod servers answer" in wt_calls(tmp_path)[0]


def test_api_ok_reports_curls_error(setup, tmp_path):
    r = setup('curl() { echo "$*" > "$WT_LOG.curl"; echo "curl: (28) Connection timed out" >&2; return 28; }; '
              'api_ok https://api.example; echo " rc=$?"')
    assert r.stdout.strip() == "curl: (28) Connection timed out rc=1"
    assert "https://api.example/system/status" in (tmp_path / "wt.log.curl").read_text()
    assert setup('curl() { :; }; api_ok https://api.example && echo ok').stdout.strip() == "ok"


def test_plain_fallback_screens(setup, tmp_path):
    r = setup(SYS_OK + 'ui_init; load_saved_config; checklist_screen && CURRENT_ENV=$(current_env) && pick_env; '
              'echo "ui=$UI chosen=$CHOSEN_ENV"', env={"KIOSK_SETUP_PLAIN": "1"}, tty="1\n4\n")
    assert "ui=plain chosen=edge" in r.stdout
    out = (tmp_path / "tty.out").read_text()
    assert "[ OK ]  Ubuntu version" in out and "1) Continue" in out and "2) Quit" in out
    assert "1) Prod" in out and "4) Edge" in out
    assert not (tmp_path / "wt.log").exists()


def test_plain_menu_enter_takes_the_default_and_unknown_answers_ask_again(setup, tmp_path):
    r = setup('ui_init; ui_menu T "Pick one" b a Apple b Banana; echo " rc=$?"; ui_menu T Pick a a Apple b Banana',
              env={"KIOSK_SETUP_PLAIN": "1"}, tty="\n9\nzz\n1\n")
    assert r.stdout.splitlines() == ["b rc=0", "a"]
    out = (tmp_path / "tty.out").read_text()
    assert "2) Banana (press Enter)" in out and "1) Apple\n" in out
    assert out.count("Type a number from 1 to 2.") == 2


def test_missing_whiptail_means_plain(setup):
    out = setup('command() { [ "$2" != whiptail ] && builtin command "$@"; }; ui_init; echo "$UI"').stdout
    assert out.strip() == "plain"
    assert setup('ui_init; echo "$UI"').stdout.strip() == "whiptail"


def test_no_tty_means_plain(setup, tmp_path):
    gone = str(tmp_path / "no-such-dir" / "tty")
    r = setup('ui_init; echo "$UI"', env={"KIOSK_TTY": gone, "KIOSK_TTY_OUT": gone})
    assert r.stdout.strip() == "plain" and r.stderr == ""


def test_plain_mode_eof_means_quit(setup):
    r = setup(SYS_OK + 'ui_init; load_saved_config; checklist_screen; echo rc=$?',
              env={"KIOSK_SETUP_PLAIN": "1"}, tty="")
    assert "rc=1" in r.stdout


def test_yes_mode_shows_no_dialogs(setup, tmp_path):
    write_config(tmp_path, *DEV, "edge")
    r = setup(SYS_OK + 'KIOSK_SETUP_YES=1; ui_init; load_saved_config; checklist_screen; echo "rc=$?"; '
              'CURRENT_ENV=$(current_env); pick_env; echo "chosen=$CHOSEN_ENV"; '
              'OPT_ENV=prod; pick_env; echo "chosen=$CHOSEN_ENV"; '
              'api_ok() { echo down; return 1; }; api_check_screen; echo "api=$?"')
    assert "[ OK ]  Ubuntu version" in r.stdout and "rc=0" in r.stdout
    assert "chosen=edge" in r.stdout and "chosen=prod" in r.stdout and "api=1" in r.stdout
    assert "down" in r.stderr
    assert not (tmp_path / "wt.log").exists()


def test_yes_mode_with_a_problem_and_a_bad_env(setup, tmp_path):
    (tmp_path / "os-release").write_text('ID=fedora\nVERSION_ID="40"\n')
    r = setup(SYS_OK + 'KIOSK_SETUP_YES=1; load_saved_config; checklist_screen; echo "rc=$?"; '
              'CURRENT_ENV=none; OPT_ENV=custom; pick_env; echo "pick=$?"')
    assert "Fix the [ FIX ] rows, then choose Check again." in r.stdout
    assert "rc=1" in r.stdout and "pick=1" in r.stdout


def test_checklist_esc_counts_as_quit(setup, tmp_path):
    # No answers: the whiptail stub behaves like Esc (exit 255); the screen must say 1.
    (tmp_path / "engine.rows").write_text(ALL_ROWS_OK)
    r = setup(SYS_OK + 'ui_init; load_saved_config; checklist_screen; echo rc=$?', answers=[])
    assert "rc=1" in r.stdout


def test_wt_size_counts_wrapped_lines(setup):
    r = setup('stty() { echo "40 80"; }; wt_size "$(printf "%0150d" 0)" 7')
    # 150 characters in a 74-column box wrap to 3 lines.
    assert r.stdout.strip() == "10 78"


# ── Task 7: progress, Try again, snapshot and restore, main ───────────

def engine_steps(tmp_path):
    return [line.split("|")[0] for line in (tmp_path / "engine.log").read_text().splitlines()]


FLOW = SYS_OK + 'api_ok() { :; }; '

ADDS = ALL_ROWS_OK.replace("row|docker|ok|fine", "row|docker|add|will be installed") \
                  .replace("row|chrome|ok|fine", "row|chrome|add|will be installed")


def test_fresh_laptop_runs_every_needed_step_once(setup, tmp_path):
    (tmp_path / "engine.rows").write_text(ADDS)
    r = setup(FLOW + 'main', answers=["0", "0 prod", "1"], check=False)
    assert r.returncode == 0, r.stderr
    assert engine_steps(tmp_path) == ["check", "docker", "docker-start", "chrome", "printers",
                                      "move-dev-data", "download", "start", "login-items", "launcher"]
    download = next(l for l in (tmp_path / "engine.log").read_text().splitlines() if l.startswith("download|"))
    assert ("--channel stable" in download and "--api-url https://api.serversherpa.com" in download
            and "--portal-url https://portal.serversherpa.com" in download)
    assert download.split("|")[2] == f"{tmp_path}/varlib/serversherpa-kiosk"
    done = wt_calls(tmp_path)[-1]
    assert "Done. Sign out and back in (or restart) to start the kiosk." in done
    assert "Restart now" in done and "Close" in done and str(tmp_path / "setup.log") in done
    gauge = (tmp_path / "wt.log.gauge").read_text()
    assert "Install download tools" in gauge and "(already installed)" in gauge


def test_engine_never_reads_the_script_pipe(setup, tmp_path):
    setup(FLOW + 'main', answers=["0", "0 prod", "1"], check=False)
    assert all(line.endswith("stdin=0") for line in (tmp_path / "engine.log").read_text().splitlines())


def test_try_again_reruns_only_the_failed_step(setup, tmp_path):
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main', answers=["0", "0 prod", "0 retry", "1"], check=False)
    assert r.returncode == 0
    steps = engine_steps(tmp_path)
    assert steps.count("start") == 2 and steps.count("download") == 1 and steps.count("printers") == 1
    fail = next(c for c in wt_calls(tmp_path) if "Try again" in c)
    assert "Show details" in fail and "Quit" in fail and "start broke" in fail
    assert "Start the kiosk and wait for it to be healthy" in fail and str(tmp_path / "setup.log") in fail


def test_show_details_then_quit_on_a_new_laptop(setup, tmp_path):
    (tmp_path / "engine.fail").write_text("download\n")
    r = setup(FLOW + 'main', answers=["0", "0 prod", "0 details", "0", "0 quit", "0"], check=False)
    assert r.returncode == 1
    calls = wt_calls(tmp_path)
    assert any("--textbox" in c for c in calls)
    assert "Error: download broke" in (tmp_path / "setup.log").read_text()
    assert "Run the setup again" in calls[-1]
    assert "restart" not in engine_steps(tmp_path)


def test_quit_after_a_failed_switch_restores_the_previous_environment(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    before = (tmp_path / "opt" / "config.env").read_text()
    (tmp_path / "opt" / "docker-compose.yml").write_text("prod compose\n")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main', answers=["0", "0 dev", "0", "0 quit", "0"], check=False)
    assert r.returncode == 1
    assert (tmp_path / "opt" / "config.env").read_text() == before
    assert (tmp_path / "opt" / "docker-compose.yml").read_text() == "prod compose\n"
    restart = [l for l in (tmp_path / "engine.log").read_text().splitlines() if l.startswith("restart|")]
    assert restart and "--api-url" not in restart[0] and restart[0].split("|")[2] == ""
    assert "back on Prod" in wt_calls(tmp_path)[-1]


def test_retrying_download_keeps_the_first_snapshot(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    before = (tmp_path / "opt" / "config.env").read_text()
    (tmp_path / "opt" / "docker-compose.yml").write_text("prod compose\n")
    (tmp_path / "engine.fail").write_text("download\nstart\n")
    setup(FLOW + 'main', answers=["0", "0 dev", "0", "0 retry", "0 quit", "0"], check=False)
    assert (tmp_path / "opt" / "config.env").read_text() == before


def test_quit_after_a_failed_same_environment_update_restores_nothing(setup, tmp_path):
    # Nothing to put back (same environment), but the kiosk is restarted as it is.
    write_config(tmp_path, *PROD, "stable")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main', answers=["0", "0 prod", "0 quit", "0"], check=False)
    assert r.returncode == 1 and engine_steps(tmp_path).count("restart") == 1
    assert (tmp_path / "opt" / "config.env").read_text() == "changed\n"


def test_success_removes_the_snapshot(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    setup(FLOW + 'main', answers=["0", "0 prod", "1"], check=False)
    assert not (tmp_path / "opt" / "setup-snapshot").exists()


def test_yes_mode_needs_no_dialogs(setup, tmp_path):
    r = setup(FLOW + 'main --env edge --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "wt.log").exists()
    assert "Done. Sign out and back in (or restart) to start the kiosk." in r.stdout
    download = next(l for l in (tmp_path / "engine.log").read_text().splitlines() if l.startswith("download|"))
    assert "--channel edge" in download and download.split("|")[2] == f"{tmp_path}/varlib/serversherpa-kiosk-dev"


def test_yes_mode_stops_on_a_problem(setup, tmp_path):
    (tmp_path / "os-release").write_text('ID=fedora\n')
    r = setup(FLOW + 'main --yes', check=False)
    assert r.returncode == 1 and "This setup supports Ubuntu 22.04 and newer." in r.stdout


def test_bad_arguments(setup):
    r = setup('main --env nightly', check=False)
    assert r.returncode == 2 and "prod, rc, dev, edge or custom" in r.stderr
    help_ = setup('main --help').stdout
    for s in ("--env", "--api-url URL", "--portal-url URL", "--channel NAME"):
        assert s in help_


def test_restart_now_reboots(setup, tmp_path):
    r = setup(FLOW + 'as_root() { "$@"; }; systemctl() { echo "systemctl $*" >> "$PWD/sys.calls"; }; main',
              answers=["0", "0 prod", "0"], check=False)
    assert r.returncode == 0 and "systemctl reboot" in (tmp_path / "sys.calls").read_text()


def test_log_gets_every_steps_output_with_24_hour_times(setup, tmp_path):
    setup(FLOW + 'main', answers=["0", "0 prod", "1"], check=False)
    log = (tmp_path / "setup.log").read_text()
    assert "Did download" in log and "Did start" in log
    import re
    assert re.search(r"^\d{4}-\d{2}-\d{2} [0-2]\d:[0-5]\d:[0-5]\d ", log, re.M)
    assert " AM" not in log and " PM" not in log


# install.sh --step logs through `exec > >(tee …) 2>&1`: its Error line can be
# on stdout and can land after the process has exited.
LATE_STDOUT_ENGINE = r'''#!/usr/bin/env bash
exec > >(sleep 0.3; cat) 2>&1
echo "Error: an earlier problem"
echo "Error: printed late on stdout"
exit 1
'''


def test_reason_is_the_last_error_line_even_on_stdout_and_late(setup, tmp_path):
    eng = tmp_path / "late.sh"; eng.write_text(LATE_STDOUT_ENGINE); eng.chmod(0o755)
    r = setup('STEP_LOG_DIR=$(mktemp -d); run_setup_step 7 "$PWD/s.log"; echo "rc=$?"; step_reason "$PWD/s.log"',
              env={"KIOSK_SETUP_ENGINE": str(eng)})
    assert r.stdout.splitlines() == ["rc=1", "printed late on stdout"]
    assert "Error: an earlier problem" in (tmp_path / "s.log").read_text()


def test_reason_without_an_error_line(setup, tmp_path):
    (tmp_path / "s.log").write_text("something went wrong\n")
    assert setup('step_reason "$PWD/s.log"').stdout == "See the details."


def test_step_needed(setup):
    out = setup('row_set tools ok x; row_set docker ok x; row_set snapdocker add x; row_set chrome ok x; '
                'row_set python3 add x; i=0; while [ "$i" -lt 9 ]; do '
                'step_needed "$i" && printf "%s " "${STEP_IDS[$i]}"; i=$((i + 1)); done').stdout
    assert out.split() == ["docker", "docker-start", "python3", "printers", "download", "start", "finish"]


def test_no_tty_and_no_yes_says_how_to_run_it(setup, tmp_path):
    gone = str(tmp_path / "no-such-dir" / "tty")
    r = setup(FLOW + 'main', env={"KIOSK_TTY": gone, "KIOSK_TTY_OUT": gone}, check=False)
    assert r.returncode == 1
    assert r.stderr.strip().splitlines() == [
        "This setup asks questions on a terminal. Run it in a terminal, or pass --env NAME --yes."]
    assert not (tmp_path / "engine.log").exists()


def test_unknown_option(setup):
    r = setup('main --frobnicate', check=False)
    assert r.returncode == 2 and r.stderr.strip() == "Unknown option '--frobnicate'. Try --help."


def test_yes_mode_failure_quits_with_the_reason(setup, tmp_path):
    (tmp_path / "engine.fail").write_text("printers\n")
    r = setup(FLOW + 'main --env prod --yes', check=False)
    assert r.returncode == 1
    assert "Step 6 of 9: Set up USB label printers ... failed" in r.stdout
    assert "printers broke" in r.stderr
    assert "The setup stopped before the kiosk was installed." in r.stdout
    assert not (tmp_path / "wt.log").exists()


def test_plain_progress_on_the_tty(setup, tmp_path):
    r = setup(FLOW + 'main', env={"KIOSK_SETUP_PLAIN": "1"}, tty="1\n1\n2\n", check=False)
    assert r.returncode == 0, r.stderr
    out = (tmp_path / "tty.out").read_text()
    assert "Step 1 of 9: Install download tools (already installed)" in out
    assert "Step 8 of 9: Start the kiosk and wait for it to be healthy ... done" in out
    assert "Done. Sign out and back in (or restart) to start the kiosk." in out


def test_env_option_preselects_the_picker(setup, tmp_path):
    setup(FLOW + 'main --env rc', answers=["0", "0 rc", "1"], check=False)
    call = next(c for c in wt_calls(tmp_path) if "--menu" in c).splitlines()
    assert call[call.index("--default-item") + 1] == "rc"


def test_sudo_keepalive_stops_with_the_setup(setup, tmp_path):
    # By PID: a pgrep -f by name also matches this test's own shell on Linux.
    r = setup(NOT_ROOT + 'row_set admin ok sudo; KIOSK_SUDO_KEEPALIVE_S=4711; start_sudo_keepalive; '
              'sleep 0.3; k=$KEEPALIVE_PID; s=$(pgrep -P "$k" sleep); '
              '[ -n "$s" ] && kill -0 "$s" && echo running; cleanup; sleep 0.3; '
              'if kill -0 "$k" 2>/dev/null || kill -0 "$s" 2>/dev/null; then echo left; else echo gone; fi')
    assert r.stdout.split() == ["running", "gone"]


def test_snapshot_never_keeps_an_earlier_runs_compose(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    snap = tmp_path / "opt" / "setup-snapshot"; snap.mkdir()
    (snap / "docker-compose.yml").write_text("stale\n")
    setup('STEP_LOG_DIR=$(mktemp -d); snapshot_config')
    assert sorted(p.name for p in snap.iterdir()) == ["config.env"]


def test_cleanup_removes_a_downloaded_engine_only(setup, tmp_path):
    dl = tmp_path / "dl.sh"; dl.write_text("x")
    given = tmp_path / "engine.sh"
    setup(f'STEP_LOG_DIR=$(mktemp -d); ENGINE="{dl}"; cleanup')
    setup('STEP_LOG_DIR=$(mktemp -d); cleanup')
    assert not dl.exists() and given.exists()


# ── Task 7 fix round 1 ────────────────────────────────────────────────

def test_done_screen_defaults_to_close(setup, tmp_path):
    setup(FLOW + 'main', answers=["0", "0 prod", "1"], check=False)
    done = wt_calls(tmp_path)[-1].splitlines()
    assert "--defaultno" in done and "Restart now" in done


def test_plain_done_screen_enter_means_close(setup, tmp_path):
    r = setup(FLOW + 'as_root() { "$@"; }; systemctl() { echo "systemctl $*" >> "$PWD/sys.calls"; }; main',
              env={"KIOSK_SETUP_PLAIN": "1"}, tty="1\n1\n\n", check=False)
    assert r.returncode == 0, r.stderr
    assert not (tmp_path / "sys.calls").exists()
    assert "2) Close (press Enter)" in (tmp_path / "tty.out").read_text()


def test_move_dev_data_failure_says_the_move_did_not_finish(setup, tmp_path):
    write_config(tmp_path, *DEV, "edge")
    (tmp_path / "engine.fail").write_text("move-dev-data\n")
    r = setup(FLOW + 'main --env edge --yes', check=False)
    assert r.returncode == 1
    assert "keeps its current version and settings" not in r.stdout
    assert "the data move didn't finish. Run the setup again to finish it." in r.stdout
    assert "download" not in engine_steps(tmp_path)


def test_setup_log_is_root_only(setup, tmp_path):
    (tmp_path / "setup.log").write_text("old\n"); (tmp_path / "setup.log").chmod(0o644)
    setup(FLOW + 'main --env prod --yes', check=False)
    assert (tmp_path / "setup.log").stat().st_mode & 0o777 == 0o600


# A step that runs until it is stopped: its pid and its child's pid go to files.
SLOW_ENGINE = r'''#!/usr/bin/env bash
d="$(dirname "$0")"
case " $* " in
  *" --step $SLOW_STEP "*)
    echo $$ > "$d/slow.pid"; sleep 300 & echo $! > "$d/sleep.pid.t"; mv "$d/sleep.pid.t" "$d/sleep.pid"
    wait; exit 0 ;;
esac
exec bash "$d/engine.sh" "$@"
'''


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def interrupted(tmp_path, body, slow_step, sig, env=None):
    from conftest import BASH, SETUP_SH
    eng = tmp_path / "slow.sh"; eng.write_text(SLOW_ENGINE); eng.chmod(0o755)
    tmp = tmp_path / "tmpdir"; tmp.mkdir()
    (tmp_path / "answers").write_text(""); (tmp_path / "tty").write_text("")
    env = {**os.environ, "KIOSK_SETUP_LIB": "1", "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
           "WT_LOG": str(tmp_path / "wt.log"), "WT_ANSWERS": str(tmp_path / "answers"),
           "SUDO_LOG": str(tmp_path / "sudo.log"), "KIOSK_TTY": str(tmp_path / "tty"),
           "KIOSK_TTY_OUT": str(tmp_path / "tty.out"), "KIOSK_SETUP_ENGINE": str(eng),
           "KIOSK_SETUP_LOG": str(tmp_path / "setup.log"), "KIOSK_OS_RELEASE": str(tmp_path / "os-release"),
           "KIOSK_DIR": str(tmp_path / "opt"), "KIOSK_VAR_LIB": str(tmp_path / "varlib"),
           "KIOSK_SETUP_POLL_S": "0.05", "TERM": "xterm", "TMPDIR": str(tmp), "SLOW_STEP": slow_step,
           **(env or {})}
    proc = subprocess.Popen([BASH, "-c", f'source "{SETUP_SH}"; {body}'], stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env, cwd=tmp_path)
    deadline = time.time() + 20
    while not (tmp_path / "sleep.pid").exists():
        assert proc.poll() is None and time.time() < deadline, proc.communicate()
        time.sleep(0.05)
    proc.send_signal(sig)
    pids = [int((tmp_path / f).read_text()) for f in ("slow.pid", "sleep.pid")]
    try:
        out, err = proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        for p in pids:   # never leave the fake step behind
            if alive(p):
                os.kill(p, signal.SIGKILL)
        raise
    time.sleep(0.2)
    return proc.returncode, out, err, pids, tmp


@pytest.mark.parametrize("sig,code", [(signal.SIGINT, 130), (signal.SIGTERM, 143)])
def test_interrupt_stops_the_running_step(setup, tmp_path, sig, code):
    rc, out, err, pids, tmp = interrupted(tmp_path, FLOW + 'main --env prod --yes', "printers", sig)
    assert rc == code, out + err
    assert not any(alive(p) for p in pids)
    assert list(tmp.iterdir()) == []           # the step logs are gone, and nothing still writes there
    assert "Step 6 of 9: Set up USB label printers ... " in out
    assert "download" not in engine_steps(tmp_path)


def test_interrupting_a_half_done_switch_puts_the_laptop_back(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    before = (tmp_path / "opt" / "config.env").read_text()
    (tmp_path / "opt" / "docker-compose.yml").write_text("prod compose\n")
    rc, out, err, pids, _ = interrupted(tmp_path, FLOW + 'main --env dev --yes', "start", signal.SIGINT)
    assert rc == 130, out + err
    assert not any(alive(p) for p in pids)
    assert (tmp_path / "opt" / "config.env").read_text() == before
    assert (tmp_path / "opt" / "docker-compose.yml").read_text() == "prod compose\n"
    assert "restart" in engine_steps(tmp_path)
    assert "The setup put this laptop back on Prod" in out


def test_a_failed_move_on_retry_still_restores_a_half_done_switch(setup, tmp_path):
    # Prod -> Dev: download fails, Try again then fails in move-dev-data. The
    # snapshot is owed a restore, so Quit must put Prod back (not just say the move didn't finish).
    write_config(tmp_path, *PROD, "stable")
    before = (tmp_path / "opt" / "config.env").read_text()
    (tmp_path / "opt" / "docker-compose.yml").write_text("prod compose\n")
    (tmp_path / "engine.fail").write_text("download\nmove-dev-data\n")
    r = setup(FLOW + 'main', answers=["0", "0 dev", "0", "0 retry", "0 quit", "0"], check=False)
    assert r.returncode == 1
    assert (tmp_path / "opt" / "config.env").read_text() == before
    assert "back on Prod" in wt_calls(tmp_path)[-1]


# ── Final fix round ───────────────────────────────────────────────────

def test_same_environment_download_failure_then_quit_restarts_the_kiosk(setup, tmp_path):
    # A dev laptop's first run with Dev: move-dev-data stops the kiosk, then download fails.
    write_config(tmp_path, *DEV, "beta")
    (tmp_path / "engine.fail").write_text("download\n")
    r = setup(FLOW + 'main', answers=["0", "0 dev", "0 quit", "0"], check=False)
    assert r.returncode == 1
    steps = engine_steps(tmp_path)
    assert steps.count("restart") == 1 and steps.index("restart") > steps.index("download")
    restart = next(l for l in (tmp_path / "engine.log").read_text().splitlines() if l.startswith("restart|"))
    assert "--api-url" not in restart
    last = wt_calls(tmp_path)[-1]
    assert "The kiosk is running again on its current version." in last
    assert "Run the setup again to finish" in last
    log = (tmp_path / "setup.log").read_text()
    assert "---- restart dev ----" in log and "Did restart" in log


def test_same_environment_failure_when_the_restart_fails_says_so(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    (tmp_path / "engine.fail").write_text("download\nrestart\n")
    r = setup(FLOW + 'main --env prod --yes', check=False)
    assert r.returncode == 1 and engine_steps(tmp_path).count("restart") == 1
    assert "The setup couldn't restart the kiosk. Run the setup again, or see the log." in r.stdout
    assert "running again" not in r.stdout


def test_a_failed_switch_still_restores_and_restarts_once(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    before = (tmp_path / "opt" / "config.env").read_text()
    (tmp_path / "engine.fail").write_text("download\n")
    r = setup(FLOW + 'main --env dev --yes', check=False)
    assert r.returncode == 1
    assert (tmp_path / "opt" / "config.env").read_text() == before
    assert engine_steps(tmp_path).count("restart") == 1
    assert "The setup put this laptop back on Prod" in r.stdout and "current version" not in r.stdout


def test_a_new_laptop_failure_restarts_nothing(setup, tmp_path):
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main --env prod --yes', check=False)
    assert r.returncode == 1 and "restart" not in engine_steps(tmp_path)


def test_hangup_restores_a_half_done_switch_into_the_log(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    before = (tmp_path / "opt" / "config.env").read_text()
    (tmp_path / "opt" / "docker-compose.yml").write_text("prod compose\n")
    rc, out, err, pids, tmp = interrupted(tmp_path, FLOW + 'main --env dev --yes', "start", signal.SIGHUP,
                                          env={"KIOSK_TTY": str(tmp_path / "gone"),
                                               "KIOSK_TTY_OUT": str(tmp_path / "gone")})
    assert rc == 129, out + err
    assert not any(alive(p) for p in pids)
    assert list(tmp.iterdir()) == []
    assert (tmp_path / "opt" / "config.env").read_text() == before
    assert "restart" in engine_steps(tmp_path)
    log = (tmp_path / "setup.log").read_text()
    assert "Interrupted (HUP)." in log
    assert "Putting this laptop back on Prod" in log and "The setup put this laptop back on Prod" in log
    assert "Putting this laptop back" not in out + err


STTY = '#!/bin/sh\necho "stty $*" >> "$(dirname "$0")/../stty.calls"\n'


def _stty(tmp_path):
    f = tmp_path / "bin" / "stty"; f.write_text(STTY); f.chmod(0o755)
    calls = tmp_path / "stty.calls"
    return lambda: calls.read_text().splitlines() if calls.exists() else []


def test_cleanup_and_signals_restore_the_terminal(setup, tmp_path):
    calls = _stty(tmp_path)
    setup('STEP_LOG_DIR=$(mktemp -d); cleanup')
    assert calls() == ["stty sane"]
    r = setup('STEP_LOG_DIR=$(mktemp -d); trap cleanup EXIT; on_signal INT', check=False)
    assert r.returncode == 130 and calls().count("stty sane") >= 3   # on_signal, then the EXIT trap


def test_terminal_restore_is_silent_without_a_tty(setup, tmp_path):
    calls = _stty(tmp_path)
    r = setup('STEP_LOG_DIR=$(mktemp -d); trap cleanup EXIT; on_signal INT', check=False,
              env={"KIOSK_TTY": str(tmp_path / "gone")})
    assert r.returncode == 130 and calls() == []
    assert r.stdout == "" and r.stderr == ""


def test_an_early_log_line_creates_a_root_only_log(setup, tmp_path):
    setup('umask 022; log_line hello')
    assert (tmp_path / "setup.log").stat().st_mode & 0o777 == 0o600
    assert "hello" in (tmp_path / "setup.log").read_text()


def test_ctrl_c_at_the_checklist_leaves_a_root_only_log(setup, tmp_path):
    r = setup('umask 022; STEP_LOG_DIR=$(mktemp -d); trap cleanup EXIT; on_signal INT', check=False)
    assert r.returncode == 130
    assert (tmp_path / "setup.log").stat().st_mode & 0o777 == 0o600
    assert "Interrupted (INT)." in (tmp_path / "setup.log").read_text()


# ── Installer on the Devices server: served base, local install.sh, served env ──

SERVED = "https://devices.dev.serversherpa.com/laptop"
GOOD_DL = 'download() { echo "$1" >> "$DL_LOG"; printf "#!/usr/bin/env bash\\necho ok\\n" > "$2"; }; '


def test_placeholder_lines_are_exact():
    from conftest import SETUP_SH
    lines = SETUP_SH.read_text().splitlines()
    assert lines.count("KIOSK_SERVED_BASE=''   # filled in by the Devices server") == 1
    assert lines.count("KIOSK_SERVED_ENV=''    # filled in by the Devices server") == 1


def test_served_base_is_used_for_install_sh_and_passed_on(setup, tmp_path):
    tmp = tmp_path / "tmpdir"; tmp.mkdir()
    r = setup(GOOD_DL + f"LOCAL_ENGINE=''; KIOSK_SERVED_BASE='{SERVED}///'; installer_source_init; "
              'fetch_engine && echo got; engine_env; printf "%s\\n" "${ENGINE_ENV[@]}"',
              env={"KIOSK_SETUP_ENGINE": "", "TMPDIR": str(tmp), "DL_LOG": str(tmp_path / "dl.log")})
    out = r.stdout.splitlines()
    assert out[0] == "got"
    assert f"KIOSK_INSTALLER_BASE={SERVED}" in out
    assert (tmp_path / "dl.log").read_text().splitlines() == [f"{SERVED}/install.sh"]
    assert r.stderr == ""


@pytest.mark.parametrize("base", ["ftp://x/laptop", "https://x/la ptop", "https://x/'a", 'https://x/"a',
                                  "https://x/\ta", "devices.dev.serversherpa.com/laptop"])
def test_a_bad_served_base_is_ignored(setup, tmp_path, base):
    tmp = tmp_path / "tmpdir"; tmp.mkdir()
    r = setup(GOOD_DL + 'LOCAL_ENGINE=\'\'; KIOSK_SERVED_BASE="$BAD"; installer_source_init; '
              'fetch_engine && echo got; engine_env; printf "%s\\n" "${ENGINE_ENV[@]}"',
              env={"KIOSK_SETUP_ENGINE": "", "TMPDIR": str(tmp), "DL_LOG": str(tmp_path / "dl.log"), "BAD": base})
    out = r.stdout.splitlines()
    assert out[0] == "got"
    assert not any(l.startswith("KIOSK_INSTALLER_BASE=") for l in out)
    assert (tmp_path / "dl.log").read_text().startswith("https://raw.githubusercontent.com/encondata/BaseCampV3/main/")
    assert "Ignoring the served installer address" in r.stderr


def test_no_served_base_downloads_from_github(setup, tmp_path):
    tmp = tmp_path / "tmpdir"; tmp.mkdir()
    r = setup(GOOD_DL + "LOCAL_ENGINE=''; fetch_engine; engine_env; printf '%s\\n' \"${ENGINE_ENV[@]}\"",
              env={"KIOSK_SETUP_ENGINE": "", "TMPDIR": str(tmp), "DL_LOG": str(tmp_path / "dl.log")})
    assert not any(l.startswith("KIOSK_INSTALLER_BASE=") for l in r.stdout.splitlines())
    assert (tmp_path / "dl.log").read_text().strip() == (
        "https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.sh")


def _install_folder(tmp_path):
    from conftest import SETUP_SH
    d = tmp_path / "kiosk"; d.mkdir()
    (d / "setup.sh").write_text(SETUP_SH.read_text())
    (d / "install.sh").write_text("#!/usr/bin/env bash\necho local\n")
    return d


def _env(tmp_path, d=None, **extra):
    # The install folder is d, and "root" is this test's user (KIOSK_SETUP_OWNER_UID).
    return {**os.environ, "KIOSK_SETUP_LIB": "1", "KIOSK_SETUP_ENGINE": "", "TMPDIR": str(tmp_path),
            "DL_LOG": str(tmp_path / "dl.log"), "KIOSK_DIR": str(d or tmp_path / "opt"),
            "KIOSK_SETUP_OWNER_UID": str(os.getuid()), **extra}


def _fetch(tmp_path, d, env):
    from conftest import BASH
    r = subprocess.run([BASH, "-c", f'source "{d}/setup.sh"; {GOOD_DL} fetch_engine && echo "engine=$ENGINE"'],
                       capture_output=True, text=True, env=env, cwd=tmp_path)
    return r.stdout.strip()


def test_the_install_folder_install_sh_is_used_and_nothing_is_downloaded(tmp_path):
    from conftest import BASH
    d = _install_folder(tmp_path)
    r = subprocess.run([BASH, "-c", f'source "{d}/setup.sh"; {GOOD_DL} KIOSK_SERVED_BASE={SERVED}; '
                        'installer_source_init; fetch_engine && echo "engine=$ENGINE"; cleanup'],
                       capture_output=True, text=True, env=_env(tmp_path, d, STEP_LOG_DIR=""), cwd=tmp_path)
    assert r.stdout.strip() == f"engine={os.path.realpath(d)}/install.sh"
    assert not (tmp_path / "dl.log").exists()
    assert (d / "install.sh").exists()   # cleanup never removes the install folder's copy


def test_an_install_sh_beside_a_downloaded_setup_is_never_used(tmp_path):
    d = _install_folder(tmp_path)   # e.g. ~/Downloads: not the install folder
    out = _fetch(tmp_path, d, _env(tmp_path, tmp_path / "opt"))
    assert out.startswith(f"engine={tmp_path}/serversherpa-install.")
    assert (tmp_path / "dl.log").exists()


@pytest.mark.parametrize("target,mode", [("dir", 0o775), ("dir", 0o757), ("file", 0o664), ("file", 0o646)])
def test_a_group_or_world_writable_install_folder_downloads(tmp_path, target, mode):
    d = _install_folder(tmp_path)
    (d if target == "dir" else d / "install.sh").chmod(mode)
    out = _fetch(tmp_path, d, _env(tmp_path, d))
    assert out.startswith(f"engine={tmp_path}/serversherpa-install.")


def test_an_install_folder_not_owned_by_root_downloads(tmp_path):
    d = _install_folder(tmp_path)
    env = _env(tmp_path, d); env.pop("KIOSK_SETUP_OWNER_UID")   # root, which this test's files aren't
    if os.getuid() == 0:
        pytest.skip("running as root")
    out = _fetch(tmp_path, d, env)
    assert out.startswith(f"engine={tmp_path}/serversherpa-install.")


def test_a_local_install_sh_failing_bash_n_downloads(tmp_path):
    d = _install_folder(tmp_path)
    (d / "install.sh").write_text("#!/usr/bin/env bash\nif then fi )\n")
    out = _fetch(tmp_path, d, _env(tmp_path, d))
    assert out.startswith(f"engine={tmp_path}/serversherpa-install.")


def test_a_piped_setup_downloads_even_beside_an_install_sh(tmp_path):
    from conftest import BASH
    d = _install_folder(tmp_path)
    script = (d / "setup.sh").read_text() + f'\n{GOOD_DL}\nfetch_engine && echo "engine=$ENGINE"\n'
    r = subprocess.run([BASH], input=script, capture_output=True, text=True, env=_env(tmp_path, d), cwd=d)
    assert r.stdout.strip().startswith(f"engine={tmp_path}/serversherpa-install.")
    assert (tmp_path / "dl.log").exists()


def test_the_engine_hook_wins_over_the_local_install_sh(tmp_path):
    from conftest import BASH
    d = _install_folder(tmp_path)
    hook = tmp_path / "hook.sh"; hook.write_text("#!/usr/bin/env bash\n")
    r = subprocess.run([BASH, "-c", f'source "{d}/setup.sh"; fetch_engine && echo "engine=$ENGINE"'],
                       capture_output=True, text=True, env=_env(tmp_path, d, KIOSK_SETUP_ENGINE=str(hook)), cwd=tmp_path)
    assert r.stdout.strip() == f"engine={hook}"


def _picker_default(tmp_path):
    call = next(c for c in wt_calls(tmp_path) if "--menu" in c).splitlines()
    return call[call.index("--default-item") + 1]


@pytest.mark.parametrize("served,want", [("dev", "dev"), ("edge", "edge"), ("rc", "rc"),
                                         ("staging", "prod"), ("", "prod"), ("custom", "prod")])
def test_served_env_preselects_on_a_new_laptop(setup, tmp_path, served, want):
    setup(f"KIOSK_SERVED_ENV='{served}'; ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env",
          answers=["0 prod"])
    assert _picker_default(tmp_path) == want


def test_served_env_does_not_preselect_on_a_laptop_already_set_up(setup, tmp_path):
    write_config(tmp_path, *PROD, "beta")
    setup("KIOSK_SERVED_ENV='edge'; ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env",
          answers=["0 rc"])
    assert _picker_default(tmp_path) == "rc"


def test_env_option_wins_over_the_served_env(setup, tmp_path):
    setup(FLOW + "KIOSK_SERVED_ENV='edge'; main --env rc", answers=["0", "0 rc", "1"], check=False)
    assert _picker_default(tmp_path) == "rc"


def test_yes_mode_on_a_new_laptop_takes_the_served_env(setup, tmp_path):
    r = setup("KIOSK_SERVED_ENV='dev'; KIOSK_SETUP_YES=1; load_saved_config; CURRENT_ENV=$(current_env); "
              'pick_env; echo "chosen=$CHOSEN_ENV"')
    assert "chosen=dev" in r.stdout


# ── Custom server: a typed API address ────────────────────────────────

OLD = "http://10.0.0.5:8000"
NEW = "http://10.0.0.9:8000"
CUSTOM_DIR = "varlib/serversherpa-kiosk-custom"
TYPED = 'TYPED_API=http://10.0.0.5:8000; TYPED_PORTAL=http://10.0.0.5:5173; TYPED_CHANNEL=edge; '


def test_custom_server_table(setup):
    out = setup(TYPED + 'for f in env_api env_portal env_channel env_label env_short_label env_desc; do '
                '"$f" typed; echo; done').stdout
    assert out.splitlines() == ["http://10.0.0.5:8000", "http://10.0.0.5:5173", "edge", "Custom server", "Custom",
                                "Type a server address (a LAN or test server)"]


MUST_START = ("The address must start with http:// or https:// and a server name or IP, "
              "like http://10.10.48.20:8000.")
NO_SPECIALS = "The address can't contain spaces, quotes, #, ?, $ or \\ characters."


@pytest.mark.parametrize("url,reason", [
    ("http://10.10.48.20:8000", ""), ("https://api.example.com", ""), ("http://kiosk-lab:8000/api", ""),
    ("", "Type an address, like http://10.10.48.20:8000."),
    ("10.10.48.20:8000", MUST_START), ("ftp://x", MUST_START), ("http://", MUST_START), ("http:///x", MUST_START),
    ("http://a b", NO_SPECIALS), ("http://x'y", NO_SPECIALS), ('http://x"y', NO_SPECIALS),
    ("http://x$y", NO_SPECIALS), ("http://x\\y", NO_SPECIALS), ("http://x\ty", NO_SPECIALS),
    ("http://x`y", NO_SPECIALS),
    # No host, and fragments or queries (final review).
    ("http://:8000", MUST_START), ("http://@x", MUST_START), ("http://?", MUST_START), ("https://#x", MUST_START),
    ("http://x#y", NO_SPECIALS), ("http://x/docs?y", NO_SPECIALS),
    ("http://[::1]:8000", ""), ("http://u@h", ""), ("https://h:8443/api/v1", ""),
])
def test_check_server_url(setup, url, reason):
    # The address goes through the environment: never into the bash text.
    r = setup('check_server_url "$U"; echo " rc=$?"', env={"U": url})
    assert r.stdout == f"{reason} rc={1 if reason else 0}\n"


@pytest.mark.parametrize("api,portal", [
    ("https://api.example.com", "https://portal.example.com"), ("http://api.lab:8000", "http://portal.lab:8000"),
    ("https://api.example.com//", "https://portal.example.com"),
    ("http://10.10.48.20:8000", ""), ("https://apiary.example.com", ""),
])
def test_derive_portal(setup, api, portal):
    assert setup('derive_portal "$U"', env={"U": api}).stdout == portal


@pytest.mark.parametrize("hand_set", [False, True])
@pytest.mark.parametrize("api,want", [
    ("http://10.0.0.5:8000", CUSTOM_DIR),
    ("https://api.serversherpa.com/", "varlib/serversherpa-kiosk"),
    ("https://api.dev.serversherpa.com", "varlib/serversherpa-kiosk-dev"),
])
def test_data_dir_for_custom_server(setup, tmp_path, api, want, hand_set):
    write_config(tmp_path, *PROD, "stable", "/srv/kiosk" if hand_set else "")
    out = setup('load_saved_config; TYPED_API="$U"; data_dir_for typed', env={"U": api}).stdout
    assert out == ("/srv/kiosk" if hand_set else f"{tmp_path}/{want}")


@pytest.mark.parametrize("api,saved,want", [
    (None, "", "varlib/serversherpa-kiosk"),                       # no config yet
    (PROD[0], "", "varlib/serversherpa-kiosk"),
    (DEV[0], "", "varlib/serversherpa-kiosk-dev"),                 # move-dev-data moves it first
    (DEV[0] + "/", "varlib/serversherpa-kiosk/", "varlib/serversherpa-kiosk-dev"),
    (DEV[0], "varlib/serversherpa-kiosk-dev", "varlib/serversherpa-kiosk-dev"),
    (OLD, CUSTOM_DIR + "/", CUSTOM_DIR),
    (OLD, "", "varlib/serversherpa-kiosk"),
    (DEV[0], "/srv/kiosk/", "/srv/kiosk"),
])
def test_current_data_dir(setup, tmp_path, api, saved, want):
    if api is not None:
        write_config(tmp_path, api, "", "stable", f"{tmp_path}/{saved}" if saved.startswith("varlib") else saved)
    out = setup('load_saved_config; current_data_dir').stdout
    assert out == (want if want.startswith("/") else f"{tmp_path}/{want}")


def test_custom_owner_reads_the_first_line_like_install_sh(setup, tmp_path):
    assert setup('custom_owner').stdout == ""
    (tmp_path / "opt" / "custom-data-api").write_text(" \thttp://10.0.0.5:8000// \r\nhttp://second\n")
    assert setup('custom_owner').stdout == "http://10.0.0.5:8000"


def test_set_engine_args_for_a_custom_server(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    out = setup(TYPED + 'load_saved_config; set_engine_args typed; '
                'printf "%s\\n" "${ENGINE_ARGS[@]}" "$ENGINE_DATA_DIR"').stdout
    assert out.splitlines() == ["--api-url", "http://10.0.0.5:8000", "--portal-url", "http://10.0.0.5:5173",
                                "--channel", "edge", "--start-fresh", f"{tmp_path}/{CUSTOM_DIR}"]


PROD_KEPT = "Its production kiosk data is kept for when you switch back."
CLEARED = (f"The kiosk data kept for {OLD} is cleared, unsent scans included, and this laptop starts as a "
           f"new kiosk on {NEW}.")


@pytest.mark.parametrize("config,owner,to,typed,note", [
    ("prod", None, "typed", NEW, f"This laptop will use a separate kiosk for {NEW}. {PROD_KEPT}"),
    ("prod", OLD, "typed", NEW, f"This laptop will use a separate kiosk for {NEW}. {PROD_KEPT} {CLEARED}"),
    ("old", OLD, "typed", NEW, CLEARED),
    ("old", OLD, "typed", OLD + "/", ""),
    ("old", OLD, "prod", "", f"This laptop will use a separate production kiosk. Its kiosk data for {OLD} is kept "
                             "for when you switch back."),
    ("old", OLD, "custom", "", ""),                                # keep current settings: nothing moves or clears
    ("prod", None, "typed", "https://api.serversherpa.com", ""),
    ("hand", OLD, "typed", NEW, ""),
    ("none", OLD, "typed", NEW, CLEARED),                         # after an uninstall: no move, but a clear
    ("none", None, "typed", NEW, ""),
])
def test_server_set_note_for_custom_servers(setup, tmp_path, config, owner, to, typed, note):
    if config == "prod":
        write_config(tmp_path, *PROD, "stable")
    elif config == "old":
        write_config(tmp_path, OLD, "http://10.0.0.5:5173", "stable", f"{tmp_path}/{CUSTOM_DIR}")
    elif config == "hand":
        write_config(tmp_path, *PROD, "stable", "/srv/kiosk")
    if owner:
        custom_folder(tmp_path, owner)
    r = setup(f'load_saved_config; TYPED_API="$U"; server_set_note "$(current_env)" {to}', env={"U": typed})
    assert r.stdout == note


def parse_body(*argv):
    """parse_args with ARGV, each passed through the environment: (body, env)."""
    return ('set -- ' + ' '.join(f'"$A{i}"' for i in range(len(argv))) + '; parse_args "$@"',
            {f"A{i}": a for i, a in enumerate(argv)})


@pytest.mark.parametrize("argv,want", [
    (["--env", "custom", "--api-url", "http://10.0.0.5:8000/", "--channel", "edge"], "typed|http://10.0.0.5:8000||edge"),
    (["--env=custom", "--api-url=http://10.0.0.5:8000", "--portal-url=http://10.0.0.5:5173/", "--channel=beta"],
     "typed|http://10.0.0.5:8000|http://10.0.0.5:5173|beta"),
    (["--api-url", "http://10.0.0.5:8000", "--portal-url", "http://10.0.0.5:5173"],
     "typed|http://10.0.0.5:8000|http://10.0.0.5:5173|"),
    (["--api-url", "http://10.0.0.5:8000", "--env", "custom"], "typed|http://10.0.0.5:8000||"),
    (["--env", "custom"], "custom|||"),
    (["--api-url", " http://10.0.0.5:8000/ ", "--portal-url= http://10.0.0.5:5173/ "],
     "typed|http://10.0.0.5:8000|http://10.0.0.5:5173|"),
])
def test_parse_args_custom_server_flags(setup, argv, want):
    body, env = parse_body(*argv)
    r = setup(body + '; echo "$OPT_ENV|$OPT_API_URL|$OPT_PORTAL_URL|$OPT_CHANNEL"', env=env)
    assert r.stdout == want + "\n"


@pytest.mark.parametrize("argv,err", [
    (["--env", "prod", "--api-url", "http://x"], "--api-url, --portal-url and --channel go with --env custom."),
    (["--portal-url", "http://x"], "--portal-url and --channel need --api-url."),
    (["--channel", "beta"], "--portal-url and --channel need --api-url."),
    (["--api-url", "10.0.0.5"], f"--api-url: {MUST_START}"),
    (["--api-url", "http://x", "--portal-url", "http://a b"], f"--portal-url: {NO_SPECIALS}"),
    (["--api-url", "http://x", "--channel", "nightly"], "Unknown channel 'nightly' (use stable, beta or edge)."),
    (["--api-url"], "--api-url needs a value."),
    (["--api-url", "http://x", "--portal-url"], "--portal-url needs a value."),
    (["--api-url", "http://x", "--channel"], "--channel needs a value."),
    (["--api-url="], "--api-url needs a value."), (["--api-url", "  "], "--api-url needs a value."),
    (["--api-url", "http://x", "--portal-url="], "--portal-url needs a value."),
    (["--api-url", "http://x", "--portal-url", ""], "--portal-url needs a value."),
    (["--api-url", "http://x", "--channel="], "--channel needs a value."),
])
def test_parse_args_custom_server_errors(setup, argv, err):
    body, env = parse_body(*argv)
    r = setup(body, env=env, check=False)
    assert r.returncode == 2 and r.stderr == err + "\n"


YES_PICK = ('KIOSK_SETUP_YES=1; load_saved_config; CURRENT_ENV=$(current_env); pick_env; echo "rc=$?"; '
            'echo "CHOSEN_ENV=$CHOSEN_ENV TYPED_API=$TYPED_API TYPED_PORTAL=$TYPED_PORTAL TYPED_CHANNEL=$TYPED_CHANNEL"')


def test_yes_mode_custom_server(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    r = setup(f'OPT_ENV=typed; OPT_API_URL={OLD}; OPT_PORTAL_URL=http://10.0.0.5:5173; ' + YES_PICK)
    assert r.stdout.splitlines() == [
        f"This laptop will use a separate kiosk for {OLD}. {PROD_KEPT}", "rc=0",
        f"CHOSEN_ENV=typed TYPED_API={OLD} TYPED_PORTAL=http://10.0.0.5:5173 TYPED_CHANNEL=stable"]
    r = setup('OPT_ENV=typed; OPT_API_URL=https://api.lab.example.com; OPT_CHANNEL=edge; ' + YES_PICK)
    assert r.stdout.splitlines()[-1] == ("CHOSEN_ENV=typed TYPED_API=https://api.lab.example.com "
                                         "TYPED_PORTAL=https://portal.lab.example.com TYPED_CHANNEL=edge")
    write_config(tmp_path, *PROD, "beta")
    r = setup('OPT_ENV=typed; OPT_API_URL=https://api.lab.example.com; ' + YES_PICK)
    assert r.stdout.splitlines()[-1].endswith(" TYPED_CHANNEL=beta")
    r = setup(f'OPT_ENV=typed; OPT_API_URL={OLD}; ' + YES_PICK)
    assert "rc=1" in r.stdout and "CHOSEN_ENV= " in r.stdout
    assert r.stderr == f"Can't work out the portal address from {OLD}; pass --portal-url.\n"


def test_yes_mode_installs_a_custom_server(setup, tmp_path):
    r = setup(FLOW + f'main --env custom --api-url {OLD}/ --portal-url http://10.0.0.5:5173 --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    download = next(l for l in (tmp_path / "engine.log").read_text().splitlines() if l.startswith("download|"))
    assert f"--api-url {OLD} --portal-url http://10.0.0.5:5173 --channel stable" in download
    assert download.split("|")[2] == f"{tmp_path}/{CUSTOM_DIR}"


# ── Custom server boxes in the picker ─────────────────────────────────

OLD_PORTAL = "http://10.0.0.5:5173"
LAB = "https://api.lab.example.com"
LAB_PORTAL = "https://portal.lab.example.com"
API_TEXT = "Type the API address of the server, like http://10.10.48.20:8000. Leave it empty to go back."
PORTAL_TEXT = "Type the portal address of the server (where its web app opens). Leave it empty to go back."
VERSION_ITEMS = ["stable", "Stable  released versions", "beta", "Beta  release candidates",
                 "edge", "Edge  every build of main", "back", "Go back to the environment list"]
PLAIN = {"KIOSK_SETUP_PLAIN": "1"}
CUSTOM_ITEM = "Custom server  Type a server address (a LAN or test server)"
ASK = ('ui_init; load_saved_config; CURRENT_ENV=$(current_env); ask_typed; echo "rc=$?"; '
       'echo "TYPED_API=$TYPED_API TYPED_PORTAL=$TYPED_PORTAL TYPED_CHANNEL=$TYPED_CHANNEL"')
PICK = ('ui_init; load_saved_config; CURRENT_ENV=$(current_env); pick_env; '
        'echo "rc=$? chosen=$CHOSEN_ENV TYPED_CHANNEL=$TYPED_CHANNEL TYPED_API=$TYPED_API"')


def calls_of(tmp_path, kind):
    """The whiptail calls with KIND (--inputbox, --menu, ...), each as its argument list."""
    return [c.splitlines() for c in wt_calls(tmp_path) if kind in c.splitlines()]


def arg_after(call, flag):
    return call[call.index(flag) + 1]


def test_ui_input_whiptail(setup, tmp_path):
    r = setup('ui_init; ui_input T "Say" pre; echo " rc=$?"', answers=["0 typed"])
    assert r.stdout == "typed rc=0\n"
    call = wt_calls(tmp_path)[0].splitlines()
    assert arg_after(call, "--inputbox") == "Say Leave it empty to go back." and arg_after(call, "--title") == "T"
    assert "--backtitle" in call and call[-1] == "pre"
    for answers in ([], ["1"]):   # Esc, Cancel
        assert setup('ui_init; ui_input T Say pre; echo " rc=$?"', answers=answers).stdout == " rc=1\n"


def test_ui_input_plain(setup, tmp_path):
    plain = {"KIOSK_SETUP_PLAIN": "1"}
    r = setup('ui_init; ui_input T Say pre; echo; ui_input T Say pre; echo', env=plain, tty="\nhello\n")
    assert r.stdout.splitlines() == ["pre", "hello"]
    out = (tmp_path / "tty.out").read_text()
    assert "== T ==\n\nSay\nPress Enter to keep: pre, or type back to go back.\n> " in out
    assert "Leave it empty" not in out
    (tmp_path / "tty.out").unlink()
    assert setup('ui_init; ui_input T Say ""; echo " rc=$?"', env=plain, tty="x\n").stdout == "x rc=0\n"
    out = (tmp_path / "tty.out").read_text()
    assert "Say\nLeave it empty to go back.\n> " in out and "Press Enter to keep" not in out
    assert setup('ui_init; ui_input T Say pre; echo " rc=$?"', env=plain, tty="").stdout == " rc=1\n"
    for back in ("back", " Back ", "BACK"):
        assert setup('ui_init; ui_input T Say pre; echo " rc=$?"', env=plain, tty=back + "\n").stdout == " rc=1\n"


def test_ask_typed_takes_three_answers(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    r = setup(ASK, answers=[f"0 {OLD}/", f"0 {OLD_PORTAL}", "0 beta"])
    assert r.stdout.splitlines() == ["rc=0", f"TYPED_API={OLD} TYPED_PORTAL={OLD_PORTAL} TYPED_CHANNEL=beta"]
    api, portal, version = (c.splitlines() for c in wt_calls(tmp_path))
    assert arg_after(api, "--inputbox") == API_TEXT and api[-1] == ""
    assert arg_after(portal, "--inputbox") == PORTAL_TEXT and portal[-1] == ""   # no api. name to change
    assert arg_after(version, "--menu") == "Choose the app version for this laptop."
    assert arg_after(version, "--default-item") == "stable" and version[-len(VERSION_ITEMS):] == VERSION_ITEMS
    for call in (api, portal, version):
        assert arg_after(call, "--title") == "Custom server"


def test_ask_typed_derives_the_portal_box(setup, tmp_path):
    setup(ASK, answers=[f"0 {LAB}"])   # then Esc in the portal box
    assert calls_of(tmp_path, "--inputbox")[1][-1] == LAB_PORTAL


def test_ask_typed_bad_address_says_why_and_asks_again(setup, tmp_path):
    r = setup(ASK, answers=["0 10.0.0.5", "0", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable"])
    calls = [c.splitlines() for c in wt_calls(tmp_path)]
    assert arg_after(calls[1], "--msgbox") == MUST_START and arg_after(calls[1], "--title") == "Custom server"
    assert arg_after(calls[2], "--inputbox") == API_TEXT and calls[2][-1] == "10.0.0.5"
    assert r.stdout.splitlines() == ["rc=0", f"TYPED_API={OLD} TYPED_PORTAL={OLD_PORTAL} TYPED_CHANNEL=stable"]


def test_ask_typed_bad_portal_says_why_and_asks_again(setup, tmp_path):
    r = setup(ASK, answers=[f"0 {OLD}", "0 portal.lab ", "0", "0 http://a b", "0", f"0 {OLD_PORTAL}//", "0 edge"])
    calls = [c.splitlines() for c in wt_calls(tmp_path)]
    assert arg_after(calls[2], "--msgbox") == MUST_START
    assert arg_after(calls[3], "--inputbox") == PORTAL_TEXT and calls[3][-1] == "portal.lab"
    assert arg_after(calls[4], "--msgbox") == NO_SPECIALS
    assert calls[5][-1] == "http://a b"
    assert r.stdout.splitlines() == ["rc=0", f"TYPED_API={OLD} TYPED_PORTAL={OLD_PORTAL} TYPED_CHANNEL=edge"]


@pytest.mark.parametrize("answers", [
    ["0 "], ["0    "], ["1"], [],                      # empty, only spaces, Cancel, Esc in the API box
    ["0 http://x", "0 "], ["0 http://x", "1"],          # the portal box
    ["0 http://x", "0 http://y", "1"],                  # Cancel at the version menu
    ["0 http://x", "0 http://y", "0 back"],             # its Go back item
])
def test_ask_typed_goes_back(setup, tmp_path, answers):
    r = setup(ASK, answers=answers)
    # Nothing is kept until all three answers are in.
    assert r.stdout.splitlines() == ["rc=1", "TYPED_API= TYPED_PORTAL= TYPED_CHANNEL="]


@pytest.mark.parametrize("saved_api", [OLD, OLD + "/"])
def test_ask_typed_starts_from_a_custom_laptops_settings(setup, tmp_path, saved_api):
    write_config(tmp_path, saved_api, OLD_PORTAL, "edge", f"{tmp_path}/{CUSTOM_DIR}")
    r = setup('ui_init; load_saved_config; CURRENT_ENV=$(current_env); echo "env=$CURRENT_ENV"; ask_typed',
              answers=[f"0 {OLD}/", f"0 {OLD_PORTAL}", "0 edge"])
    assert r.stdout == "env=custom\n"
    api, portal, version = (c.splitlines() for c in wt_calls(tmp_path))
    assert api[-1] == OLD
    assert portal[-1] == OLD_PORTAL   # the API answer is unchanged (once trimmed)
    assert arg_after(version, "--default-item") == "edge"


def test_ask_typed_starts_from_the_flags(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    setup(f'OPT_API_URL={LAB}; OPT_CHANNEL=edge; ' + ASK, answers=[f"0 {LAB}", f"0 {LAB_PORTAL}", "0 edge"])
    api, portal, version = (c.splitlines() for c in wt_calls(tmp_path))
    assert api[-1] == LAB and portal[-1] == LAB_PORTAL and arg_after(version, "--default-item") == "edge"
    (tmp_path / "wt.log").unlink()
    setup(f'OPT_API_URL={OLD}; OPT_PORTAL_URL={OLD_PORTAL}; ' + ASK, answers=[f"0 {OLD}"])
    api, portal = calls_of(tmp_path, "--inputbox")
    assert api[-1] == OLD and portal[-1] == OLD_PORTAL


def test_picker_offers_custom_server_on_every_laptop(setup, tmp_path):
    r = setup(PICK, answers=["0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable"])
    assert f"rc=0 chosen=typed TYPED_CHANNEL=stable TYPED_API={OLD}" in r.stdout
    menu = wt_calls(tmp_path)[0].splitlines()
    assert arg_after(menu, "typed") == CUSTOM_ITEM
    assert not calls_of(tmp_path, "--yesno")
    for config in ((*PROD, "stable"), (OLD, OLD_PORTAL, "stable")):
        (tmp_path / "wt.log").unlink()
        write_config(tmp_path, *config)
        setup(PICK, answers=["1"])
        menu = wt_calls(tmp_path)[0].splitlines()
        assert arg_after(menu, "typed") == CUSTOM_ITEM
    assert "custom" in menu   # a custom laptop gets both


def test_picker_custom_server_from_prod_shows_the_note(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    r = setup(PICK, answers=["0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable", "0"])
    assert "rc=0 chosen=typed" in r.stdout
    assert f"This laptop will use a separate kiosk for {OLD}. {PROD_KEPT}" in calls_of(tmp_path, "--yesno")[0]


def test_picker_back_from_the_note_keeps_the_custom_server_answers(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    r = setup(PICK, answers=["0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 beta", "1",
                             "0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 beta", "0"])
    assert f"rc=0 chosen=typed TYPED_CHANNEL=beta TYPED_API={OLD}" in r.stdout
    boxes = calls_of(tmp_path, "--inputbox")
    assert [b[-1] for b in boxes] == ["", "", OLD, OLD_PORTAL]
    assert arg_after(calls_of(tmp_path, "--menu")[3], "--default-item") == "beta"


def test_picker_back_from_the_custom_server_boxes(setup, tmp_path):
    r = setup(PICK, answers=["0 typed", "1", "0 prod"])
    assert "rc=0 chosen=prod" in r.stdout
    menus = calls_of(tmp_path, "--menu")
    assert len(menus) == 2 and menus[0] == menus[1]


def test_env_option_with_api_url_highlights_custom_server(setup, tmp_path):
    r = setup(f'OPT_ENV=typed; OPT_API_URL={OLD}; ' + PICK,
              answers=["0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable"])
    assert "rc=0 chosen=typed" in r.stdout
    assert arg_after(calls_of(tmp_path, "--menu")[0], "--default-item") == "typed"
    assert calls_of(tmp_path, "--inputbox")[0][-1] == OLD


def test_plain_custom_server(setup, tmp_path):
    r = setup(PICK, env={"KIOSK_SETUP_PLAIN": "1"}, tty=f"5\n{OLD}\n{OLD_PORTAL}\n\n")
    assert f"rc=0 chosen=typed TYPED_CHANNEL=stable TYPED_API={OLD}" in r.stdout
    out = (tmp_path / "tty.out").read_text()
    assert f"5) {CUSTOM_ITEM}" in out and "Leave it empty to go back." in out
    assert "1) Stable  released versions (press Enter)" in out
    assert not (tmp_path / "wt.log").exists()


# ── Fix round 1 ───────────────────────────────────────────────────────

def test_ask_typed_flags_win_over_a_custom_laptops_portal(setup, tmp_path):
    # --api-url on a custom laptop: the old server's portal is not offered.
    write_config(tmp_path, OLD, OLD_PORTAL, "beta", f"{tmp_path}/{CUSTOM_DIR}")
    r = setup(f'OPT_API_URL={LAB}; ' + ASK, env=PLAIN, tty="\n\n\n")
    assert r.stdout.splitlines() == ["rc=0", f"TYPED_API={LAB} TYPED_PORTAL={LAB_PORTAL} TYPED_CHANNEL=beta"]
    out = (tmp_path / "tty.out").read_text()
    assert f"Press Enter to keep: {LAB_PORTAL}, or type back to go back." in out and OLD_PORTAL not in out


def test_plain_boxes_say_how_to_go_back(setup, tmp_path):
    setup(ASK, env=PLAIN, tty=f"{LAB}\n")
    out = (tmp_path / "tty.out").read_text()
    assert ("Type the API address of the server, like http://10.10.48.20:8000.\n"
            "Leave it empty to go back.\n> ") in out
    assert ("Type the portal address of the server (where its web app opens).\n"
            f"Press Enter to keep: {LAB_PORTAL}, or type back to go back.\n> ") in out


@pytest.mark.parametrize("back", ["back", " Back ", "BACK"])
def test_plain_box_with_a_default_goes_back_to_the_picker(setup, tmp_path, back):
    r = setup(f'OPT_ENV=typed; OPT_API_URL={OLD}; ' + PICK, env=PLAIN, tty=f"\n{back}\n1\n")
    assert "rc=0 chosen=prod TYPED_CHANNEL= TYPED_API=" in r.stdout
    out = (tmp_path / "tty.out").read_text()
    assert f"Press Enter to keep: {OLD}, or type back to go back." in out
    assert out.count("== 2 of 3: Environment ==") == 2


def test_plain_bad_answer_then_enter_goes_back(setup, tmp_path):
    # The bad answer, Enter at its reason, then Enter in the box asked again.
    r = setup(ASK, env=PLAIN, tty="10.0.0.5\n\n\nhttp://never.read\n")
    assert r.stdout.splitlines() == ["rc=1", "TYPED_API= TYPED_PORTAL= TYPED_CHANNEL="]
    out = (tmp_path / "tty.out").read_text()
    assert out.count(MUST_START) == 1
    assert out.count("Leave it empty to go back.") == 2 and "Press Enter to keep" not in out


def test_plain_version_menu_goes_back(setup, tmp_path):
    r = setup(PICK, env=PLAIN, tty=f"5\n{OLD}\n{OLD_PORTAL}\n4\n1\n")
    assert "rc=0 chosen=prod TYPED_CHANNEL= TYPED_API=" in r.stdout
    out = (tmp_path / "tty.out").read_text()
    assert "4) Go back to the environment list" in out
    assert out.count("== 2 of 3: Environment ==") == 2


def test_whiptail_never_prefills_an_answer_starting_with_a_dash(setup, tmp_path):
    r = setup(ASK, answers=["0 -10.0.0.5", "0", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable"])
    calls = [c.splitlines() for c in wt_calls(tmp_path)]
    assert arg_after(calls[1], "--msgbox") == MUST_START
    assert arg_after(calls[2], "--inputbox") == API_TEXT and calls[2][-1] == ""
    assert r.stdout.splitlines()[0] == "rc=0"


def test_an_unknown_saved_channel_starts_custom_server_on_stable(setup, tmp_path):
    write_config(tmp_path, *PROD, "nightly")
    r = setup(f'OPT_ENV=typed; OPT_API_URL={LAB}; ' + YES_PICK)
    assert r.stdout.splitlines()[-1].endswith(" TYPED_CHANNEL=stable")
    setup(ASK, answers=[f"0 {LAB}", f"0 {LAB_PORTAL}"])
    assert arg_after(calls_of(tmp_path, "--menu")[0], "--default-item") == "stable"


# ── Custom server: the clear step, snapshot and restore ───────────────

NEW_PORTAL = "http://10.0.0.9:5173"
AGAIN_NEW_KIOSK = ("The setup put this laptop back on Custom, and its kiosk is running again. Its kiosk data was "
                   f"already cleared, so it starts as a new kiosk on {OLD}.")
CUSTOM_ARGS = f"--api-url {OLD} --portal-url {OLD_PORTAL} --channel stable"
CUSTOM_TAIL = ["move-dev-data", "clear-custom-data", "download", "start", "login-items", "launcher"]

# A wrapper over the fake install.sh: its clear-custom-data step writes the
# --api-url it was given into the owner file, as the real step does, then the
# fake logs it. Two ways it fails, as the real step can: an address named in
# owner.fail fails like a stop that failed (the owner is left as it was); a
# clear-custom-data line in engine.fail fails like a delete that failed (the
# owner was dropped first).
OWNER_ENGINE = r'''#!/usr/bin/env bash
d="$(dirname "$0")"; step=''; api=''; prev=''
for a in "$@"; do
  [ "$prev" != --step ] || step=$a
  [ "$prev" != --api-url ] || api=$a
  prev=$a
done
if [ "$step" = clear-custom-data ]; then
  if grep -qxF -- "$api" "$d/owner.fail" 2>/dev/null; then echo clear-custom-data >> "$d/engine.fail"
  elif grep -qx clear-custom-data "$d/engine.fail" 2>/dev/null; then rm -f "$KIOSK_DIR/custom-data-api"
  else printf '%s\n' "$api" > "$KIOSK_DIR/custom-data-api"
  fi
fi
exec bash "$d/engine.sh" "$@"
'''


def owner_engine(tmp_path):
    w = tmp_path / "owner-engine.sh"; w.write_text(OWNER_ENGINE); w.chmod(0o755)
    return {"KIOSK_SETUP_ENGINE": str(w)}


def engine_lines(tmp_path, step):
    return [l for l in (tmp_path / "engine.log").read_text().splitlines() if l.startswith(step + "|")]


def test_new_laptop_custom_server_runs_the_clear_step(setup, tmp_path):
    r = setup(FLOW + 'main', answers=["0", "0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable", "1"], check=False)
    assert r.returncode == 0, r.stderr
    assert engine_steps(tmp_path)[-len(CUSTOM_TAIL):] == CUSTOM_TAIL
    for step in ("clear-custom-data", "download"):
        line, = engine_lines(tmp_path, step)
        assert CUSTOM_ARGS in line and line.split("|")[2] == f"{tmp_path}/{CUSTOM_DIR}"


def test_yes_mode_custom_server_run(setup, tmp_path):
    r = setup(FLOW + f'main --env custom --api-url {OLD} --portal-url {OLD_PORTAL} --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert not (tmp_path / "wt.log").exists()
    assert "Done." in r.stdout
    assert engine_steps(tmp_path)[-len(CUSTOM_TAIL):] == CUSTOM_TAIL
    for step in ("clear-custom-data", "download"):
        line, = engine_lines(tmp_path, step)
        assert CUSTOM_ARGS in line and line.split("|")[2] == f"{tmp_path}/{CUSTOM_DIR}"


def test_custom_server_with_prods_address_uses_the_prod_folder(setup, tmp_path):
    r = setup(FLOW + 'main --env custom --api-url https://api.serversherpa.com/ '
                     '--portal-url https://portal.serversherpa.com --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "clear-custom-data" not in engine_steps(tmp_path)
    download, = engine_lines(tmp_path, "download")
    assert download.split("|")[2] == f"{tmp_path}/varlib/serversherpa-kiosk"


def test_keep_current_settings_never_clears(setup, tmp_path):
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    r = setup(FLOW + 'main --env custom --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    steps = engine_steps(tmp_path)
    assert "download" in steps and "clear-custom-data" not in steps


def test_quit_after_a_failed_custom_switch_restores_the_owner(setup, tmp_path):
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    before = (tmp_path / "opt" / "config.env").read_text()
    custom_folder(tmp_path)
    owner = tmp_path / "opt" / "custom-data-api"; owner.write_text(OLD + "\n")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main', env=owner_engine(tmp_path), check=False,
              answers=["0", "0 typed", f"0 {NEW}", f"0 {NEW_PORTAL}", "0 stable", "0", "0 quit", "0"])
    assert r.returncode == 1
    assert owner.read_text() == OLD + "\n"
    assert (tmp_path / "opt" / "config.env").read_text() == before
    assert engine_steps(tmp_path)[-4:] == ["download", "start", "clear-custom-data", "restart"]
    switch, back = engine_lines(tmp_path, "clear-custom-data")
    assert f"--api-url {NEW} --portal-url {NEW_PORTAL} --channel stable" in switch
    assert back.split("|")[1:3] == [f"--step clear-custom-data --yes --api-url {OLD}", f"{tmp_path}/{CUSTOM_DIR}"]
    restart, = engine_lines(tmp_path, "restart")
    assert "--api-url" not in restart and restart.split("|")[2] == ""
    assert AGAIN_NEW_KIOSK in wt_calls(tmp_path)[-1]
    assert any(CLEARED in c and "--yesno" in c for c in wt_calls(tmp_path))   # the note was shown and answered


def test_restore_removes_an_owner_the_snapshot_did_not_have(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main', env=owner_engine(tmp_path), check=False,
              answers=["0", "0 typed", f"0 {NEW}", f"0 {NEW_PORTAL}", "0 stable", "0", "0 quit", "0"])
    assert r.returncode == 1
    steps = engine_steps(tmp_path)
    assert steps.count("clear-custom-data") == 1 and steps[-1] == "restart"
    assert not (tmp_path / "opt" / "custom-data-api").exists()
    assert "The setup put this laptop back on Prod" in wt_calls(tmp_path)[-1]


def test_restore_leaves_an_unchanged_owner_alone(setup, tmp_path):
    # The owner is compared as install.sh reads it: no CR or trailing slash.
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    owner = tmp_path / "opt" / "custom-data-api"; owner.write_text(OLD + "/\r\n")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + 'main', env=owner_engine(tmp_path), check=False,
              answers=["0", "0 typed", f"0 {OLD}", f"0 {OLD_PORTAL}", "0 stable", "0 quit", "0"])
    assert r.returncode == 1
    steps = engine_steps(tmp_path)
    assert steps.count("clear-custom-data") == 1 and steps[-2:] == ["start", "restart"]
    assert owner.exists()


def test_restore_says_so_when_the_old_owner_is_not_put_back(setup, tmp_path):
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    (tmp_path / "opt" / "custom-data-api").write_text(OLD + "\n")
    (tmp_path / "engine.fail").write_text("start\n")
    (tmp_path / "owner.fail").write_text(OLD)
    r = setup(FLOW + f'main --env custom --api-url {NEW} --portal-url {NEW_PORTAL} --yes',
              env=owner_engine(tmp_path), check=False)
    assert r.returncode == 1
    steps = engine_steps(tmp_path)
    assert steps.count("clear-custom-data") == 2 and "restart" not in steps
    assert "The setup couldn't restart the Custom kiosk. Run the setup again, or see the log." in r.stdout
    assert not (tmp_path / "opt" / "custom-data-api").exists()   # dropped before the clear that failed


def test_snapshot_keeps_the_owner_file(setup, tmp_path):
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    snap = tmp_path / "opt" / "setup-snapshot"
    setup('STEP_LOG_DIR=$(mktemp -d); snapshot_config')
    assert sorted(p.name for p in snap.iterdir()) == ["config.env"]
    (tmp_path / "opt" / "custom-data-api").write_text(OLD + "\n")
    setup('STEP_LOG_DIR=$(mktemp -d); snapshot_config')
    assert sorted(p.name for p in snap.iterdir()) == ["config.env", "custom-data-api"]
    assert (snap / "custom-data-api").read_text() == OLD + "\n"


def test_restore_leaves_the_owner_when_the_snapshot_copy_names_no_address(setup, tmp_path):
    # A blank copy has no address to clear for, and never deletes the owner file.
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    owner = tmp_path / "opt" / "custom-data-api"; owner.write_text("\n")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + f'main --env custom --api-url {NEW} --portal-url {NEW_PORTAL} --yes',
              env=owner_engine(tmp_path), check=False)
    assert r.returncode == 1
    steps = engine_steps(tmp_path)
    assert steps.count("clear-custom-data") == 1 and steps[-1] == "restart"
    assert owner.read_text() == NEW + "\n"


# ── Final review fixes ────────────────────────────────────────────────

LAN = "http://10.10.48.20:8000"
LAN_PORTAL = "http://10.10.48.20:5173"


@pytest.mark.parametrize("saved_dir,want", [
    ("", "varlib/serversherpa-kiosk"), ("varlib/serversherpa-kiosk", "varlib/serversherpa-kiosk"),
    ("varlib/serversherpa-kiosk-dev/", "varlib/serversherpa-kiosk-dev"), (CUSTOM_DIR, CUSTOM_DIR),
])
def test_custom_server_on_the_laptops_own_address_keeps_its_folder(setup, tmp_path, saved_dir, want):
    # A LAN laptop set up by hand, pressing through Custom server with its own address.
    write_config(tmp_path, LAN, LAN_PORTAL, "stable", f"{tmp_path}/{saved_dir}" if saved_dir else "")
    r = setup('load_saved_config; TYPED_API="$U"; data_dir_for typed; echo "|$(server_set_note custom typed)|"',
              env={"U": LAN + "/"})
    assert r.stdout == f"{tmp_path}/{want}||\n"   # no move, no note


def test_custom_server_run_on_the_laptops_own_address_keeps_its_folder(setup, tmp_path):
    write_config(tmp_path, LAN, LAN_PORTAL, "stable")
    r = setup(FLOW + f'main --env custom --api-url {LAN}/ --portal-url {LAN_PORTAL} --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    assert "clear-custom-data" not in engine_steps(tmp_path)
    download, = engine_lines(tmp_path, "download")
    assert download.split("|")[2] == f"{tmp_path}/varlib/serversherpa-kiosk"
    assert "separate kiosk" not in r.stdout and "is kept" not in r.stdout


@pytest.mark.parametrize("config,argv,fresh", [
    (None, f"--env custom --api-url {OLD} --portal-url {OLD_PORTAL}", True),
    ("lan", f"--env custom --api-url {NEW} --portal-url {NEW_PORTAL}", True),
    (None, "--env prod", False), (None, "--env dev", False),
    (None, "--env custom --api-url https://api.serversherpa.com --portal-url https://portal.serversherpa.com", False),
    ("lan", f"--env custom --api-url {LAN} --portal-url {LAN_PORTAL}", False),   # its own address, its own folder
])
def test_only_the_custom_folder_starts_fresh(setup, tmp_path, config, argv, fresh):
    # A phase-1 kiosk's data is never copied into the custom folder.
    if config == "lan":
        write_config(tmp_path, LAN, LAN_PORTAL, "stable")
    elif config == "old":
        write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    r = setup(FLOW + f'main {argv} --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    download, = engine_lines(tmp_path, "download")
    assert ("--start-fresh" in download.split("|")[1]) == fresh
    assert (download.split("|")[2] == f"{tmp_path}/{CUSTOM_DIR}") == fresh


LAN2 = "http://10.10.48.30:8000"
LEFT = f"The kiosk data for {LAN} is left behind"


def custom_folder(tmp_path, owner=None):
    """The custom data folder, and its owner file when OWNER is given."""
    (tmp_path / CUSTOM_DIR).mkdir(parents=True, exist_ok=True)
    if owner:
        (tmp_path / "opt" / "custom-data-api").write_text(owner + "\n")


@pytest.mark.parametrize("saved_dir,to,owner,note", [
    # No picker choice leads back to a LAN server's data in the prod or dev folder.
    ("", "typed", None, f"This laptop will use a separate kiosk for {LAN2}. {LEFT}, unsent scans included, "
                        f"and this laptop starts as a new kiosk on {LAN2}."),
    ("varlib/serversherpa-kiosk-dev", "typed", None,
     f"This laptop will use a separate kiosk for {LAN2}. {LEFT}, unsent scans included, "
     f"and this laptop starts as a new kiosk on {LAN2}."),
    ("", "typed", OLD, f"This laptop will use a separate kiosk for {LAN2}. {LEFT}, the kiosk data kept for {OLD} "
                       f"is cleared (unsent scans included in both), and this laptop starts as a new kiosk on {LAN2}."),
    ("", "typed", LAN2, f"This laptop will use a separate kiosk for {LAN2}. {LEFT}, unsent scans included."),
    ("", "dev", None, f"This laptop will use a separate dev kiosk. {LEFT}, unsent scans included."),
    ("varlib/serversherpa-kiosk-dev", "prod", None,
     f"This laptop will use a separate production kiosk. {LEFT}, unsent scans included."),
])
def test_switch_note_says_a_lan_servers_data_is_left_behind(setup, tmp_path, saved_dir, to, owner, note):
    write_config(tmp_path, LAN, LAN_PORTAL, "stable", f"{tmp_path}/{saved_dir}" if saved_dir else "")
    if owner:
        custom_folder(tmp_path, owner)
    r = setup(f'load_saved_config; TYPED_API="$U"; server_set_note "$(current_env)" {to}', env={"U": LAN2})
    assert r.stdout == note


@pytest.mark.parametrize("saved_dir,to,note", [
    (CUSTOM_DIR, "prod", "This laptop will use a separate production kiosk. "
                         "Its current kiosk data is kept for when you switch back."),
    ("", "typed", f"This laptop will use a separate kiosk for {NEW}. This laptop's current kiosk data is left "
                  f"behind, unsent scans included, and this laptop starts as a new kiosk on {NEW}."),
])
def test_switch_note_without_an_address_to_name(setup, tmp_path, saved_dir, to, note):
    # A damaged config.env with no API address, and no owner file.
    write_config(tmp_path, "", "", "stable", f"{tmp_path}/{saved_dir}" if saved_dir else "")
    r = setup(f'load_saved_config; TYPED_API="$U"; server_set_note "$(current_env)" {to}', env={"U": NEW})
    assert r.stdout == note


def test_yes_mode_after_an_uninstall_says_the_kept_data_is_cleared(setup, tmp_path):
    custom_folder(tmp_path, OLD)
    r = setup(f'OPT_ENV=typed; OPT_API_URL={NEW}; OPT_PORTAL_URL={NEW_PORTAL}; ' + YES_PICK)
    assert r.stdout.splitlines()[:2] == [CLEARED, "rc=0"]


def test_keep_current_settings_on_a_laptop_without_them_points_to_api_url(setup, tmp_path):
    write_config(tmp_path, *PROD, "stable")
    r = setup('OPT_ENV=custom; ' + YES_PICK)
    assert "rc=1" in r.stdout
    assert r.stderr == ("This laptop has no custom settings to keep; pass --api-url for a Custom server, "
                        "or choose prod, rc, dev or edge.\n")


def test_restore_message_after_a_reclear_on_another_folder_is_the_usual_one(setup, tmp_path):
    # Prod laptop whose custom folder belonged to OLD: the re-clear touches no data of the Prod kiosk.
    write_config(tmp_path, *PROD, "stable")
    owner = tmp_path / "opt" / "custom-data-api"; owner.write_text(OLD + "\n")
    (tmp_path / "engine.fail").write_text("start\n")
    r = setup(FLOW + f'main --env custom --api-url {NEW} --portal-url {NEW_PORTAL} --yes',
              env=owner_engine(tmp_path), check=False)
    assert r.returncode == 1
    assert engine_steps(tmp_path)[-2:] == ["clear-custom-data", "restart"] and owner.read_text() == OLD + "\n"
    assert "The setup put this laptop back on Prod, and its kiosk is running again." in r.stdout
    assert "already cleared" not in r.stdout


def test_a_failed_forward_clear_is_redone_for_the_old_address(setup, tmp_path):
    # The delete failed after the owner was dropped: the restore sees no owner and clears for OLD.
    write_config(tmp_path, OLD, OLD_PORTAL, "stable", f"{tmp_path}/{CUSTOM_DIR}")
    owner = tmp_path / "opt" / "custom-data-api"; owner.write_text(OLD + "\n")
    (tmp_path / "engine.fail").write_text("clear-custom-data\n")
    r = setup(FLOW + f'main --env custom --api-url {NEW} --portal-url {NEW_PORTAL} --yes',
              env=owner_engine(tmp_path), check=False)
    assert r.returncode == 1
    assert engine_steps(tmp_path)[-3:] == ["clear-custom-data", "clear-custom-data", "restart"]
    assert "download" not in engine_steps(tmp_path)
    back = engine_lines(tmp_path, "clear-custom-data")[-1]
    assert back.split("|")[1:3] == [f"--step clear-custom-data --yes --api-url {OLD}", f"{tmp_path}/{CUSTOM_DIR}"]
    assert owner.read_text() == OLD + "\n"
    assert AGAIN_NEW_KIOSK in r.stdout


def test_a_failed_forward_clear_on_a_new_laptop_leaves_no_owner(setup, tmp_path):
    (tmp_path / "opt" / "custom-data-api").write_text(OLD + "\n")
    (tmp_path / "engine.fail").write_text("clear-custom-data\n")
    r = setup(FLOW + f'main --env custom --api-url {NEW} --portal-url {NEW_PORTAL} --yes',
              env=owner_engine(tmp_path), check=False)
    assert r.returncode == 1 and "restart" not in engine_steps(tmp_path)
    assert not (tmp_path / "opt" / "custom-data-api").exists()


def test_going_back_keeps_the_typed_addresses_as_the_next_defaults(setup, tmp_path):
    r = setup(PICK, answers=["0 typed", f"0 {LAB}", "1",                                  # back from the portal box
                             "0 typed", f"0 {LAB}", "0 http://portal.x", "0 back",         # back from the version menu
                             "0 typed", f"0 {LAB}", "0 http://portal.x", "0 edge"])
    assert f"rc=0 chosen=typed TYPED_CHANNEL=edge TYPED_API={LAB}" in r.stdout
    assert [b[-1] for b in calls_of(tmp_path, "--inputbox")] == ["", LAB_PORTAL, LAB, LAB_PORTAL,
                                                                 LAB, "http://portal.x"]


def test_plain_going_back_from_an_empty_portal_box_keeps_the_api_address(setup, tmp_path):
    # A bare IP has no portal to suggest: Enter there goes back, and the API address is kept.
    r = setup(PICK, env=PLAIN, tty=f"5\n{OLD}\n\n5\n\n{OLD_PORTAL}\n\n")
    assert f"rc=0 chosen=typed TYPED_CHANNEL=stable TYPED_API={OLD}" in r.stdout
    assert f"Press Enter to keep: {OLD}, or type back to go back." in (tmp_path / "tty.out").read_text()


# ── Residual round ────────────────────────────────────────────────────

def test_a_failed_restore_clear_still_restarts_a_kiosk_on_another_folder(setup, tmp_path):
    # Prod's own kiosk is not on the custom folder; with no owner, that folder is safe as it is.
    write_config(tmp_path, *PROD, "stable")
    custom_folder(tmp_path, OLD)
    (tmp_path / "engine.fail").write_text("start\n")
    (tmp_path / "owner.fail").write_text(OLD)
    r = setup(FLOW + f'main --env custom --api-url {NEW} --portal-url {NEW_PORTAL} --yes',
              env=owner_engine(tmp_path), check=False)
    assert r.returncode == 1
    assert engine_steps(tmp_path)[-2:] == ["clear-custom-data", "restart"]
    assert "The setup put this laptop back on Prod, and its kiosk is running again." in r.stdout
    assert not (tmp_path / "opt" / "custom-data-api").exists()
    log = (tmp_path / "setup.log").read_text()
    assert (f"Couldn't clear the Custom server folder for {OLD}. It has no owner now, so the next Custom "
            "server run clears it.") in log


@pytest.mark.parametrize("saved_dir,fresh", [
    (CUSTOM_DIR + "/", True), ("/srv/kiosk", False), ("", False), ("varlib/serversherpa-kiosk-dev", False),
])
def test_keep_current_settings_starts_fresh_only_on_the_custom_folder(setup, tmp_path, saved_dir, fresh):
    write_config(tmp_path, OLD, OLD_PORTAL, "stable",
                 f"{tmp_path}/{saved_dir}" if saved_dir.startswith("varlib") else saved_dir)
    r = setup(FLOW + 'main --env custom --yes', check=False)
    assert r.returncode == 0, r.stdout + r.stderr
    download, = engine_lines(tmp_path, "download")
    assert ("--start-fresh" in download.split("|")[1]) == fresh
    assert "--api-url" not in download and "clear-custom-data" not in engine_steps(tmp_path)


def test_no_clear_sentence_when_the_custom_folder_is_gone(setup, tmp_path):
    # After --uninstall --purge-data an old installer could leave the owner file behind.
    (tmp_path / "opt" / "custom-data-api").write_text(OLD + "\n")
    note = f'TYPED_API="$U"; server_set_note none typed'
    assert setup(note, env={"U": NEW}).stdout == ""
    custom_folder(tmp_path)
    assert setup(note, env={"U": NEW}).stdout == CLEARED
    write_config(tmp_path, *PROD, "stable")
    (tmp_path / CUSTOM_DIR).rmdir()
    r = setup(f'load_saved_config; TYPED_API="$U"; server_set_note "$(current_env)" typed', env={"U": NEW})
    assert r.stdout == f"This laptop will use a separate kiosk for {NEW}. {PROD_KEPT}"


def test_a_custom_laptops_portal_comes_back_with_its_own_address(setup, tmp_path):
    write_config(tmp_path, OLD, "http://10.0.0.5:3000", "stable", f"{tmp_path}/{CUSTOM_DIR}")
    r = setup(PICK, answers=["0 typed", f"0 {NEW}", "1",                  # back out of the portal box
                             "0 typed", f"0 {OLD}", "0 http://10.0.0.5:3000", "0 stable"])
    assert f"rc=0 chosen=typed TYPED_CHANNEL=stable TYPED_API={OLD}" in r.stdout
    assert [b[-1] for b in calls_of(tmp_path, "--inputbox")] == [OLD, "", NEW, "http://10.0.0.5:3000"]
