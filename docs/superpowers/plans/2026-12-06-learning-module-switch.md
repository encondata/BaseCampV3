# Learning Module Switch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** When an environment is deployed with Learning off (Sirdar's `learn` app), Learning shows nowhere, sends nothing, and any Learning data a restored copy brings in is deleted before the app starts. With Learning on, nothing changes.

**Architecture:** One runtime switch, `learning_on()`, read from the existing `SS_APPS` setting. Every place that shows or runs Learning checks it: the API (routes, shared hooks, notifications, email, access, reports), the portal (through `/system/status`), and a new `learning-strip` one-off that `ss-stack up` runs after `migrate`. Sirdar locks Learning on once a deploy has started it, refuses older code for an environment without Learning, and offers starter content on the Update that turns Learning on.

**Tech Stack:** FastAPI + SQLAlchemy async + Postgres + typer CLI (API), React + Vitest (portal, Sirdar web), bash + docker compose (`ss-stack`), Ansible playbooks + FastAPI + alembic (Sirdar API).

**Spec:** `docs/superpowers/specs/2026-12-06-learning-module-switch-design.md`. Read it before any task. Where this plan and the spec differ, the plan's "Calls made while planning" section says why. Those calls come from reading the code.

## Global Constraints

- **The switch:**
  - "Learning off" means `SS_APPS` is non-empty and doesn't list `learn`.
  - An empty `SS_APPS` means every app is on, Learning included.
  - Never cache `learning_on()` or any list filtered by it at import time. Tests change `SS_APPS` and call `get_settings.cache_clear()`.
- With Learning on, every existing behavior and API shape stays the same. Existing tests keep passing. The only exceptions are the pins this plan names.
- **Copy:** American English, plain words. These strings are fixed exactly:
  - Needs-wiki (`ss-stack`, Sirdar web `LEARN_NEEDS_WIKI`, `MESSAGES.learn_needs_wiki`): `Learning needs the wiki: turn the wiki on, or turn Learning off.`
  - Sirdar wiki-off note under the switches: `Learning needs the wiki, so it is off while the wiki is.`
  - Sirdar `LEARN_HINT`: `Learning covers the portal's Learning pages, the learner site, Learning emails and the kiosk's training step. It can be turned on later, but once a deploy starts it, it stays on.`
  - Sirdar `LEARN_LOCKED_NOTE`: `Learning has been deployed here, so it stays on, and so does the wiki it needs.`
  - Sirdar `MESSAGES.learning_locked`: `Learning has been deployed on this environment, so it can't be turned off, and neither can the wiki.`
  - Sirdar `MESSAGES.seed_content_not_allowed`: `Starter content can be seeded only by the first deploy of an environment that starts empty, or by the Update that turns Learning on.`
  - Sirdar Update dialog seed hint: `Learning is new on this environment. Seeding loads Learning's sample documents and an "Everyone" rule that gives the sample training to everyone added to an initiative from now on. It also reloads the label builder's stock fonts and templates, putting back any that were deleted.`
  - render.yml refusal: `Learning is off, and this commit predates hiding it: it would still show Learning and send its emails. Deploy a newer commit.`
  - `ss-stack seed --learning` with Learning off: `Learning is off (STACK_APPS leaves out learn): run seed without --learning, or turn Learning on.`
  - `ss-stack up` when the strip fails: `the Learning strip failed (see above), so nothing more starts`
  - `serversherpa learning-seed` with Learning off: `Learning is off for this environment (SS_APPS leaves out learn), so there is nothing to seed.`
  - `serversherpa learning-strip`:
    - with Learning on: `Learning is on for this environment, so nothing was removed.`
    - when the record names this environment: `This environment ran Learning, so its Learning data stays. Turn Learning back on in Sirdar.`
    - on failure: `Couldn't remove the Learning data ({ExceptionClassName}). Nothing was deleted.`
    - with nothing to remove: `No Learning data to remove.`
    - after removing data: `Learning data removed:`, then one line per non-zero count as `  {table}: {n}`, then `Stored files queued for deletion: {n}`
  - Wiki reserved key: `{"detail": {"code": "key_reserved", "message": "That key is reserved. Choose another."}}`, status 422.
- **Repository rules:**
  - Never commit `api/src/serversherpa/_dev_reload.py`. Test runs can rewrite it.
  - Run every test suite in the FOREGROUND with a 600000 ms timeout. Never background a suite.
  - Never run the strip against the dev database (`serversherpa`).
  - Use `SS_TEST_DB=serversherpa_test_learnoff` for API tests, and `SIRDAR_TEST_DB=sirdar_test_lm` for Sirdar tests.
  - macOS report and PDF tests need `DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib`.
- **Worktree setup.** Do this once, before Task 1, in the execution worktree:
  - Settings file: symlink the worktree root's `.env` to the main checkout's (`ln -s /Users/jrh1812/Developer/BaseCampV3/.env <worktree>/.env`). It is gitignored; never commit it. The API's `Settings` reads `<worktree>/.env`, and without it every API test errors at collection. It doesn't set `SS_APPS`, so Learning is on unless a test turns it off.
  - API: symlink `api/.venv` to the main checkout's `api/.venv`. Run every API command from `api/` with `PYTHONPATH=src`, so the worktree's code is imported, not main's. Check it with `PYTHONPATH=src .venv/bin/python -c "import serversherpa; print(serversherpa.__file__); from serversherpa.config import Settings; Settings()"`, which must print a path inside the worktree and raise nothing.
  - Portal and kiosk: if `portal/node_modules` or `kiosk/node_modules` is missing, symlink it to main's. Never run `npm install` into a symlinked `node_modules`.
  - Sirdar web: run `npm --prefix sirdar/web ci`. It gets its own `node_modules`.
  - Sirdar's database must be up before any Sirdar test. Use the main checkout's compose file by its absolute path, so the existing `basecampv3` project's container is reused: `docker compose -f /Users/jrh1812/Developer/BaseCampV3/docker-compose.dev.yml up -d sirdar-db` (port 5434). Don't start it from the worktree's copy: that makes a second compose project that fights over the port. Never stop the main stack's containers.
  - Sirdar API, from `sirdar/api`:
    - Make the alembic shim: `mkdir -p .venv/bin && printf '#!/bin/sh\nexec /Users/jrh1812/Developer/BaseCampV3/.claude/worktrees/sirdar/sirdar/api/.venv/bin/python -m alembic "$@"\n' > .venv/bin/alembic && chmod +x .venv/bin/alembic`. This file is ignored; don't commit it.
    - Run tests as `SIRDAR_TEST_DB=sirdar_test_lm PYTHONPATH=src /Users/jrh1812/Developer/BaseCampV3/.claude/worktrees/sirdar/sirdar/api/.venv/bin/python -m pytest -q <files>`.
  - Deploy tests run from the worktree root, never the main checkout, because `-c deploy/pytest.ini` resolves against the current folder, and from the main checkout the run tests main's `deploy/` and `ss-stack`, not the branch's: `cd <worktree> && PYTHONPATH=api/src api/.venv/bin/python -m pytest -c deploy/pytest.ini -q <files>`. `api/.venv` is the symlink to main's venv, whose editable install points at main's `api/src`, so `PYTHONPATH=api/src` is what makes `from serversherpa ...` in the deploy tests import the branch's code.
  - **Lint.** Main already has about 1,300 ruff findings, so `ruff check src tests` never comes back clean. The rule: new files are ruff-clean, and no modified `.py` file has more findings than it has on main. Compare from `api/` with `for f in $(git diff --name-only main...HEAD -- src tests | grep '\.py$' | sed 's#^api/##'); do a=$(.venv/bin/ruff check -q $f | grep -c ':'); b=$(git show main:api/$f 2>/dev/null | .venv/bin/ruff check -q --stdin-filename $f - | grep -c ':'); echo "$f $b -> $a"; done`. Fix any finding on a line this branch added or changed; leave existing findings alone.
- **Order:**
  - Task 10 adds the `LEARNING_STRIP=` marker line to `ss-stack`. Sirdar reads that line as "this checkout hides Learning". It must not land before Tasks 1–9.
  - Task 12 depends on Task 10, and Task 13 depends on Task 11.

## Calls made while planning

These settle what the code showed and the spec didn't. Each one is reflected in the tasks.

1. **API routes.**
   - With Learning off, `create_app()` leaves out the Learning routers. That covers `/learning`, `/learn`, `/system/learning` and the four kiosk Learning routes. To make that possible, the last two groups move onto their own small routers.
   - A router dependency also answers `404 {"detail":"Not Found"}` for an app built while Learning was on.
   - Leaving the routers out matters for two reasons:
     - Routing answers some requests before any dependency runs, with 405, 307 or 422. Without the routers, each Learning path answers exactly like an unknown path of the same shape.
     - `/docs`, which is served outside production, lists no Learning routes.
2. **Reports.** With Learning off, the Learning compliance definition answers the same as an unknown definition id (`404 {"detail":{"code":"definition_not_found"}}`). That covers runs, clone, edit and delete. Runs of that type are left out of run lists.
3. **Notification groups.** Migration 0113 removed their categories, and the three Learning kinds can't be watched. So nothing about groups changes. A stored personal `learning` switch is dropped silently, the same way unknown categories are today, not refused.
4. **Dropped email leaves no log row.**
   - `enqueue` returns `None` for Learning mail when Learning is off.
   - The delivery worker marks an already-queued Learning row `skipped` with `skip_reason='learning_off'`.
   - Neither writes a delivery-log row, so the Delivery log never shows a Learning entry.
5. **Hidden access stays stored.** Every write that replaces a set (role matrix, overrides, a person's roles, copy access, wiki space and page grants) keeps the hidden `learning` grants and `learning_admin` role it can't see. Hidden roles are also left out of per-person role lists, session roles and the wiki's role picker. `set_roles` refuses a hidden role name (422 `unknown_role`), whether the person holds it or not. Demote to worker still removes everything, `learning_admin` included, and its audit row records every removal. Cloning a role copies its hidden grants, so a role cloned while Learning is off keeps them. A hidden role is inert everywhere while Learning is off: the resolver, the wiki grant matcher, wiki review approvers, the 2FA policy and its recipients, approver lists, plan staff, badges and the workers export all leave it out, and `perms.learning` is left out of sign-in and `/auth/me`. The audit views (GET /audit, a person's activity) hide the hidden names while Learning is off; the stored rows don't change.
6. **The portal hides Learning until it knows.** In the portal, Learning counts as on only once `/system/status` says `apps.learn: true`. That means:
   - Nothing about Learning flashes before the status arrives.
   - If the status can't be fetched, Learning stays hidden.
   - Wiki, Kiosk and Devices keep today's rule.
   - The check sits at each place outside the Learning pages, not inside `useLearningAccess`. A guard test makes sure every such place has it.
7. **The strip's stored files.**
   - The strip doesn't touch object storage itself. In the same transaction as the deletes, it queues one wiki `purge` job for every collected key: wiki file versions, previews, page assets, export files and report files.
   - The wiki worker deletes the files once the app is running. It already deletes only keys no remaining row uses.
   - On a brand-new environment, storage isn't reachable at Start services anyway. With the wiki off, the job waits forever and the files stay unreachable (an accepted limit).
8. **What else the strip removes:**
   - `notification_log` rows: the Delivery log is that table.
   - `notification_held` rows in the `learning` category.
   - Summary emails not yet sent (queued or sending) that bundle Learning items. Sent ones stay.
   - The `system_config` `learning` section, so the code defaults apply.
   - The `learning_override_id` and `learning_override_rejected` keys inside `kiosk_clock_in` audit rows. The rows themselves stay.
   - Personal `notif.switches.learning`.
9. **What the strip keeps:**
   - Company notification defaults (hidden by the API).
   - Sent summary emails that bundled Learning items with others.
   - `wiki_search_log`.
   - Process logs.
   - Audit rows it can't tie to Learning, such as a page purged earlier.
10. **The strip refuses the copy if a Learning wiki node has a child in another space.** Such a node would cascade-delete content outside Learning. The strip rolls back and exits with a failure.
11. **The "ran Learning" record:**
    - It is `system_config` section `learning_ran`, holding `{"api_base_urls": [...]}` with each URL normalized (`strip().rstrip("/").lower()`).
    - Every API start with Learning on writes it. So does every notification-worker Learning sweep, so a revert can't leave it missing for long.
    - Writing it never blocks start-up.
12. **Sirdar lock:**
    - It is set when step `up` succeeds with `learn` in the apps, in every plan that has `up`: Update, Reset, Restore backup, Roll back, the DigitalOcean and Blue/Green updates, and the automatic other-side update. Adopt sets it too.
    - Activate and Restore VM snapshot don't run Start services and don't set it.
    - Cleanup (back to never-deployed) clears it.
    - The migration backfills environments with `current_sha` set, or with any succeeded `up` step, that have `learn` in their apps.
13. **Seed on the Update that turns Learning on:**
    - It's offered only when the dialog's mode is Update, `learn` is in the apps, the lock isn't set, and no seed snapshot is restored.
    - It defaults to off, because the "Everyone" rule reaches every future initiative add.
    - It runs the whole `ss-stack seed --learning`, label fonts and templates included. The hint says so.
14. **Sirdar web copy.**
    - The switch lives in New deployment › Extras › Apps and in Environment › Settings › Apps & mail. Both use `AppToggles`, so the hint goes there.
    - The Review step needs no change; its Apps line already says "Learning".
15. **The Start services log shows the strip's output.** `up.yml` registers `ss-stack up`'s stdout and prints it with a debug task, as `seed.yml` does. When `ss-stack up` fails, the step still fails, and its log ends with the last 20 lines (the strip's reason and ss-stack's among them).
16. **Older code and Retry in Sirdar:**
    - Every deploy kind that runs Render config refuses older code with Learning off. So with Learning off, an environment still on a commit from before this change can't Restore backup or Roll back until it Updates.
    - Activate runs no Render config: the slot smoke test (step 13) greps the slot's `ss-stack` for the same marker and refuses a slot running older code with Learning off.
    - Each deployment records the apps it rendered (`deployments.apps`). A Retry that starts after Render config is refused (409 `learning_changed`) when Learning was turned on or off since the deploy started. A Retry from Render config re-renders.
17. **Accepted limits found while building:**
    - Restore VM snapshot brings back the snapshot's own commit and `.env`.
    - Developer › Database › Health lists the `learning_*` table names, and the non-production `/docs` still names Learning fields.
    - A database copied into an environment at the same address that ran Learning can't be stripped there. Restore it into an environment with a different address.
    - A role cloned while Learning is off keeps the source's hidden Learning grants.

## Review Focus

These are the inputs most likely to bite once this ships. Each has a test in the task named.

1. **Saving a form that sends back what it read, with Learning off.** This covers the role matrix, overrides, a person's roles and copy access. Each must keep the hidden `learning` grants and a person's `learning_admin`, including when the override editor sends back exactly what GET returned. A person who already holds `learning_admin` must be able to save their other roles. Tests are in Task 5.
2. **A Learning-off portal before `/system/status` answers, or when it fails.** No Learning menu, tab, panel, chip, timeline marker or setting row appears, and `/learning` URLs render nothing, then go home. Tests are in Task 8.
3. **The strip, run more than once, or failing.** On an empty database it prints `No Learning data to remove.`. A second run deletes nothing. A failure part-way leaves every row. Tests are in Task 7.
4. **The strip on a copy restored from an older schema.** The strip runs after `migrate`. This is checked by the call-order test in Task 10.
5. **A Learning-on environment.** Every positive control in Tasks 2–9, plus the full suites in Task 14.

---

### Task 1: The switch helper and shared test fixtures

**Files:**
- Modify: `api/src/serversherpa/config.py` (after `get_settings`, before `learn_url`, about `:241`)
- Modify: `api/tests/conftest.py` (next to `email_on`, about `:494`)
- Modify: `api/tests/test_apps_setting.py` (drop its local `apps_env` at `:9-18`; it now comes from conftest)

**Interfaces:**
- Produces:
  - `serversherpa.config.learning_on() -> bool`, which returns `get_settings().app_on("learn")` on every call.
  - conftest `LEARNING_OFF_APPS = "wiki,kiosk,status,devices,mailpit"`. pytest injects only fixtures from conftest, so a test module that uses the constant imports it: `from tests.conftest import LEARNING_OFF_APPS` (the pattern `test_kiosk_label_station_api.py:245` already uses).
  - conftest fixture `apps_env`, which yields `set_apps(raw: str) -> None`. That function calls `monkeypatch.setenv("SS_APPS", raw)` and `get_settings.cache_clear()`. The fixture clears the cache again on teardown.
  - conftest fixture `learning_off`, which calls `apps_env(LEARNING_OFF_APPS)` and yields `None`.

- [ ] **Step 1: Write the failing tests** in `api/tests/test_apps_setting.py`:

```python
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
```

- [ ] **Step 2: Run them; they fail** (`learning_on` and `learning_off` don't exist yet).
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff PYTHONPATH=src .venv/bin/pytest -q tests/test_apps_setting.py`
- [ ] **Step 3: Implement.** Add `learning_on()` to `config.py` with a docstring saying it is read on every call. Move `apps_env` into conftest unchanged, and add `LEARNING_OFF_APPS` and `learning_off`.
- [ ] **Step 4: Run** the same command. Every test in the file passes.
- [ ] **Step 5: Commit:** `git add api/src/serversherpa/config.py api/tests/conftest.py api/tests/test_apps_setting.py && git commit -m "feat(learning): learning_on() switch helper and Learning-off test fixtures"`

---

### Task 2: API routes answer as if Learning doesn't exist

**Files:**
- Modify: `api/src/serversherpa/api/deps.py` (near `require_permission`, `:336-344`)
- Modify: `api/src/serversherpa/api/routes/learning/__init__.py:19` and `api/src/serversherpa/api/routes/learn/__init__.py:10`
- Modify: `api/src/serversherpa/api/routes/system.py:248-281`. Move both `/learning` routes onto a new `learning_router`.
- Modify: `api/src/serversherpa/api/routes/kiosk.py:3069-3116`. Move the four Learning routes onto a new `learning_router`. The helpers `_learning_link` and `_learning_override` stay where they are.
- Modify: `api/src/serversherpa/api/app.py:116-169`, the router includes.
- Modify: `api/src/serversherpa/api/routes/reports.py`: `_definition` (`:43-47`), `list_definitions` (`:74-81`) and `_visible_runs` (`:181-211`).
- Create: `api/tests/test_learning_off_routes.py`
- Modify: `api/tests/test_reports_api.py`. Add the Learning-off report tests here, reusing `tests/test_learning_compliance_report._definition(db)` to insert the definition.

**Interfaces:**
- Consumes: `learning_on()`, and the fixtures `learning_off` and `apps_env` (Task 1).
- Produces:
  - `serversherpa.api.deps.learning_route() -> None`. It is async, and raises `HTTPException(status_code=404)` when Learning is off.
  - `serversherpa.api.deps.LEARNING_ROUTE = Depends(learning_route)`.
  - `routes.system.learning_router = APIRouter(prefix="/system", tags=["system"], dependencies=[LEARNING_ROUTE])`.
  - `routes.kiosk.learning_router = APIRouter(prefix="/kiosk", tags=["kiosk"], dependencies=[LEARNING_ROUTE])`.
  - The `/learning` and `/learn` routers get `dependencies=[LEARNING_ROUTE]`.
  - `create_app()` includes `learning.router`, `learn.router`, `system.learning_router` and `kiosk.learning_router` only when `learning_on()` is true. The kiosk one goes after `kiosk.router`, so routes keep today's match order.

- [ ] **Step 1: Write the failing tests** in `test_learning_off_routes.py`:
  - `ROUTES` is computed once at import, while conftest's `SS_APPS=""` is in force: `sorted((m.upper(), p) for p, ops in create_app().openapi()["paths"].items() if "learn" in p for m in ops)`.
  - `_url(path)` fills every `{param}` with a fresh uuid.
  - `_sibling(url)` replaces the last path segment with `"zz-" + uuid4().hex[:8]`.
  - `_answer(client, method, url, headers)` returns `(status, content-type, body bytes)`, sending `json={}` for POST, PUT and PATCH.
  - Admin headers come from `tests/wiki_helpers.login_as(client, db, roles=("admin",))`.

```python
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
async def test_each_learning_route_answers_like_an_unknown_sibling(learning_off, client, db, method, path, signed_in):
    headers = (await login_as(client, db, roles=("admin",)))[0] if signed_in else {}
    url = _url(path)
    assert await _answer(client, method, url, headers) == await _answer(client, method, _sibling(url), headers)

async def test_a_running_app_404s_learning_routes_once_learning_is_off(client, db, apps_env):
    headers, _ = await login_as(client, db, roles=("admin",))   # client was built with Learning on
    apps_env(LEARNING_OFF_APPS)
    for method, path in ROUTES:
        r = await client.request(method, _url(path), headers=headers,
                                 json={} if method in ("POST", "PUT", "PATCH") else None)
        assert (r.status_code, r.json()) == (404, {"detail": "Not Found"}), (method, path)

async def test_with_learning_on_the_routes_still_answer(client):
    assert (await client.get("/learning/rules")).status_code == 401
```

  Note: in each Learning-off test, list `learning_off` before `client` in the signature. That way the client's app is built with Learning off.

- [ ] **Step 2: Write the failing report tests** in `test_reports_api.py`. With `learning_off`, an admin, and the Learning definition `d` inserted:
  - `GET /reports/definitions` has no item with `report_type == "learning_compliance"`.
  - `POST /reports/runs {"definition_id": d}` answers the same `(status, json)` as the same body with a random uuid.
  - Clone, PATCH and DELETE of `d` likewise answer the same as for a random uuid.
  - A `ReportRun` of that type, inserted directly:
    - is absent from `GET /reports/runs`;
    - `GET /reports/runs/{id}` answers like a random id.
  - Positive control: with Learning on, `GET /reports/definitions` includes it.
- [ ] **Step 3: Run both files; they fail.**
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib PYTHONPATH=src .venv/bin/pytest -q tests/test_learning_off_routes.py tests/test_reports_api.py`
- [ ] **Step 4: Implement**, following the Interfaces block.
  - For reports:
    - `_definition` raises `_err(404, "definition_not_found")` for a `learning_compliance` definition when Learning is off.
    - `list_definitions` adds `.where(ReportDefinition.report_type != learning_report.report_type)` when Learning is off.
    - `_visible_runs` treats the type as not visible when Learning is off.
  - In `system.py` and `kiosk.py`, keep the routes' decorators, paths and response models. Only the router object they hang on changes.
- [ ] **Step 5: Run** the command from Step 3, then the regression files. Everything passes.
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib PYTHONPATH=src .venv/bin/pytest -q tests/test_learning_settings.py tests/test_learning_timeclock.py tests/test_learning_compliance_report.py tests/test_learn_auth.py tests/test_learn_training.py tests/test_learning_library.py tests/test_learning_packets_rules.py tests/test_learning_stats.py tests/test_system_api.py tests/test_wiki_route_guards.py tests/test_kiosk_timeclock_api.py tests/test_kiosk_station_timeclock.py`
- [ ] **Step 6: Commit:** `feat(learning): with Learning off, its routes answer like unknown paths`

---

### Task 3: Shared code that runs Learning does nothing when it's off

**Files:**
- Modify: `api/src/serversherpa/learning/assign.py`
  - `assign_on_add` (`:331`): add `if not learning_on(): return` before `plan_for`.
  - `cancel_for_removed` (`:349`): no gate. It runs whatever the switch says: it only keeps existing codes in step (revokes a leaver's code).
- `api/src/serversherpa/learning/codes.py:127` `refresh_expiry`: no gate, for the same reason (it re-stamps existing codes' expiry).
- Modify: `api/src/serversherpa/learning/invites.py:101` `send_markers`: return `{}`.
- Modify: `api/src/serversherpa/learning/completion.py:53` `check`: return `False`.
- Modify: `api/src/serversherpa/api/routes/kiosk.py`
  - `_learning_out` (`:2676`): return `None` before opening the savepoint.
  - `_claim_override` (`:2699`): return `(None, None)` when Learning is off. The `raw_id is None` check at `:2707` becomes `raw_id is None or not learning_on()`.
- Modify: `api/src/serversherpa/notifications/worker.py:90` `run_learning`: return at once when Learning is off.
- Modify: `api/src/serversherpa/devtools/cleanup.py`
  - Add `Category.app: str | None = None` (`:107-114`).
  - Set `app="learn"` on `learn_sessions` (`:697-702`).
  - Make `preview` and `run` use `live_categories(group)`.
- Tests: `api/tests/test_learning_assign.py`, `test_learning_scheduler.py`, `test_learning_timeclock.py`, `test_notification_worker.py`, `test_cleanup_api.py`, `test_team_bulk_service.py`, `test_assign_bulk_service.py`.

**Interfaces:**
- Consumes: `learning_on()` and the fixtures `learning_off` and `apps_env` (Task 1).
- Produces: `serversherpa.devtools.cleanup.live_categories(group: Group) -> tuple[Category, ...]`. It returns the group's categories, minus any whose `app` is set and switched off.

- [ ] **Step 1: Write the failing tests.** Each runs with Learning off. Build Learning data directly in the database, because the `/learning` routes 404 when off. Use the helpers `_doc`, `_publish`, `_packet`, `_initiative` and `_worker` from `test_learning_assign.py`, and a `LearningInviteSchedule(mode="scheduled", sent_at=<past>, late_adds=True)`.
  - `test_learning_off_adds_create_no_assignments`:
    - Setup: an "Everyone" packet plus a sent schedule.
    - Action: one single add (`POST /initiatives/{id}/people`), one team `commit`, one assign-bulk `commit`.
    - Assert: zero `LearningAssignment`, zero `LearningCode` and zero `EmailOutbox` rows.
  - `test_learning_off_remove_and_expiry_leave_codes_alone`:
    - Create a code while on (`apps_env("")`), then call `apps_env(LEARNING_OFF_APPS)`.
    - PATCH `scheduled_end`: `expires_at` is unchanged.
    - DELETE the person: `revoked_at` is still `None`.
  - `test_learning_off_initiatives_have_no_send_marker`: with a sent schedule, `GET /initiatives` and `GET /initiatives/{id}` return `"learning_send_at": None`.
  - `test_learning_off_time_clock_has_no_learning_block`:
    - Station `_status(...)` and session `GET /kiosk/timeclock/{pid}` with an owing person both return `json()["learning"] is None`.
    - Clock-in that sends an existing override id returns 200, and the override's `time_entry_id` stays `None`.
    - The `kiosk_clock_in` audit `changes` has neither `learning_override_id` nor `learning_override_rejected`.
  - `test_learning_off_the_worker_skips_the_learning_sweep`: copy `test_run_forever_runs_the_learning_sweep` and add `learning_off`. Assert `calls == []`.
  - `test_learning_off_cleanup_has_no_learn_sessions`:
    - The preview's `signin` categories don't include `learn_sessions`.
    - A run naming it returns 422 `unknown_category`.
- [ ] **Step 2: Run; they fail.**
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff PYTHONPATH=src .venv/bin/pytest -q tests/test_learning_assign.py tests/test_learning_scheduler.py tests/test_learning_timeclock.py tests/test_notification_worker.py tests/test_cleanup_api.py tests/test_team_bulk_service.py tests/test_assign_bulk_service.py tests/test_kiosk_timeclock_api.py tests/test_kiosk_timeclock_station_key.py`
- [ ] **Step 3: Implement** the one-line returns listed under Files, plus `live_categories`. No call site changes.
- [ ] **Step 4: Run** the Step 2 command; everything passes. Then run `cd kiosk && npx vitest run src/timeclock/flow.test.ts`; it passes unchanged.
- [ ] **Step 5: Commit:** `feat(learning): adds, markers, kiosk block, sweep and cleanup skip Learning when off`

---

### Task 4: Notifications and email never carry Learning when it's off

**Files:**
- Modify: `api/src/serversherpa/notifications/kinds.py`. Add the helpers below. The `CATEGORIES` and `KINDS` registries stay unchanged.
- Modify: `api/src/serversherpa/mail/outbox.py`. Change `enqueue` at `:30-62`.
- Modify: `api/src/serversherpa/learning/emails.py:138-146`. In `_enqueue`, return `None` when `enqueue` does.
- Modify: `api/src/serversherpa/mail/delivery.py:92`. Add a first check in `_deliver`.
- Modify: `api/src/serversherpa/notifications/inbox.py:38`. Add a check in `notify` right after `info = kind_info(kind)`.
- Modify: `api/src/serversherpa/notifications/company.py:85-90`. Change `critical_eligible`; `load_company_settings` stays as it is.
- Modify: `api/src/serversherpa/api/routes/notifications.py`:
  - `_kind_flags` (`:767`)
  - `_settings_out` defaults (`:800`)
  - the PUT `defaults` validation (`:830-831`)
  - `check_delivery` (`:748`): an unknown or hidden kind gives 422 `invalid_kind`
- Modify: `api/src/serversherpa/notifications/inbox_ops.py:63`, the category check in `list_page`.
- Modify: `api/src/serversherpa/api/schemas.py:146-157`, the `NotifPrefs` switches validator. Check `category_on(k)` at validation time; don't filter the module-level `_SWITCH_CATEGORIES`.
- Tests: `api/tests/test_mail_outbox.py`, `test_mail_delivery.py`, `test_notifications_inbox.py`, `test_notification_settings_api.py`, `test_notification_log_api.py`, `test_preferences.py`, `test_kiosk_notifications_api.py`, `test_group_watches_api.py`.

**Interfaces:**
- Consumes: `learning_on()` and the fixture `learning_off`.
- Produces:
  - `notifications.kinds.LEARNING_CATEGORY = "learning"`
  - `notifications.kinds.category_on(category: str) -> bool`: false only for `learning` while Learning is off.
  - `notifications.kinds.kind_on(kind: str) -> bool`: an unknown kind counts as on; otherwise it follows `category_on` of the kind's category.
  - `mail.outbox.LEARNING_TEMPLATES = frozenset({"learning_invite", "learning_reminder", "learning_link", "learning_new_version", "learning_complete"})`. Keep it in step with `learning/emails.py` `TEMPLATES`. A test pins it.
  - `mail.outbox.learning_mail(template: str, kind: str | None) -> bool`: true for a Learning template, or for a kind in the `learning` category.
  - `mail.outbox.enqueue(...) -> EmailOutbox | None`: `None` for Learning mail while Learning is off, with no row and no log row written.

- [ ] **Step 1: Write the failing tests.** All of them use `learning_off` unless a step says otherwise.
  - `test_mail_outbox.py::test_learning_mail_is_refused_when_learning_is_off`:
    - For each of the five templates, `await enqueue(db, t, "a@x.test", person_id=p.id)` is `None`.
    - Afterward, `EmailOutbox` and `NotificationLog` both count 0.
  - `test_mail_outbox.py::test_learning_templates_match_learning_emails`: `LEARNING_TEMPLATES == frozenset(learning.emails.TEMPLATES.values())`. This one runs with Learning on.
  - `test_mail_delivery.py::test_queued_learning_mail_is_dropped_never_sent_never_retried`:
    - Setup: `email_on` plus `learning_off`; queue `_queue(db, template="learning_invite")` and `_queue(db, template="notification", kind="learning_overdue")`.
    - After `deliver_once`:
      - `send.calls == []`
      - each row is `(status, skip_reason, attempts) == ("skipped", "learning_off", 0)`
      - no `email_skipped` log row exists
      - a second `deliver_once` returns 0
  - `test_notifications_inbox.py::test_learning_kinds_make_nothing_when_learning_is_off`:
    - Setup: `email_on`, `fcm_on`, and `push_helpers._company` with Learning push on.
    - For each of `learning_complete`, `learning_overdue` and `learning_quiz_locked`, `notify(...)` is `None`.
    - `Notification`, `EmailOutbox`, `PushOutbox` and `NotificationLog` all count 0.
    - Control: `report_ready` still lands.
  - Settings API:
    - `/notifications/kinds` and `GET /notifications/settings` contain no `learning` category, no Learning kind and no `defaults.learning`.
    - `PUT /notifications/settings` with `defaults={"learning": {...}}` gives 422 `invalid_category`.
    - `PUT /notifications/settings` with `critical_kinds=["learning_complete"]` gives 422 `invalid_kind`.
  - `/notifications/check?kind=learning_overdue` gives 422 `invalid_kind`.
  - Inbox: `GET /notifications/inbox?category=learning` and `GET /kiosk/notifications?category=learning` each give 422 `invalid_category`.
  - Preferences: `PUT /auth/me/preferences` with `notif.switches={"learning": {"inbox": False}, "reports": {"inbox": False}}` comes back with `reports` and without `learning`.
  - Watches (a pin): a group or person watch naming `learning_complete` gives 422 `invalid_kind`, with Learning on and with it off.
  - Positive controls: with Learning on, every one of these behaves as today. The existing tests cover that, unchanged.
- [ ] **Step 2: Run; they fail.**
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff PYTHONPATH=src .venv/bin/pytest -q tests/test_mail_outbox.py tests/test_mail_delivery.py tests/test_notifications_inbox.py tests/test_notification_kinds.py tests/test_notification_settings_api.py tests/test_notification_log_api.py tests/test_preferences.py tests/test_learning_emails.py tests/test_notification_push_decide.py tests/test_push_delivery.py tests/test_notification_summary.py tests/test_notification_email.py tests/test_notification_switches.py tests/test_notification_worker.py tests/test_kiosk_notifications_api.py tests/test_group_watches_api.py`
- [ ] **Step 3: Implement**, following the Interfaces block and calls 3 and 4.
  - In `_deliver`, the check comes before the SMTP check. It sets `status="skipped"` and `skip_reason="learning_off"`, logs one process-log line, and returns. It does not call `_skip`, which writes a log row.
  - `notify` returns `None` with no log row.
  - `critical_eligible` adds `and category_on(info.category)`.
- [ ] **Step 4: Run** the Step 2 command; everything passes. Then run the lint comparison from Global Constraints › Lint; no changed file gains findings.
- [ ] **Step 5: Commit:** `feat(learning): no Learning notice, email or push while Learning is off`

---

### Task 5: Permissions and roles hide Learning, and keep what they hide

**Files:**
- Modify: `api/src/serversherpa/learning/__init__.py`. Add `LEARNING_ADMIN_ROLE = "learning_admin"`, and point `learning/seed.py:51` at it.
- Modify: `api/src/serversherpa/access/resources.py`. Add the helpers below `:134`. `REGISTRY` stays unchanged.
- Modify: `api/src/serversherpa/access/effective.py:60`. Iterate `shown_resources()`.
- Modify: `api/src/serversherpa/api/routes/access.py`:
  - `summary` (`:45-110`): roles, `matrix_for`, `resources`, `gates`
  - `effective` (`:113-132`)
  - `_load_role_for_edit` (`:146-154`): a hidden role gives 404 `role_not_found`
  - `_validated_matrix_edit` (`:157-185`): a hidden resource gives 422 `unknown_resource`, and `before` leaves out hidden resources
  - `preview_matrix` (`:264`)
  - `clone_role` (`:323-325`): a hidden source role gives 404 `role_not_found`, before any write. Cloning a shown role copies all of its stored `RolePermission` rows, hidden `learning` grants included (they stay stored, as call 5 says).
  - `set_gates` (`:511`)
  - `get_overrides` (`:540`): leave out hidden resources.
  - `put_overrides` (`:557-587`): a hidden resource gives 422 `unknown_resource`, and the stored hidden overrides are merged back into `desired` before `apply_overrides`.
- Modify: `api/src/serversherpa/access/copy.py` `plan_copy` (`:95-143`):
  - Never copy hidden roles or overrides.
  - Keep the target's own hidden ones.
  - Leave hidden names out of the from/to display.
- Modify: `api/src/serversherpa/api/routes/users.py`:
  - `list_users` (`:117-118`)
  - `get_user_detail`: roles (`:321-328`), `gated_pages` (`:284-285`), `overrides` (`:288-292`)
  - `create_user` (`:374-377`): a hidden role gives 422 `unknown_role`
  - `set_roles` (`:885-922`):
    - Refuse a hidden role name in the list (422 `unknown_role`), whether the person holds it or not, so the answer never tells who does.
    - Before `apply_global_roles`, set `desired |= current & hidden_roles()`.
    - Leave hidden names out of the audit and out of the reply.
  - `demote_to_worker`: the audit `roles` records every removal, `learning_admin` included.
- Modify: `api/src/serversherpa/api/routes/auth.py:160` and `:387`: leave hidden roles out of `SessionOut.roles` and `MeOut.roles`.
- Modify: `api/src/serversherpa/api/routes/wiki/spaces.py`:
  - `list_principals` role branch (`:353-360`) leaves out hidden roles.
  - `_principal_exists` (`:222-223`) returns `False` for a hidden role.
- Tests: `api/tests/test_access_api.py`, `test_access_roles_api.py`, `test_access_overrides_api.py`, `test_access_copy_api.py`, `test_access_matrix_preview_api.py`, `test_users_api.py`, `test_users_detail_api.py`, `test_account_mgmt.py`, `test_wiki_spaces_api.py`.

**Interfaces:**
- Consumes: `learning_on()` and the fixtures `learning_off` and `apps_env`.
- Produces, in `access.resources`:
  - `hidden_resources() -> frozenset[str]`: `frozenset({"learning"})` while Learning is off, otherwise empty.
  - `shown_resources() -> dict[str, Resource]`
  - `hidden_roles() -> frozenset[str]`: `frozenset({LEARNING_ADMIN_ROLE})` while Learning is off.

- [ ] **Step 1: Write the failing tests** (Learning off unless a test name says otherwise).
  - `/access/summary`:
    - no resource with id `learning`
    - no `learning` key in any role's `matrix`
    - no role named `learning_admin`
    - no `learning` gate
  - `/access/effective/{id}` and `GET /users/{id}`: no `learning` cells, override, gated page or role.
  - `GET /users`: a person holding `learning_admin` and `staff` lists only `staff`.
  - `GET /auth/me` and the login response: `roles` has no `learning_admin`.
  - Hidden role edits, matrix, gates and overrides: `PUT /access/roles/learning_admin/matrix` gives 404 `role_not_found`; the gates and matrix PUT for resource `learning` give 422 `unknown_resource`.
  - **Kept on write, in four tests:**
    - `test_role_matrix_save_keeps_hidden_learning_grants`. Setup: give `staff` the grants `learning:view` while on, switch off, then PUT staff's matrix built from `shown_resources()`. Assert: the `RolePermission(staff, learning, view)` row still exists.
    - `test_override_editor_round_trip_with_learning_off`: a person has a `learning` override set while Learning was on. With it off, `GET /access/overrides/{id}` has no `learning` key. A PUT of exactly what GET returned (values padded with `null`, as `OverrideEditor` does) gives 200, and the stored `learning` `PermissionOverride` row still exists.
    - `test_set_roles_keeps_a_held_learning_admin`:
      - A person holds `staff` and `learning_admin`. While off, `PUT /users/{id}/roles` with only `["staff"]` returns 200, and the person still holds both. The reply and the audit don't name `learning_admin`.
      - `PUT /users/{id}/roles` with `["staff", "learning_admin"]` gives 422 `unknown_role`, alike for someone who holds it and someone who doesn't.
    - `test_copy_access_never_copies_or_drops_learning_admin`: the source holds it and the target doesn't, so the target doesn't get it. When the target holds it, it keeps it.
  - `create_user` with `roles=["learning_admin"]` gives 422 `unknown_role`.
  - `POST /access/roles` (`RoleCloneIn`) with `source: "learning_admin"` gives 404 `role_not_found`, and no new `Role` row exists.
  - `test_demote_removes_and_records_learning_admin`: a person holds `staff` and `learning_admin`. While off, `POST /users/{id}/demote` removes both, and its `account.demote` audit row's `roles` records both.
  - `GET /wiki/principals?type=role` doesn't list `learning_admin`. A space grant to role `learning_admin` gives 422 `bad_principal`.
  - `test_with_learning_on_access_shows_learning`: the summary has resource `learning` and role `learning_admin`.
- [ ] **Step 2: Run; they fail.**
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff PYTHONPATH=src .venv/bin/pytest -q tests/test_access_api.py tests/test_access_roles_api.py tests/test_access_overrides_api.py tests/test_access_groups_api.py tests/test_access_copy_api.py tests/test_access_matrix_preview_api.py tests/test_access_registry.py tests/test_access_resolver.py tests/test_users_api.py tests/test_users_detail_api.py tests/test_account_mgmt.py tests/test_wiki_spaces_api.py tests/test_wiki_node_permissions_api.py tests/test_learning_seed.py`
- [ ] **Step 3: Implement**, following call 5 and the Files list. `access/resolver.py` stays unchanged; it still uses the full `REGISTRY`, and `learning/access.py` depends on that.
- [ ] **Step 4: Run** the Step 2 command. Everything passes.
- [ ] **Step 5: Commit:** `feat(learning): access hides the Learning permission and role, and keeps them on every save`

---

### Task 6: Seeding refuses, and the wiki reserves its Learning key

**Files:**
- Modify: `api/src/serversherpa/cli.py` `learning_seed` (`:268`). Refuse at the top, before `check_render_server`.
- Modify: `api/src/serversherpa/api/routes/wiki/spaces.py` `create_space` (`:92-109`). Add the key check after the `KEY_RE` check and before the `key_taken` lookup.
- Tests: `api/tests/test_learning_seed.py`, `api/tests/test_wiki_spaces_api.py`.

**Interfaces:**
- Consumes: `learning_on()`, and `LEARNING_SPACE_KEY` from `serversherpa.learning`.
- Produces: `cli.EXIT_LEARNING_OFF`, a new exit code. Use a value not already used among `cli.py`'s exit constants (`:44-58`, `:264-265`).

- [ ] **Step 1: Write the failing tests.**
  - `test_learning_seed.py::test_learning_seed_refuses_when_learning_is_off`:
    - Uses `cli_db` and `learning_off`.
    - `CliRunner().invoke(app, ["learning-seed"])` exits with `EXIT_LEARNING_OFF`.
    - The output contains the fixed refusal sentence.
    - No `WikiSpace` with key `learning` exists afterward.
  - `test_wiki_spaces_api.py::test_the_learning_key_is_reserved_while_learning_is_off`:
    - Off: `_create_space(..., key="learning")` gives 422 with the fixed `key_reserved` body.
    - Off: `key="Learning "` also gives 422.
    - On: it gives 201.
- [ ] **Step 2: Run; they fail.**
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff PYTHONPATH=src .venv/bin/pytest -q tests/test_learning_seed.py tests/test_wiki_spaces_api.py`
- [ ] **Step 3: Implement.** Use the wiki `err(422, "key_reserved", message=...)` helper. The CLI refusal uses `typer.secho(..., err=True)` and then `raise typer.Exit(code=EXIT_LEARNING_OFF)`.
- [ ] **Step 4: Run** the Step 2 command. Everything passes.
- [ ] **Step 5: Commit:** `feat(learning): learning-seed refuses and the wiki reserves 'learning' while Learning is off`

---

### Task 7: The Learning strip and the "ran Learning" record

**Files:**
- Create: `api/src/serversherpa/learning/strip.py`
- Modify: `api/src/serversherpa/cli.py`. Add the `learning-strip` command after `learning_seed`.
- Modify: `api/src/serversherpa/api/app.py` `_lifespan` (`:27-68`). Call `remember_learning_ran` after the heartbeat wait and before `yield`.
- Modify: `api/src/serversherpa/notifications/worker.py` `run_learning`. When Learning is on, call `remember_learning_ran(maker)` before the sweep.
- Create: `api/tests/test_learning_strip.py`

**Interfaces:**
- Consumes:
  - `learning_on()` and `get_settings().api_base_url`
  - `serversherpa.wiki.files.enqueue(db, "purge", payload={"keys": [...]})` (`wiki/files.py:224`)
  - `serversherpa.wiki.trash.storage_keys(db, node_ids)` (`wiki/trash.py:165`)
  - `LEARNING_SPACE_KEY`
  - `notifications.kinds.LEARNING_CATEGORY` and `mail.outbox.LEARNING_TEMPLATES` (Task 4). "The Learning kinds" below means `[k for k, i in KINDS.items() if i.category == LEARNING_CATEGORY]` (today `learning_complete`, `learning_overdue`, `learning_quiz_locked`).
- Produces, in `serversherpa.learning.strip`:
  - `RAN_SECTION = "learning_ran"`
  - `normalize_url(url: str) -> str`, which returns `url.strip().rstrip("/").lower()`.
  - `async record_ran(db: AsyncSession, api_base_url: str) -> None`. An idempotent upsert of the normalized URL into `system_config[RAN_SECTION].data["api_base_urls"]`. It doesn't commit.
  - `async remember_learning_ran(maker) -> None`. It opens a session, calls `record_ran` with the settings URL, and commits. It never raises: on any exception it logs a warning with the class name only.
  - `async ran_here(db: AsyncSession, api_base_url: str) -> bool`
  - `class StripBlocked(Exception)`. Raised when a Learning-space node has a child node in another space.
  - `@dataclass StripResult`, with:
    - `counts: dict[str, int]`, in delete order, keyed by table name (plus `audit_log.kiosk_clock_in_cleaned` for the key removal)
    - `purge_keys: list[str]`
  - `async strip(db: AsyncSession) -> StripResult`. It runs every delete and queues the purge job. It doesn't commit.
  - `report_lines(result: StripResult) -> list[str]`, using the fixed strings in Global Constraints.
- Produces, in `serversherpa.cli`:
  - `EXIT_STRIP_LEARNING_ON` and `EXIT_STRIP_RAN_HERE`, using values not already used. Failure uses the existing `EXIT_FAILED`.
  - `async _learning_strip() -> tuple[list[str], int]`
  - `@app.command(name="learning-strip") learning_strip() -> None`:
    - It calls `_name_connections("learning-strip")`.
    - It prints the lines to stdout and exits with the code.
    - On an exception it prints the fixed failure sentence to stderr and exits with `EXIT_FAILED`.
    - It writes no audit row.

**What `strip` deletes, in this order.** It's one transaction: the CLI commits once, after `strip` returns.
1. **Guards and lookups:**
   - Let `S` be the wiki space with key `learning` (it may be absent), and `N` its node ids, trashed ones included.
   - If any `wiki_nodes` row with `parent_id` in `N` has a `space_id` other than `S`, raise `StripBlocked`.
2. **Collect ids before anything is deleted:**
   - File version ids `FV`.
   - Wiki storage keys, from `storage_keys(db, N)`.
   - Wiki job ids `J`: `node_id` in `N`, `file_version_id` in `FV`, or an `export` job whose payload names a node in `N`, space `S` or space key `learning`. Keep the export job ids as `EJ`, and each export job's `result["key"]` as a purge key.
   - The ids of wiki comments, reviews, share links, help links (by `node_id` in `N`) and templates (by `space_id = S`). Also the ids of `notification_watches` on `S` or `N`.
   - Report definition ids `D_all` (`report_type='learning_compliance'`, archived ones included). Then report runs `R` (`report_type='learning_compliance'` or `definition_id` in `D_all`), with their `storage_key`s as purge keys.
   - Notifications `Nt`, any of:
     - `kind` in the three Learning kinds
     - a `wiki_*` kind whose payload `space_key` is `learning` or whose `node_id` is in `N`
     - a `wiki_export_ready` or `wiki_export_failed` whose `job_id` is in `EJ`
     - a `report_ready` or `report_failed` whose `run_id` is in `R`
   - Outbox rows `O`: `template` in `LEARNING_TEMPLATES`, `kind` in the Learning kinds, or `notification_id` in `Nt`.
3. **`notification_log`** rows with `notification_id` in `Nt`, `outbox_id` in `O`, `category='learning'`, or `kind` in the Learning kinds or Learning templates. Then **`notification_held`** rows with `category='learning'` or `notification_id` in `Nt`.
4. **`email_outbox`** rows in `O`, then **`notifications`** in `Nt`. `push_outbox` rows go by cascade; count them first.
5. **The 15 Learning tables**, in this order: `learning_quiz_attempts`, `learning_email_log`, `learning_signoffs`, `learning_assignments`, `learning_sessions`, `learning_codes`, `learning_overrides`, `learning_invite_schedules`, `learning_rules`, `learning_packet_items`, `learning_packets`, `learning_translations`, `learning_quiz_questions`, `learning_document_versions`, `learning_documents`.
6. **Certifications:** `worker_certifications` where `source='learning'`.
7. **Reports:**
   - `report_runs` in `R`.
   - `attachments` named by those runs (expected none).
   - `report_definitions` with `report_type='learning_compliance' AND NOT is_system`.
8. **Wiki jobs** in `J`.
9. **Wiki rows**, each deleted explicitly so it gets a count:
   - with `node_id` in `N`: `wiki_page_views`, `wiki_favorites`, `wiki_share_links`, `wiki_help_links`, `wiki_reviews`, `wiki_comments`
   - `notification_watches` on `S` or `N`
   - `wiki_grants` and `wiki_templates` on `S`
   - with `node_id` in `N`: `wiki_page_assets`, `wiki_file_versions`, `wiki_files`, `wiki_page_versions`, `wiki_pages`
   - `wiki_nodes` in `S`
   - `wiki_spaces` `S`
10. **Settings:**
    - `system_config` section `learning`.
    - `user_accounts.ui_prefs`: remove the path `{notif,switches,learning}` wherever it exists.
11. **`audit_log`**, delete rows matching any of:
    - `entity_type LIKE 'learning\_%'`
    - `entity_type='system' AND entity_id='learning'`
    - `entity_type='auth'` and either `action='learning_code_failed'` or `action='login_failed' AND changes->>'via'='learning_override'`
    - `wiki_space` or `wiki_grant` rows for `S`
    - `wiki_node` or `wiki_grant` rows for any id in `N`
    - comment, review, share-link, help-link and template rows for the collected ids
    - `wiki_watch` rows for the collected watch ids, or whose `changes` name a node in `N` or space `S`
    - `report_definition` rows for `D_all`, the system one included
    - `report_run` rows for `R`

    Then, for `entity_type='time_entry' AND action='kiosk_clock_in'`, remove the keys `learning_override_id` and `learning_override_rejected` from `changes`. Count the rows changed.
12. **Purge job.** If any purge keys were collected, queue one wiki `purge` job with all of them (`wiki.files.enqueue`). The keys go in `StripResult.purge_keys`, not in `counts`, so `report_lines` prints them only on the `Stored files queued for deletion: {n}` line.

- [ ] **Step 1: Write the failing tests** in `test_learning_strip.py`.
  - Fixtures: import `cli_db`, `stored` and `renderer` with `from tests.test_learning_seed import cli_db, stored  # noqa: F401` and `from tests.test_learning_library import renderer, service_token  # noqa: F401`, the pattern `test_learning_seed.py:26` uses. Imported autouse fixtures stay autouse.
  - Build the data with Learning on, putting one row in every place the "What `strip` deletes" list names, so each collection query, delete and audit match is exercised. Use:
    - `learning.seed.seed(db, actor_id=None)` for the space, its grants, folders, pages, page assets, documents, versions, quiz questions, packets, packet items and the rule
    - the `test_learning_assign` helpers (`_worker`, `_doc`, `_publish`, `_packet`, `_initiative`, `_signoff`) for an assignment and a sign-off
    - direct ORM rows for a `LearningCode`, `LearningSession` and `LearningOverride` (see `test_learning_codes.py` and `test_learning_timeclock.py` for their required fields), and for a `LearningQuizAttempt`, `LearningTranslation`, `LearningEmailLog` and `LearningInviteSchedule`
    - on Learning nodes or `S`, direct ORM rows for: a `WikiFile` node with a `WikiFileVersion` that has a `storage_key` and a `preview_key`, plus a `file_preview` `WikiJob` for that version; a `WikiComment`, `WikiReview`, `WikiFavorite`, `WikiShareLink`, `WikiHelpLink` and `WikiPageView`; a `WikiTemplate` on `S`; `NotificationWatch` rows on `S` and on a node
    - notices and mail: a Learning-kind notification with a `PushOutbox` row; a wiki notice on a Learning page; an export job naming a Learning node, with its `result["key"]` set, and its `wiki_export_ready` notice; outbox rows (a template one and a `notification` one with a Learning kind); `NotificationLog` rows tied by `notification_id`, by `outbox_id` and by `category='learning'`; `NotificationHeld` rows tied by `category='learning'` and only by `notification_id`
    - reports: a `learning_compliance` definition (migration 0109's SQL), a clone, and runs, one with a `storage_key`, plus a `report_ready` notice for that run
    - settings: a `source='learning'` certification, a `system_config['learning']` row, a `ui_prefs` Learning switch
    - audit rows, one for each Stage 11 rule: `learning_*` entity rows, `system`/`learning`, auth `learning_code_failed`, auth `login_failed` with `via=learning_override`, `wiki_space` and `wiki_grant` for `S`, `wiki_node` for a node in `N`, comment, review, share-link, help-link and template rows for the collected ids, a `wiki_watch` row, `report_definition` rows (the system one included) and a `report_run` row, plus a `kiosk_clock_in` row carrying `learning_override_id`
  - Add controls that must survive:
    - another wiki space with a page, a page asset and a comment
    - a manual certification
    - a `report_ready` notice for a `move_report` run
    - a `password_changed` outbox row and its log row
    - non-Learning audit rows
    - people, and their roles
  - Then call `apps_env(LEARNING_OFF_APPS)` and `monkeypatch.setenv("SS_API_BASE_URL", "https://api.copy.test")` + `get_settings.cache_clear()`.
  - Tests:
    - `test_strip_removes_every_learning_record_and_keeps_the_rest`:
      - `lines, code = await cli._learning_strip()` gives `code == 0` and `lines[0] == "Learning data removed:"`.
      - Every Learning row listed above is gone (assert each kind by name), and every control remains.
      - The `kiosk_clock_in` audit row remains without the two keys.
      - Exactly one `WikiJob(kind="purge")` exists. Its `payload["keys"]` includes the file version's storage and preview keys, the page-asset keys, the export file key and the report run's storage key, and it includes no control key.
    - `test_a_second_strip_deletes_nothing`: the second run returns `(["No Learning data to remove."], 0)`.
    - `test_an_empty_database_has_nothing_to_strip`: the same result on a database with no Learning data.
    - `test_a_failing_step_leaves_every_row`:
      - Write it as a sync `def`, as `test_learning_seed.py:279-317` are: the command runs its own `asyncio.run`, which can't start inside a running loop.
      - Build and commit the Learning data before invoking, in an async fixture that commits or with `asyncio.run(...)` on a `cli_db()()` session.
      - Monkeypatch one of `strip`'s stage helpers (one that runs after earlier deletes) to raise a test-local `class StripBoom(Exception)`.
      - Invoke through `CliRunner` with `cli_db`.
      - The exit code is `EXIT_FAILED`, and the printed sentence is `Couldn't remove the Learning data (StripBoom). Nothing was deleted.`, so the test can't pass on some other error. Check with `asyncio.run` on a `cli_db()()` session that every Learning row still exists.
    - `test_the_strip_refuses_with_learning_on`: with `apps_env("")`, it returns `EXIT_STRIP_LEARNING_ON` with its sentence, and nothing is deleted.
    - `test_the_strip_refuses_where_learning_ran`:
      - `record_ran(db, "https://API.copy.test/")` then commit. The strip returns `EXIT_STRIP_RAN_HERE` with its sentence, and nothing is deleted.
      - When the record names `https://api.demo.test` instead, the strip runs.
    - `test_a_cross_space_child_blocks_the_strip`: a node in another space whose parent is a Learning node makes the strip fail with `EXIT_FAILED`, and nothing is deleted.
    - `test_record_ran_is_idempotent_and_keeps_a_list`:
      - Record two URLs, then repeat both. Assert `data["api_base_urls"]` equals the two normalized URLs, with no duplicates.
      - `ran_here` is true for either, and false for a third.
    - `test_the_api_start_records_learning_ran`: with Learning on, `with TestClient(create_app()):` leaves the record naming the settings URL. This is the lifespan pattern from `tests/test_system_wiring.py:17-31`. With Learning off, nothing is recorded.
    - `test_remember_learning_ran_never_raises`: monkeypatch `record_ran` to raise; the function returns `None`.
- [ ] **Step 2: Run; they fail.**
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib PYTHONPATH=src .venv/bin/pytest -q tests/test_learning_strip.py`
- [ ] **Step 3: Implement `learning/strip.py`.**
  - Write each numbered stage above as a small private async function, each returning its counts.
  - Use SQLAlchemy Core `delete(...)` and `update(...)` statements. Take counts from `result.rowcount`.
  - Pass id lists as bound parameters; never format them into SQL text.
  - Use a JSONB path removal for `ui_prefs` and the audit `changes` keys.
- [ ] **Step 4: Implement the CLI command, the lifespan call and the worker call**, following the Interfaces block. The CLI looks up `get_sessionmaker` through the `cli` module, so the `cli_db` fixture works.
- [ ] **Step 5: Run** the Step 2 command, plus `tests/test_learning_seed.py tests/test_system_wiring.py tests/test_notification_worker.py tests/test_cli_unblock_address.py`. Everything passes. Then run `cd api && PYTHONPATH=src .venv/bin/serversherpa learning-strip --help`, which exits 0.
- [ ] **Step 6: Commit:** `feat(learning): learning-strip removes a copy's Learning data; the API records where Learning ran`

---

### Task 8: Portal: Learning shows only when the environment runs it

**Files:**
- Modify: `portal/src/lib/systemStatus.ts`. Add `learningOn`, and make `appOn` use it for `learn`.
- Create: `portal/src/lib/useLearningShown.ts`, holding only the hook. Don't add it to `systemStatusContext.tsx`: about 15 existing tests replace that module with a `vi.mock` factory that exports only `useSystemStatus`, and Vitest 4 throws on reading an export a factory left out. In its own module, the hook calls the mocked `useSystemStatus`, so those tests control it through `status.apps.learn`.
- Modify: `portal/src/lib/godmode.ts:17,26`. Widen `app` and the `appOn` parameter to `PortalApp` (`import type`).
- Modify: `portal/src/layout/navSections.tsx`:
  - `:20`: `NavItem.app?: PortalApp`, using `import type` only (the file must load in bare node).
  - Add `app: 'learn'` to the five Learning items (`:353-409`).
- Modify: `portal/src/components/ProtectedRoute.tsx`. Add an `app?: PortalApp` prop, checked first. Name the system status `system` (`status` is already taken by auth).
- Modify: `portal/src/App.tsx:181-198`. Give all six `/learning` routes `app="learn"`.
- Modify: `portal/src/pages/InitiativeDetail.tsx:331`. The tab needs `canSeeLearning && learningShown`.
- Modify: `portal/src/pages/WorkerDetail.tsx:363`. Render `LearningHistoryPanel` only when `learningShown`.
- Modify: `portal/src/components/workers/CertsPanel.tsx:119-126`. Both the "Learning" chip and the Certificate button need `learningShown`.
- Modify: `portal/src/pages/InitiativeTimeline.tsx:820`. `markPct` is `null` unless `learningShown`.
- Modify: `portal/src/components/dev/CleanupTab.tsx`:
  - Add `app?: PortalApp` to the category spec, and mark `learn_sessions` with `app: 'learn'`.
  - `CleanupTab` filters its categories with `appOn(status, c.app)`.
- Create: `portal/src/learningSurfaces.test.ts`
- Tests: `layout/learningNav.test.tsx`, `layout/appsNav.test.tsx`, `layout/AppShell.test.tsx`, `components/ProtectedRoute.learning.test.tsx`, `App.matchingRoutes.test.ts` (or a new `App.learningRoutes.test.ts`), `pages/WorkerDetail.test.tsx`, `pages/InitiativeDetail.test.tsx`, `pages/InitiativeTimeline.test.tsx`, `components/workers/CertsPanel.test.tsx`, `components/dev/CleanupTab.test.tsx`, and `lib/systemStatus.test.ts` (create it if missing).

**Interfaces:**
- Consumes: `GET /system/status` `apps.learn` (unchanged API).
- Produces:
  - `systemStatus.learningOn(status: SystemStatus): boolean`, which returns `status.apps?.learn === true`.
  - `appOn(status, 'learn')` returns `learningOn(status)`. Other apps are unchanged (`!== false`).
  - `useLearningShown(): boolean` in `portal/src/lib/useLearningShown.ts`: `import { learningOn } from './systemStatus'; import { useSystemStatus } from './systemStatusContext'; export function useLearningShown(): boolean { return learningOn(useSystemStatus().status); }`.
  - `ProtectedRoute` prop `app?: PortalApp`. The rule: if `app` is set and the app isn't on, render `null` while the status hasn't loaded, and `<Navigate to="/" replace />` once it has.

- [ ] **Step 1: Write the failing tests.**
  - `lib/systemStatus.test.ts`:
    - `learningOn` is false for `DEFAULT_SYSTEM_STATUS`, for `apps: undefined` and for `apps.learn: false`, and true only for `apps.learn: true`.
    - `appOn(s, 'wiki')` is still true when `apps` is missing.
  - `layout/appsNav.test.tsx`, two existing pins that this task changes on purpose:
    - `:44`: Learning is now off by default. Rename the test to `appOn: only an explicit false is off, except Learning, which needs an explicit true`, change the pin to `expect(appOn(DEFAULT_SYSTEM_STATUS, 'learn')).toBe(false)`, and add `expect(appOn({ ...DEFAULT_SYSTEM_STATUS, apps: { wiki: true, kiosk: true, learn: true } }, 'learn')).toBe(true)` and `expect(appOn(DEFAULT_SYSTEM_STATUS, 'wiki')).toBe(true)`.
    - `:36`: widen the parameter annotation to `PortalApp` (`import type { PortalApp } from '../lib/systemStatus'`). Don't drop the annotation: an unannotated arrow is an implicit-any error under `strict`, and test files are type-checked.
  - `layout/learningNav.test.tsx`:
    - With the status mock `apps.learn: false`, and separately with `apps` missing, no "Learning" section or item renders.
    - With `apps.learn: true`, the five items render as today. Update the file's existing mock to `apps: { wiki: true, kiosk: true, learn: true }`.
  - `components/ProtectedRoute.learning.test.tsx`: mock `../lib/systemStatusContext` with `{ status, loaded }`.
    - `app="learn"` with `loaded: false` renders nothing and doesn't navigate.
    - With `loaded: true` and `learn: false`, it navigates to `/`. Use a `Probe` reading `useLocation`, as `LegacyRedirect.test.tsx` does.
    - With `learn: true`, the child renders.
  - `App.learningRoutes.test.ts`: copy the text-scan style of `App.matchingRoutes.test.ts`. Every `<Route path="/learning` element carries `app="learn"`, and there are 6 of them.
  - `pages/WorkerDetail.test.tsx`:
    - Add a `systemStatusContext` mock.
    - With `learn: false` or `apps` missing, `data-testid="learning-history"` is absent.
    - With `learn: true`, it is present (this is the existing test, with the mock added).
  - `pages/InitiativeDetail.test.tsx`: with `learn: false`, there's no Learning tab, and `renderPage('learning')` shows Overview.
  - `components/workers/CertsPanel.test.tsx`: with `learn: false`, a `source: 'learning'` certificate shows neither the "Learning" chip nor the Certificate button.
  - `pages/InitiativeTimeline.test.tsx`: with `learn: false`, there's no `.itl-learning-mark`, even when an item carries `learning_send_at`.
  - `components/dev/CleanupTab.test.tsx`: with `learn: false`, there's no "Expired or revoked learn sessions" toggle, and Delete selected doesn't send `learn_sessions`.
  - `learningSurfaces.test.ts`, a text scan:
    - Look at every `.ts`/`.tsx` file under `portal/src`, excluding tests, `pages/learning/`, `components/learning/`, `App.tsx` and `lib/api.ts` (which only declares the types).
    - Rule 1: any file that calls `useLearningAccess(` or imports from `components/learning/` must also contain `useLearningShown(`.
    - Rule 2: any file that contains `learning_send_at` or `'learn_sessions'` must also contain `useLearningShown(` or `app: 'learn'`.
    - Separately, assert the list of files matched by either rule is exactly `InitiativeDetail.tsx`, `WorkerDetail.tsx`, `CertsPanel.tsx`, `Reports.tsx`, `InitiativeTimeline.tsx` and `CleanupTab.tsx`. That way a new consumer fails the test until it's added on purpose.
  - `pages/Reports.tsx`: add `useLearningShown()` to the `canViewLearning` gate at `:258` (`canViewLearning && learningShown`), so the scan holds. Update `Reports.test.tsx`'s status mock to `learn: true` where it tests Learning compliance.
- [ ] **Step 2: Run; they fail.**
  Run: `cd portal && npx vitest run src/lib/systemStatus.test.ts src/layout/learningNav.test.tsx src/components/ProtectedRoute.learning.test.tsx src/App.learningRoutes.test.ts src/pages/WorkerDetail.test.tsx src/pages/InitiativeDetail.test.tsx src/components/workers/CertsPanel.test.tsx src/pages/InitiativeTimeline.test.tsx src/components/dev/CleanupTab.test.tsx src/learningSurfaces.test.ts`
- [ ] **Step 3: Implement**, following the Files list and the Interfaces block.
- [ ] **Step 4: Run the whole portal suite**: `npm --prefix portal test`.
  - Any existing test that now fails only because Learning is hidden by default gets `apps.learn: true` in its status mock. If it has no mock, add one in the `AppShell.test.tsx` style.
  - Change nothing else in those tests, apart from the `appsNav.test.tsx` edits named in Step 1.
  - Then run `cd portal && npx tsc -b`, `cd kiosk && npx tsc -b` and `npm --prefix portal run build`. All pass.
- [ ] **Step 5: Commit:** `feat(portal): Learning shows only once the environment says it runs`

---

### Task 9: Portal: notification settings and filters leave Learning out

**Files:**
- Modify: `portal/src/lib/notificationKinds.ts`. Add `categoriesFor`.
- Modify: `portal/src/components/notifications/SwitchGrid.tsx:98`. Use `categoriesFor(useLearningShown())`.
- Modify: `portal/src/pages/NotificationsInbox.tsx:33-36`. Build the category options inside the component.
- Modify: `portal/src/components/notifications/DeliveryLogTab.tsx:40-47`. Make it `facetGroups(learnOn: boolean)`, called inside the component.
- Modify: `portal/src/components/notifications/NotificationDefaultsTab.tsx:234-237`. With Learning hidden, the note's "Password reset requests and Quiz locked are never emailed" becomes "Password reset requests are never emailed". The rest of the sentence stays.
- Tests: `components/notifications/SwitchGrid.test.tsx`, `pages/NotificationsInbox.test.tsx`, `components/notifications/DeliveryLogTab.test.tsx`, `components/notifications/NotificationDefaultsTab.test.tsx`, `pages/me/MeNotifications.test.tsx`, `lib/notificationKinds.test.ts`.

**Interfaces:**
- Consumes: `useLearningShown()` from `portal/src/lib/useLearningShown.ts` (Task 8).
- Produces: `notificationKinds.categoriesFor(learnOn: boolean)`. It returns `NOTIFICATION_CATEGORIES` when `learnOn` is true, and otherwise the same list without `learning`.

- [ ] **Step 1: Write the failing tests.**
  - `notificationKinds.test.ts`: `categoriesFor(false)` has no `learning` and is one shorter than `categoriesFor(true)`.
  - `SwitchGrid.test.tsx`, in person mode and in defaults mode, with `learn: false`:
    - no row labeled "Learning"
    - 11 rows instead of 12
  - `NotificationsInbox.test.tsx` and `DeliveryLogTab.test.tsx`, with `learn: false`: no "Learning" option in the category filter.
  - `NotificationDefaultsTab.test.tsx`: with `learn: false`, the note says "Password reset requests are never emailed" and doesn't contain "Quiz locked". With `learn: true`, the existing pin stays.
  - Existing tests that expect the Learning row get `learn: true` in their status mock. `SwitchGrid.test.tsx`, `NotificationsInbox.test.tsx` and `DeliveryLogTab.test.tsx` have no `systemStatusContext` mock today, and with no provider the context counts Learning as off. Add a controllable mock to each, in the `AppShell.test.tsx` style, defaulting to `learn: true` so the existing pins (12 rows and the rest) keep holding.
- [ ] **Step 2: Run; they fail.**
  Run: `cd portal && npx vitest run src/lib/notificationKinds.test.ts src/components/notifications/SwitchGrid.test.tsx src/pages/NotificationsInbox.test.tsx src/components/notifications/DeliveryLogTab.test.tsx src/components/notifications/NotificationDefaultsTab.test.tsx src/pages/me/MeNotifications.test.tsx`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `npm --prefix portal test`, `cd portal && npx tsc -b` and `npm --prefix portal run build`. All pass.
- [ ] **Step 5: Commit:** `feat(portal): notification settings and filters leave Learning out when it's off`

---

### Task 10: `ss-stack` runs the strip, refuses Learning seeding, and carries the marker

**Files:**
- Modify: `deploy/stack/api/compose.yml`. Add the `learning-strip` one-off after `migrate` (`:88-94`): `<<: *ss-service`, `profiles: ["jobs"]`, `command: ["serversherpa", "learning-strip"]`, `restart: "no"`.
- Modify: `deploy/stack/ss-stack`:
  - **Marker.** Beside `DEVICES_DB` (`:115-121`), add a comment saying Sirdar's render.yml greps for the line and that the strip runs in `up`. Then the line `LEARNING_STRIP=learning-strip`.
  - **`up`.** Right after `dc api run --rm migrate` (`:464`), add: `if ! app_on learn; then dc api run --rm "$LEARNING_STRIP" || die "the Learning strip failed (see above), so nothing more starts"; fi`.
  - **`seed`.** After `[[ $# -eq 0 ]] || usage` (`:675`), add: `if (( learning )) && ! app_on learn; then die "<fixed seed refusal>"; fi`.
  - **Needs-wiki.** The `die` at `:111` uses the fixed needs-wiki sentence.
  - **Header.** Reword `:22-23` and `:33-38` so `learn` reads as "Learning (portal pages, learner site, emails, kiosk step)". If the command list changes length, keep the `sed -n '6,23p'` range in `usage()` right.
- Modify: `deploy/stack/README.md` `:10` and `:117-125`.
- Modify: `deploy/tests/test_ss_stack.py`:
  - Add a `FAKE_DOCKER` case `*" run --rm learning-strip")` that fails when `FAKE_FAIL_STRIP` is set.
  - Update the needs-wiki pin at `:947-948`.
- Modify: `deploy/tests/test_stack_config.py` `:101`, `:107`, `:186`, `:524`. Add the new service, plus a command and restart check next to `:112`.

**Interfaces:**
- Consumes: the CLI command `learning-strip` (Task 7). Its exit codes are 0 for success and non-zero for a refusal or failure.
- Produces: the marker line `LEARNING_STRIP=learning-strip`. Task 12's grep is `^LEARNING_STRIP=`; that pattern contains no lowercase `learn`.

- [ ] **Step 1: Write the failing tests** in `deploy/tests/test_ss_stack.py`.
  - Every parametrized case below whose app list leaves out `mailpit` writes its `.env` as `SMTP + "STACK_APPS=...\n"`, as the existing `_apps` tests do (`:876`, `:936`, `:995`). Without an SMTP host, `check_mail` dies before `migrate` and the test fails, or passes, for the wrong reason. Each test asserts `out.returncode == 0, out.stderr` before it looks at the calls.
  - `test_up_strips_learning_after_migrate_when_learning_is_off`, parametrized over `STACK_APPS` = `wiki,kiosk,status` and `none`. The call list has `dc(env_dir, "api", "run --rm learning-strip")` immediately after `dc(env_dir, "api", "run --rm migrate")` and before the first api `up` call: `dc(env_dir, "api", WAIT)`, or for `none`, `dc(env_dir, "api", f"{WAIT} --scale wiki-worker=0 --scale wiki-export-worker=0")` (`WAIT` is defined at `:354`).
  - `test_up_never_strips_with_learning_on`, parametrized over `""`, no line, `wiki,learn` and every app: no call contains `learning-strip`.
  - `test_a_failing_strip_stops_up`:
    - Setup: `FAKE_FAIL_STRIP=1`.
    - The return code isn't 0, and stderr has the fixed sentence.
    - The strip is the last call, and no api, web, devices or status `up` follows.
  - `test_seed_learning_refused_when_learning_is_off`:
    - Return code isn't 0, the fixed sentence is shown, and `calls == []`.
    - Plain `seed` with Learning off still runs both label commands.
  - `test_the_strip_marker_names_the_cli_command_and_the_compose_job`:
    - Parse `^LEARNING_STRIP=([a-z-]+)$` from `ss-stack`.
    - Assert that `typer.main.get_command(serversherpa.cli.app).commands` has that name.
    - Assert that `api/compose.yml`, read with yaml, has a service of that name with `command == ["serversherpa", name]`, profile `jobs` and `restart: "no"`.
  - The existing needs-wiki test asserts the new sentence.
- [ ] **Step 2: Run; they fail.**
  Run, from the worktree root: `PYTHONPATH=api/src api/.venv/bin/python -m pytest -c deploy/pytest.ini -q deploy/tests/test_ss_stack.py deploy/tests/test_stack_config.py deploy/tests/test_sirdar_greps.py`.
- [ ] **Step 3: Implement**, following the Files list.
- [ ] **Step 4: Run** the Step 2 command. Everything passes.
  - `test_sirdar_greps.py` must still pass unchanged. The marker adds no lowercase `learn`.
  - `test_stack_config.py` skips without the docker CLI. Confirm it ran (not skipped) on this Mac.
- [ ] **Step 5: Commit:** `feat(stack): up runs learning-strip when Learning is off; seed --learning refuses; marker line`

---

### Task 11: Sirdar API: the Learning lock and the seed choice

**Files:**
- Create: `sirdar/api/migrations/versions/<next>_learning_lock.py`.
  - `<next>` is the next free number after the current head. Today that's `0022`. Check `ls sirdar/api/migrations/versions` and `git log` for an existing `0022` first.
  - Hand-written SQL, as `0021` and `0015` are. The upgrade:

```sql
ALTER TABLE environments ADD COLUMN learning_locked_at timestamptz;
UPDATE environments e SET learning_locked_at = now()
 WHERE 'learn' = ANY (e.apps)
   AND (e.current_sha IS NOT NULL
        OR EXISTS (SELECT 1 FROM deployment_steps s JOIN deployments d ON d.id = s.deployment_id
                    WHERE d.environment_id = e.id AND s.key = 'up' AND s.status = 'succeeded'));
```

  The downgrade drops the column.
- Modify: `sirdar/api/src/sirdar_api/db/models.py:199-251`. Add `learning_locked_at: Mapped[datetime | None]`, with a comment.
- Modify: `sirdar/api/src/sirdar_api/deploy/environments.py`:
  - `_update_apps_and_mail` (`:583-620`): after `apps_on` is computed, `if env.learning_locked_at is not None and not {"learn", "wiki"} <= set(apps_on): raise EnvError("learning_locked")`.
  - `adopt` (`:873`): when `learn` is in `apps_on`, set `env.learning_locked_at = _now()` (or the module's clock helper).
- Modify: `sirdar/api/src/sirdar_api/api/routes/deploy.py`:
  - Add `"learning_locked": 409` to `_ENV_STATUS` (`:398-407`).
  - `_seed_requested` (`:1418-1424`) becomes `_seed_requested(body, env, *, first, snapshot) -> bool`. It allows seeding when the mode is `update`, no snapshot is restored, and either `first` or (`"learn" in env.apps and env.learning_locked_at is None`). Otherwise it refuses with `seed_content_not_allowed`.
  - Pass `env` at the three callers (`:1202`, `:1337`, `:1675`).
- Modify: `sirdar/api/src/sirdar_api/deploy/pipeline.py`. Right after `step.status, step.finished_at = "succeeded", _now()` (`:1651`), outside the existing `up`/slot `elif`, add: `if step.key == "up" and "learn" in env.apps and env.learning_locked_at is None: env.learning_locked_at = _now()`. It is committed with the step.
- Modify: `sirdar/api/src/sirdar_api/deploy/cleanup.py` `reset()` (`:39-51`): set `env.learning_locked_at = None`.
- Modify: `sirdar/api/src/sirdar_api/deploy/serialize.py:144`. Add `"learning_locked_at"`, formatted the way the serializer formats its other timestamps.
- Modify: `sirdar/api/src/sirdar_api/deploy/apps.py:1-10`. Docstring only: `learn` is the whole Learning module.
- Docstrings: `steps.py:39-43`, `models.py:338-339`, `pipeline.py:350` and `deploy.py:1419` say that the Update turning Learning on may seed.
- Tests:
  - `sirdar/api/tests/test_deploy_apps_edit_api.py`
  - `test_deploy_environments_api.py` (`ENV_KEYS` at `:25-31`)
  - `test_deploy_models.py`: bump the nine `== "0021"` head pins to the new revision, and add a migration backfill test
  - `test_deploy_pipeline.py`, `test_deploy_pipeline_do.py`, `test_deploy_pipeline_lan.py`
  - `test_deploy_pipeline_seed.py`: `test_seed_content_only_for_a_first_update`, `:131-143`, must set `learning_locked_at` for its refusal half
  - `test_deploy_apps_api.py` (adopt)
  - `test_deploy_cleanup_reset.py` (the file that covers `cleanup.reset()`)

**Interfaces:**
- Produces:
  - `Environment.learning_locked_at: datetime | None`
  - the error code `learning_locked` (409)
  - `environment_out` key `learning_locked_at` (ISO string or null)
  - the `seed_content` rule above. `DeploymentIn.seed_content` is unchanged.

- [ ] **Step 1: Write the failing tests.**
  - **PATCH:** with `learning_locked_at` set, `{"apps": ["wiki","kiosk","mailpit"]}` and `{"apps": ["kiosk","mailpit"]}` each give `(409, "learning_locked")`. Without the lock, both give 200.
  - **Pipeline:**
    - An Update whose `seed` step is forced to fail (`fake_runner.results["seed"] = RunResult(status="failed", rc=2)`) leaves `learning_locked_at` set.
    - Reset, Restore backup and Roll back plans set it.
    - A plan failing at `render` leaves it NULL.
    - Apps without `learn` leave it NULL.
    - The DigitalOcean and LAN Blue/Green updates set it.
  - **Adopt:** with `STACK_APPS` including `learn`, adopt sets it. Without `learn`, it doesn't.
  - **Cleanup:** cleanup `reset()` clears it.
  - **Migration:** downgrade to `0021`, then insert four environments:
    - learn and `current_sha` set
    - learn with no `current_sha` but a succeeded `up` step
    - learn, never deployed
    - no learn, `current_sha` set

    Upgrade. Only the first two are locked.
  - **Seed:**
    - On a deployed, unlocked, learn-on environment, `POST .../deployments {"mode":"update","seed_content":true}` is accepted. Its plan ends in `["up", ..., "seed"]`, with `extravars["seed_learning"] is True`.
    - On a locked environment it gives 422 `seed_content_not_allowed`.
    - With `mode: "reset"` it gives 422.
  - **Serializer:** `ENV_KEYS` includes `learning_locked_at`.
- [ ] **Step 2: Run; they fail.**
  Run, from `sirdar/api`: `SIRDAR_TEST_DB=sirdar_test_lm PYTHONPATH=src /Users/jrh1812/Developer/BaseCampV3/.claude/worktrees/sirdar/sirdar/api/.venv/bin/python -m pytest -q tests/test_deploy_apps.py tests/test_deploy_apps_api.py tests/test_deploy_apps_edit_api.py tests/test_deploy_environments_api.py tests/test_deploy_pipeline.py tests/test_deploy_pipeline_seed.py tests/test_deploy_pipeline_do.py tests/test_deploy_pipeline_lan.py tests/test_deploy_models.py`
- [ ] **Step 3: Implement**, following the Files list.
- [ ] **Step 4: Run** the Step 2 command, plus `tests/test_deploy_cleanup_reset.py tests/test_deploy_cleanup_route.py`. Everything passes.
- [ ] **Step 5: Commit:** `feat(sirdar): lock Learning on once a deploy starts it; seed on the Update that turns it on`

---

### Task 12: Sirdar playbooks: refuse older code, and print the strip's output

**Files:**
- Modify: `sirdar/api/src/sirdar_api/deploy/ansible/render.yml`. Add two tasks between "Which apps the .env runs" (`:32`) and the learner-site grep, so nothing is written before a refusal:

```yaml
- name: Does this checkout hide Learning when it's off?
  ansible.builtin.command:
    argv: [grep, -qE, "^LEARNING_STRIP=", "{{ ss_stack }}"]
  register: hides_learning
  changed_when: false
  failed_when: false
  when: ss_stack is defined and 'learn' not in stack_apps.split(',')
- name: Refuse it when it doesn't
  ansible.builtin.fail:
    msg: >-
      Learning is off, and this commit predates hiding it: it would still show Learning and send its emails. Deploy a newer commit.
  when: hides_learning is not skipped and hides_learning.rc != 0
```

  Also update the header comment (`:1-14`).
- Modify: `sirdar/api/src/sirdar_api/deploy/ansible/up.yml`. Register the `ss-stack up` command's result and add a debug task that prints `stdout_lines`, as `seed.yml:29-37` does.
- Modify: `sirdar/api/tests/test_deploy_stack_drift.py` and its twin `deploy/tests/test_sirdar_greps.py`:
  - Add `test_the_learning_off_grep_is_render_s_and_finds_only_its_marker`:
    - It is render.yml's only grep for `LEARNING_STRIP`.
    - Against the real `ss-stack`, it finds exactly `["LEARNING_STRIP=learning-strip"]`.
    - It matches none of the frozen older stacks' lines.
  - Extend `test_the_playbook_greps_cover_learn_devices_and_the_commands` (`:153-159`) and its twin, which is named `test_the_learn_devices_and_command_greps_are_all_found` (`deploy/tests/test_sirdar_greps.py:62-67`), to include it.
- Modify: `sirdar/api/tests/test_deploy_playbooks.py`:
  - These tests render with Learning off against frozen pre-marker stacks, so re-parametrize them to keep `learn` on: `:1161-1166`, `:1183-1188` (turn this one into a refusal test), `:1191-1197` and `:1200-1214`.
  - Add a `_render_refused(tmp_path, apps, stack)` helper: the return code isn't 0, the fixed message is in stdout, and `.env` is unchanged.
  - Add refusal tests for each frozen stack × (`"wiki,kiosk"`, `"none"`).
  - Add an acceptance test: the real `ss-stack` with Learning off renders.
  - Add an `up.yml` test that the strip's stdout shows in the play output.
  - Never edit the frozen `CASE_SS_STACK` text (`:1087`) or the other frozen stacks.

**Interfaces:**
- Consumes: the marker line from Task 10.

- [ ] **Step 1: Write the failing tests** listed above.
- [ ] **Step 2: Run; they fail.**
  Run, from `sirdar/api`: `SIRDAR_TEST_DB=sirdar_test_lm PYTHONPATH=src /Users/jrh1812/Developer/BaseCampV3/.claude/worktrees/sirdar/sirdar/api/.venv/bin/python -m pytest -q tests/test_deploy_stack_drift.py tests/test_deploy_playbooks.py tests/test_deploy_stack_external.py`. Also, from the worktree root: `PYTHONPATH=api/src api/.venv/bin/python -m pytest -c deploy/pytest.ini -q deploy/tests/test_sirdar_greps.py`.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** both Step 2 commands. Everything passes.
- [ ] **Step 5: Commit:** `feat(sirdar): refuse pre-switch code with Learning off; show the strip in Start services`

---

### Task 13: Sirdar web: copy, the locked switch, and the seed choice

**Files:**
- Modify: `sirdar/web/src/lib/appRules.ts`:
  - `LEARN_NEEDS_WIKI` (`:19`) gets the fixed sentence.
  - Add `LEARN_HINT` and `LEARN_LOCKED_NOTE`.
  - `appsProblem(form, learnLocked = false)` returns the lock sentence (the same text as `MESSAGES.learning_locked` in Global Constraints) when it's locked and Learning or the wiki is off. `MESSAGES` is private to `sirdarApi.ts` and `appRules.ts` imports only types from it, so keep the sentence as its own exported literal, `LEARNING_LOCKED`, in `appRules.ts`, the way `LEARN_NEEDS_WIKI` already duplicates its message. `sirdarApi.test.ts` pins that the two are equal.
  - Reword the `switchApp` doc comment.
- Modify: `sirdar/web/src/components/AppsMail.tsx` `AppToggles` (`:65-81`):
  - Add the prop `learnLocked?: boolean`.
  - When it's locked, the Learning and Wiki switches are `checked` and `disabled`.
  - After the grid, show `<p className="page-hint">{LEARN_HINT}</p>`.
  - Then show either `LEARN_LOCKED_NOTE` when locked, or the fixed wiki-off note when the wiki is off.
- Modify: `sirdar/web/src/pages/environments/EnvSettings.tsx`:
  - `CODE_FIELD` gets `learning_locked: 'apps'`.
  - Pass `learnLocked={!!env.learning_locked_at}` to `AppToggles` at `:392`.
  - Call `appsProblem(form, learnLocked)` at `:195`.
  - When locked, `patchOf` forces `learn` and `wiki` on.
- Modify: `sirdar/web/src/lib/sirdarApi.ts`:
  - `MESSAGES`: the new `learn_needs_wiki` and `seed_content_not_allowed` sentences, and the new `learning_locked` entry.
  - Add `Environment.learning_locked_at: string | null` (`:593-630`).
  - Update the `DeploymentBody.seed_content` doc comment (`:739-740`).
- Modify: `sirdar/web/src/pages/environments/testData.ts:24`: `ENV` gets `learning_locked_at: null`.
- Modify: `sirdar/web/src/pages/environments/DeployModal.tsx`:
  - Add `seedContent: boolean` to `Attempt`.
  - `offersSeed = mode === 'update' && env.apps.includes('learn') && !env.learning_locked_at && !seeded`
  - A `Toggle` labeled "Seed starter content", default **off**, with the fixed hint. It is rendered after the mode block (`:231`) and outside the `(!slotted || seeded)` block.
  - The update body spreads `seed_content: true` only when the toggle is ticked and offered.
- Modify: `sirdar/web/src/pages/deploy/steps/DataStep.tsx:222`: "the sample learning documents" becomes "Learning's sample documents".
- Tests:
  - `sirdar/web/src/lib/appRules.test.ts`
  - `pages/deploy/steps/ExtrasStep.test.tsx` (`:20,23,37`). `AppsMail.tsx` has no test file of its own; its `AppToggles` is tested through `ExtrasStep.test.tsx` and `EnvSettings.test.tsx`.
  - `pages/environments/EnvSettings.test.tsx` (`:318-325`, `:356-362`)
  - `pages/deploy/flowState.test.ts` (`:247-250`)
  - `pages/environments/DeployModal.test.tsx`
  - `lib/sirdarApi.test.ts`: the code-coverage guard at `:128-185` must find `learning_locked`
  - `pages/deploy/steps/DataStep.test.tsx`

**Interfaces:**
- Consumes:
  - `environment_out.learning_locked_at` and the error code `learning_locked` (Task 11)
  - `DeploymentBody.seed_content`, which is the existing field

- [ ] **Step 1: Write the failing tests.**
  - `appRules.test.ts`: `appsProblem({apps:{...on, learn:false}}, true)` and `appsProblem({apps:{...on, wiki:false, learn:false}}, true)` both return the lock sentence. With `false`, the first returns `''`.
  - `EnvSettings.test.tsx`:
    - **Locked:** `open({ ...ENV, apps: ['wiki','kiosk','learn','status','mailpit'], learning_locked_at: '2026-12-06T12:00:00Z' })`. Learning and Wiki are checked and disabled, and `LEARN_LOCKED_NOTE` shows.
    - **Unlocked:** both are enabled.
    - **Save error:** an `ApiError(409, 'learning_locked', ...)` on save lands on the apps error with the lock sentence.
  - `ExtrasStep.test.tsx`: `LEARN_HINT` shows. The wiki-off note is the new sentence.
  - `DeployModal.test.tsx`:
    - Learning newly on: `open({ ...ENV, apps: [...ENV.apps, 'learn'] })` shows the toggle, unticked, with the hint.
    - Ticking it, then Deploy, sends `{ mode: 'update', git_ref: 'main', seed_content: true }`.
    - Unticked sends no `seed_content`.
    - The toggle isn't offered:
      - when locked
      - when `learn` is off (`ENV` as it is)
      - in Reset mode
      - on a first deploy that restores a `seed_snapshot`
    - It is offered on `DO_ENV` and `LAN_ENV` with `learn` added.
  - `sirdarApi.test.ts`: `errorText` for `learning_locked` and for `seed_content_not_allowed` gives the fixed sentences, and `errorText` for `learning_locked` equals `appRules.LEARNING_LOCKED`. The coverage guard passes.
- [ ] **Step 2: Run; they fail.**
  Run: `npm --prefix sirdar/web test -- src/lib/appRules.test.ts src/pages/deploy/steps/ExtrasStep.test.tsx src/pages/environments/EnvSettings.test.tsx src/pages/environments/DeployModal.test.tsx src/lib/sirdarApi.test.ts src/pages/deploy/flowState.test.ts src/pages/deploy/steps/DataStep.test.tsx`
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run** `npm --prefix sirdar/web test` and `npm --prefix sirdar/web run build`. Both pass.
- [ ] **Step 5: Commit:** `feat(sirdar-web): Learning copy, the locked switch, and seeding on the Update that turns it on`

---

### Task 14: Whole-branch verification

**Files:** none. Fix only what these runs show broken, in the task that owns the code, with its own commit.

- [ ] **Step 1:** Full API suite, in the foreground. It takes about 2 h 10 to 2 h 30 over about 530 test files, and one call may not pass 10 minutes. So run it in chunks of about 25 files: chunk `k` is `$(ls tests/test_*.py | sed -n "$((25*k-24)),$((25*k))p")` for `k = 1..22`. Split a chunk in half if it times out.
  Run: `cd api && SS_TEST_DB=serversherpa_test_learnoff DYLD_FALLBACK_LIBRARY_PATH=/opt/homebrew/lib PYTHONPATH=src .venv/bin/pytest -q <chunk>`
  Expected: 0 failed in every chunk.
- [ ] **Step 2:** The lint comparison from Global Constraints › Lint. New files are clean, and no changed file has more findings than on main.
- [ ] **Step 3:** `npm --prefix portal test`, `cd portal && npx tsc -b`, `npm --prefix portal run build`, `cd kiosk && npx tsc -b`, and `cd kiosk && npx vitest run`. All pass.
- [ ] **Step 4:** `PYTHONPATH=api/src api/.venv/bin/python -m pytest -c deploy/pytest.ini -q deploy/tests`, from the worktree root. It passes, and `test_stack_config.py` ran (not skipped).
- [ ] **Step 5:** The full Sirdar API suite (about 2,990 tests), with Task 11's command, in chunks of test files the way Step 1 does it. 0 failed, apart from the known `test_deploy_vmcommon::test_recording_and_clearing_a_vm_snapshot`, which fails without `SIRDAR_SECRETS_KEY`. Note it if it appears.
- [ ] **Step 6:** `npm --prefix sirdar/web test` and `npm --prefix sirdar/web run build`. Both pass.
- [ ] **Step 7:** Check that `git status` shows no `_dev_reload.py`, no alembic shim and no `dist/` staged.

---

## After the branch is merged (needs Jimmy)

This is the spec's "Proof on a real environment". It needs throwaway Sirdar environments and Jimmy's go-ahead:
1. **Learning off.** Deploy a throwaway environment with Learning off.
   - Sign in as an admin and as a worker manager. There's no Learning menu, tab, panel, report, notification row, filter, role or permission, and `/learning` goes home.
   - A web kiosk clock-in shows no training step.
   - Add people to an initiative and wait past a notification-worker cycle. Mailpit gets no Learning email.
2. **Turn Learning on.** Turn Learning on and Update with "Seed starter content" ticked. Learning appears with its starter content, and the switch shows locked.
3. **A copy of demo.** Build a second throwaway environment with Learning off from a demo snapshot.
   - The Start services log lists what the strip deleted.
   - There's no Learning wiki space, no Learning certification, and nothing from Learning in the inbox, Delivery log, audit log or Reports.
   - Wait past a notification-worker cycle (it also delivers the email outbox). Mailpit receives no Learning email.
