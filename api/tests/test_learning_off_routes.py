"""With Learning off, every Learning route answers exactly like an unknown
path of the same shape: an app built with Learning off leaves the Learning
routers out, and an app built while Learning was on 404s them through the
routers' dependency. With Learning on, the routes still answer.
Spec: docs/superpowers/specs/2026-12-06-learning-module-switch-design.md"""
import re
import uuid

import pytest

from serversherpa.api.app import create_app
from tests.conftest import LEARNING_OFF_APPS
from tests.wiki_helpers import login_as

# Computed once at import, while conftest's SS_APPS="" (every app on) is in
# force: every (METHOD, path) whose path mentions learn.
ROUTES = sorted((m.upper(), p) for p, ops in create_app().openapi()["paths"].items()
                if "learn" in p for m in ops)

_BODY_METHODS = ("POST", "PUT", "PATCH")


def _url(path: str) -> str:
    """The path with every {param} filled with a fresh uuid."""
    return re.sub(r"\{[^}]+\}", lambda _m: str(uuid.uuid4()), path)


def _sibling(url: str) -> str:
    """The same url with its last segment swapped for an unknown one."""
    return url.rsplit("/", 1)[0] + "/zz-" + uuid.uuid4().hex[:8]


async def _answer(client, method: str, url: str, headers: dict):
    r = await client.request(method, url, headers=headers,
                             json={} if method in _BODY_METHODS else None)
    return r.status_code, r.headers.get("content-type"), r.content


def test_the_route_list_is_complete():
    assert len(ROUTES) >= 65
    assert ("PUT", "/system/learning") in ROUTES
    for p in ("/kiosk/station/timeclock/learning-link", "/kiosk/station/timeclock/learning-override",
              "/kiosk/timeclock/learning-link", "/kiosk/timeclock/learning-override"):
        assert ("POST", p) in ROUTES


def test_an_app_built_with_learning_off_lists_no_learning_route(learning_off):
    assert [p for p in create_app().openapi()["paths"] if "learn" in p] == []


@pytest.mark.parametrize("method,path", ROUTES)
@pytest.mark.parametrize("signed_in", [False, True])
async def test_each_learning_route_answers_like_an_unknown_sibling(
        learning_off, client, db, method, path, signed_in):
    headers = (await login_as(client, db, roles=("admin",)))[0] if signed_in else {}
    url = _url(path)
    assert await _answer(client, method, url, headers) == await _answer(
        client, method, _sibling(url), headers)


async def test_a_running_app_404s_learning_routes_once_learning_is_off(client, db, apps_env):
    headers, _ = await login_as(client, db, roles=("admin",))   # client was built with Learning on
    apps_env(LEARNING_OFF_APPS)
    for method, path in ROUTES:
        r = await client.request(method, _url(path), headers=headers,
                                 json={} if method in _BODY_METHODS else None)
        assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), (method, path)


async def test_with_learning_on_the_routes_still_answer(client):
    assert (await client.get("/learning/rules")).status_code == 401
