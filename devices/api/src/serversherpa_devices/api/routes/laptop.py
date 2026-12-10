"""The laptop kiosk installer, served publicly at /laptop/<name> so a person
can download kiosk-setup.sh from the Devices page, and the installer can
fetch its companion files from this same server.

Only the names in FILES are served, each mapped to a fixed file in the
installer folder (settings.laptop_installer_dir); a path is never built from
the request. Files are read on every request (they are small), so an edit in
a dev checkout is picked up at once.

kiosk-setup.sh is setup.sh with its two placeholder lines filled in: the
address the files are served from and the environment this server belongs
to. A public_url carrying quotes, spaces or control characters can't be put
in a single-quoted shell value safely, so it is treated as no base at all
(logged); setup.sh then falls back to its own default."""

import logging
import re
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter
from fastapi.responses import PlainTextResponse, Response

from serversherpa_devices.config import get_settings

log = logging.getLogger(__name__)

public_router = APIRouter(tags=["laptop"], include_in_schema=False)

# Served name -> file in the installer folder.
FILES: dict[str, str] = {
    "kiosk-setup.sh": "setup.sh",
    "install.sh": "install.sh",
    "update.sh": "update.sh",
    "hostnet.sh": "hostnet.sh",
    "launch.sh": "launch.sh",
    "kiosk_session.py": "kiosk_session.py",
    "docker-compose.yml": "docker-compose.yml",
}

_TYPES = {
    ".sh": "text/x-shellscript; charset=utf-8",
    ".py": "text/x-python; charset=utf-8",
    ".yml": "text/yaml; charset=utf-8",
}

# The Devices hosts that name an environment; any other host suggests none.
_ENV_BY_HOST = {
    "devices.dev.serversherpa.com": "dev",
    "devices.serversherpa.com": "prod",
}

BASE_PLACEHOLDER = "KIOSK_SERVED_BASE=''   # filled in by the Devices server"
ENV_PLACEHOLDER = "KIOSK_SERVED_ENV=''    # filled in by the Devices server"

# Anything setup.sh's installer_base_ok would refuse, or that would break
# out of a single-quoted shell value.
_UNSAFE = re.compile(r"[\"'\s\x00-\x1f\x7f]")


class PlaceholderError(Exception):
    """setup.sh doesn't hold a placeholder line exactly once."""


def served_base(public_url: str) -> str:
    """<public_url>/laptop, or "" when public_url is unsafe to embed."""
    url = public_url.strip().rstrip("/")
    if not url or _UNSAFE.search(url):
        log.warning("laptop installer: DEVICES_PUBLIC_URL is empty or holds quotes, "
                    "spaces or control characters; kiosk-setup.sh gets no served base")
        return ""
    return f"{url}/laptop"


def served_env(public_url: str) -> str:
    """dev or prod from the public_url's host, else ""."""
    try:
        host = (urlsplit(public_url.strip()).hostname or "").lower()
    except ValueError:
        return ""
    return _ENV_BY_HOST.get(host, "")


def _replace_line(lines: list[str], placeholder: str, value: str) -> None:
    found = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == placeholder]
    if len(found) != 1:
        raise PlaceholderError(f"{placeholder.split('=')[0]} found {len(found)} times")
    i = found[0]
    ending = lines[i][len(lines[i].rstrip("\r\n")):]
    name = placeholder.split("=", 1)[0]
    lines[i] = f"{name}='{value}'{ending}"


def render_setup(text: str, public_url: str) -> str:
    """setup.sh with both placeholder lines filled; PlaceholderError when
    either isn't there exactly once."""
    lines = text.splitlines(keepends=True)
    _replace_line(lines, BASE_PLACEHOLDER, served_base(public_url))
    _replace_line(lines, ENV_PLACEHOLDER, served_env(public_url))
    return "".join(lines)


def _not_found() -> PlainTextResponse:
    return PlainTextResponse("Not found.", status_code=404,
                             headers={"Cache-Control": "no-cache"})


@public_router.get("/laptop/{name}")
async def laptop_file(name: str) -> Response:
    filename = FILES.get(name)
    if filename is None:
        return _not_found()
    settings = get_settings()
    path = Path(settings.laptop_installer_dir) / filename
    try:
        body = path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError, IsADirectoryError):
        log.warning("laptop installer: %s is missing from %s", filename,
                    settings.laptop_installer_dir)
        return _not_found()
    if name == "kiosk-setup.sh":
        try:
            body = render_setup(body, settings.public_url)
        except PlaceholderError as exc:
            log.error("laptop installer: can't serve kiosk-setup.sh: setup.sh placeholder "
                      "%s (expected exactly once)", exc)
            return PlainTextResponse("The installer is unavailable right now.",
                                     status_code=500, headers={"Cache-Control": "no-cache"})
    return Response(body, media_type=_TYPES[Path(name).suffix], headers={
        "Content-Disposition": f'attachment; filename="{name}"',
        "Cache-Control": "no-cache",
        "X-Content-Type-Options": "nosniff",
    })
