"""SS_APPS: which optional apps this environment runs (deploy/stack's
STACK_APPS). Unset or empty means every app is on; "none" means none."""

import pytest

from serversherpa.config import Settings


@pytest.mark.parametrize("raw, apps", [
    ("", []), (" ", []), ("wiki,kiosk", ["wiki", "kiosk"]),
    ("Wiki, LEARN ,", ["wiki", "learn"]), ("none", ["none"]),
])
def test_the_setting_is_split_trimmed_and_lowercased(monkeypatch, raw, apps):
    monkeypatch.setenv("SS_APPS", raw)
    assert Settings().apps == apps


@pytest.mark.parametrize("raw, on", [
    ("", {"wiki": True, "kiosk": True, "learn": True}),
    ("none", {"wiki": False, "kiosk": False, "learn": False}),
    ("kiosk,status", {"wiki": False, "kiosk": True, "learn": False}),
    ("wiki,learn,mailpit", {"wiki": True, "kiosk": False, "learn": True}),
])
def test_app_on(monkeypatch, raw, on):
    monkeypatch.setenv("SS_APPS", raw)
    settings = Settings()
    assert {app: settings.app_on(app) for app in on} == on


async def test_the_status_says_which_apps_run(client, apps_env):
    apps_env("kiosk,status")
    body = (await client.get("/system/status")).json()
    assert body["apps"] == {"wiki": False, "kiosk": True, "learn": False, "devices": False}
    apps_env("")
    body = (await client.get("/system/status")).json()
    assert body["apps"] == {"wiki": True, "kiosk": True, "learn": True, "devices": True}


async def test_devices_flag_follows_ss_apps(client, apps_env):
    apps_env("wiki")
    assert (await client.get("/system/status")).json()["apps"]["devices"] is False
    apps_env("")
    assert (await client.get("/system/status")).json()["apps"]["devices"] is True


def test_learning_on_follows_ss_apps(apps_env):
    from serversherpa.config import learning_on
    apps_env("");                 assert learning_on() is True
    apps_env("wiki,learn");       assert learning_on() is True
    apps_env("wiki,kiosk");       assert learning_on() is False
    apps_env("none");             assert learning_on() is False


def test_learning_off_fixture_turns_only_learning_off(learning_off):
    from serversherpa.config import get_settings, learning_on
    assert learning_on() is False
    assert all(get_settings().app_on(a) for a in ("wiki", "kiosk", "status", "devices", "mailpit"))
