import os

import pytest

from conftest import store_docker

STABLE = "ghcr.io/encondata/serversherpa-kiosk-laptop:stable"
PREV_TAG = "serversherpa-kiosk-laptop:previous"

STEP_FUNCS = ("ensure_root check_minimums start_log setup_docker_cli ensure_download_tools ensure_docker "
              "enable_docker_autostart wait_for_engine check_compose ensure_chrome ensure_python3 have_python3 "
              "setup_label_printers merge_config find_browser create_data_dir write_config render_compose "
              "migrate_legacy_data prepare_kiosk_image start_kiosk install_login_items install_setup_launcher "
              "move_dev_data clear_custom_data restart_kiosk check_rows")
STUBS = f'for f in {STEP_FUNCS}; do eval "$f() {{ echo $f; }}"; done; OS=Linux; KIOSK_DIR="$PWD/k"; '


@pytest.mark.parametrize("step,calls", [
    ("tools", ["ensure_download_tools"]),
    ("docker", ["setup_docker_cli", "ensure_docker"]),
    ("docker-start", ["setup_docker_cli", "enable_docker_autostart", "wait_for_engine", "check_compose"]),
    ("chrome", ["ensure_chrome"]),
    ("python3", ["ensure_python3", "have_python3"]),
    ("printers", ["setup_label_printers"]),
    ("move-dev-data", ["setup_docker_cli", "move_dev_data"]),
    ("clear-custom-data", ["setup_docker_cli", "clear_custom_data"]),
    ("download", ["merge_config", "setup_docker_cli", "find_browser", "create_data_dir", "write_config",
                  "migrate_legacy_data", "prepare_kiosk_image", "render_compose"]),
    ("start", ["merge_config", "setup_docker_cli", "start_kiosk"]),
    ("login-items", ["install_login_items"]),
    ("launcher", ["install_setup_launcher"]),
    ("restart", ["setup_docker_cli", "restart_kiosk"]),
])
def test_run_step_runs_its_functions_in_order(sh, step, calls):
    out = sh(STUBS + f'run_step {step} --step {step} --yes').stdout.split()
    assert out[:3] == ["ensure_root", "check_minimums", "start_log"]
    assert out[3:] == calls


def test_check_step_needs_no_root_and_writes_no_log(sh):
    assert sh(STUBS + 'run_step check').stdout.split() == ["setup_docker_cli", "check_rows"]


def test_unknown_step_is_refused_before_sudo(sh):
    r = sh(STUBS + 'run_step bogus', check=False)
    assert r.returncode != 0 and "Unknown step 'bogus'" in r.stderr and "ensure_root" not in r.stdout


def test_step_mode_is_linux_only(sh):
    r = sh(STUBS + 'OS=Darwin; run_step tools', check=False)
    assert r.returncode != 0 and "--step is for the Ubuntu setup (setup.sh)." in r.stderr


def test_python3_step_fails_when_python3_is_still_missing(sh):
    r = sh(STUBS + 'have_python3() { return 1; }; run_step python3', check=False)
    assert r.returncode != 0 and "python3 didn't install" in r.stderr


def test_parse_args_takes_step_and_main_dispatches(sh):
    assert sh('parse_args --step start --channel edge; echo "$STEP $OPT_CHANNEL"').stdout.strip() == "start edge"
    r = sh('parse_args --step', check=False)
    assert r.returncode != 0 and "--step needs a value." in r.stderr
    out = sh('run_step() { echo "run_step $*"; }; main --step tools --yes').stdout
    assert "run_step tools --step tools --yes" in out
    r = sh('main --step tools --uninstall', check=False)
    assert r.returncode != 0 and "--step and --uninstall can't be used together." in r.stderr
    assert "--step NAME" in sh('usage').stdout


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_prepare_then_start_keeps_previous_and_runs_the_new_image(sh, tmp_path, mode):
    fake, store = store_docker(tmp_path, mode, STABLE, {STABLE: "sha256:old"}, running="sha256:old",
                               pulled="sha256:new")
    base = (f'DOCKER=("{fake}"); KIOSK_DIR="{tmp_path}"; CFG_CHANNEL=stable; HEALTH_POLL_S=0; '
            f'HEALTH_TIMEOUT_S=0; identity_check() {{ echo ok; }}; ')
    sh(base + 'prepare_kiosk_image', env={"KIOSK_IMAGE": ""})
    tags, running = store()
    assert tags[PREV_TAG] == "sha256:old" and tags[STABLE] == "sha256:new" and running == "sha256:old"
    sh(base + 'start_kiosk', env={"KIOSK_IMAGE": ""})
    tags, running = store()
    assert running == "sha256:new" and tags[PREV_TAG] == "sha256:old"


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_start_retry_after_a_rollback_tries_the_new_image_again(sh, tmp_path, mode):
    fake, store = store_docker(tmp_path, mode, STABLE, {STABLE: "sha256:old"}, running="sha256:old",
                               pulled="sha256:new", bad=("sha256:new",))
    base = (f'DOCKER=("{fake}"); KIOSK_DIR="{tmp_path}"; CFG_CHANNEL=stable; HEALTH_POLL_S=0; '
            f'HEALTH_TIMEOUT_S=0; identity_check() {{ echo ok; }}; ')
    sh(base + 'prepare_kiosk_image', env={"KIOSK_IMAGE": ""})
    assert sh(base + 'start_kiosk', env={"KIOSK_IMAGE": ""}, check=False).returncode != 0
    assert store()[1] == "sha256:old"            # rolled back
    (tmp_path / "store" / "bad").write_text("")  # the image is fine now
    sh(base + 'start_kiosk', env={"KIOSK_IMAGE": ""})
    assert store()[1] == "sha256:new"


def test_restart_kiosk_dies_when_unhealthy(sh, tmp_path):
    fake, _ = store_docker(tmp_path, "classic", STABLE, {STABLE: "sha256:a"}, running="sha256:a",
                           bad=("sha256:a",))
    r = sh(f'DOCKER=("{fake}"); KIOSK_DIR="{tmp_path}"; HEALTH_POLL_S=0; HEALTH_TIMEOUT_S=0; restart_kiosk',
           check=False)
    assert r.returncode != 0 and "didn't become healthy" in r.stderr


def test_ensure_download_tools_installs_only_what_is_missing(sh, tmp_path):
    calls = tmp_path / "calls"
    body = (f'apt-get() {{ echo "apt-get $*" >> "{calls}"; }}; pkg_installed() {{ return 0; }}; '
            'command() { [ "$2" != gpg ] && builtin command "$@"; }; ensure_download_tools')
    sh(body)
    log = calls.read_text()
    assert "update" in log and "install -y gpg" in log and "curl" not in log
    calls.unlink()
    sh(f'apt-get() {{ echo "apt-get $*" >> "{calls}"; }}; pkg_installed() {{ return 0; }}; ensure_download_tools')
    assert not calls.exists()


def test_ensure_download_tools_failure_is_fatal(sh):
    r = sh('apt-get() { return 100; }; pkg_installed() { return 1; }; ensure_download_tools', check=False)
    assert r.returncode != 0 and "Couldn't install" in r.stderr


def test_restart_kiosk_shows_compose_errors(sh, tmp_path):
    fake = tmp_path / "docker"
    fake.write_text('#!/bin/sh\ncase "$1" in compose) echo "compose: port 8090 is taken" >&2;; '
                    'inspect) echo healthy;; esac\nexit 0\n')
    fake.chmod(0o755)
    r = sh(f'DOCKER=("{fake}"); KIOSK_DIR="{tmp_path}"; HEALTH_POLL_S=0; HEALTH_TIMEOUT_S=0; restart_kiosk')
    assert "compose: port 8090 is taken" in r.stderr


def test_start_and_download_share_the_keep_previous_helper():
    from conftest import INSTALL_SH
    body = INSTALL_SH.read_text()

    def func(name):
        start = body.index(f"\n{name}() {{")
        return body[start:body.index("\n}\n", start)]
    for name in ("start_kiosk", "prepare_kiosk_image"):
        assert "keep_running_image" in func(name) and "keep_previous" not in func(name)


def _apt_env(tmp_path, release_ok=True, ubuntu=True, codename="noble", release_rc=None):
    if release_rc is None:
        release_rc = 0 if release_ok else 22
    rel = tmp_path / "os-release"
    rel.write_text(f'ID={"ubuntu" if ubuntu else "debian"}\nVERSION_ID="24.04"\n'
                   f'VERSION_CODENAME={codename}\nUBUNTU_CODENAME={codename}\n')
    for d in ("keyrings", "sources"):
        (tmp_path / d).mkdir(exist_ok=True)
    calls = tmp_path / "apt.calls"
    stubs = (f'curl() {{ echo "curl $*" >> "{calls}"; case "$*" in *dists/*) return {release_rc};; '
             f'*" -o "*) for a; do l=$a; done; echo KEY > "$l";; *) echo ARMORED;; esac; }}; '
             f'gpg() {{ echo "gpg $*" >> "{calls}"; for a; do l=$a; done; cat > "$l"; }}; '
             f'apt-get() {{ echo "apt-get $*" >> "{calls}"; }}; dpkg() {{ echo amd64; }}; ')
    env = {"KIOSK_OS_RELEASE": str(rel), "KIOSK_APT_KEYRINGS": str(tmp_path / "keyrings"),
           "KIOSK_APT_SOURCES": str(tmp_path / "sources")}
    return stubs, env, calls


def test_docker_from_dockers_apt_repo(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path)
    sh(stubs + 'install_docker_engine', env=env)
    assert (tmp_path / "keyrings" / "docker.asc").read_text() == "KEY\n"
    assert (tmp_path / "sources" / "docker.list").read_text() == (
        f"deb [arch=amd64 signed-by={tmp_path}/keyrings/docker.asc] "
        "https://download.docker.com/linux/ubuntu noble stable\n")
    log = calls.read_text()
    assert "https://download.docker.com/linux/ubuntu/dists/noble/Release" in log
    assert ("install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin"
            in log)
    assert "get.docker.com" not in log


def test_docker_falls_back_to_ubuntus_packages_for_a_new_codename(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path, release_ok=False, codename="zesty")
    r = sh(stubs + 'install_docker_engine', env=env)
    assert "install -y docker.io docker-compose-v2" in calls.read_text()
    assert "Docker's apt repository doesn't serve Ubuntu zesty yet" in r.stdout
    assert not (tmp_path / "sources" / "docker.list").exists()


def test_docker_fallback_removes_a_stale_docker_list(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path, release_ok=False)
    (tmp_path / "sources" / "docker.list").write_text("deb stale\n")
    (tmp_path / "sources" / "docker.sources").write_text("Types: deb\n")
    sh(stubs + 'install_docker_engine', env=env)
    assert not (tmp_path / "sources" / "docker.list").exists()
    assert not (tmp_path / "sources" / "docker.sources").exists()


def test_docker_list_replaces_a_deb822_docker_sources(sh, tmp_path):
    stubs, env, _ = _apt_env(tmp_path)
    (tmp_path / "sources" / "docker.sources").write_text("Types: deb\n")
    sh(stubs + 'install_docker_engine', env=env)
    assert not (tmp_path / "sources" / "docker.sources").exists()
    assert (tmp_path / "sources" / "docker.list").exists()


ENSURE_DOCKER = ('OS=Linux; lp_engine_present() { return 1; }; lp_snap_has() { return 1; }; '
                 'ensure_compose_plugin() { :; }; lp_remove_snap_docker() { :; }; unset SUDO_USER; ensure_docker')


@pytest.mark.parametrize("rc", [6, 28])
def test_docker_network_failure_stops_without_falling_back(sh, tmp_path, rc):
    stubs, env, calls = _apt_env(tmp_path, release_rc=rc)
    (tmp_path / "sources" / "docker.list").write_text("deb kept\n")
    (tmp_path / "sources" / "docker.sources").write_text("Types: deb\n")
    r = sh(stubs + ENSURE_DOCKER, env=env, check=False)
    assert r.returncode != 0
    assert "Couldn't reach Docker's apt repository" in r.stderr and "re-run" in r.stderr
    assert "Docker Engine didn't install" not in r.stderr
    log = calls.read_text()
    assert "docker.io" not in log and "apt-get" not in log
    assert (tmp_path / "sources" / "docker.list").read_text() == "deb kept\n"
    assert (tmp_path / "sources" / "docker.sources").exists()


def test_docker_http_error_still_falls_back(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path, release_rc=22, codename="zesty")
    r = sh(stubs + ENSURE_DOCKER, env=env)
    assert "install -y docker.io docker-compose-v2" in calls.read_text()
    assert "Couldn't reach" not in r.stderr


def test_docker_off_ubuntu_keeps_get_docker_com(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path, ubuntu=False)
    sh(stubs.replace('*) echo ARMORED;;', '*) echo true;;') + 'install_docker_engine', env=env)
    assert "https://get.docker.com" in calls.read_text() and "apt-get" not in calls.read_text()


def test_docker_install_is_idempotent(sh, tmp_path):
    stubs, env, _ = _apt_env(tmp_path)
    sh(stubs + 'install_docker_engine; install_docker_engine', env=env)
    assert (tmp_path / "sources" / "docker.list").read_text().count("deb ") == 1


@pytest.mark.parametrize("have,pkg", [("docker-ce", "docker-compose-plugin"), ("docker.io", "docker-compose-v2")])
def test_missing_compose_is_installed_to_match_the_engine(sh, tmp_path, have, pkg):
    stubs, env, calls = _apt_env(tmp_path)
    sh(stubs + f'DOCKER=(false); lp_engine_present() {{ :; }}; pkg_installed() {{ [ "$1" = {have} ]; }}; '
       'ensure_compose_plugin', env=env)
    log = calls.read_text()
    assert f"install -y {pkg}" in log
    assert "update" in log and log.index("update") < log.index(f"install -y {pkg}")


def test_chrome_from_googles_apt_repo(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path)
    r = sh(stubs + 'ARCH=amd64; OS=Linux; chrome_installed() { return 1; }; ensure_chrome strict', env=env)
    assert r.returncode == 0
    assert (tmp_path / "keyrings" / "google-chrome.gpg").read_text() == "ARMORED\n"
    assert (tmp_path / "sources" / "google-chrome.list").read_text() == (
        f"deb [arch=amd64 signed-by={tmp_path}/keyrings/google-chrome.gpg] "
        "https://dl.google.com/linux/chrome/deb/ stable main\n")
    log = calls.read_text()
    assert "https://dl.google.com/linux/linux_signing_key.pub" in log and "--dearmor" in log
    assert "install -y google-chrome-stable" in log


def test_chrome_already_installed_touches_nothing(sh, tmp_path):
    stubs, env, calls = _apt_env(tmp_path)
    sh(stubs + 'ARCH=amd64; OS=Linux; chrome_installed() { :; }; ensure_chrome strict', env=env)
    assert not calls.exists()


@pytest.mark.parametrize("mode,fails", [("strict", True), ("warn", False)])
def test_chrome_on_arm64(sh, tmp_path, mode, fails):
    stubs, env, _ = _apt_env(tmp_path)
    r = sh(stubs + f'ARCH=arm64; OS=Linux; chrome_installed() {{ return 1; }}; ensure_chrome {mode}',
           env=env, check=False)
    assert (r.returncode != 0) == fails
    assert "Google Chrome isn't available for this processor." in r.stderr


def test_chrome_install_failure_strict_dies_warn_continues(sh, tmp_path):
    stubs, env, _ = _apt_env(tmp_path)
    stubs += 'apt-get() { return 100; }; '
    r = sh(stubs + 'ARCH=amd64; OS=Linux; chrome_installed() { return 1; }; ensure_chrome strict', env=env, check=False)
    assert r.returncode != 0 and "Google Chrome didn't install" in r.stderr
    assert "a re-run will retry" in r.stdout
    assert (tmp_path / "sources" / "google-chrome.list").exists()
    r = sh(stubs + 'ARCH=amd64; OS=Linux; chrome_installed() { return 1; }; ensure_chrome warn', env=env)
    assert "Couldn't install Google Chrome" in r.stderr


def test_main_installs_chrome_before_the_config_is_written():
    from conftest import INSTALL_SH
    body = INSTALL_SH.read_text()
    body = body[body.index("\nmain() {"):]
    assert body.index("setup_label_printers") < body.index("ensure_chrome warn") \
        < body.index("find_browser") < body.index("write_config")


MAIN_FUNCS = ("parse_args detect_os default_dirs load_config ensure_root check_minimums start_log prompt_settings "
              "merge_config check_api_reachable setup_docker_cli ensure_docker enable_docker_autostart "
              "wait_for_engine check_compose setup_label_printers create_data_dir write_config render_compose "
              "migrate_legacy_data prepare_kiosk_image start_kiosk install_login_items summary")


@pytest.mark.parametrize("case,count", [("darwin", 1), ("not-ubuntu", 1), ("installed", 1), ("new", 2)])
def test_main_looks_for_the_browser_again_only_after_installing_chrome(sh, tmp_path, case, count):
    calls = tmp_path / "browser.calls"
    stubs = (f'for f in {MAIN_FUNCS}; do eval "$f() {{ :; }}"; done; KIOSK_DIR="$PWD/k"; ARCH=amd64; '
             f'find_browser() {{ echo find_browser >> "{calls}"; }}; install_chrome_apt() {{ :; }}; ')
    stubs += {"darwin": "OS=Darwin; ",
              "not-ubuntu": "OS=Linux; is_ubuntu() { return 1; }; ",
              "installed": "OS=Linux; is_ubuntu() { :; }; chrome_installed() { :; }; ",
              "new": "OS=Linux; is_ubuntu() { :; }; chrome_installed() { return 1; }; "}[case]
    sh(stubs + 'main')
    assert calls.read_text().count("find_browser") == count


# ── check rows and the Set up kiosk launcher (Task 3) ──────────────────
from conftest import lp_stubs  # noqa: E402

CHECK = ('ARCH=amd64; chrome_installed() { :; }; have_python3() { :; }; printers_ok() { :; }; '
         'lp_engine_present() { :; }; lp_snap_has() { return 1; }; '
         'systemctl() { return 0; }; DOCKER=(true); ')


def _rows(out):
    return {line.split("|")[1]: line.split("|")[2:] for line in out.splitlines() if line.startswith("row|")}


def test_check_rows_all_installed(sh, tmp_path):
    (tmp_path / "docker-compose.yml").write_text("x")
    fake = tmp_path / "d"; fake.write_text('#!/bin/sh\necho healthy\n'); fake.chmod(0o755)
    rows = _rows(sh(CHECK + f'KIOSK_DIR="{tmp_path}"; DOCKER=("{fake}"); check_rows').stdout)
    assert list(rows) == ["docker", "snapdocker", "chrome", "python3", "printers", "kiosk"]
    assert all(state == "ok" for state, _ in rows.values())


def test_check_rows_missing_things_are_add(sh, tmp_path):
    out = sh(CHECK + f'KIOSK_DIR="{tmp_path}"; lp_engine_present() {{ return 1; }}; '
             'lp_snap_has() { [ "$1" = docker ]; }; chrome_installed() { return 1; }; '
             'have_python3() { return 1; }; printers_ok() { return 1; }; check_rows').stdout
    rows = _rows(out)
    assert rows["docker"] == ["add", "will be installed"]
    assert rows["snapdocker"] == ["add", "will be replaced"]
    assert rows["chrome"] == ["add", "will be installed"]
    assert rows["python3"] == ["add", "will be installed"]
    assert rows["printers"] == ["add", "will be set up"]
    assert rows["kiosk"] == ["add", "will be installed"]


def test_check_rows_chrome_on_arm64_is_a_problem(sh, tmp_path):
    rows = _rows(sh(CHECK + f'KIOSK_DIR="{tmp_path}"; ARCH=arm64; chrome_installed() {{ return 1; }}; check_rows').stdout)
    assert rows["chrome"] == ["fix", "Google Chrome isn't available for this processor."]


def test_printers_ok_follows_the_printer_block(sh, tmp_path):
    stubs = lp_stubs(tmp_path, usblp=False, lpstat="")
    assert sh(stubs + 'printers_ok && echo yes || echo no').stdout.strip() == "no"
    sh(stubs + 'lp_ensure_udev_rule; lp_ensure_no_usblp')
    assert sh(stubs + 'printers_ok && echo yes || echo no').stdout.strip() == "yes"
    from conftest import LPSTAT_V
    stubs = lp_stubs(tmp_path, usblp=False, lpstat=LPSTAT_V)
    assert sh(stubs + 'printers_ok && echo yes || echo no').stdout.strip() == "no"


def _launcher_env(tmp_path):
    inst = tmp_path / "inst"; inst.mkdir()
    home = tmp_path / "uhome"; home.mkdir()
    return inst, home, (f'KIOSK_DIR="{inst}"; desktop_user() {{ printf alice; }}; '
                        f'user_home() {{ printf "%s" "{home}"; }}; as_user() {{ shift; "$@"; }}; '
                        'xdg-user-dir() { return 1; }; id() { echo 501; }; ')


def test_setup_launcher_runs_the_install_folders_setup(sh, tmp_path):
    inst, home, stubs = _launcher_env(tmp_path)
    sh(stubs + 'install_setup_launcher', env={"KIOSK_INSTALLER_REF": "release/1.2"})
    runner = (inst / "setup-kiosk.sh")
    assert runner.stat().st_mode & 0o777 == 0o755
    text = runner.read_text()
    assert text.startswith("#!/usr/bin/env bash\n")
    assert f"setup='{inst}/setup.sh'\n" in text and "raw.githubusercontent.com" not in text
    icon = (home / "Desktop" / "serversherpa-setup-kiosk.desktop")
    assert icon.stat().st_mode & 0o777 == 0o755
    t = icon.read_text()
    assert "Name=Set up kiosk\n" in t and f"Exec={inst}/setup-kiosk.sh\n" in t and "Terminal=true\n" in t
    import subprocess
    from conftest import BASH
    assert subprocess.run([BASH, "-n", str(runner)]).returncode == 0


def test_setup_launcher_is_idempotent_and_ignores_an_unsafe_ref(sh, tmp_path):
    inst, home, stubs = _launcher_env(tmp_path)
    sh(stubs + 'install_setup_launcher; install_setup_launcher', env={"KIOSK_INSTALLER_REF": "a;rm"})
    assert "KIOSK_INSTALLER_REF='main' bash " in (inst / "setup-kiosk.sh").read_text()


def test_setup_launcher_without_desktop_user_warns(sh, tmp_path):
    inst, home, stubs = _launcher_env(tmp_path)
    r = sh(stubs + 'desktop_user() { :; }; install_setup_launcher')
    assert "Set up kiosk" in r.stderr and (inst / "setup-kiosk.sh").exists()


def test_uninstall_removes_the_setup_launcher(sh, tmp_path):
    inst, home, stubs = _launcher_env(tmp_path)
    sh(stubs + 'install_setup_launcher')
    sh(stubs + f'OS=Linux; SYSTEMD_UNIT_DIR="{tmp_path}"; systemctl() {{ :; }}; '
       'restore_desktop_lock() { :; }; remove_login_items')
    assert not (home / "Desktop" / "serversherpa-setup-kiosk.desktop").exists()


def _saved(tmp_path, api, data_dir, channel="beta"):
    inst = tmp_path / "inst"; inst.mkdir(exist_ok=True)
    (inst / "config.env").write_text(
        f"EDGE_CLOUD_API_URL={api}\nEDGE_PORTAL_URL=https://portal.x\nKIOSK_CHANNEL={channel}\n"
        f"KIOSK_DATA_DIR={data_dir}\nKIOSK_BROWSER=/usr/bin/google-chrome\nKIOSK_INSTALLER_REF=main\n")
    (inst / "docker-compose.yml").write_text("old\n")
    varlib = tmp_path / "varlib"; varlib.mkdir(exist_ok=True)
    calls = tmp_path / "docker.calls"
    fake = tmp_path / "docker"; fake.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n'); fake.chmod(0o755)
    body = (f'KIOSK_DIR="{inst}"; DOCKER=("{fake}"); load_config "{inst}/config.env"; move_dev_data')
    return inst, varlib, calls, body, {"KIOSK_VAR_LIB": str(varlib), "KIOSK_IMAGE": ""}


def test_move_dev_data_moves_a_dev_laptops_folder_once(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"; prod.mkdir(); (prod / "identity.json").write_text("dev-id")
    inst, _, calls, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com/", str(prod), channel="edge")
    r = sh(body, env=env)
    dev = varlib / "serversherpa-kiosk-dev"
    assert (dev / "identity.json").read_text() == "dev-id" and not prod.exists()
    cfg = (inst / "config.env").read_text()
    assert f"KIOSK_DATA_DIR={dev}\n" in cfg and "KIOSK_BROWSER=/usr/bin/google-chrome\n" in cfg
    compose = (inst / "docker-compose.yml").read_text()
    assert f'"{dev}:/data"' in compose and "serversherpa-kiosk-laptop:edge" in compose
    assert "compose" in calls.read_text() and " stop" in calls.read_text()
    assert "Moved the dev kiosk's data" in r.stdout
    sh(body, env=env)   # second run: config now names the dev folder -> nothing to do
    assert (dev / "identity.json").exists()


def test_move_dev_data_never_moves_production_data(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"; prod.mkdir(); (prod / "identity.json").write_text("prod-id")
    inst, _, calls, body, env = _saved(tmp_path, "https://api.serversherpa.com", str(prod), channel="stable")
    sh(body, env=env)
    assert (prod / "identity.json").read_text() == "prod-id"
    assert not (varlib / "serversherpa-kiosk-dev").exists() and not calls.exists()


def test_move_dev_data_never_moves_a_custom_folder(sh, tmp_path):
    custom = tmp_path / "srv-kiosk"; custom.mkdir(); (custom / "identity.json").write_text("x")
    inst, varlib, calls, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(custom))
    sh(body, env=env)
    assert (custom / "identity.json").exists() and not (varlib / "serversherpa-kiosk-dev").exists()


def test_move_dev_data_without_config_does_nothing(sh, tmp_path):
    r = sh(f'KIOSK_DIR="{tmp_path}"; DOCKER=(false); load_config "{tmp_path}/none"; move_dev_data; echo rc=$?',
           env={"KIOSK_VAR_LIB": str(tmp_path)})
    assert "rc=0" in r.stdout


def test_move_dev_data_refuses_when_both_folders_hold_data(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"; prod.mkdir(); (prod / "edge.db").write_text("a")
    dev = varlib / "serversherpa-kiosk-dev"; dev.mkdir(); (dev / "edge.db").write_text("b")
    inst, _, _, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod))
    r = sh(body, env=env, check=False)
    assert r.returncode != 0 and "Both" in r.stderr and "Move one of them aside" in r.stderr
    assert (prod / "edge.db").read_text() == "a" and (dev / "edge.db").read_text() == "b"


def test_move_dev_data_into_an_empty_dev_folder(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"; prod.mkdir(); (prod / "edge.db").write_text("a")
    (varlib / "serversherpa-kiosk-dev").mkdir()
    inst, _, _, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod))
    sh(body, env=env)
    assert (varlib / "serversherpa-kiosk-dev" / "edge.db").read_text() == "a"


def test_set_config_line_keeps_other_lines(sh, tmp_path):
    f = tmp_path / "c.env"; f.write_text("A=1\nB=2\n")
    sh(f'set_config_line "{f}" B 3; set_config_line "{f}" C 4')
    assert f.read_text() == "A=1\nB=3\nC=4\n" and oct(f.stat().st_mode & 0o777) == "0o644"


def test_move_dev_data_finishes_a_move_cut_short_before_the_config_update(sh, tmp_path):
    # The folder moved, then the run died before config.env was updated: the
    # next run must point the config at the dev folder, not leave it on an
    # empty production path (where the kiosk would start fresh).
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"
    dev = varlib / "serversherpa-kiosk-dev"; dev.mkdir(); (dev / "identity.json").write_text("dev-id")
    inst, _, _, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod), channel="edge")
    sh(body, env=env)
    assert f"KIOSK_DATA_DIR={dev}\n" in (inst / "config.env").read_text()
    assert f'"{dev}:/data"' in (inst / "docker-compose.yml").read_text()
    assert (dev / "identity.json").read_text() == "dev-id" and not prod.exists()


def test_move_dev_data_never_moves_into_a_dev_folder_it_cant_remove(sh, tmp_path):
    # An empty dev folder that won't go away (a mount point, say) would make
    # mv put the data *inside* it; refuse instead.
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"; prod.mkdir(); (prod / "edge.db").write_text("a")
    (varlib / "serversherpa-kiosk-dev").mkdir()
    inst, _, _, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod))
    r = sh('rmdir() { return 1; }; ' + body, env=env, check=False)
    assert r.returncode != 0 and (prod / "edge.db").read_text() == "a"
    assert not (varlib / "serversherpa-kiosk-dev" / "serversherpa-kiosk").exists()
    assert f"KIOSK_DATA_DIR={prod}\n" in (inst / "config.env").read_text()


def test_set_config_line_keeps_a_backslash_and_ignores_lookalike_keys(sh, tmp_path):
    f = tmp_path / "c.env"; f.write_text("KEY_X=1\nKEY=2\n")
    sh(f"set_config_line \"{f}\" KEY 'a\\tb'")
    assert f.read_text() == "KEY_X=1\nKEY=a\\tb\n"


# ── Fix round 1 ────────────────────────────────────────────────────────
def test_move_dev_data_compose_failure_changes_nothing_and_a_retry_finishes(sh, tmp_path):
    # The compose template can't be fetched (offline): nothing is stopped,
    # moved or rewritten. The retry then moves the data and mounts it.
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"; prod.mkdir(); (prod / "identity.json").write_text("dev-id")
    inst, _, calls, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod), channel="edge")
    cfg_before = (inst / "config.env").read_text()
    r = sh('fetch_companion() { die "Couldn\'t download $1"; }; ' + body, env=env, check=False)
    assert r.returncode != 0 and "Couldn't download docker-compose.yml" in r.stderr
    assert (prod / "identity.json").read_text() == "dev-id"
    assert not (varlib / "serversherpa-kiosk-dev").exists() and not calls.exists()
    assert (inst / "config.env").read_text() == cfg_before
    assert (inst / "docker-compose.yml").read_text() == "old\n"
    assert sorted(p.name for p in inst.iterdir()) == ["config.env", "docker-compose.yml"]
    sh(body, env=env)
    dev = varlib / "serversherpa-kiosk-dev"
    assert (dev / "identity.json").read_text() == "dev-id" and not prod.exists()
    assert f'"{dev}:/data"' in (inst / "docker-compose.yml").read_text()
    assert f"KIOSK_DATA_DIR={dev}\n" in (inst / "config.env").read_text()


def test_move_dev_data_rerenders_compose_still_mounting_production(sh, tmp_path):
    # config.env already names the dev folder, but compose still mounts the
    # production one (an older run cut short): point compose at the data.
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"
    dev = varlib / "serversherpa-kiosk-dev"; dev.mkdir(); (dev / "identity.json").write_text("dev-id")
    inst, _, _, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(dev), channel="edge")
    (inst / "docker-compose.yml").write_text(f'    volumes:\n      - "{prod}:/data"\n')
    sh(body, env=env)
    compose = (inst / "docker-compose.yml").read_text()
    assert f'"{dev}:/data"' in compose and f'"{prod}:/data"' not in compose
    assert (dev / "identity.json").read_text() == "dev-id" and not prod.exists()


def test_move_dev_data_leaves_a_compose_that_already_mounts_dev(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    dev = varlib / "serversherpa-kiosk-dev"; dev.mkdir(); (dev / "identity.json").write_text("dev-id")
    inst, _, calls, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(dev))
    sh(body, env=env)
    assert (inst / "docker-compose.yml").read_text() == "old\n" and not calls.exists()


def test_move_dev_data_refuses_a_symlinked_production_folder(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    real = tmp_path / "elsewhere"; real.mkdir(); (real / "identity.json").write_text("dev-id")
    prod = varlib / "serversherpa-kiosk"; prod.symlink_to(real)
    inst, _, calls, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod))
    r = sh(body, env=env, check=False)
    assert r.returncode != 0 and "symbolic link" in r.stderr and str(real) in r.stderr
    assert prod.is_symlink() and (real / "identity.json").read_text() == "dev-id"
    assert not (varlib / "serversherpa-kiosk-dev").exists() and not calls.exists()
    assert f"KIOSK_DATA_DIR={prod}\n" in (inst / "config.env").read_text()


def test_move_dev_data_finishing_prints_finishing_and_finished_only(sh, tmp_path):
    varlib = tmp_path / "varlib"; varlib.mkdir()
    prod = varlib / "serversherpa-kiosk"
    dev = varlib / "serversherpa-kiosk-dev"; dev.mkdir(); (dev / "identity.json").write_text("dev-id")
    inst, _, _, body, env = _saved(tmp_path, "https://api.dev.serversherpa.com", str(prod))
    out = sh(body, env=env).stdout
    assert "Finishing the earlier move" in out and "Finished moving the dev kiosk's data" in out
    assert "Moved the dev kiosk's data" not in out


def _logging_docker(tmp_path, script):
    calls = tmp_path / "docker.calls"
    fake = tmp_path / "d"
    fake.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\n{script}'); fake.chmod(0o755)
    return fake, calls


def test_check_rows_engine_inactive_reports_the_kiosk_stopped_without_waking_docker(sh, tmp_path):
    (tmp_path / "docker-compose.yml").write_text("x")
    fake, calls = _logging_docker(tmp_path, "echo healthy\n")
    rows = _rows(sh(CHECK + f'KIOSK_DIR="{tmp_path}"; DOCKER=("{fake}"); '
                    'systemctl() { [ "$1" != is-active ]; }; check_rows').stdout)
    assert rows["docker"] == ["add", "installed; will be started"]
    assert rows["kiosk"] == ["add", "installed, stopped (Docker isn't running); will be started"]
    assert not calls.exists() or "inspect" not in calls.read_text()


def test_check_rows_kiosk_unhealthy(sh, tmp_path):
    (tmp_path / "docker-compose.yml").write_text("x")
    fake, _ = _logging_docker(tmp_path, "echo unhealthy\n")
    rows = _rows(sh(CHECK + f'KIOSK_DIR="{tmp_path}"; DOCKER=("{fake}"); check_rows').stdout)
    assert rows["kiosk"] == ["add", "installed, not healthy (unhealthy); will be started"]


def test_check_rows_kiosk_without_docker_permission_is_not_checked(sh, tmp_path):
    (tmp_path / "docker-compose.yml").write_text("x")
    fake, _ = _logging_docker(tmp_path, (
        'echo "permission denied while trying to connect to the Docker daemon socket at '
        'unix:///var/run/docker.sock" >&2\nexit 1\n'))
    rows = _rows(sh(CHECK + f'KIOSK_DIR="{tmp_path}"; DOCKER=("{fake}"); check_rows').stdout)
    assert rows["kiosk"][0] == "add" and "not checked" in rows["kiosk"][1]
    assert "not healthy" not in rows["kiosk"][1]


def test_check_rows_compose_missing_while_the_engine_runs_is_add(sh, tmp_path):
    fake, _ = _logging_docker(tmp_path, 'if [ "$1" = compose ]; then exit 1; fi\necho healthy\n')
    rows = _rows(sh(CHECK + f'KIOSK_DIR="{tmp_path}"; DOCKER=("{fake}"); check_rows').stdout)
    assert rows["docker"] == ["add", "installed; will be started"]


def test_uninstall_removes_the_setup_runner_and_snapshot(sh, tmp_path):
    inst, data = tmp_path / "inst", tmp_path / "data"
    inst.mkdir(); data.mkdir()
    for f in ("config.env", "setup-kiosk.sh"):
        (inst / f).write_text("x")
    snap = inst / "setup-snapshot"; snap.mkdir(); (snap / "config.env").write_text("x")
    sh(f'DOCKER=(true); KIOSK_DIR="{inst}"; KIOSK_DATA_DIR="{data}"; '
       'remove_login_items() { :; }; remove_label_printer_files() { :; }; uninstall')
    assert not (inst / "setup-kiosk.sh").exists() and not snap.exists()


# ── Final fix round ───────────────────────────────────────────────────

def _dpkg_stubs(tmp_path, dpkg_body="return 0"):
    calls = tmp_path / "dpkg.calls"
    return calls, ('is_root() { :; }; '
                   f'dpkg() {{ echo "dpkg $* FRONTEND=${{DEBIAN_FRONTEND:-}}" >> "{calls}"; {dpkg_body}; }}; '
                   f'apt-get() {{ echo "apt-get $*" >> "{calls}"; }}; sleep() {{ echo "sleep $*" >> "{calls}"; }}; ')


def test_apt_first_finishes_an_interrupted_dpkg_once(sh, tmp_path):
    calls, stubs = _dpkg_stubs(tmp_path)
    sh(stubs + 'apt_update && apt_install curl && apt_update')
    lines = calls.read_text().splitlines()
    assert lines[0] == "dpkg --configure -a FRONTEND=noninteractive"
    assert [l for l in lines if l.startswith("dpkg")] == [lines[0]]
    assert [l.split()[-1] for l in lines[1:]] == ["update", "curl", "update"]


def test_apt_install_alone_also_finishes_an_interrupted_dpkg(sh, tmp_path):
    calls, stubs = _dpkg_stubs(tmp_path)
    sh(stubs + 'apt_install curl')
    assert calls.read_text().splitlines()[0] == "dpkg --configure -a FRONTEND=noninteractive"


def test_dpkg_recovery_waits_for_the_lock(sh, tmp_path):
    n = tmp_path / "n"; n.write_text("")
    calls, stubs = _dpkg_stubs(tmp_path, f'echo x >> "{n}"; [ "$(wc -l < "{n}")" -ge 3 ] && return 0; '
                                         'echo "dpkg: error: dpkg frontend lock was locked by another process" >&2; return 2')
    r = sh(stubs + 'apt_update')
    lines = calls.read_text().splitlines()
    assert sum(l.startswith("dpkg --configure -a") for l in lines) == 3
    assert any(l.startswith("sleep") for l in lines) and lines[-1] == "apt-get -o DPkg::Lock::Timeout=120 update"
    assert "Warning" not in r.stderr


def test_dpkg_recovery_is_best_effort_and_logged(sh, tmp_path):
    calls, stubs = _dpkg_stubs(tmp_path, 'echo "dpkg: error: something else" >&2; return 1')
    r = sh(stubs + 'apt_update')
    lines = calls.read_text().splitlines()
    assert sum(l.startswith("dpkg --configure -a") for l in lines) == 1
    assert not any(l.startswith("sleep") for l in lines)
    assert lines[-1] == "apt-get -o DPkg::Lock::Timeout=120 update"
    assert "dpkg --configure -a" in r.stderr and "something else" in r.stdout + r.stderr


def test_dpkg_recovery_gives_up_on_the_lock_after_the_timeout(sh, tmp_path):
    calls, stubs = _dpkg_stubs(tmp_path, 'echo "dpkg status database is locked by another process" >&2; return 2')
    r = sh(stubs + 'DPKG_LOCK_WAIT_S=6; apt_update')
    lines = calls.read_text().splitlines()
    assert sum(l.startswith("dpkg --configure -a") for l in lines) == 4   # 0, 2, 4, 6 s
    assert lines[-1].startswith("apt-get") and "dpkg --configure -a" in r.stderr


def test_setup_runner_passes_its_ref_to_setup(sh, tmp_path):
    inst, home, stubs = _launcher_env(tmp_path)
    sh(stubs + 'install_setup_launcher', env={"KIOSK_INSTALLER_REF": "release/1.2"})
    runner = inst / "setup-kiosk.sh"
    assert "KIOSK_INSTALLER_REF='release/1.2' bash " in runner.read_text()
    (inst / "setup.sh").write_text('#!/usr/bin/env bash\necho "ref=$KIOSK_INSTALLER_REF args=$*"\n')
    import os
    import subprocess
    from conftest import BASH
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    env.pop("KIOSK_INSTALLER_REF", None)
    r = subprocess.run([BASH, str(runner), "--env", "dev"], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and r.stdout == "ref=release/1.2 args=--env dev\n"


def test_setup_runner_passes_its_install_folder_to_setup(sh, tmp_path):
    import os
    import subprocess
    from conftest import BASH
    inst = tmp_path / "it's here"; inst.mkdir()
    home = tmp_path / "uhome"; home.mkdir()
    stubs = (f'KIOSK_DIR="{inst}"; desktop_user() {{ printf alice; }}; '
             f'user_home() {{ printf "%s" "{home}"; }}; as_user() {{ shift; "$@"; }}; '
             'xdg-user-dir() { return 1; }; id() { echo 501; }; ')
    sh(stubs + 'install_setup_launcher')
    runner = inst / "setup-kiosk.sh"
    assert "KIOSK_DIR=\"$kiosk_dir\" KIOSK_INSTALLER_REF=" in runner.read_text()
    (inst / "setup.sh").write_text('#!/usr/bin/env bash\nprintf "%s" "$KIOSK_DIR"\n')
    env = {**os.environ, "TMPDIR": str(tmp_path)}
    env.pop("KIOSK_DIR", None)
    r = subprocess.run([BASH, str(runner)], capture_output=True, text=True, env=env)
    assert r.returncode == 0 and r.stdout == str(inst)


def test_setup_runner_passes_main_for_an_unsafe_ref(sh, tmp_path):
    inst, home, stubs = _launcher_env(tmp_path)
    sh(stubs + 'install_setup_launcher', env={"KIOSK_INSTALLER_REF": "a;rm"})
    assert "KIOSK_INSTALLER_REF='main' bash " in (inst / "setup-kiosk.sh").read_text()


# ── Installer files from the kiosk image (/opt/kiosk-installer) ───────
from conftest import INSTALL_SH, INSTALLER_FILES, docker_calls, image_files, installer_docker  # noqa: E402

INSTALL_DIR = INSTALL_SH.parent

GITHUB_BASE = "https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer"


def _curl_logger(tmp_path):
    """A curl that logs its URL and writes 'downloaded <url>' to -o."""
    bindir = tmp_path / "cbin"; bindir.mkdir()
    (bindir / "curl").write_text('#!/bin/sh\nurl=""; out=""\n'
                                 'while [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -*) ;; *) url="$1" ;; esac; shift; done\n'
                                 'echo "$url" >> "$(dirname "$0")/curl.log"\nprintf "downloaded %s\\n" "$url" > "$out"\n')
    (bindir / "curl").chmod(0o755)
    return bindir


def _companion(sh, tmp_path, fake, name="launch.sh", env=None, extra=""):
    bindir = _curl_logger(tmp_path)
    dest = tmp_path / f"out-{name}"
    r = sh(f'PATH="{bindir}:$PATH"; DOCKER=("{fake}"); CFG_CHANNEL=stable; {extra} '
           f'fetch_companion {name} "{dest}"; echo "from=$COMPANIONS_FROM"',
           env={"KIOSK_TEMPLATE_DIR": "", "KIOSK_IMAGE": "", **(env or {})}, check=False)
    curl = (bindir / "curl.log").read_text().splitlines() if (bindir / "curl.log").exists() else []
    return r, (dest.read_text() if dest.exists() else None), curl


def test_extract_installer_copies_the_images_folder(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    dest = tmp_path / "dest"; dest.mkdir()
    sh(f'DOCKER=("{fake}"); extract_installer img/kiosk:stable "{dest}"')
    assert sorted(p.name for p in dest.iterdir()) == sorted(INSTALLER_FILES)
    assert (dest / "update.sh").read_text() == "#!/usr/bin/env bash\necho image-update.sh\n"
    assert docker_calls(tmp_path) == ["create --pull never img/kiosk:stable",
                                      "cp cid123:/opt/kiosk-installer/. -", "rm -f cid123"]


def test_extract_installer_fails_without_the_folder_and_still_removes_the_container(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    dest = tmp_path / "dest"; dest.mkdir()
    r = sh(f'DOCKER=("{fake}"); extract_installer img/kiosk:stable "{dest}" && echo yes || echo no')
    assert r.stdout.strip() == "no" and "rm -f cid123" in docker_calls(tmp_path)


def test_extract_installer_fails_when_a_file_is_missing(sh, tmp_path):
    files = image_files(); del files["launch.sh"]
    fake = installer_docker(tmp_path, files)
    dest = tmp_path / "dest"; dest.mkdir()
    assert sh(f'DOCKER=("{fake}"); extract_installer i "{dest}" && echo yes || echo no').stdout.strip() == "no"


def test_extract_installer_fails_without_the_image(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    (tmp_path / "no-image").write_text("")
    dest = tmp_path / "dest"; dest.mkdir()
    assert sh(f'DOCKER=("{fake}"); extract_installer i "{dest}" && echo yes || echo no').stdout.strip() == "no"
    assert not any(c.startswith("cp ") for c in docker_calls(tmp_path))


def test_companions_come_from_the_template_folder_first(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    r, text, curl = _companion(sh, tmp_path, fake, env={"KIOSK_TEMPLATE_DIR": str(INSTALL_DIR)})
    assert r.returncode == 0, r.stderr
    assert text == (INSTALL_DIR / "launch.sh").read_text()
    assert docker_calls(tmp_path) == [] and curl == []


def test_companions_come_from_the_kiosk_image(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    r, text, curl = _companion(sh, tmp_path, fake, env={"KIOSK_INSTALLER_BASE": "https://devices.x.test/laptop"})
    assert r.returncode == 0, r.stderr
    assert text == "#!/usr/bin/env bash\necho image-launch.sh\n" and curl == []
    assert "from=image" in r.stdout
    assert "installer files from the kiosk image ghcr.io/encondata/serversherpa-kiosk-laptop:stable" in r.stdout


def test_companions_are_extracted_once(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    _companion(sh, tmp_path, fake, extra=f'fetch_companion hostnet.sh "{tmp_path}/h";')
    assert sum(c.startswith("create ") for c in docker_calls(tmp_path)) == 1


def test_companions_without_the_folder_come_from_the_installer_base(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    r, text, curl = _companion(sh, tmp_path, fake, env={"KIOSK_INSTALLER_BASE": "https://devices.x.test/laptop/"})
    assert r.returncode == 0, r.stderr
    assert curl == ["https://devices.x.test/laptop/launch.sh"] and "from=download" in r.stdout
    assert "downloading them from https://devices.x.test/laptop" in r.stdout


def test_setup_sh_from_a_devices_base_is_kiosk_setup_sh(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    _, _, curl = _companion(sh, tmp_path, fake, name="setup.sh",
                            env={"KIOSK_INSTALLER_BASE": "http://devices.x.test:8080/laptop"})
    assert curl == ["http://devices.x.test:8080/laptop/kiosk-setup.sh"]


def test_setup_sh_from_another_base_keeps_its_name(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    _, _, curl = _companion(sh, tmp_path, fake, name="setup.sh",
                            env={"KIOSK_INSTALLER_BASE": "https://mirror.x.test/installer"})
    assert curl == ["https://mirror.x.test/installer/setup.sh"]


def test_companions_without_folder_or_base_come_from_github(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    r, _, curl = _companion(sh, tmp_path, fake)
    assert r.returncode == 0, r.stderr
    assert curl == [f"{GITHUB_BASE}/launch.sh"]
    assert "downloading them from https://raw.githubusercontent.com/" in r.stdout


def test_setup_sh_from_github_keeps_its_name(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    _, _, curl = _companion(sh, tmp_path, fake, name="setup.sh")
    assert curl == [f"{GITHUB_BASE}/setup.sh"]


@pytest.mark.parametrize("base", ["ftp://devices.x.test/laptop", "devices.x.test/laptop",
                                  "https://devices.x.test/la ptop", "https://devices.x.test/'laptop",
                                  'https://devices.x.test/"laptop', "https://devices.x.test/\tlaptop"])
def test_a_bad_installer_base_is_ignored_with_a_warning(sh, tmp_path, base):
    fake = installer_docker(tmp_path, None)
    r, _, curl = _companion(sh, tmp_path, fake, env={"KIOSK_INSTALLER_BASE": base})
    assert curl == [f"{GITHUB_BASE}/launch.sh"]
    assert "Ignoring KIOSK_INSTALLER_BASE" in r.stderr


def test_ensure_root_forwards_the_installer_base(sh, tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "sudo").write_text('#!/bin/sh\nfor a in "$@"; do echo "ARG:$a"; done\n'); (bindir / "sudo").chmod(0o755)
    r = sh(f'PATH="{bindir}:$PATH"; is_root() {{ return 1; }}; ensure_root --yes',
           env={"KIOSK_INSTALLER_BASE": "https://devices.x.test/laptop"})
    assert "ARG:KIOSK_INSTALLER_BASE=https://devices.x.test/laptop" in r.stdout


def test_ensure_root_downloads_its_copy_from_the_base_not_the_image(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    bindir = _curl_logger(tmp_path)
    (bindir / "sudo").write_text('#!/bin/sh\nexit 0\n'); (bindir / "sudo").chmod(0o755)
    sh(f'PATH="{bindir}:$PATH"; DOCKER=("{fake}"); is_root() {{ return 1; }}; self_script() {{ :; }}; ensure_root --yes',
       env={"KIOSK_TEMPLATE_DIR": "", "KIOSK_INSTALLER_BASE": "https://devices.x.test/laptop"})
    assert (bindir / "curl.log").read_text().splitlines() == ["https://devices.x.test/laptop/install.sh"]
    assert docker_calls(tmp_path) == []


def test_pull_image_pulls_the_image_itself(sh, tmp_path):
    fake = installer_docker(tmp_path, None)
    sh(f'DOCKER=("{fake}"); CFG_CHANNEL=beta; pull_image', env={"KIOSK_IMAGE": ""})
    assert docker_calls(tmp_path) == ["pull ghcr.io/encondata/serversherpa-kiosk-laptop:beta"]


def test_start_kiosk_after_prepare_doesnt_pull_again(sh, tmp_path):
    fake = installer_docker(tmp_path, None, extra='case "$*" in *Health*) echo healthy ;; '
                                                  '*"{{.Image}}"*|*"{{.Id}}"*) echo sha256:old ;; esac\n')
    sh(f'DOCKER=("{fake}"); KIOSK_DIR="{tmp_path}"; CFG_CHANNEL=stable; HEALTH_POLL_S=0; '
       'identity_check() { echo ok; }; prepare_kiosk_image; start_kiosk', env={"KIOSK_IMAGE": ""})
    calls = docker_calls(tmp_path)
    assert sum(c.startswith("pull ") for c in calls) == 1
    assert calls.index(f"tag {STABLE} {PREV_TAG}") < calls.index(f"pull {STABLE}")
    assert sum(c.startswith("tag ") for c in calls) == 1


def test_main_pulls_before_the_compose_file_is_rendered(sh, tmp_path):
    funcs = ("preflight start_log prompt_settings merge_config check_api_reachable setup_docker_cli ensure_docker "
             "enable_docker_autostart wait_for_engine check_compose setup_label_printers ensure_chrome create_data_dir "
             "write_config render_compose migrate_legacy_data prepare_kiosk_image start_kiosk install_login_items summary")
    out = sh(f'for f in {funcs}; do eval "$f() {{ echo $f; }}"; done; KIOSK_DIR="{tmp_path}/k"; main --yes').stdout.split()
    assert out.index("prepare_kiosk_image") < out.index("render_compose") < out.index("start_kiosk")
    assert out.index("migrate_legacy_data") < out.index("prepare_kiosk_image")


def test_install_login_items_places_setup_and_install(sh, tmp_path):
    inst = tmp_path / "inst"; inst.mkdir()
    sh(f'KIOSK_DIR="{inst}"; OS=Linux; install_login_items_linux() {{ :; }}; install_login_items')
    for f in ("setup.sh", "install.sh", "update.sh", "launch.sh", "hostnet.sh", "kiosk_session.py"):
        assert (inst / f).read_text() == (INSTALL_DIR / f).read_text()
        assert (inst / f).stat().st_mode & 0o777 == 0o755


def test_uninstall_removes_setup_and_install(sh, tmp_path):
    inst, data = tmp_path / "inst", tmp_path / "data"
    inst.mkdir(); data.mkdir()
    for f in ("config.env", "setup.sh", "install.sh"):
        (inst / f).write_text("x")
    sh(f'DOCKER=(true); KIOSK_DIR="{inst}"; KIOSK_DATA_DIR="{data}"; '
       'remove_login_items() { :; }; remove_label_printer_files() { :; }; uninstall')
    assert not (inst / "setup.sh").exists() and not (inst / "install.sh").exists()


def _runner(sh, tmp_path, ref=None):
    inst, home, stubs = _launcher_env(tmp_path)
    sh(stubs + 'install_setup_launcher', env={"KIOSK_INSTALLER_REF": ref} if ref else None)
    return inst, inst / "setup-kiosk.sh"


def _run_runner(tmp_path, runner, *args):
    import os
    import subprocess
    from conftest import BASH
    bindir = tmp_path / "nonet"; bindir.mkdir(exist_ok=True)
    for tool in ("curl", "wget"):
        (bindir / tool).write_text(f'#!/bin/sh\necho "{tool} called" >&2\nexit 1\n'); (bindir / tool).chmod(0o755)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}", "TMPDIR": str(tmp_path)}
    env.pop("KIOSK_INSTALLER_REF", None)
    return subprocess.run([BASH, str(runner), *args], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)


def test_setup_runner_runs_the_install_folders_setup(sh, tmp_path):
    inst, runner = _runner(sh, tmp_path, ref="release/1.2")
    text = runner.read_text()
    assert "raw.githubusercontent.com" not in text and "wget" not in text and "curl" not in text
    (inst / "setup.sh").write_text('#!/usr/bin/env bash\necho "local ref=$KIOSK_INSTALLER_REF args=$*"\n')
    r = _run_runner(tmp_path, runner, "--env", "dev")
    assert r.returncode == 0 and r.stdout == "local ref=release/1.2 args=--env dev\n"
    assert "called" not in r.stderr


def test_setup_runner_without_setup_sh_says_where_to_get_it(sh, tmp_path):
    inst, runner = _runner(sh, tmp_path)
    r = _run_runner(tmp_path, runner)
    assert r.returncode != 0 and "called" not in r.stderr
    assert "kiosk-setup.sh" in r.stdout and "Devices page" in r.stdout


def test_setup_runner_quotes_an_install_folder_with_a_quote(sh, tmp_path):
    inst = tmp_path / "it's here"; inst.mkdir()
    sh(f'render_setup_runner "{tmp_path}/r.sh"', env={"KIOSK_DIR": str(inst)})
    (inst / "setup.sh").write_text('#!/usr/bin/env bash\necho ran\n')
    r = _run_runner(tmp_path, tmp_path / "r.sh")
    assert r.stdout == "ran\n"


def test_a_compose_copy_from_the_image_without_the_placeholder_is_downloaded_instead(sh, tmp_path):
    files = image_files()
    files["docker-compose.yml"] = "services: {}\n"
    fake = installer_docker(tmp_path, files)
    bindir = tmp_path / "cbin"; bindir.mkdir()
    (bindir / "curl").write_text('#!/bin/sh\nwhile [ $# -gt 0 ]; do case "$1" in -o) out="$2"; shift ;; -*) ;; '
                                 '*) echo "$1" >> "$(dirname "$0")/curl.log" ;; esac; shift; done\n'
                                 'printf "services:\\n  edge:\\n    image: __IMAGE__\\n" > "$out"\n')
    (bindir / "curl").chmod(0o755)
    out = tmp_path / "compose.yml"
    r = sh(f'PATH="{bindir}:$PATH"; DOCKER=("{fake}"); CFG_CHANNEL=stable; KIOSK_DATA_DIR=/d; render_compose "{out}"',
           env={"KIOSK_TEMPLATE_DIR": "", "KIOSK_IMAGE": "", "KIOSK_INSTALLER_BASE": "https://devices.x.test/laptop"})
    assert "isn't the template" in r.stdout
    assert (bindir / "curl.log").read_text().splitlines() == ["https://devices.x.test/laptop/docker-compose.yml"]
    assert "image: ghcr.io/encondata/serversherpa-kiosk-laptop:stable" in out.read_text()


def test_a_compose_template_from_the_image_is_used_as_is(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    out = tmp_path / "compose.yml"
    sh(f'DOCKER=("{fake}"); CFG_CHANNEL=stable; KIOSK_DATA_DIR=/d; curl() {{ echo CURL >&2; return 1; }}; '
       f'render_compose "{out}"', env={"KIOSK_TEMPLATE_DIR": "", "KIOSK_IMAGE": ""})
    text = out.read_text()
    assert text.startswith("# image\n") and '"/d:/data"' in text


def test_extract_installer_unpacks_without_the_archives_owner(sh, tmp_path):
    fake = installer_docker(tmp_path, image_files())
    dest = tmp_path / "dest"; dest.mkdir()
    calls = tmp_path / "tar.calls"
    sh(f'DOCKER=("{fake}"); tar() {{ echo "tar $*" >> "{calls}"; command tar "$@"; }}; extract_installer i "{dest}"')
    assert "--no-same-owner" in calls.read_text()


# ---- clear_custom_data (--step clear-custom-data) ----

def _custom(tmp_path, owner=None, api="http://10.0.0.9:8000/", mounts="custom", docker_rc_stop=0,
            files=("identity.json", "edge.db", "sub/x"), make_folder=True):
    inst = tmp_path / "inst"; inst.mkdir(exist_ok=True)
    varlib = tmp_path / "varlib"; varlib.mkdir(exist_ok=True)
    custom = varlib / "serversherpa-kiosk-custom"
    prod = varlib / "serversherpa-kiosk"
    if make_folder:
        custom.mkdir()
        for f in files:
            (custom / f).parent.mkdir(parents=True, exist_ok=True)
            (custom / f).write_text("data")
    mounted = custom if mounts == "custom" else prod
    (inst / "docker-compose.yml").write_text(f'volumes:\n  - "{mounted}:/data"\n')
    if owner is not None:
        (inst / "custom-data-api").write_text(owner)
    calls = tmp_path / "docker.calls"
    fake = tmp_path / "docker"
    fake.write_text(f'#!/bin/sh\necho "$*" >> "{calls}"\ncase "$*" in *" stop"*) exit {docker_rc_stop};; esac\nexit 0\n')
    fake.chmod(0o755)
    def body(data_dir=custom, url=api):
        return (f'KIOSK_DIR="{inst}"; DOCKER=("{fake}"); KIOSK_DATA_DIR="{data_dir}"; '
                f'OPT_API_URL="$API"; clear_custom_data')
    return inst, varlib, custom, prod, calls, body, {"KIOSK_VAR_LIB": str(varlib), "API": api}


def test_clear_custom_data_empties_another_servers_folder(sh, tmp_path):
    inst, _, custom, _, calls, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n")
    r = sh(body(), env=env)
    assert custom.is_dir() and os.listdir(custom) == []
    marker = inst / "custom-data-api"
    assert marker.read_text() == "http://10.0.0.9:8000\n" and (marker.stat().st_mode & 0o777) == 0o644
    assert "compose" in calls.read_text() and " stop" in calls.read_text()
    assert (f"Cleared the kiosk data kept for http://10.0.0.5:8000 from {custom}, unsent scans included."
            in r.stdout)


def test_clear_custom_data_keeps_the_same_servers_data(sh, tmp_path):
    _, _, custom, _, calls, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000/\n")
    env["API"] = "http://10.0.0.5:8000"
    r = sh(body(), env=env)
    assert (custom / "identity.json").exists() and not calls.exists()
    assert f"The kiosk data in {custom} is already for http://10.0.0.5:8000." in r.stdout


def test_clear_custom_data_without_an_owner_clears_and_claims(sh, tmp_path):
    inst, _, custom, _, calls, body, env = _custom(tmp_path, owner=None, mounts="prod", files=("edge.db",))
    r = sh(body(), env=env)
    assert os.listdir(custom) == [] and (inst / "custom-data-api").read_text() == "http://10.0.0.9:8000\n"
    assert " stop" in calls.read_text()
    assert "another server" in r.stdout


def test_clear_custom_data_on_a_new_laptop_writes_only_the_owner(sh, tmp_path):
    inst, _, custom, _, _, body, env = _custom(tmp_path, make_folder=False)
    r = sh(body(), env=env)
    assert r.returncode == 0 and not custom.exists()
    assert (inst / "custom-data-api").read_text() == "http://10.0.0.9:8000\n"


def test_clear_custom_data_refuses_any_other_folder(sh, tmp_path):
    inst, varlib, custom, prod, _, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n")
    prod.mkdir(); (prod / "identity.json").write_text("prod")
    r = sh(body(data_dir=prod), env=env, check=False)
    assert r.returncode != 0
    assert f"The clear-custom-data step only clears {custom}" in r.stderr
    assert (prod / "identity.json").read_text() == "prod"


def test_clear_custom_data_refuses_a_link(sh, tmp_path):
    inst, varlib, custom, _, _, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n", make_folder=False)
    target = tmp_path / "elsewhere"; target.mkdir(); (target / "identity.json").write_text("x")
    custom.symlink_to(target)
    r = sh(body(), env=env, check=False)
    assert r.returncode != 0 and "is a symbolic link" in r.stderr
    assert (target / "identity.json").read_text() == "x"


def test_clear_custom_data_deletes_nothing_when_the_kiosk_wont_stop(sh, tmp_path):
    inst, _, custom, _, _, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n", docker_rc_stop=1)
    r = sh(body(), env=env, check=False)
    assert r.returncode != 0 and (custom / "identity.json").exists()
    assert (inst / "custom-data-api").read_text() == "http://10.0.0.5:8000\n"
    assert "Couldn't stop the kiosk to clear its data." in r.stderr


@pytest.mark.parametrize("url,msg", [
    ("", "The clear-custom-data step needs --api-url."),
    ("10.0.0.5", "must start with http:// or https://"),
    ("http://x'y", "contains a newline, quote or $ character"),
    ("http://10.0.0.5:8000 ", "The API URL can't contain spaces."),
])
def test_clear_custom_data_needs_a_clean_api_url(sh, tmp_path, url, msg):
    _, _, custom, _, _, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n")
    env["API"] = url
    r = sh(body(), env=env, check=False)
    assert r.returncode != 0 and (custom / "identity.json").exists()
    assert msg in r.stderr


def test_clear_custom_data_stops_the_kiosk_whatever_the_compose_file_mounts(sh, tmp_path):
    inst, _, custom, _, calls, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n")
    (inst / "docker-compose.yml").write_text(f'volumes:\n  - "{custom}/:/data"\n')
    sh(body(), env=env)
    assert " stop" in calls.read_text() and os.listdir(custom) == []


def test_clear_custom_data_makes_no_docker_calls_for_an_empty_or_missing_folder(sh, tmp_path):
    _, _, custom, _, calls, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n", files=())
    sh(body(), env=env)
    assert not calls.exists()


@pytest.mark.parametrize("owner", ["http://10.0.0.5:8000\r\n", "  http://10.0.0.5:8000  \n"])
def test_clear_custom_data_owner_comparison_ignores_cr_and_spaces(sh, tmp_path, owner):
    _, _, custom, _, calls, body, env = _custom(tmp_path, owner=owner)
    env["API"] = "http://10.0.0.5:8000"
    r = sh(body(), env=env)
    assert (custom / "identity.json").exists() and not calls.exists()
    assert "is already for" in r.stdout


def test_clear_custom_data_drops_the_owner_before_the_delete(sh, tmp_path):
    # A delete that fails leaves data with no owner, which the next Custom server run clears.
    inst, _, custom, _, calls, body, env = _custom(tmp_path, owner="http://10.0.0.5:8000\n")
    r = sh('find() { return 1; }; ' + body(), env=env, check=False)
    assert r.returncode != 0 and f"Couldn't clear {custom}." in r.stderr
    assert " stop" in calls.read_text() and (custom / "identity.json").exists()
    assert not (inst / "custom-data-api").exists()
