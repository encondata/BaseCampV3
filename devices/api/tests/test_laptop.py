"""GET /laptop/<name>: the laptop kiosk installer files, served publicly,
with kiosk-setup.sh's placeholder lines filled from DEVICES_PUBLIC_URL."""

import logging

import pytest

from serversherpa_devices.api.routes import laptop
from serversherpa_devices.config import get_settings

NAMES = ["kiosk-setup.sh", "install.sh", "update.sh", "hostnet.sh", "launch.sh",
         "kiosk_session.py", "docker-compose.yml"]
TYPES = {"sh": "text/x-shellscript; charset=utf-8",
         "py": "text/x-python; charset=utf-8",
         "yml": "text/yaml; charset=utf-8"}

SETUP = ("#!/usr/bin/env bash\n"
         "echo before\n"
         f"{laptop.BASE_PLACEHOLDER}\n"
         f"{laptop.ENV_PLACEHOLDER}\n"
         "echo after\n")


@pytest.fixture
def settings_env(monkeypatch):
    """Set DEVICES_* values for the app; the settings cache is rebuilt
    after, so later tests see conftest's values again."""
    def set_(**values):
        for key, value in values.items():
            monkeypatch.setenv(f"DEVICES_{key.upper()}", value)
        get_settings.cache_clear()
    yield set_
    monkeypatch.undo()
    get_settings.cache_clear()


@pytest.fixture
def installer_dir(tmp_path, settings_env):
    """A temp installer folder with a small file per name."""
    for filename in laptop.FILES.values():
        (tmp_path / filename).write_text(f"# {filename}\n")
    (tmp_path / "setup.sh").write_text(SETUP)
    settings_env(laptop_installer_dir=str(tmp_path))
    return tmp_path


def _setup_values(body: str) -> tuple[str, str]:
    base = [ln for ln in body.splitlines() if ln.startswith("KIOSK_SERVED_BASE=")]
    env = [ln for ln in body.splitlines() if ln.startswith("KIOSK_SERVED_ENV=")]
    assert len(base) == 1 and len(env) == 1
    return base[0], env[0]


@pytest.mark.parametrize("name", NAMES)
async def test_each_name_is_served_without_sign_in(client, name):
    # `client` sends no Authorization header and no cookies.
    resp = await client.get(f"/laptop/{name}")
    assert resp.status_code == 200
    assert resp.headers["content-type"] == TYPES[name.rsplit(".", 1)[1]]
    assert resp.headers["content-disposition"] == f'attachment; filename="{name}"'
    assert resp.headers["cache-control"] == "no-cache"
    assert resp.headers["x-content-type-options"] == "nosniff"
    assert resp.text


async def test_files_come_from_the_repo_installer(client):
    # The checkout's own kiosk_laptop/installer is the default folder.
    from pathlib import Path
    folder = Path(get_settings().laptop_installer_dir)
    resp = await client.get("/laptop/install.sh")
    assert resp.text == (folder / "install.sh").read_text()
    setup = await client.get("/laptop/kiosk-setup.sh")
    assert laptop.BASE_PLACEHOLDER not in setup.text
    assert "KIOSK_SERVED_BASE='https://devices.test/laptop'" in setup.text


@pytest.mark.parametrize("path", [
    "/laptop/setup.sh",            # the file's own name isn't a served name
    "/laptop/nope.sh",
    "/laptop/tests",
    "/laptop/",
    "/laptop/../install.sh",
    "/laptop/..%2Finstall.sh",
    "/laptop/..%2F..%2Fapi%2Fpyproject.toml",
    "/laptop/%2e%2e%2fsetup.sh",
    "/laptop/install.sh%00",
])
async def test_other_names_are_404(client, path):
    resp = await client.get(path)
    assert resp.status_code == 404


@pytest.mark.parametrize("public_url, base, env", [
    ("https://devices.dev.serversherpa.com", "https://devices.dev.serversherpa.com/laptop", "dev"),
    ("https://devices.serversherpa.com/", "https://devices.serversherpa.com/laptop", "prod"),
    ("https://DEVICES.SERVERSHERPA.COM", "https://DEVICES.SERVERSHERPA.COM/laptop", "prod"),
    ("https://devices.rc.serversherpa.com", "https://devices.rc.serversherpa.com/laptop", ""),
    ("http://localhost:8099", "http://localhost:8099/laptop", ""),
    ("https://devices.serversherpa.com.evil.test", "https://devices.serversherpa.com.evil.test/laptop", ""),
])
async def test_kiosk_setup_placeholders_are_filled(client, installer_dir, settings_env,
                                                   public_url, base, env):
    settings_env(public_url=public_url)
    resp = await client.get("/laptop/kiosk-setup.sh")
    assert resp.status_code == 200
    assert _setup_values(resp.text) == (f"KIOSK_SERVED_BASE='{base}'",
                                        f"KIOSK_SERVED_ENV='{env}'")
    # Everything else is untouched.
    assert resp.text.startswith("#!/usr/bin/env bash\necho before\n")
    assert resp.text.endswith("echo after\n")


@pytest.mark.parametrize("public_url", ["https://devices.test/it's", "https://devices .test",
                                        "https://devices.test/\nrm -rf /", ""])
async def test_unsafe_public_url_gives_no_base(client, installer_dir, settings_env, public_url):
    settings_env(public_url=public_url)
    resp = await client.get("/laptop/kiosk-setup.sh")
    assert resp.status_code == 200
    base, _ = _setup_values(resp.text)
    assert base == "KIOSK_SERVED_BASE=''"


@pytest.mark.parametrize("setup", [
    "echo no placeholders\n",
    f"{laptop.BASE_PLACEHOLDER}\n",                                   # env line missing
    f"{laptop.BASE_PLACEHOLDER}\n{laptop.BASE_PLACEHOLDER}\n{laptop.ENV_PLACEHOLDER}\n",
])
async def test_missing_or_repeated_placeholder_is_500(client, installer_dir, setup, caplog):
    (installer_dir / "setup.sh").write_text(setup)
    with caplog.at_level(logging.ERROR, logger=laptop.__name__):
        resp = await client.get("/laptop/kiosk-setup.sh")
    assert resp.status_code == 500
    assert "KIOSK_SERVED" not in resp.text
    assert any("kiosk-setup.sh" in r.getMessage() for r in caplog.records)


async def test_missing_file_is_404(client, installer_dir):
    (installer_dir / "update.sh").unlink()
    assert (await client.get("/laptop/update.sh")).status_code == 404
    assert (await client.get("/laptop/install.sh")).status_code == 200


async def test_missing_folder_is_404_and_the_app_starts(client, tmp_path, settings_env):
    settings_env(laptop_installer_dir=str(tmp_path / "gone"))
    for name in NAMES:
        assert (await client.get(f"/laptop/{name}")).status_code == 404
    assert (await client.get("/healthz")).status_code == 200


def test_laptop_is_never_answered_by_the_spa():
    from serversherpa_devices.api import app
    assert "laptop" in app._NOT_SPA
