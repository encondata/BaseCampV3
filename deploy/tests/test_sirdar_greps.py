"""Sirdar's playbooks grep a checkout's ss-stack to tell what it can do (the
learning site and the Devices app; hiding Learning when it's off; the data, hba,
admin and seed commands). Each grep must still find its line in this ss-stack,
or Sirdar treats this checkout as an older one and quietly drops the feature
(or, with Learning off, refuses to deploy it).

This is a twin of the grep checks in sirdar/api/tests/test_deploy_stack_drift.py
(deploy/tests can't import Sirdar): change both together. PyYAML comes with
the api's uvicorn[standard] dependency."""
from __future__ import annotations

import subprocess

import pytest
import yaml

from conftest import REPO, SS_STACK

PLAYBOOKS = REPO / "sirdar" / "api" / "src" / "sirdar_api" / "deploy" / "ansible"
SS_STACK_ARG = "{{ ss_stack }}"
MODULES = ("command", "shell", "raw", "action", "local_action")
ODD_MESSAGE = ("grep ss-stack as argv: [grep, ..., \"{{ ss_stack }}\"], and keep other greps out "
               "of tasks that mention ss-stack:\n")


def _scan_stack_greps() -> tuple[list[tuple[str, str, list[str]]], list[str]]:
    """(playbook, task name, argv) for every task, tasks/ included, whose argv
    greps "{{ ss_stack }}", and the names of any task that runs grep on
    ss-stack in a form these tests can't run (free-form, cmd:, shell, raw,
    action strings)."""
    found: list[tuple[str, str, list[str]]] = []
    odd: list[str] = []

    def walk(node, playbook: str) -> None:
        if isinstance(node, dict):
            for key, module in node.items():
                # PyYAML loads keys like 80: or on: as int or bool: never a module.
                if not isinstance(key, str) or key.rsplit(".", 1)[-1] not in MODULES:
                    continue
                if module is None or isinstance(module, dict):
                    # argv can also sit in the task's args:
                    args = node.get("args")
                    module = {**(args if isinstance(args, dict) else {}), **(module or {})}
                argv = module.get("argv") if isinstance(module, dict) else None
                text = str(module)
                if argv and argv[0] == "grep" and argv[-1] == SS_STACK_ARG:
                    found.append((playbook, node.get("name"), argv))
                elif "grep" in text and ("ss_stack" in text or "ss-stack" in text):
                    odd.append(f"{playbook}: {node.get('name')!r} ({key})")
            node = list(node.values())
        if isinstance(node, list):
            for item in node:
                walk(item, playbook)

    for path in sorted([*PLAYBOOKS.rglob("*.yml"), *PLAYBOOKS.rglob("*.yaml")]):
        walk(yaml.safe_load(path.read_text()), path.relative_to(PLAYBOOKS).as_posix())
    return found, odd


GREPS, ODD = _scan_stack_greps()


def test_the_learn_devices_and_command_greps_are_all_found():
    for app in ("learn", "devices"):
        assert {p for p, _, argv in GREPS if app in argv[-2]} == {"render.yml", "slot_smoke.yml"}
    for playbook, command in (("data.yml", "data"), ("dump.yml", "hba"),
                              ("first_admin.yml", "admin"), ("seed.yml", "seed")):
        assert any(p == playbook and f"{command})" in argv[-2] for p, _, argv in GREPS), playbook
    assert {p for p, _, argv in GREPS if "LEARNING_STRIP" in argv[-2]} == {"render.yml",
                                                                           "slot_smoke.yml"}


def test_every_ss_stack_grep_is_one_these_tests_can_run():
    assert not ODD, ODD_MESSAGE + "\n".join(ODD)


@pytest.mark.parametrize("app", ["learn", "devices"])
def test_render_and_slot_smoke_ask_the_same_question(app):
    asked: dict[str, list[list[str]]] = {}
    for playbook, _, argv in GREPS:
        if app in argv[-2]:
            asked.setdefault(playbook, []).append(argv)
    assert sorted(asked) == ["render.yml", "slot_smoke.yml"]
    assert len(asked["render.yml"]) == len(asked["slot_smoke.yml"]) == 1, asked
    assert asked["render.yml"] == asked["slot_smoke.yml"]


@pytest.mark.parametrize("playbook, name, argv", GREPS, ids=[p for p, _, _ in GREPS])
def test_each_sirdar_grep_finds_its_line(playbook, name, argv):
    rc = subprocess.run([*argv[:-1], str(SS_STACK)], check=False).returncode
    assert rc == 0, f"{playbook}: {name!r} greps ss-stack for {argv[-2]!r} and finds nothing"


# The lines 79674823f through efefc975a's merge know devices by (its case
# line, then OPTIONAL_APPS), verbatim. Those commits run devices with the
# main Spaces key and no data VM pg_hba.conf lines, so Sirdar treats them as
# predating it: the devices grep must not find them.
OLDER_DEVICES_LINES = ("      wiki|kiosk|learn|status|devices|mailpit) ;;\n",
                       "OPTIONAL_APPS=(wiki kiosk learn status devices mailpit)\n")


def test_the_devices_grep_finds_only_the_devices_db_line():
    (argv,) = {tuple(argv) for _, _, argv in GREPS if "devices" in argv[-2]}
    found = subprocess.run(["grep", "-E", argv[-2], str(SS_STACK)], check=False,
                           capture_output=True, text=True).stdout.splitlines()
    assert found == ["DEVICES_DB=serversherpa_devices"]
    for line in OLDER_DEVICES_LINES:
        rc = subprocess.run(["grep", "-qE", argv[-2]], input=line, text=True,
                            check=False).returncode
        assert rc == 1, line


# The lines the frozen older ss-stacks in sirdar/api/tests/test_deploy_playbooks.py
# are known by (the case lines, the OPTIONAL_APPS list, the DEVICES_DB line),
# verbatim. None of those commits hides Learning, so the Learning-off grep
# must not find them.
OLDER_STACK_LINES = ("      wiki|kiosk|status|mailpit) ;;\n",
                     "      wiki|kiosk|learn|status|mailpit) ;;\n",
                     *OLDER_DEVICES_LINES,
                     "DEVICES_DB=serversherpa_devices\n")


def test_the_learning_off_grep_is_render_s_and_slot_smoke_s_and_finds_only_its_marker():
    marker = [(p, argv) for p, _, argv in GREPS if "LEARNING_STRIP" in argv[-2]]
    assert [p for p, _ in marker] == ["render.yml", "slot_smoke.yml"]
    assert marker[0][1] == marker[1][1], marker
    argv = marker[0][1]
    found = subprocess.run(["grep", "-E", argv[-2], str(SS_STACK)], check=False,
                           capture_output=True, text=True).stdout.splitlines()
    assert found == ["LEARNING_STRIP=learning-strip"]
    for line in OLDER_STACK_LINES:
        rc = subprocess.run(["grep", "-qE", argv[-2]], input=line, text=True,
                            check=False).returncode
        assert rc == 1, line
