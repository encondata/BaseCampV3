"""update.sh (nightly updater) and launch.sh (at-login launcher)."""
import os
import subprocess
from pathlib import Path

from conftest import BASH

UPDATE_SH = Path(__file__).resolve().parents[1] / "update.sh"
LAUNCH_SH = Path(__file__).resolve().parents[1] / "launch.sh"


def _upd(tmp_path, body, docker_script, status_json, extra_env=None):
    fake = tmp_path / "docker"; fake.write_text(docker_script); fake.chmod(0o755)
    st = tmp_path / "status.json"; st.write_text(status_json)
    # An empty template folder: the helper-script refresh finds nothing (and never downloads).
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(tmp_path),
           "KIOSK_TEMPLATE_DIR": str(tmp_path / "no-templates"), **(extra_env or {})}
    return subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); '
                           f'status_json() {{ cat "{st}"; }}; HEALTH_POLL_S=0; {body}'],
                          capture_output=True, text=True, env=env)


IDLE = '{"outbox": {"queued": 0, "sending": 0, "needs_sign_in": 4, "failed": 1}}'


def test_update_skips_while_uploading(tmp_path):
    r = _upd(tmp_path, 'main; echo rc=$?', '#!/bin/sh\necho "$@" >> "$0.log"\n',
             '{"outbox": {"queued": 2, "sending": 0}}')
    assert "rc=0" in r.stdout and "skipped" in (tmp_path / "update.log").read_text()
    assert not (tmp_path / "docker.log").exists() or "pull" not in (tmp_path / "docker.log").read_text()


def test_update_noop_when_digest_unchanged(tmp_path):
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in *inspect*) echo sha256:same ;; *"image inspect"*) echo sha256:same ;; esac\n')
    r = _upd(tmp_path, 'main; echo rc=$?', script, IDLE)
    log = (tmp_path / "docker.log").read_text()
    assert "rc=0" in r.stdout and "pull" in log and " up " not in f" {log} "


def test_update_rolls_back_when_unhealthy(tmp_path):
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in\n'
              '  *"--format {{.Image}}"*) echo sha256:old ;;\n'
              '  *"image inspect"*) echo sha256:new ;;\n'
              '  *Health*) echo unhealthy ;;\n'
              'esac\n')
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?', script, IDLE)
    log = (tmp_path / "docker.log").read_text()
    assert "rc=1" in r.stdout and "tag sha256:old" in log
    assert "rolled back" in (tmp_path / "update.log").read_text()
    # the rollback re-tags the channel image, then starts it again
    lines = log.splitlines()
    tag = max(i for i, l in enumerate(lines) if l.startswith("tag sha256:old ghcr.io/"))
    assert any(l.endswith("up -d") for l in lines[tag:])


def test_update_log_is_trimmed(tmp_path):
    (tmp_path / "update.log").write_text("x" * (2 * 1024 * 1024) + "TAIL")
    _upd(tmp_path, 'trim_log', '#!/bin/sh\n', '{}')
    text = (tmp_path / "update.log").read_text()
    assert len(text.encode()) <= 1024 * 1024 and text.endswith("TAIL")


# ── beyond the brief ──────────────────────────────────────────────────

HEALTHY_NEW = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
               'case "$*" in\n'
               '  *"--format {{.Image}}"*) echo sha256:old ;;\n'
               '  *"image inspect"*) echo sha256:new ;;\n'
               '  *Health*) echo healthy ;;\n'
               'esac\n')


def test_update_applies_new_image_keeps_previous_and_prunes(tmp_path):
    r = _upd(tmp_path, 'main; echo rc=$?', HEALTHY_NEW, IDLE)
    lines = (tmp_path / "docker.log").read_text().splitlines()
    assert "rc=0" in r.stdout
    # the previous image keeps a tag so the prune can't remove it
    i_keep = lines.index("tag sha256:old serversherpa-kiosk-laptop:previous")
    i_up = next(i for i, l in enumerate(lines) if l.endswith("up -d"))
    i_prune = lines.index("image prune -f --filter "
                          "label=org.opencontainers.image.source=https://github.com/encondata/BaseCampV3")
    assert i_keep < i_up < i_prune
    assert "sha256:old" in (tmp_path / "update-state.json").read_text()
    assert "updated" in (tmp_path / "update.log").read_text()


def test_update_uses_image_from_compose_file(tmp_path):
    (tmp_path / "docker-compose.yml").write_text("services:\n  edge:\n    image: local/kiosk:test\n")
    _upd(tmp_path, 'main', HEALTHY_NEW, IDLE)
    assert "image inspect --format {{.Id}} local/kiosk:test" in (tmp_path / "docker.log").read_text()


def test_update_channel_from_config_when_no_compose_file(tmp_path):
    (tmp_path / "config.env").write_text("KIOSK_CHANNEL=edge\n")
    _upd(tmp_path, 'main', HEALTHY_NEW, IDLE)
    assert "ghcr.io/encondata/serversherpa-kiosk-laptop:edge" in (tmp_path / "docker.log").read_text()


def test_update_runs_when_status_unreachable(tmp_path):
    # a dead kiosk must still be repairable: no status = not uploading
    r = _upd(tmp_path, 'status_json() { return 7; }; main; echo rc=$?', HEALTHY_NEW, IDLE)
    assert "rc=0" in r.stdout and "pull" in (tmp_path / "docker.log").read_text()


def test_update_pull_failure_exits_2(tmp_path):
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in *pull*) exit 1 ;; *"--format {{.Image}}"*) echo sha256:old ;; esac\n')
    r = _upd(tmp_path, 'main; echo rc=$?', script, IDLE)
    assert "rc=2" in r.stdout and " up " not in f' {(tmp_path / "docker.log").read_text()} '


def test_uploading_sed_fallback(tmp_path):
    body = ('python_bin() { return 1; }; '
            'status_json() { echo \'{"outbox":{"queued":0,"sending":3}}\'; }; uploading && echo BUSY; '
            'status_json() { echo \'{"outbox": {"queued": 0, "sending": 0}}\'; }; uploading || echo IDLE')
    out = _upd(tmp_path, body, '#!/bin/sh\n', '{}').stdout
    assert "BUSY" in out and "IDLE" in out


def test_uploading_python(tmp_path):
    body = ('status_json() { echo \'{"outbox":{"queued":1,"sending":0}}\'; }; uploading && echo BUSY; '
            'status_json() { echo \'not json\'; }; uploading || echo IDLE')
    out = _upd(tmp_path, body, '#!/bin/sh\n', '{}').stdout
    assert "BUSY" in out and "IDLE" in out


def test_update_log_falls_back_when_not_writable(tmp_path):
    # the macOS job runs as the desktop user; a root-owned folder must not stop it
    ro = tmp_path / "ro"; ro.mkdir(); ro.chmod(0o500)
    try:
        r = _upd(tmp_path, f'KIOSK_DIR="{ro}"; UPDATE_LOG="{ro}/update.log"; '
                 f'UPDATE_STATE="{ro}/update-state.json"; '
                 f'TMPDIR="{tmp_path}"; main; echo rc=$?', HEALTHY_NEW, IDLE)
    finally:
        ro.chmod(0o700)
    assert "rc=0" in r.stdout
    assert "updated" in (tmp_path / "serversherpa-kiosk-update.log").read_text()



# ── fix round 1: interrupted updates, rejected images ────────────────

def _state(tmp_path, **kw):
    import json
    (tmp_path / "update-state.json").write_text(json.dumps({"previous_image": "", "image": "",
                                                            "rejected_image": "", "phase": "done", **kw}))


def _read_state(tmp_path):
    import json
    return json.loads((tmp_path / "update-state.json").read_text())


def _docker(running, pulled, health):
    return ('#!/bin/sh\necho "$@" >> "$0.log"\n'
            'case "$*" in\n'
            f'  *"--format {{{{.Image}}}}"*) echo {running} ;;\n'
            f'  *"image inspect"*) echo {pulled} ;;\n'
            f'  *Health*) echo {health} ;;\n'
            'esac\n')


def test_update_recovers_from_interrupted_update(tmp_path):
    _state(tmp_path, previous_image="sha256:old", phase="updating")
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?',
             _docker("sha256:new", "sha256:new", "unhealthy"), IDLE)
    log = (tmp_path / "docker.log").read_text()
    assert "rc=1" in r.stdout
    assert "tag sha256:old ghcr.io/encondata/serversherpa-kiosk-laptop:stable" in log
    assert "pull" not in log
    assert "recovered from an interrupted update" in (tmp_path / "update.log").read_text()
    st = _read_state(tmp_path)
    assert st["rejected_image"] == "sha256:new" and st["phase"] == "done"


def test_update_no_recovery_when_interrupted_update_is_healthy(tmp_path):
    _state(tmp_path, previous_image="sha256:old", phase="updating")
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?',
             _docker("sha256:new", "sha256:new", "healthy"), IDLE)
    assert "rc=0" in r.stdout and "tag sha256:old" not in (tmp_path / "docker.log").read_text()
    assert _read_state(tmp_path)["phase"] == "done"


def test_update_no_recovery_after_finished_update(tmp_path):
    # a finished update whose container later turns unhealthy is not rolled back
    _state(tmp_path, previous_image="sha256:old", phase="done")
    _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main', _docker("sha256:new", "sha256:new", "unhealthy"), IDLE)
    assert "recovered" not in (tmp_path / "update.log").read_text()
    assert "tag sha256:old" not in (tmp_path / "docker.log").read_text()


def test_update_rollback_records_rejected_image(tmp_path):
    _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main', _docker("sha256:old", "sha256:new", "unhealthy"), IDLE)
    assert _read_state(tmp_path)["rejected_image"] == "sha256:new"


def test_update_skips_rejected_image(tmp_path):
    _state(tmp_path, previous_image="sha256:old", rejected_image="sha256:bad")
    r = _upd(tmp_path, 'main; echo rc=$?', _docker("sha256:old", "sha256:bad", "healthy"), IDLE)
    log = (tmp_path / "docker.log").read_text()
    assert "rc=0" in r.stdout
    assert "skipping sha256:bad — it failed its health check before" in (tmp_path / "update.log").read_text()
    assert "tag sha256:old ghcr.io/encondata/serversherpa-kiosk-laptop:stable" in log
    assert " up " not in f" {log} "
    assert _read_state(tmp_path)["rejected_image"] == "sha256:bad"


def test_update_newer_image_clears_rejected(tmp_path):
    _state(tmp_path, previous_image="sha256:older", rejected_image="sha256:bad")
    r = _upd(tmp_path, 'main; echo rc=$?', _docker("sha256:old", "sha256:newer", "healthy"), IDLE)
    assert "rc=0" in r.stdout
    st = _read_state(tmp_path)
    assert st["rejected_image"] == "" and st["previous_image"] == "sha256:old"



# ── fix round 2 ───────────────────────────────────────────────────────

def test_failed_rollback_keeps_phase_updating(tmp_path):
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in\n'
              '  tag*) exit 1 ;;\n'
              '  *"--format {{.Image}}"*) echo sha256:old ;;\n'
              '  *"image inspect"*) echo sha256:new ;;\n'
              '  *Health*) echo unhealthy ;;\n'
              'esac\n')
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?', script, IDLE)
    assert "rc=2" in r.stdout
    st = _read_state(tmp_path)
    assert st["phase"] == "updating" and st["previous_image"] == "sha256:old"
    assert "failed" in (tmp_path / "update.log").read_text()


def test_failed_recovery_keeps_phase_updating(tmp_path):
    _state(tmp_path, previous_image="sha256:old", phase="updating")
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in\n'
              '  tag*) exit 1 ;;\n'
              '  *"--format {{.Image}}"*) echo sha256:new ;;\n'
              '  *Health*) echo unhealthy ;;\n'
              'esac\n')
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?', script, IDLE)
    assert "rc=2" in r.stdout and _read_state(tmp_path)["phase"] == "updating"


def test_recovery_with_docker_down_leaves_state_alone(tmp_path):
    _state(tmp_path, previous_image="sha256:old", phase="updating")
    before = (tmp_path / "update-state.json").read_text()
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in info*) exit 1 ;; *) exit 1 ;; esac\n')
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?', script, IDLE)
    assert "rc=2" in r.stdout
    assert (tmp_path / "update-state.json").read_text() == before
    log = (tmp_path / "docker.log").read_text()
    assert "tag" not in log and "pull" not in log


def test_recovery_when_previous_is_running_marks_done(tmp_path):
    # interrupted before the new container replaced the old one
    _state(tmp_path, previous_image="sha256:old", phase="updating")
    r = _upd(tmp_path, 'main; echo rc=$?', _docker("sha256:old", "sha256:old", "healthy"), IDLE)
    assert "rc=0" in r.stdout and _read_state(tmp_path)["phase"] == "done"


def test_rejected_image_with_no_container_still_starts_kiosk(tmp_path):
    _state(tmp_path, rejected_image="sha256:bad")
    r = _upd(tmp_path, 'main; echo rc=$?', _docker("", "sha256:bad", "healthy"), IDLE)
    log = (tmp_path / "docker.log").read_text()
    assert "rc=0" in r.stdout and any(l.endswith("up -d") for l in log.splitlines())
    assert "starting it anyway" in (tmp_path / "update.log").read_text()


def test_rejected_image_with_no_container_prefers_previous_tag(tmp_path):
    _state(tmp_path, rejected_image="sha256:bad")
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in\n'
              '  *"--format {{.Image}}"*) exit 1 ;;\n'
              '  *"image inspect --format {{.Id}} serversherpa-kiosk-laptop:previous"*) echo sha256:prev ;;\n'
              '  *"image inspect"*) echo sha256:bad ;;\n'
              'esac\n')
    r = _upd(tmp_path, 'main; echo rc=$?', script, IDLE)
    lines = (tmp_path / "docker.log").read_text().splitlines()
    # by name: on the containerd store the ID alone may not resolve
    i_tag = lines.index("tag serversherpa-kiosk-laptop:previous ghcr.io/encondata/serversherpa-kiosk-laptop:stable")
    assert "rc=0" in r.stdout and any(l.endswith("up -d") for l in lines[i_tag:])
    assert "sha256:prev" in (tmp_path / "update.log").read_text()


# ── final fix round ──────────────────────────────────────────────────

def test_recovery_without_container_keeps_earlier_rejected_image(tmp_path):
    _state(tmp_path, previous_image="sha256:old", phase="updating", rejected_image="sha256:bad")
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in\n'
              '  *"--format {{.Image}}"*) exit 1 ;;\n'
              '  *Health*) exit 1 ;;\n'
              'esac\n')
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?', script, IDLE)
    assert "rc=1" in r.stdout
    st = _read_state(tmp_path)
    assert st["rejected_image"] == "sha256:bad" and st["phase"] == "done"


def test_recovery_records_running_image_as_rejected(tmp_path):
    _state(tmp_path, previous_image="sha256:old", phase="updating", rejected_image="sha256:bad")
    r = _upd(tmp_path, 'HEALTH_TIMEOUT_S=0; main; echo rc=$?',
             _docker("sha256:new", "sha256:new", "unhealthy"), IDLE)
    assert "rc=1" in r.stdout and _read_state(tmp_path)["rejected_image"] == "sha256:new"


def test_rejected_image_no_container_logs_failed_retag(tmp_path):
    _state(tmp_path, rejected_image="sha256:bad")
    script = ('#!/bin/sh\necho "$@" >> "$0.log"\n'
              'case "$*" in\n'
              '  tag*) exit 1 ;;\n'
              '  *"--format {{.Image}}"*) exit 1 ;;\n'
              '  *"image inspect --format {{.Id}} serversherpa-kiosk-laptop:previous"*) echo sha256:prev ;;\n'
              '  *"image inspect"*) echo sha256:bad ;;\n'
              'esac\n')
    r = _upd(tmp_path, 'main; echo rc=$?', script, IDLE)
    log = (tmp_path / "update.log").read_text()
    assert "rc=0" in r.stdout
    assert ("Couldn't re-tag ghcr.io/encondata/serversherpa-kiosk-laptop:stable to the kept previous "
            "image sha256:prev; starting it anyway (sha256:bad).") in log
    assert "no earlier image is kept" not in log
    assert any(l.endswith("up -d") for l in (tmp_path / "docker.log").read_text().splitlines())


# ── fix round 3: containerd image store ──────────────────────────────

from conftest import store_docker  # noqa: E402

REF = "ghcr.io/encondata/serversherpa-kiosk-laptop:stable"
PREV = "serversherpa-kiosk-laptop:previous"


def _run_store(tmp_path, body="main; echo rc=$?"):
    st = tmp_path / "status.json"; st.write_text(IDLE)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(tmp_path)}
    return subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{tmp_path}/docker"); '
                           f'status_json() {{ cat "{st}"; }}; HEALTH_POLL_S=0; HEALTH_TIMEOUT_S=0; {body}'],
                          capture_output=True, text=True, env=env)


def _calls(tmp_path):
    return (tmp_path / "docker.log").read_text().splitlines()


import pytest  # noqa: E402


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_store_update_tags_previous_by_name_before_the_pull(tmp_path, mode):
    _, store = store_docker(tmp_path, mode, REF, {REF: "sha256:old"}, running="sha256:old", pulled="sha256:new")
    r = _run_store(tmp_path)
    assert "rc=0" in r.stdout
    calls = _calls(tmp_path)
    i_prev = calls.index(f"tag {REF} {PREV}")
    assert i_prev < next(i for i, c in enumerate(calls) if c.endswith(" pull"))
    tags, running = store()
    assert tags[PREV] == "sha256:old" and running == "sha256:new"
    assert "Couldn't tag" not in (tmp_path / "update.log").read_text()


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_store_rollback_tags_from_previous(tmp_path, mode):
    _, store = store_docker(tmp_path, mode, REF, {REF: "sha256:old"}, running="sha256:old",
                            pulled="sha256:new", bad=("sha256:new",))
    r = _run_store(tmp_path)
    assert "rc=1" in r.stdout, (tmp_path / "update.log").read_text()
    assert f"tag {PREV} {REF}" in _calls(tmp_path)
    tags, running = store()
    assert running == "sha256:old" and tags[REF] == "sha256:old"
    assert _read_state(tmp_path)["rejected_image"] == "sha256:new"


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_store_rejected_skip_repoints_ref_from_previous(tmp_path, mode):
    _state(tmp_path, rejected_image="sha256:bad")
    _, store = store_docker(tmp_path, mode, REF, {REF: "sha256:old"}, running="sha256:old", pulled="sha256:bad")
    r = _run_store(tmp_path)
    assert "rc=0" in r.stdout
    assert f"tag {PREV} {REF}" in _calls(tmp_path)
    tags, running = store()
    assert tags[REF] == "sha256:old" and running == "sha256:old"
    assert "Couldn't re-tag" not in (tmp_path / "update.log").read_text()


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_store_recovery_tags_from_previous(tmp_path, mode):
    # interrupted: :previous was tagged before the pull, the new (bad) image runs
    _state(tmp_path, previous_image="sha256:old", phase="updating")
    _, store = store_docker(tmp_path, mode, REF, {REF: "sha256:new", PREV: "sha256:old"},
                            running="sha256:new", pulled="sha256:new", bad=("sha256:new",))
    r = _run_store(tmp_path)
    assert "rc=1" in r.stdout, (tmp_path / "update.log").read_text()
    tags, running = store()
    assert running == "sha256:old" and tags[REF] == "sha256:old"
    assert "recovered from an interrupted update" in (tmp_path / "update.log").read_text()


@pytest.mark.parametrize("mode", ["containerd", "classic"])
def test_store_start_without_container_uses_previous_name(tmp_path, mode):
    _state(tmp_path, rejected_image="sha256:bad")
    _, store = store_docker(tmp_path, mode, REF, {REF: "sha256:old", PREV: "sha256:old"},
                            running="", pulled="sha256:bad")
    r = _run_store(tmp_path)
    assert "rc=0" in r.stdout
    assert f"tag {PREV} {REF}" in _calls(tmp_path)
    tags, running = store()
    assert running == "sha256:old"


def test_store_previous_holding_another_image_falls_back_to_id_and_logs(tmp_path):
    # classic store: :previous is stale, the ID still resolves
    _, store = store_docker(tmp_path, "classic", REF, {REF: "sha256:old", PREV: "sha256:older"},
                            running="sha256:old", pulled="sha256:new", bad=("sha256:new",))
    r = _run_store(tmp_path, 'PREV_IMAGE=sha256:old; NEW_IMAGE=sha256:new; rollback sha256:old; echo rc=$?')
    assert "rc=1" in r.stdout
    assert f"tag sha256:old {REF}" in _calls(tmp_path)
    assert "holds sha256:older, not sha256:old" in r.stdout   # log() prints; main sends it to update.log


# ── launch.sh ─────────────────────────────────────────────────────────

def _launch(tmp_path, body, config="KIOSK_BROWSER=/usr/bin/google-chrome\n"):
    (tmp_path / "config.env").write_text(config)
    env = {**os.environ, "KIOSK_LAUNCH_LIB": "1", "KIOSK_DIR": str(tmp_path)}
    return subprocess.run([BASH, "-c", f'source "{LAUNCH_SH}"; KIOSK_LAUNCH_POLL_S=0; {body}'],
                          capture_output=True, text=True, env=env)


def test_launch_waits_for_identity_then_opens_linux(tmp_path):
    calls = tmp_path / "calls"
    body = (f'n=0; kiosk_answers() {{ n=$((n+1)); [ $n -ge 3 ]; }}; '
            f'run_browser() {{ echo "$*" >> "{calls}"; }}; OS=Linux; main; echo "tries=$n"')
    r = _launch(tmp_path, body)
    assert "tries=3" in r.stdout
    assert calls.read_text().strip() == "/usr/bin/google-chrome --app=http://localhost:8090"


def test_launch_opens_app_mode_on_macos(tmp_path):
    calls = tmp_path / "calls"
    body = (f'kiosk_answers() {{ :; }}; open() {{ echo "$*" >> "{calls}"; }}; OS=Darwin; main')
    _launch(tmp_path, body, config="KIOSK_BROWSER=/Applications/Google Chrome.app\n")
    assert calls.read_text().strip() == \
        "-na /Applications/Google Chrome.app --args --app=http://localhost:8090"


def test_launch_gives_up_waiting_and_still_opens(tmp_path):
    calls = tmp_path / "calls"
    body = (f'kiosk_answers() {{ return 1; }}; run_browser() {{ echo "$*" >> "{calls}"; }}; '
            f'KIOSK_LAUNCH_TIMEOUT_S=0; OS=Linux; main; echo rc=$?')
    r = _launch(tmp_path, body)
    assert "rc=0" in r.stdout and calls.exists()


def test_launch_without_browser_uses_default_opener(tmp_path):
    calls = tmp_path / "calls"
    body = (f'kiosk_answers() {{ :; }}; xdg-open() {{ echo "xdg $*" >> "{calls}"; }}; '
            f'find_browser() {{ :; }}; '
            f'open() {{ echo "open $*" >> "{calls}"; }}; OS=Linux; main; OS=Darwin; main')
    _launch(tmp_path, body, config="KIOSK_BROWSER=\n")
    assert calls.read_text().splitlines() == ["xdg http://localhost:8090", "open http://localhost:8090"]



def _session_launch(tmp_path, rc):
    calls = tmp_path / "calls"
    body = (f'session_ready() {{ :; }}; run_session() {{ echo "run $*" >> "{calls}"; return {rc}; }}; '
            f'restore_session_desktop() {{ echo restore >> "{calls}"; }}; kiosk_answers() {{ :; }}; '
            f'stop_session_chrome() {{ echo "stop-chrome $*" >> "{calls}"; }}; '
            f'run_browser() {{ echo "app $*" >> "{calls}"; }}; OS=Linux; main; echo rc=$?')
    r = _launch(tmp_path, body)
    return r, (calls.read_text().splitlines() if calls.exists() else [])


def test_launch_session_exit_zero_is_a_normal_exit(tmp_path):
    r, calls = _session_launch(tmp_path, 0)
    assert calls == ["run /usr/bin/google-chrome"] and "rc=0" in r.stdout


@pytest.mark.parametrize("rc", [1, 3])   # 3: the kiosk app has no lockdown (RC_NO_LOCKDOWN)
def test_launch_session_crash_closes_chrome_restores_then_opens_the_app_window(tmp_path, rc):
    r, calls = _session_launch(tmp_path, rc)
    assert calls == ["run /usr/bin/google-chrome", "stop-chrome /usr/bin/google-chrome", "restore",
                     "app /usr/bin/google-chrome --app=http://localhost:8090"]


def test_launch_stop_session_chrome_calls_the_helper(tmp_path):
    calls = tmp_path / "calls"
    body = (f'python3() {{ echo "py $*" >> "{calls}"; return 1; }}; '
            f'stop_session_chrome /usr/bin/google-chrome; restore_session_desktop; echo rc=$?')
    r = _launch(tmp_path, body)
    assert calls.read_text().splitlines() == [
        f"py {tmp_path}/kiosk_session.py stop-chrome --browser /usr/bin/google-chrome",
        f"py {tmp_path}/kiosk_session.py restore"]
    assert "rc=0" in r.stdout          # a failing helper never stops the fallback


def test_the_no_lockdown_code_matches_launch_sh(tmp_path):
    """launch.sh's fallback comment and kiosk_session.py agree on rc 3."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("ks_rc", LAUNCH_SH.parent / "kiosk_session.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.RC_NO_LOCKDOWN == 3 and "3 = the kiosk app has no lockdown" in LAUNCH_SH.read_text()


def test_launch_detects_browser_when_none_configured_linux(tmp_path):
    bindir = tmp_path / "bin"; bindir.mkdir()
    for name in ("microsoft-edge", "chromium"):
        (bindir / name).write_text("#!/bin/sh\n"); (bindir / name).chmod(0o755)
    import shutil
    for tool in ("grep", "head"):   # only these on PATH: no real Chrome on a CI runner
        (bindir / tool).symlink_to(shutil.which(tool))
    calls = tmp_path / "calls"
    body = (f'kiosk_answers() {{ :; }}; run_browser() {{ echo "$*" >> "{calls}"; }}; '
            f'PATH="{bindir}"; OS=Linux; main')
    _launch(tmp_path, body, config="KIOSK_BROWSER=\n")
    # the installer's order: Chromium before Edge
    assert calls.read_text().strip() == f"{bindir}/chromium --app=http://localhost:8090"


def test_launch_detects_browser_when_none_configured_macos(tmp_path):
    apps = tmp_path / "Applications"
    (apps / "Microsoft Edge.app").mkdir(parents=True)
    (apps / "Google Chrome.app").mkdir()
    calls = tmp_path / "calls"
    body = (f'kiosk_answers() {{ :; }}; open() {{ echo "$*" >> "{calls}"; }}; '
            f'MAC_APPS_DIR="{apps}"; OS=Darwin; main')
    _launch(tmp_path, body, config="KIOSK_BROWSER=\n")
    assert calls.read_text().strip() == f"-na {apps}/Google Chrome.app --args --app=http://localhost:8090"


# ── helper-script refresh ─────────────────────────────────────────────

OLD_HOSTNET = "#!/usr/bin/env bash\necho old-hostnet\n"
NEW_HOSTNET = "#!/usr/bin/env bash\necho new-hostnet\n"


def _helpers(tmp_path, installed, published, body='refresh_helpers; echo rc=$?', extra_env=None):
    """KIOSK_DIR = tmp_path/k (the installed scripts); KIOSK_TEMPLATE_DIR = tmp_path/t."""
    k = tmp_path / "k"; t = tmp_path / "t"
    k.mkdir(); t.mkdir()
    for name, text in installed.items():
        (k / name).write_text(text); (k / name).chmod(0o755)
    for name, text in published.items():
        (t / name).write_text(text)
    fake = tmp_path / "docker"; fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k),
           "KIOSK_TEMPLATE_DIR": str(t), **(extra_env or {})}
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); {body}'],
                       capture_output=True, text=True, env=env)
    return r, k


def test_helper_changed_file_is_replaced_keeps_mode_and_runs_hostnet(tmp_path):
    # the published hostnet.sh records that it ran (it is the stub)
    published = "#!/usr/bin/env bash\necho ran >> \"$(dirname \"$0\")/ran.txt\"\n"
    r, k = _helpers(tmp_path, {"hostnet.sh": OLD_HOSTNET, "launch.sh": OLD_HOSTNET, "update.sh": "u"},
                    {"hostnet.sh": published, "launch.sh": NEW_HOSTNET},
                    body='chmod 750 "$KIOSK_DIR/hostnet.sh"; refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout
    assert (k / "hostnet.sh").read_text() == published
    assert oct((k / "hostnet.sh").stat().st_mode & 0o777) == "0o750"
    assert (k / "launch.sh").read_text() == NEW_HOSTNET
    assert (k / "ran.txt").read_text() == "ran\n"   # exactly once
    assert not [p for p in k.iterdir() if p.name.startswith(".")]  # no temp files left
    assert "hostnet.sh: refreshed" in r.stdout and "launch.sh: refreshed" in r.stdout


def test_helper_identical_file_is_left_alone(tmp_path):
    r, k = _helpers(tmp_path, {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET},
                    {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET},
                    body='touch -t 200001010000 "$KIOSK_DIR/hostnet.sh"; refresh_helpers; echo rc=$?')
    assert (k / "hostnet.sh").stat().st_mtime < 1e9   # year 2000, untouched
    assert "hostnet.sh: unchanged" in r.stdout and "refreshed" not in r.stdout
    assert not (k / "ran.txt").exists()


def test_helper_bad_files_are_rejected_and_old_kept(tmp_path):
    for bad, why in (("#!/usr/bin/env bash\nif then fi (\n", "syntax"), ("echo hi\n", "shebang"), ("", "empty")):
        sub = tmp_path / why; sub.mkdir()
        r, k = _helpers(sub, {"hostnet.sh": OLD_HOSTNET, "launch.sh": OLD_HOSTNET},
                        {"hostnet.sh": bad, "launch.sh": bad})
        assert "rc=0" in r.stdout
        assert (k / "hostnet.sh").read_text() == OLD_HOSTNET and (k / "launch.sh").read_text() == OLD_HOSTNET
        assert "hostnet.sh: failed" in r.stdout and why in r.stdout


def test_helper_download_failure_is_logged_and_exit_code_unaffected(tmp_path):
    # no KIOSK_TEMPLATE_DIR: curl is a stub that always fails
    k = tmp_path / "k"; k.mkdir()
    (k / "hostnet.sh").write_text(OLD_HOSTNET); (k / "launch.sh").write_text(OLD_HOSTNET)
    (k / "update.sh").write_text("u")
    (k / "config.env").write_text("KIOSK_INSTALLER_REF=feature-x\n")
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "curl").write_text('#!/bin/sh\necho "$@" >> "$0.log"\nexit 22\n'); (bindir / "curl").chmod(0o755)
    fake = tmp_path / "docker"; fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k),
           "PATH": f"{bindir}:{os.environ['PATH']}"}
    env.pop("KIOSK_TEMPLATE_DIR", None)
    # the image step fails (2); the refresh must not change that, nor block it
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); '
                        f'status_json() {{ echo "{{}}"; }}; pull_changed() {{ return 2; }}; '
                        f'run_update; echo rc=$?'], capture_output=True, text=True, env=env)
    assert "rc=2" in r.stdout
    assert "hostnet.sh: failed (download)" in r.stdout and "launch.sh: failed (download)" in r.stdout
    assert (k / "hostnet.sh").read_text() == OLD_HOSTNET
    calls = (bindir / "curl.log").read_text()
    assert "--max-time 30" in calls and "/feature-x/kiosk_laptop/installer/hostnet.sh" in calls


def test_helper_ref_defaults_to_main(tmp_path):
    r, _ = _helpers(tmp_path, {}, {}, body='installer_ref')
    assert r.stdout == "main"


def test_helper_refresh_runs_after_image_step_and_never_touches_update_sh(tmp_path):
    k = tmp_path / "k"; k.mkdir(); t = tmp_path / "t"; t.mkdir()
    (k / "update.sh").write_text("#!/usr/bin/env bash\n# original\n")
    (t / "update.sh").write_text("#!/usr/bin/env bash\n# replaced\n")
    (t / "hostnet.sh").write_text(NEW_HOSTNET); (t / "launch.sh").write_text(NEW_HOSTNET)
    fake = tmp_path / "docker"; fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    st = tmp_path / "status.json"; st.write_text('{"outbox": {"queued": 2, "sending": 0}}')
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "KIOSK_TEMPLATE_DIR": str(t)}
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); status_json() {{ cat "{st}"; }}; '
                        f'main; echo rc=$?'], capture_output=True, text=True, env=env)
    log = (k / "update.log").read_text()
    assert "rc=0" in r.stdout
    assert log.index("skipped") < log.index("hostnet.sh: refreshed")   # even when the image step skipped
    assert (k / "update.sh").read_text() == "#!/usr/bin/env bash\n# original\n"


# ── round 3b: macOS (folder root's, file the desktop user's), ref safety, time limit ──

def _curl_stub(tmp_path, body_text=NEW_HOSTNET):
    bindir = tmp_path / "bin"; bindir.mkdir()
    (bindir / "curl").write_text(
        '#!/bin/sh\necho "$@" >> "$0.log"\nwhile [ $# -gt 0 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
        f'printf %s \'{body_text}\' > "$out"\n')
    (bindir / "curl").chmod(0o755)
    return bindir


def _run_refresh(tmp_path, k, bindir, extra=''):
    fake = tmp_path / "docker"; fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "TMPDIR": str(tmp_path),
           "PATH": f"{bindir}:{os.environ['PATH']}"}
    env.pop("KIOSK_TEMPLATE_DIR", None)
    return subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); {extra} refresh_helpers; echo rc=$?'],
                          capture_output=True, text=True, env=env)


def test_helper_in_place_when_folder_is_not_writable_but_file_is(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    (k / "hostnet.sh").write_text(OLD_HOSTNET); (k / "hostnet.sh").chmod(0o750)
    (k / "launch.sh").write_text(OLD_HOSTNET); (k / "launch.sh").chmod(0o755)
    inode = (k / "hostnet.sh").stat().st_ino
    k.chmod(0o555)
    try:
        bindir = _curl_stub(tmp_path)
        r = _run_refresh(tmp_path, k, bindir)
    finally:
        k.chmod(0o755)
    assert "rc=0" in r.stdout, r.stderr
    assert (k / "hostnet.sh").read_text() == NEW_HOSTNET and (k / "launch.sh").read_text() == NEW_HOSTNET
    assert (k / "hostnet.sh").stat().st_ino == inode          # overwritten in place, not replaced
    assert oct((k / "hostnet.sh").stat().st_mode & 0o777) == "0o750"
    assert "hostnet.sh: refreshed" in r.stdout
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("kiosk-helper")]   # temp file removed
    assert not [p for p in k.iterdir() if p.name.startswith(".")]


def test_helper_skips_before_download_when_neither_folder_nor_file_is_writable(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    for n in ("hostnet.sh", "launch.sh"):
        (k / n).write_text(OLD_HOSTNET); (k / n).chmod(0o555)
    k.chmod(0o555)
    try:
        bindir = _curl_stub(tmp_path)
        r = _run_refresh(tmp_path, k, bindir)
    finally:
        k.chmod(0o755)
    assert "rc=0" in r.stdout
    assert "can't update hostnet.sh: re-run the install command" in r.stdout
    assert "can't update launch.sh: re-run the install command" in r.stdout
    assert not (bindir / "curl.log").exists()                 # never downloaded
    assert (k / "hostnet.sh").read_text() == OLD_HOSTNET


def test_helper_in_place_rejects_a_bad_download_and_keeps_the_file(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    for n in ("hostnet.sh", "launch.sh"):
        (k / n).write_text(OLD_HOSTNET); (k / n).chmod(0o755)
    k.chmod(0o555)
    try:
        bindir = _curl_stub(tmp_path, "echo no shebang")
        r = _run_refresh(tmp_path, k, bindir)
    finally:
        k.chmod(0o755)
    assert (k / "hostnet.sh").read_text() == OLD_HOSTNET and "no bash shebang" in r.stdout


@pytest.mark.parametrize("ref,expect", [
    ("feature-x", "feature-x"), ("release/1.2", "release/1.2"),
    ("a..b", "main"), ("../x", "main"), ("x y", "main"), ("x;id", "main"), ("x$(id)", "main"),
])
def test_helper_ref_is_validated(tmp_path, ref, expect):
    k = tmp_path / "k"; k.mkdir()
    (k / "config.env").write_text(f"KIOSK_INSTALLER_REF={ref}\n")
    fake = tmp_path / "docker"; fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k)}
    out = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; installer_ref'], capture_output=True, text=True, env=env)
    assert out.stdout == expect
    if expect == "main" and ref != "main":
        assert "ignoring" in out.stderr.lower() or "ignoring" in out.stdout.lower()


def test_helper_bad_ref_is_logged_by_refresh(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    (k / "config.env").write_text("KIOSK_INSTALLER_REF=../evil\n")
    (k / "hostnet.sh").write_text(OLD_HOSTNET); (k / "launch.sh").write_text(OLD_HOSTNET)
    bindir = _curl_stub(tmp_path)
    r = _run_refresh(tmp_path, k, bindir)
    assert "evil" not in (bindir / "curl.log").read_text()
    assert "/main/kiosk_laptop/installer/hostnet.sh" in (bindir / "curl.log").read_text()
    assert "ignoring" in (r.stdout + r.stderr).lower()


def test_helper_hostnet_run_is_time_limited(tmp_path):
    k = tmp_path / "k"; k.mkdir(); t = tmp_path / "t"; t.mkdir()
    (k / "hostnet.sh").write_text(OLD_HOSTNET); (k / "launch.sh").write_text(NEW_HOSTNET)
    (k / "hostnet.sh").chmod(0o755)
    # the published hostnet.sh hangs far past the shortened limit
    (t / "hostnet.sh").write_text("#!/usr/bin/env bash\nsleep 20\n"); (t / "launch.sh").write_text(NEW_HOSTNET)
    fake = tmp_path / "docker"; fake.write_text("#!/bin/sh\n"); fake.chmod(0o755)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "KIOSK_TEMPLATE_DIR": str(t)}
    import time
    t0 = time.time()
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); HOSTNET_LIMIT_S=1; refresh_helpers; echo rc=$?'],
                       capture_output=True, text=True, env=env, timeout=15)
    assert time.time() - t0 < 10
    assert "rc=0" in r.stdout and "hostnet.sh: refreshed" in r.stdout
    assert "didn't finish" in r.stdout


# ── kiosk lockdown: launch.sh hands off to kiosk_session.py on Linux ──
def test_launch_hands_off_to_the_session_on_linux(tmp_path):
    (tmp_path / "kiosk_session.py").write_text("#!/usr/bin/env python3\n")
    calls = tmp_path / "calls"
    body = (f'have_python3() {{ :; }}; run_session() {{ echo "session $*" >> "{calls}"; }}; '
            f'run_browser() {{ echo "app $*" >> "{calls}"; }}; kiosk_answers() {{ :; }}; OS=Linux; main')
    _launch(tmp_path, body)
    assert calls.read_text().splitlines() == ["session /usr/bin/google-chrome"]


def test_launch_without_the_session_file_keeps_the_app_window(tmp_path):
    calls = tmp_path / "calls"
    body = (f'have_python3() {{ :; }}; run_session() {{ echo "session $*" >> "{calls}"; }}; '
            f'run_browser() {{ echo "app $*" >> "{calls}"; }}; kiosk_answers() {{ :; }}; OS=Linux; main')
    _launch(tmp_path, body)
    assert calls.read_text().splitlines() == ["app /usr/bin/google-chrome --app=http://localhost:8090"]


def test_launch_never_hands_off_on_macos(tmp_path):
    (tmp_path / "kiosk_session.py").write_text("#!/usr/bin/env python3\n")
    calls = tmp_path / "calls"
    body = (f'have_python3() {{ :; }}; run_session() {{ echo "session $*" >> "{calls}"; }}; '
            f'kiosk_answers() {{ :; }}; open() {{ echo "open $*" >> "{calls}"; }}; OS=Darwin; main')
    _launch(tmp_path, body, config="KIOSK_BROWSER=/Applications/Google Chrome.app\n")
    assert calls.read_text().splitlines() == ["open -na /Applications/Google Chrome.app --args --app=http://localhost:8090"]


def test_launch_without_a_browser_restores_the_desktop_then_opens_the_default(tmp_path):
    (tmp_path / "kiosk_session.py").write_text("#!/usr/bin/env python3\n")
    calls = tmp_path / "calls"
    body = (f'have_python3() {{ :; }}; find_browser() {{ :; }}; kiosk_answers() {{ :; }}; '
            f'restore_session_desktop() {{ echo restore >> "{calls}"; }}; '
            f'xdg-open() {{ echo "xdg $*" >> "{calls}"; }}; OS=Linux; main')
    _launch(tmp_path, body, config="KIOSK_BROWSER=\n")
    assert calls.read_text().splitlines() == ["restore", "xdg http://localhost:8090"]


# ── kiosk lockdown: update.sh refreshes kiosk_session.py on Linux ─────
GOOD_PY = "#!/usr/bin/env python3\nprint('new session')\n"


def test_session_py_is_refreshed_on_linux(tmp_path):
    r, k = _helpers(tmp_path, {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET},
                    {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET, "kiosk_session.py": GOOD_PY},
                    body='OS=Linux; refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout and "kiosk_session.py: refreshed" in r.stdout
    assert (k / "kiosk_session.py").read_text() == GOOD_PY
    assert oct((k / "kiosk_session.py").stat().st_mode & 0o777) == "0o755"


def test_session_py_is_never_refreshed_on_macos(tmp_path):
    r, k = _helpers(tmp_path, {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET},
                    {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET, "kiosk_session.py": GOOD_PY},
                    body='OS=Darwin; refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout and "kiosk_session.py" not in r.stdout
    assert not (k / "kiosk_session.py").exists()


@pytest.mark.parametrize("bad,why", [
    ("#!/usr/bin/env bash\necho hi\n", "no python3 shebang"),
    ("#!/usr/bin/env python3\ndef broken(:\n", "syntax error"),
])
def test_a_bad_session_py_is_rejected_and_the_old_one_kept(tmp_path, bad, why):
    r, k = _helpers(tmp_path, {"kiosk_session.py": GOOD_PY}, {"kiosk_session.py": bad},
                    body='OS=Linux; refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout and f"kiosk_session.py: failed ({why})" in r.stdout
    assert (k / "kiosk_session.py").read_text() == GOOD_PY


# ── release channels: the helper scripts follow the running image's commit ──
SHA_A = "a" * 40
SHA_B = "0123456789abcdef0123456789abcdef01234567"
REVISION_FMT = '{{index .Config.Labels "org.opencontainers.image.revision"}}'

# A fake docker whose images carry a revision label. refid = what the channel
# tag names; `compose pull` points it at sha256:new; `tag SRC REF` points it
# at SRC (:previous is sha256:old); `compose up -d` runs it. LABELS maps an
# image ID to its revision label (no entry = no label: docker's "<no value>").
# Health is unhealthy for sha256:new when the file "bad" exists.
LABEL_DOCKER = r'''#!/bin/sh
D="$(dirname "$0")/ld"
echo "$*" >> "$D/docker.log"
last() { for a in "$@"; do l="$a"; done; printf '%s' "$l"; }
resolve() {
  case "$1" in
    sha256:*) echo "$1" ;;
    *:previous) echo sha256:old ;;
    *) cat "$D/refid" ;;
  esac
}
label_of() { v=$(grep "^$1 " "$D/labels" | cut -d' ' -f2); echo "${v:-<no value>}"; }
case "$1" in
  inspect)
    run=$(cat "$D/running")
    [ -n "$run" ] || { echo "Error: No such object" >&2; exit 1; }
    case "$*" in
      *State.Health*) if [ "$run" = sha256:new ] && [ -f "$D/bad" ]; then echo unhealthy; else echo healthy; fi ;;
      *"{{.Image}}"*) echo "$run" ;;
      *Labels*) [ -f "$D/no-image-inspect" ] || exit 0; label_of "$run" ;;
    esac ;;
  image)
    case "$*" in
      *Labels*) [ ! -f "$D/no-image-inspect" ] || { echo "Error: No such image" >&2; exit 1; }
                label_of "$(last "$@")" ;;
      *"{{.Id}}"*) resolve "$(last "$@")" ;;
    esac ;;
  tag) case "$3" in *:previous) ;; *) resolve "$2" > "$D/refid" ;; esac ;;
  compose)
    case "$*" in
      *" pull") echo sha256:new > "$D/refid" ;;
      *" up -d") cat "$D/refid" > "$D/running" ;;
    esac ;;
esac
exit 0
'''


def _label_run(tmp_path, labels, body='main; echo rc=$?', config="", running="sha256:old",
               bad=False, no_image_inspect=False):
    """update.sh against LABEL_DOCKER, helpers downloaded through a curl stub;
    returns (CompletedProcess, curl.log text, update.log text)."""
    k = tmp_path / "k"; k.mkdir()
    (k / "hostnet.sh").write_text(OLD_HOSTNET); (k / "launch.sh").write_text(OLD_HOSTNET)
    if config:
        (k / "config.env").write_text(config)
    d = tmp_path / "ld"; d.mkdir()
    (d / "running").write_text(running)
    (d / "refid").write_text(running)
    (d / "labels").write_text("".join(f"{i} {v}\n" for i, v in labels.items()))
    if bad:
        (d / "bad").write_text("")
    if no_image_inspect:
        (d / "no-image-inspect").write_text("")
    fake = tmp_path / "docker"; fake.write_text(LABEL_DOCKER); fake.chmod(0o755)
    st = tmp_path / "status.json"; st.write_text(IDLE)
    bindir = _curl_stub(tmp_path)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "TMPDIR": str(tmp_path),
           "PATH": f"{bindir}:{os.environ['PATH']}"}
    env.pop("KIOSK_TEMPLATE_DIR", None)
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); '
                        f'status_json() {{ cat "{st}"; }}; HEALTH_POLL_S=0; HEALTH_TIMEOUT_S=0; {body}'],
                       capture_output=True, text=True, env=env)
    curl = (bindir / "curl.log").read_text() if (bindir / "curl.log").exists() else ""
    log = (k / "update.log").read_text() if (k / "update.log").exists() else ""
    return r, curl, log


@pytest.mark.parametrize("config", ["", "KIOSK_INSTALLER_REF=\n", "KIOSK_INSTALLER_REF=main\n"])
def test_helper_ref_is_the_running_images_revision_label(tmp_path, config):
    r, _, _ = _label_run(tmp_path, {"sha256:old": SHA_B}, body='installer_ref', config=config)
    assert r.stdout == SHA_B
    assert f"the running image's revision label ({SHA_B})" in r.stderr
    assert f"image inspect --format {REVISION_FMT} sha256:old" in (tmp_path / "ld" / "docker.log").read_text()


def test_helper_refresh_downloads_from_the_revision(tmp_path):
    r, curl, _ = _label_run(tmp_path, {"sha256:old": SHA_B}, body='refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout
    assert f"/BaseCampV3/{SHA_B}/kiosk_laptop/installer/hostnet.sh" in curl
    assert f"/{SHA_B}/kiosk_laptop/installer/launch.sh" in curl
    assert "/main/" not in curl
    assert f"Refreshing helper scripts (ref {SHA_B})" in r.stdout


@pytest.mark.parametrize("label", [
    None,                                         # built before this change: no label at all
    "",                                           # a local build (KIOSK_REVISION left empty)
    "a" * 39, "a" * 41, "A" * 40,                 # wrong length, uppercase
    "g" * 40, "main", "0123456789abcdef0123456789abcdef0123456;",
])
def test_helper_ref_falls_back_to_main_without_a_valid_label(tmp_path, label):
    labels = {} if label is None else {"sha256:old": label}
    r, _, _ = _label_run(tmp_path, labels, body='installer_ref')
    assert r.stdout == "main"
    assert "no usable revision label" in r.stderr and "using main" in r.stderr


def test_helper_ref_is_main_when_no_kiosk_container_runs(tmp_path):
    r, _, _ = _label_run(tmp_path, {"sha256:old": SHA_B}, body='installer_ref', running="")
    assert r.stdout == "main" and "using main" in r.stderr


def test_helper_ref_reads_the_containers_labels_when_the_image_cant_be_inspected(tmp_path):
    # Docker Desktop's containerd store can't find an image by ID once no name is left.
    r, _, _ = _label_run(tmp_path, {"sha256:old": SHA_B}, body='installer_ref', no_image_inspect=True)
    assert r.stdout == SHA_B


@pytest.mark.parametrize("pinned", ["feature-x", "release/1.2", SHA_A])
def test_a_pinned_installer_ref_beats_the_label(tmp_path, pinned):
    r, _, _ = _label_run(tmp_path, {"sha256:old": SHA_B}, body='installer_ref',
                         config=f"KIOSK_INSTALLER_REF={pinned}\n")
    assert r.stdout == pinned
    assert f"pinned by KIOSK_INSTALLER_REF in config.env ({pinned})" in r.stderr
    calls = tmp_path / "ld" / "docker.log"
    assert not calls.exists() or "Labels" not in calls.read_text()   # the label isn't even read


def test_a_40_hex_ref_passes_validation(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    (k / "config.env").write_text(f"KIOSK_INSTALLER_REF={SHA_B}\n")
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k)}
    out = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=(false); installer_ref'],
                         capture_output=True, text=True, env=env)
    assert out.stdout == SHA_B and "Ignoring" not in out.stderr


def test_the_refresh_follows_the_image_the_update_just_started(tmp_path):
    r, curl, log = _label_run(tmp_path, {"sha256:old": SHA_A, "sha256:new": SHA_B})
    assert "rc=0" in r.stdout, log
    assert (tmp_path / "ld" / "running").read_text().strip() == "sha256:new"
    assert f"/{SHA_B}/kiosk_laptop/installer/hostnet.sh" in curl and SHA_A not in curl
    assert log.index("updated to sha256:new") < log.index(f"Refreshing helper scripts (ref {SHA_B})")


def test_the_refresh_follows_the_image_a_rollback_put_back(tmp_path):
    r, curl, log = _label_run(tmp_path, {"sha256:old": SHA_A, "sha256:new": SHA_B}, bad=True)
    assert "rc=1" in r.stdout, log
    assert (tmp_path / "ld" / "running").read_text().strip() == "sha256:old"
    assert f"/{SHA_A}/kiosk_laptop/installer/hostnet.sh" in curl and SHA_B not in curl
    assert log.index("rolled back to sha256:old") < log.index(f"Refreshing helper scripts (ref {SHA_A})")


# ── helpers from the running kiosk container's /opt/kiosk-installer ──
from conftest import docker_calls, image_files, installer_docker  # noqa: E402

# The helpers come out of the running container's IMAGE (by its ID, through a
# stopped copy), never out of the container itself.
CREATE_CALL = "create --pull never sha256:old"
CP_CALL = "cp cid123:/opt/kiosk-installer/. -"
CONTAINER_CP = "cp serversherpa-kiosk-edge-1:"
REFRESHED = ("launch.sh", "kiosk_session.py", "setup.sh", "install.sh", "update.sh", "hostnet.sh")


def _from_image(tmp_path, files, config="", body='OS=Linux; refresh_helpers; echo rc=$?', installed=None,
                label=SHA_B):
    """update.sh against a container whose /opt/kiosk-installer holds FILES
    (None = no folder), no KIOSK_TEMPLATE_DIR, curl stubbed. Returns
    (CompletedProcess, KIOSK_DIR, curl.log text)."""
    k = tmp_path / "k"; k.mkdir()
    for name, text in (installed if installed is not None else
                       {n: f"#!/usr/bin/env bash\necho old-{n}\n" for n in ("launch.sh", "hostnet.sh", "update.sh")}).items():
        (k / name).write_text(text); (k / name).chmod(0o755)
    (k / "docker-compose.yml").write_text("rendered compose\n")
    if config:
        (k / "config.env").write_text(config)
    extra = ('case "$*" in *"{{.Image}}"*) echo sha256:old ;; '
             f'*Labels*) echo "{label}" ;; esac\n')
    fake = installer_docker(tmp_path, files, extra=extra)
    bindir = _curl_stub(tmp_path)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "TMPDIR": str(tmp_path),
           "PATH": f"{bindir}:{os.environ['PATH']}"}
    env.pop("KIOSK_TEMPLATE_DIR", None)
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); HOSTNET_LIMIT_S=5; {body}'],
                       capture_output=True, text=True, env=env, timeout=30)
    curl = (bindir / "curl.log").read_text() if (bindir / "curl.log").exists() else ""
    return r, k, curl


def test_helpers_come_from_the_running_container_including_update_sh(tmp_path):
    files = image_files("img")
    files["hostnet.sh"] = "#!/usr/bin/env bash\necho ran >> \"$(dirname \"$0\")/ran.txt\"\n"
    r, k, curl = _from_image(tmp_path, files, body='OS=Linux; refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout, r.stdout + r.stderr
    assert curl == ""                                                  # nothing downloaded
    calls = docker_calls(tmp_path)
    assert calls.index(CREATE_CALL) < calls.index(CP_CALL) < calls.index("rm -f cid123")
    assert not any(c.startswith(CONTAINER_CP) for c in calls)
    assert "Refreshing helper scripts from the running kiosk image (/opt/kiosk-installer)" in r.stdout
    for name in REFRESHED:
        assert (k / name).read_text() == files[name], name
        assert oct((k / name).stat().st_mode & 0o777) == "0o755", name
        assert f"{name}: refreshed" in r.stdout
    assert (k / "ran.txt").read_text() == "ran\n"                      # the new hostnet.sh ran once
    assert (k / "docker-compose.yml").read_text() == "rendered compose\n"   # never re-rendered here
    assert not [p for p in k.iterdir() if p.name.startswith(".")]      # no temp files left
    assert not [p for p in tmp_path.iterdir() if p.name.startswith("kiosk-installer")]   # extraction removed


def test_update_sh_is_replaced_by_a_rename_not_rewritten(tmp_path):
    k_inode_file = tmp_path / "ino"
    body = (f'OS=Linux; ls -i "$KIOSK_DIR/update.sh" | awk \'{{print $1}}\' > "{k_inode_file}"; '
            'refresh_helpers; echo rc=$?')
    r, k, _ = _from_image(tmp_path, image_files("img"), body=body)
    assert "update.sh: refreshed" in r.stdout
    assert int(k_inode_file.read_text()) != (k / "update.sh").stat().st_ino


def test_a_file_from_the_image_that_fails_bash_n_is_not_installed(tmp_path):
    files = image_files("img")
    files["update.sh"] = "#!/usr/bin/env bash\nif then fi (\n"
    files["setup.sh"] = "#!/usr/bin/env bash\ncase x in\n"
    r, k, _ = _from_image(tmp_path, files)
    assert "rc=0" in r.stdout
    assert (k / "update.sh").read_text() == "#!/usr/bin/env bash\necho old-update.sh\n"
    assert not (k / "setup.sh").exists()
    assert "update.sh: failed (syntax error)" in r.stdout and "setup.sh: failed (syntax error)" in r.stdout
    assert (k / "launch.sh").read_text() == files["launch.sh"]       # the others still come in


def test_a_session_py_from_the_image_that_doesnt_compile_is_not_installed(tmp_path):
    files = image_files("img")
    files["kiosk_session.py"] = "#!/usr/bin/env python3\ndef broken(:\n"
    r, k, _ = _from_image(tmp_path, files)
    assert "kiosk_session.py: failed (syntax error)" in r.stdout and not (k / "kiosk_session.py").exists()
    assert not [p for p in tmp_path.rglob("*.pyc")]                    # the compile check leaves nothing


def test_the_compose_file_is_neither_taken_nor_needed(tmp_path):
    files = image_files("img")
    del files["docker-compose.yml"]
    r, k, curl = _from_image(tmp_path, files)
    assert "rc=0" in r.stdout and curl == ""
    assert "docker-compose.yml" not in r.stdout
    assert (k / "docker-compose.yml").read_text() == "rendered compose\n"
    assert (k / "update.sh").read_text() == files["update.sh"]


def test_files_come_without_the_archives_owner(tmp_path):
    r, k, _ = _from_image(tmp_path, image_files("img"),
                          body='OS=Linux; tar() { echo "tar $*" >> "$KIOSK_DIR/tar.calls"; command tar "$@"; }; '
                               'refresh_helpers; echo rc=$?')
    assert "--no-same-owner" in (k / "tar.calls").read_text()


def test_the_copy_is_removed_when_the_folder_is_missing(tmp_path):
    r, _, curl = _from_image(tmp_path, None)
    calls = docker_calls(tmp_path)
    assert CREATE_CALL in calls and "rm -f cid123" in calls and "/hostnet.sh" in curl


def test_no_running_container_means_github_and_no_copy(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    (k / "hostnet.sh").write_text(OLD_HOSTNET); (k / "launch.sh").write_text(OLD_HOSTNET)
    fake = installer_docker(tmp_path, image_files("img"),
                            extra='case "$*" in *"{{.Image}}"*) echo "No such object" >&2; exit 1 ;; esac\n')
    bindir = _curl_stub(tmp_path)
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "TMPDIR": str(tmp_path),
           "PATH": f"{bindir}:{os.environ['PATH']}"}
    env.pop("KIOSK_TEMPLATE_DIR", None)
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); refresh_helpers; echo rc=$?'],
                       capture_output=True, text=True, env=env)
    assert "rc=0" in r.stdout and "Refreshing helper scripts (ref main)" in r.stdout
    assert not any(c.startswith(("create", "cp")) for c in docker_calls(tmp_path))


def test_session_py_from_the_image_is_skipped_on_macos(tmp_path):
    r, k, _ = _from_image(tmp_path, image_files("img"), body='OS=Darwin; refresh_helpers; echo rc=$?')
    assert "rc=0" in r.stdout and not (k / "kiosk_session.py").exists()


def test_without_the_folder_the_revision_label_github_refresh_runs(tmp_path):
    r, k, curl = _from_image(tmp_path, None)
    assert "rc=0" in r.stdout
    assert CP_CALL in docker_calls(tmp_path) and "rm -f cid123" in docker_calls(tmp_path)
    assert f"Refreshing helper scripts (ref {SHA_B})" in r.stdout
    assert f"/BaseCampV3/{SHA_B}/kiosk_laptop/installer/hostnet.sh" in curl
    assert "update.sh" not in curl and "setup.sh" not in curl and "install.sh" not in curl
    assert (k / "update.sh").read_text() == "#!/usr/bin/env bash\necho old-update.sh\n"


def test_an_incomplete_folder_falls_back_to_github(tmp_path):
    files = image_files("img"); del files["install.sh"]
    r, k, curl = _from_image(tmp_path, files)
    assert f"Refreshing helper scripts (ref {SHA_B})" in r.stdout and "/hostnet.sh" in curl
    assert (k / "update.sh").read_text() == "#!/usr/bin/env bash\necho old-update.sh\n"


@pytest.mark.parametrize("pinned", ["feature-x", "release/1.2"])
def test_a_pinned_ref_uses_github_not_the_image(tmp_path, pinned):
    r, k, curl = _from_image(tmp_path, image_files("img"), config=f"KIOSK_INSTALLER_REF={pinned}\n")
    assert "rc=0" in r.stdout
    assert not any(c.startswith(("create", "cp")) for c in docker_calls(tmp_path))
    assert f"/BaseCampV3/{pinned}/kiosk_laptop/installer/hostnet.sh" in curl
    assert (k / "update.sh").read_text() == "#!/usr/bin/env bash\necho old-update.sh\n"


@pytest.mark.parametrize("config", ["", "KIOSK_INSTALLER_REF=\n", "KIOSK_INSTALLER_REF=main\n"])
def test_main_or_no_ref_uses_the_image(tmp_path, config):
    r, _, curl = _from_image(tmp_path, image_files("img"), config=config)
    assert CREATE_CALL in docker_calls(tmp_path) and curl == "" and "from the running kiosk image" in r.stdout


def test_a_template_folder_still_wins_over_the_image(tmp_path):
    r, k = _helpers(tmp_path, {"hostnet.sh": OLD_HOSTNET, "launch.sh": OLD_HOSTNET},
                    {"hostnet.sh": NEW_HOSTNET, "launch.sh": NEW_HOSTNET})
    assert "rc=0" in r.stdout and "from the running kiosk image" not in r.stdout
    assert (k / "launch.sh").read_text() == NEW_HOSTNET


def test_installer_scripts_are_left_when_the_folder_isnt_writable(tmp_path):
    # macOS: the job runs as the desktop user; the folder and update.sh are root's.
    installed = {"launch.sh": OLD_HOSTNET, "hostnet.sh": OLD_HOSTNET, "update.sh": "#!/usr/bin/env bash\n# old\n"}
    files = image_files("img")
    body = ('OS=Darwin; chmod 555 "$KIOSK_DIR/update.sh"; chmod 555 "$KIOSK_DIR"; '
            'refresh_helpers; echo rc=$?; chmod 755 "$KIOSK_DIR"')
    r, k, _ = _from_image(tmp_path, files, body=body, installed=installed)
    assert "rc=0" in r.stdout
    assert (k / "launch.sh").read_text() == files["launch.sh"]       # in place, as before
    assert (k / "update.sh").read_text() == "#!/usr/bin/env bash\n# old\n"
    assert "setup.sh, install.sh and update.sh: left as they are" in r.stdout
    assert "can't update update.sh" not in r.stdout


def test_the_image_refresh_runs_after_the_image_step(tmp_path):
    k = tmp_path / "k"; k.mkdir()
    for n in ("launch.sh", "hostnet.sh", "update.sh"):
        (k / n).write_text(OLD_HOSTNET)
    fake = installer_docker(tmp_path, image_files("img"), extra='case "$*" in *"{{.Image}}"*) echo sha256:old ;; esac\n')
    st = tmp_path / "status.json"; st.write_text('{"outbox": {"queued": 2, "sending": 0}}')
    env = {**os.environ, "KIOSK_UPDATE_LIB": "1", "KIOSK_DIR": str(k), "TMPDIR": str(tmp_path)}
    env.pop("KIOSK_TEMPLATE_DIR", None)
    r = subprocess.run([BASH, "-c", f'source "{UPDATE_SH}"; DOCKER=("{fake}"); status_json() {{ cat "{st}"; }}; '
                        f'main; echo rc=$?'], capture_output=True, text=True, env=env)
    log = (k / "update.log").read_text()
    assert "rc=0" in r.stdout
    assert log.index("skipped") < log.index("from the running kiosk image") < log.index("update.sh: refreshed")
