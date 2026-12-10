# Laptop installer on the Devices page: implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: use superpowers:subagent-driven-development. Steps use checkbox (`- [ ]`) syntax.

**Goal:** the kiosk image carries its installer files, install.sh, update.sh and setup.sh stop downloading from GitHub, and the Devices app serves `kiosk-setup.sh` (plus a fixed set of installer files) publicly, with a Laptop Kiosk card on its Apps page.

**Spec:** `docs/superpowers/specs/2026-12-10-laptop-installer-on-devices-design.md`. Read it first.

**Tech stack:**
- installer: bash (bash 3.2 compatible) plus pytest-with-stubs tests in `kiosk_laptop/installer/tests`;
- Devices API: FastAPI (`devices/api`, pytest);
- Devices web: React + Vite + Vitest (`devices/web`).

## Global constraints
- Use American English in all copy, comments and docs.
- Bash 3.2: never use `[a-f]`-style ranges, so spell character sets out. On Linux, `pgrep -f` matches the test's own shell, so check processes by PID.
- `shellcheck kiosk_laptop/installer/{install,launch,update,hostnet,setup}.sh` must be clean.
- `install.sh` and `hostnet.sh` share the byte-identical `# >>> USB label printers` block, and a drift test checks it. Don't touch it.
- `docker-compose.yml` in the installer folder is a template (`__IMAGE__` etc.). Copy it out of the image as is, and render it the same way as today.
- Windows `.ps1` files are out of scope. Leave them unchanged.
- The image folder is exactly `/opt/kiosk-installer/`, holding: `setup.sh install.sh update.sh hostnet.sh launch.sh kiosk_session.py docker-compose.yml`.
- The Devices public path is exactly `/laptop/<name>`, where `<name>` is one of `kiosk-setup.sh install.sh update.sh hostnet.sh launch.sh kiosk_session.py docker-compose.yml`. `kiosk-setup.sh` is served from `setup.sh`.
- The setup.sh placeholder lines are exactly these, one per line, filled by Devices with a single-quoted value:
  - `KIOSK_SERVED_BASE=''   # filled in by the Devices server`
  - `KIOSK_SERVED_ENV=''    # filled in by the Devices server`
- Commit with explicit `git add` paths, ending the message with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never push.
- Run tests in the foreground:
  - `python3 -m pytest -q kiosk_laptop/installer/tests`;
  - `cd devices/api && .venv/bin/pytest -q` (the venv is in the main checkout at `/Users/jrh1812/Developer/BaseCampV3/devices/api/.venv`, so use that interpreter with this worktree's source);
  - `cd devices/web && npx vitest run` (node_modules are in the main checkout's `devices/web`; symlink or point at them, and never run `npm install` in the worktree).

---

### Task 1: Image carries the installer; install.sh and update.sh take helpers from it

**Files:** `kiosk_laptop/Dockerfile`, `kiosk_laptop/installer/install.sh`, `kiosk_laptop/installer/update.sh`, and the tests in `kiosk_laptop/installer/tests/` (test_install_sh.py, test_install_steps.py, test_update_sh.py, plus `test_linux_e2e.sh` kept consistent, `bash -n`). Update `kiosk_laptop/README.md`.

- [ ] **Dockerfile:**
  - COPY the seven files listed in Global constraints into `/opt/kiosk-installer/`, mode 755 for the shell scripts. Never copy the tests.
  - Put the COPY before the final `ARG KIOSK_REVISION` lines, so caching stays sensible.
- [ ] **install.sh, image extraction.** Add `extract_installer IMAGE DEST_DIR`:
  - copy `/opt/kiosk-installer/.` out of the image with `docker create` + `docker cp` + `docker rm`, using the same docker command array install.sh already uses;
  - return non-zero when the image has no such folder.
- [ ] **install.sh, companions.** Companions are obtained in this order:
  1. `KIOSK_TEMPLATE_DIR`, as today, for tests and CI;
  2. otherwise extracted from the kiosk image once it's pulled;
  3. otherwise downloaded from the installer base: `KIOSK_INSTALLER_BASE` when set (a URL whose path ends in `/laptop`, or any URL; files are `$BASE/<name>`), else today's GitHub raw URL.

  Restructure where companions are fetched relative to the image pull if needed, so the image is pulled before the companions are placed. Also:
  - setup.sh is now also placed in the install folder as `$KIOSK_DIR/setup.sh`;
  - log which source was used.
- [ ] **install.sh, Set up kiosk runner.** `render_setup_runner` writes a runner that runs `bash "$KIOSK_DIR/setup.sh" "$@"` (the install-folder copy) and downloads nothing. If the file is missing, it prints a clear message saying to download kiosk-setup.sh from the Devices page.
- [ ] **update.sh, refresh_helpers.** When `KIOSK_INSTALLER_REF` is empty or `main`:
  1. copy `/opt/kiosk-installer/.` out of the **running kiosk container**, the one `installer_ref` already inspects, after the image step has settled (keep the existing ordering comment true);
  2. check each file: `bash -n` for `.sh`, and `python3 -m py_compile` (to a temp location) for `kiosk_session.py`; `docker-compose.yml` must contain `__IMAGE__`, or the extracted copy is simply ignored. **Don't re-render the compose file in update.sh** (out of scope), so leave the compose file alone;
  3. swap each changed file in atomically (write a temp file in the same folder, chmod, mv);
  4. refresh `launch.sh`, `kiosk_session.py` (Linux), `hostnet.sh` (and run it once as today), and now also `update.sh`, `setup.sh` and `install.sh`. Replacing update.sh while it runs is safe only via mv to a new inode; add a comment saying so.

  When the container has no folder, fall back to today's revision-label GitHub refresh, unchanged. A pinned non-main ref keeps today's GitHub behavior. Update the header comments that say update.sh never refreshes itself, and that the runner downloads setup.sh.
- [ ] **Tests** (stub docker as the existing tests do):
  - extraction is used when the image has the folder;
  - the fallback order (template dir, image, `KIOSK_INSTALLER_BASE`, GitHub);
  - the runner runs the local setup.sh;
  - update.sh refreshes from the container, including update.sh itself;
  - a file failing `bash -n` is not installed;
  - no folder falls back to the GitHub refresh;
  - a pinned ref uses GitHub.
- [ ] Run the installer tests and shellcheck, then commit.

### Task 2: setup.sh, served base and suggested environment

**Files:** `kiosk_laptop/installer/setup.sh`, `kiosk_laptop/installer/tests/test_setup_sh.py`.

- [ ] Add the two placeholder lines from Global constraints near the existing `BASE_URL`.
  - When `KIOSK_SERVED_BASE` is non-empty, setup.sh downloads `install.sh` from `$KIOSK_SERVED_BASE/install.sh` instead of GitHub.
  - It exports `KIOSK_INSTALLER_BASE="$KIOSK_SERVED_BASE"` to every install.sh run (through ENGINE_ENV), so install.sh's fallback uses Devices.
  - Validate the base: it must start with `https://` or `http://`, with no quotes, spaces or control characters; otherwise ignore it with a warning.
- [ ] When setup.sh runs from an install folder that has `install.sh` beside it (the runner case: `$(dirname "$0")/install.sh` exists and the script isn't piped), use that local install.sh and download nothing. The existing `KIOSK_SETUP_ENGINE` test hook still wins.
- [ ] `KIOSK_SERVED_ENV` (only `prod`, `rc`, `dev` or `edge` count; anything else is ignored) becomes the preselected environment on a **new** laptop, one with no current environment. A laptop already set up still preselects its current environment. `--env` still wins over both.
- [ ] Tests:
  - a served base is used for install.sh and passed on;
  - a bad base is ignored;
  - the local install.sh is used when present;
  - the served env preselects on a new laptop but not on an existing one;
  - `--env` overrides.

  Run the tests and shellcheck, then commit.

### Task 3: Devices API serves the installer files

**Files:**
- new `devices/api/src/serversherpa_devices/api/routes/laptop.py`;
- `devices/api/src/serversherpa_devices/api/app.py` (include it at the root, and add `laptop` to `_NOT_SPA`);
- `devices/api/src/serversherpa_devices/config.py` (a `laptop_installer_dir` setting; the default resolves to the repo's `kiosk_laptop/installer` when that exists relative to the package, else `/app/kiosk-installer`);
- `devices/Dockerfile` (COPY the seven files into `/app/kiosk-installer/`, and set `DEVICES_LAPTOP_INSTALLER_DIR`);
- `devices/web/vite.config.ts` (proxy `/laptop` to DEVICES_API);
- tests in `devices/api/tests/`.

- [ ] `GET /laptop/{name}`, **public (no auth)**, with `name` from the fixed list in Global constraints only; anything else is a 404. Never build a path from the raw name: map name to file. Respond with:
  - `Content-Type` `text/x-shellscript; charset=utf-8` for `.sh`, `text/x-python; charset=utf-8` for `.py`, `text/yaml; charset=utf-8` for `.yml`;
  - `Content-Disposition: attachment; filename="<name>"`;
  - `Cache-Control: no-cache`;
  - `X-Content-Type-Options: nosniff`.
- [ ] `kiosk-setup.sh` is setup.sh with the two placeholder lines replaced exactly once each:
  - `KIOSK_SERVED_BASE='<public_url without trailing slash>/laptop'`;
  - `KIOSK_SERVED_ENV='<env>'`, where the env comes from the public_url host: `devices.dev.serversherpa.com` gives `dev`, `devices.serversherpa.com` gives `prod`, and anything else gives empty.

  If a placeholder line isn't found exactly once, answer 500 with a clear log line; never serve a half-filled script. The public_url must not contain `'` or newlines (refuse at startup or treat as empty base; your call, documented).
- [ ] If the installer folder or a file is missing, answer 404, and the service still starts.
- [ ] Tests:
  - each allowed name is served;
  - an unknown name, `../`, and an encoded traversal are 404;
  - no auth is needed;
  - placeholders are filled for dev, prod and other hosts;
  - a missing placeholder gives 500;
  - the headers are set.

  Run the devices API tests, then commit.

### Task 4: Devices web, Laptop Kiosk card

**Files:** new `devices/web/web/src/components/LaptopKioskCard.tsx` (+ test), `devices/web/web/src/pages/AppsPage.tsx`, and CSS in `devices/web/web/src/styles/devices.css` only if needed.

- [ ] On the Apps page, after the app cards, add a card matching AppCard's look:
  - title "Laptop Kiosk";
  - subtitle "Ubuntu 22.04 or newer";
  - a primary link-button "Download kiosk-setup.sh" (`href="/laptop/kiosk-setup.sh"`, `download`);
  - the text "Then open Terminal on the laptop and paste:";
  - a code line `bash ~/Downloads/kiosk-setup.sh` with a Copy button using `navigator.clipboard.writeText`, which shows "Copied" briefly and fails quietly;
  - the note "Later runs: double-click Set up kiosk on the laptop's desktop."

  It is shown to everyone who can see the Apps page, on every device type, follows light and dark theme, and has rounded corners like the other cards.
- [ ] Tests (Vitest):
  - the card renders with the link href and download attribute;
  - Copy writes the exact line;
  - it renders while the apps list is loading and when it is empty.

  Run the devices web tests and the type check (`npx tsc --noEmit -p devices/web` or the project's script), then commit.
