# Laptop setup Custom server Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** The Ubuntu laptop setup's environment step gets a **Custom server**
choice where the person types the API address, the portal address and the
app version. Typed servers share one data folder, which is emptied when the
address changes.

**Architecture:** setup.sh gets a new internal environment tag, `typed`,
next to prod/rc/dev/edge and the existing `custom` (keep current settings).
Its URLs live in `TYPED_API`/`TYPED_PORTAL`/`TYPED_CHANNEL` and go to
install.sh as the usual `--api-url/--portal-url/--channel`. A new install.sh
step, `clear-custom-data`, empties `/var/lib/serversherpa-kiosk-custom` when
it holds another address's data. A root-owned owner file,
`$KIOSK_DIR/custom-data-api`, records which API address the folder's data
belongs to. setup.sh runs that step inside its existing "download" progress
step. The setup snapshot and restore carry the owner file too.

**Tech Stack:** bash (must run on macOS's bash 3.2 and Linux bash), pytest
shell tests with the whiptail/sudo/engine stubs in
`kiosk_laptop/installer/tests/conftest.py`.

**Spec:** `docs/superpowers/specs/2026-12-10-laptop-setup-custom-server-design.md`

## Global Constraints

- bash 3.2: no `${v,,}`, no associative arrays, no `mapfile`, no `[[ =~ ]]`
  captures; `case` patterns and `printf -v` are fine (both already used).
- Every string the plan quotes in "quotes" is exact copy: use it verbatim.
  American English, plain words.
- No password or sign-in for Custom server (Jimmy, 2026-12-10).
- Custom server data folder: `$VAR_LIB/serversherpa-kiosk-custom` (setup.sh)
  = `${KIOSK_VAR_LIB:-/var/lib}/serversherpa-kiosk-custom` (install.sh).
- Owner file: `$KIOSK_DIR/custom-data-api`. One line holding the API address
  with no trailing slash, mode 644, root-owned, written atomically.
- The clear never touches any folder but the custom folder, and never a
  hand-set folder (one that isn't prod, dev or custom).
- Unsent scans are dropped with no stop and no extra check (Jimmy: "drop any
  unsent scans").
- Tests: `python3 -m pytest -q kiosk_laptop/installer/tests` from the worktree
  root. The baseline is green; keep it green.

## Rulings made in this plan (beyond the spec)

- **Hand-set folder:** on a laptop with a hand-set `KIOSK_DATA_DIR` (neither
  prod, dev nor custom), Custom server keeps that folder and clears nothing,
  like every other choice does today.
- **Switch notes:** they follow the data folder, not the server set, so moving
  between prod/dev and a typed server also says what is kept. The note copy
  is in Task 2.
- **Owner file present but differs:** setup.sh's note warns only then. When
  there is no owner file but the folder holds data, install.sh still clears
  it (and logs it) with no note. This state only comes from a run cut short.
- **Going back to the picker:** an empty API or portal box, Cancel/Esc in
  any box, or Cancel on the version menu goes back to the environment
  picker. It never quits.

## Review Focus

1. **Typed address equal to Prod's or Dev's API** (with or without a trailing
   slash): it must use that folder, show no note and never run the clear step.
   Pinned in Task 2 (`test_data_dir_for_custom_server`) and Task 4
   (`test_custom_server_with_prods_address_uses_the_prod_folder`).
2. **A failed or interrupted switch after the clear ran:** Quit/Ctrl+C must
   put the old owner file back, or remove it when there was none. Otherwise
   the next run reuses one server's data for another. Pinned in Task 4.
3. **Addresses that would break config.env or the compose file:** quotes, `$`,
   backslash, spaces, control characters. They are refused in the box, in
   the flags, and again in install.sh. Pinned in Tasks 1 and 2.
4. **Plain (no whiptail) mode:** each box must say how to keep the default and
   how to go back, and EOF must quit cleanly rather than loop. Pinned in
   Task 3.
5. **The kiosk running on the custom folder while it is cleared:** it must be
   stopped first, and when the stop fails nothing may be deleted. Pinned in
   Task 1.

---

### Task 1: install.sh `clear-custom-data` step

**Files:**
- Modify: `kiosk_laptop/installer/install.sh`: the globals near
  `PROD_DATA_DIR` (line ~107); a new function after `move_dev_compose`; and
  `run_step`, both its allowed list and its "Unknown step" message.
- Test: `kiosk_laptop/installer/tests/test_install_steps.py`

**Interfaces:**
- Produces: `CUSTOM_DATA_DIR="${KIOSK_VAR_LIB:-/var/lib}/serversherpa-kiosk-custom"`;
  `clear_custom_data` (reads `KIOSK_DATA_DIR`, `OPT_API_URL`, `KIOSK_DIR`,
  `DOCKER`; dies on failure); the step `--step clear-custom-data`, which runs
  `setup_docker_cli; clear_custom_data`. setup.sh (Task 4) calls it with
  `KIOSK_DATA_DIR=<custom folder>` in the environment and
  `--api-url URL --portal-url URL --channel C`.

- [ ] **Step 1: Write the failing tests**

Add `clear_custom_data` to `STEP_FUNCS`. Add
`("clear-custom-data", ["setup_docker_cli", "clear_custom_data"])` to the
`test_run_step_runs_its_functions_in_order` parameters. Then add tests built
like `_saved`/`move_dev_data`'s: a fake docker that logs to `docker.calls`,
`KIOSK_VAR_LIB=<tmp>/varlib` and a compose file. The body sets
`KIOSK_DIR=…; DOCKER=(fake); KIOSK_DATA_DIR=…; OPT_API_URL=…; clear_custom_data`.

- `test_clear_custom_data_empties_another_servers_folder`: the folder holds
  `identity.json`, `edge.db` and `sub/x`; the owner file says
  `http://10.0.0.5:8000`; the compose file mounts `"<folder>:/data"`.
  `OPT_API_URL=http://10.0.0.9:8000/`. After the run:
  - the folder still exists and `os.listdir(folder) == []`;
  - the owner file reads `"http://10.0.0.9:8000\n"`, mode `0o644`;
  - `docker.calls` has `compose` and ` stop`;
  - stdout has
    `"Cleared the kiosk data kept for http://10.0.0.5:8000 from <folder>, unsent scans included."`.
- `test_clear_custom_data_keeps_the_same_servers_data`: the owner file says
  `http://10.0.0.5:8000/` and `OPT_API_URL=http://10.0.0.5:8000`.
  `identity.json` is kept, there are no docker calls, and stdout has
  `"The kiosk data in <folder> is already for http://10.0.0.5:8000."`.
- `test_clear_custom_data_without_an_owner_clears_and_claims`: there is no
  owner file, the folder holds `edge.db` and the compose file mounts the
  *prod* folder. The folder is emptied, the owner file is written, and
  `docker.calls` has no ` stop` (this kiosk isn't running on it). The
  message names `another server`.
- `test_clear_custom_data_on_a_new_laptop_writes_only_the_owner`: the folder
  is missing. The owner file is written, the folder is still missing, and
  `rc == 0`.
- `test_clear_custom_data_refuses_any_other_folder`: `KIOSK_DATA_DIR` is the
  prod folder, which holds `identity.json`. Exit is non-zero, stderr has
  `"The clear-custom-data step only clears <custom folder>"`, and the prod
  data is intact.
- `test_clear_custom_data_refuses_a_link`: the custom folder is a symlink to
  a folder holding `identity.json`. Exit is non-zero, the target's file is
  intact, and stderr has `"is a symbolic link"`.
- `test_clear_custom_data_deletes_nothing_when_the_kiosk_wont_stop`: the
  fake docker exits 1 for `compose … stop` and 0 otherwise, and the compose
  file mounts the folder. Exit is non-zero, `identity.json` is still there,
  the owner file is unchanged, and stderr has
  `"Couldn't stop the kiosk to clear its data."`.
- `test_clear_custom_data_needs_a_clean_api_url`, parametrized over `""`,
  `"10.0.0.5"` and `"http://x'y"`. Exit is non-zero and nothing is deleted.

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_install_steps.py -k "clear_custom or run_step_runs"`
Expected: FAIL (`clear_custom_data: command not found` / unknown step).

- [ ] **Step 3: Implement**

In install.sh:
- Add `CUSTOM_DATA_DIR`.
- Add `clear-custom-data` to `run_step`'s allowed list and to its "Steps:"
  message. Its case arm is `clear-custom-data) setup_docker_cli; clear_custom_data ;;`.
  There is no `merge_config`: the folder comes from `KIOSK_DATA_DIR` and the
  address from `--api-url`.

`clear_custom_data` does, in order:
1. Trim trailing slashes from `KIOSK_DATA_DIR` and `OPT_API_URL`.
2. If the folder isn't `$CUSTOM_DATA_DIR`, die with
   `"The clear-custom-data step only clears $CUSTOM_DATA_DIR (got '$dir')."`.
3. If the address is empty, die with `"The clear-custom-data step needs --api-url."`.
   Then run `check_url_scheme "The API URL"` and `check_config_value "API URL"` on it.
4. Read the owner: the first line of `$KIOSK_DIR/custom-data-api`, trailing
   slashes trimmed. If it equals the address, print the "already for" info
   line and return 0.
5. If the folder is a symlink (`-L`), die with
   `"$dir is a symbolic link, so the installer won't clear it. Replace the link with a folder, then try again."`.
6. If the folder exists and isn't empty:
   1. If the compose file greps for `"\"$dir:/data\""` and `docker_answers`,
      run `compose stop >/dev/null 2>&1`. On failure die with
      `"Couldn't stop the kiosk to clear its data. Check 'systemctl status docker', then try again."`.
   2. Run `find "$dir" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +`. On
      failure die with `"Couldn't clear $dir."`.
   3. `info` the "Cleared …" line, with `${owner:-another server}`.
7. Write the owner file: `mktemp "$marker.XXXXXX"`, add it to `TMP_FILES`,
   printf the address and a newline, `chmod 644`, then `mv -f`. On failure
   die with `"Couldn't write $marker."`.

Give the function a comment block in the style of `move_dev_data`'s.

- [ ] **Step 4: Run the tests**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_install_steps.py kiosk_laptop/installer/tests/test_install_sh.py`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/installer/install.sh kiosk_laptop/installer/tests/test_install_steps.py
git commit -m "feat(kiosk-installer): clear-custom-data step for the Custom server folder"
```

---

### Task 2: setup.sh: the Custom server model, flags and `--yes`

**Files:**
- Modify: `kiosk_laptop/installer/setup.sh`: globals, the environment table,
  the data folders section, `pick_env`'s `--yes` branch, `usage` and
  `parse_args`.
- Test: `kiosk_laptop/installer/tests/test_setup_sh.py`

**Interfaces:**
- Produces (Tasks 3 and 4 use these):
  - **Globals:** `CUSTOM_DATA_DIR="$VAR_LIB/serversherpa-kiosk-custom"`,
    `CUSTOM_OWNER_FILE="$KIOSK_DIR/custom-data-api"`,
    `TYPED_API`/`TYPED_PORTAL`/`TYPED_CHANNEL` (all `''`) and
    `OPT_API_URL`/`OPT_PORTAL_URL`/`OPT_CHANNEL` (all `''`).
  - **Environment tag `typed`:**
    - `env_api`, `env_portal` and `env_channel` return the `TYPED_*` values;
    - `env_label typed` = `"Custom server"`;
    - `env_short_label typed` = `"Custom"`;
    - `env_desc typed` = `"Type a server address (a LAN or test server)"`;
    - `env_server_set typed` = `url_server_set "$TYPED_API"`.
  - `check_server_url URL`: 0 and silent when the address is good; else 1,
    printing one reason.
  - `derive_portal API`: prints the portal address, or nothing.
  - `custom_owner`: prints the owner file's first line, trailing slashes
    trimmed, or nothing.
  - `current_data_dir`: the folder the laptop's kiosk data is in now.
  - `parse_args` turns `--api-url` into `OPT_ENV=typed`.

- [ ] **Step 1: Write the failing tests**

- **Table:** extend `test_environment_table`'s idea in a new test,
  `test_custom_server_table`. With
  `TYPED_API=http://10.0.0.5:8000 TYPED_PORTAL=http://10.0.0.5:5173 TYPED_CHANNEL=edge`,
  `env_api`, `env_portal`, `env_channel`, `env_label`, `env_short_label` and
  `env_desc` for `typed` give those values, then `Custom server`, `Custom`
  and `Type a server address (a LAN or test server)`.
- **Address check:** `test_check_server_url`, parametrized.
  - **Good:** `http://10.10.48.20:8000`, `https://api.example.com` and
    `http://kiosk-lab:8000/api`.
  - **Bad, with their reasons:**
    - `""` → `"Type an address, like http://10.10.48.20:8000."`
    - `10.10.48.20:8000`, `ftp://x`, `http://` and `http:///x` →
      `"The address must start with http:// or https:// and a server name or IP, like http://10.10.48.20:8000."`
    - `http://a b`, `http://x'y`, `http://x"y`, `http://x$y`, `http://x\y`,
      a tab inside, and a backtick inside →
      `"The address can't contain spaces, quotes, $ or \ characters."`
- **Portal derivation:** `test_derive_portal`.
  - `https://api.example.com` → `https://portal.example.com`
  - `http://api.lab:8000` → `http://portal.lab:8000`
  - `http://10.10.48.20:8000` → `""`
  - `https://apiary.example.com` → `""`
- **Folders:** `test_data_dir_for_custom_server`, parametrized over
  `TYPED_API`.
  - `http://10.0.0.5:8000` → `varlib/serversherpa-kiosk-custom`
  - `https://api.serversherpa.com/` → `varlib/serversherpa-kiosk`
  - `https://api.dev.serversherpa.com` → `varlib/serversherpa-kiosk-dev`
  - With a saved hand-set folder `/srv/kiosk`, every case → `/srv/kiosk`.
- **Custom folder isn't "hand-set":** add the case
  `("prod", "varlib/serversherpa-kiosk-custom", "varlib/serversherpa-kiosk")`
  to `test_data_dir_for_follows_the_server_set`.
- **Engine args:** `test_set_engine_args_for_a_custom_server`:
  `set_engine_args typed` gives `--api-url <TYPED_API> --portal-url <TYPED_PORTAL> --channel <TYPED_CHANNEL>`
  and `ENGINE_DATA_DIR` = the custom folder.
- **Notes:** `test_server_set_note_for_custom_servers`. Each case writes a
  config (and, for some, an owner file) and checks
  `server_set_note FROM typed` (or `… prod`) exactly. NEW is
  `http://10.0.0.9:8000` and OLD is `http://10.0.0.5:8000`.

  | From (config) | Owner file | To | Note |
  | --- | --- | --- | --- |
  | Prod, standard folder | none | typed NEW | "This laptop will use a separate kiosk for http://10.0.0.9:8000. Its production kiosk data is kept for when you switch back." |
  | Prod | OLD | typed NEW | the same two sentences, then " The kiosk data kept for http://10.0.0.5:8000 is cleared, unsent scans included, and this laptop starts as a new kiosk on http://10.0.0.9:8000." |
  | OLD (custom), custom folder | OLD | typed NEW | only "The kiosk data kept for http://10.0.0.5:8000 is cleared, unsent scans included, and this laptop starts as a new kiosk on http://10.0.0.9:8000." |
  | OLD (custom), custom folder | OLD | typed OLD/ | "" |
  | OLD (custom), custom folder | OLD | prod | "This laptop will use a separate production kiosk. Its kiosk data for http://10.0.0.5:8000 is kept for when you switch back." |
  | Prod | none | typed `https://api.serversherpa.com` | "" |
  | Hand-set `/srv/kiosk` | OLD | typed NEW | "" |

  The existing `test_server_set_note` cases must still pass unchanged.
- **Flags:** `test_parse_args_custom_server_flags`.
  - `parse_args --env custom --api-url http://10.0.0.5:8000/ --channel edge`
    then `echo "$OPT_ENV|$OPT_API_URL|$OPT_PORTAL_URL|$OPT_CHANNEL"` →
    `typed|http://10.0.0.5:8000||edge`. The address is trimmed.
  - `--api-url=URL` and `--portal-url=URL` forms work.
  - `--api-url` without `--env` gives `typed`.
  - `--env custom` alone still gives `custom`.
- **Flag errors:** `test_parse_args_custom_server_errors`, parametrized. Each
  returns 2 with stderr:
  - `--env prod --api-url http://x` → `"--api-url, --portal-url and --channel go with --env custom."`
  - `--portal-url http://x` → `"--portal-url and --channel need --api-url."`
  - `--channel beta` → same
  - `--api-url 10.0.0.5` → `"--api-url: The address must start with http:// or https:// and a server name or IP, like http://10.10.48.20:8000."`
  - `--api-url http://x --portal-url "http://a b"` → `"--portal-url: The address can't contain spaces, quotes, $ or \ characters."`
  - `--api-url http://x --channel nightly` → `"Unknown channel 'nightly' (use stable, beta or edge)."`
  - `--api-url` (no value) → `"--api-url needs a value."`
- **`--yes`:** `test_yes_mode_custom_server`, with `KIOSK_SETUP_YES=1`.
  - **Given portal:** `OPT_ENV=typed OPT_API_URL=http://10.0.0.5:8000 OPT_PORTAL_URL=http://10.0.0.5:5173`
    on a prod-stable laptop, then `pick_env` →
    `CHOSEN_ENV=typed TYPED_API=http://10.0.0.5:8000 TYPED_PORTAL=http://10.0.0.5:5173 TYPED_CHANNEL=stable`.
    stdout has the prod→typed note.
  - **Derived portal:** `OPT_API_URL=https://api.lab.example.com` and
    `OPT_CHANNEL=edge` → `TYPED_PORTAL=https://portal.lab.example.com` and
    `TYPED_CHANNEL=edge`.
  - **Channel default:** a saved channel of `beta` and no `OPT_CHANNEL` →
    `TYPED_CHANNEL=beta`.
  - **No portal:** `OPT_API_URL=http://10.0.0.5:8000` with no portal →
    `pick_env` returns 1, with stderr
    `"Can't work out the portal address from http://10.0.0.5:8000; pass --portal-url."`.
- **Help:** `test_bad_arguments`'s help check also asserts that
  `"--api-url URL"`, `"--portal-url URL"` and `"--channel NAME"` are in
  `main --help`.

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_setup_sh.py`
Expected: the new tests FAIL; the old ones PASS.

- [ ] **Step 3: Implement**

- **Table:** add `typed` to the environment table functions as listed in
  Interfaces.
- **`check_server_url`:**
  1. Empty → the "Type an address" reason.
  2. Then the characters check:
     `case "$1" in *[[:space:][:cntrl:]\'\"\$\\\`]*)` → the "can't contain"
     reason.
  3. Then the scheme check: `http://[!/]*|https://[!/]*` passes; anything
     else gets the "must start" reason.
- **`derive_portal`:** the same rule as install.sh's `derive_portal_url`
  (only a leading `api.` host label becomes `portal.`), on the trimmed
  address.
- **`saved_custom_data_dir`:** also treats `$CUSTOM_DATA_DIR` as standard.
  Update its comment to "hand-set folder".
- **`data_dir_for typed`:**
  1. A hand-set folder wins.
  2. Else by `url_server_set "$TYPED_API"`: prod → `PROD_DATA_DIR`,
     dev → `DEV_DATA_DIR`, other → `CUSTOM_DATA_DIR`.
  3. Other environments are unchanged.
- **`current_data_dir`:** the trimmed `SAVED_DATA_DIR`, except:
  - empty or the prod folder, with a saved API on the dev servers →
    `DEV_DATA_DIR` (move-dev-data puts it there before anything runs);
  - empty otherwise → `PROD_DATA_DIR`.
- **`server_set_note FROM TO`:** rewrite it to follow folders.
  1. Print nothing when FROM is `none` or there's a hand-set folder.
  2. `from_dir=$(current_data_dir)`; `to_dir` is `from_dir` when TO is
     `custom`, else `data_dir_for TO`.
  3. If they differ, print the move sentence:
     `"This laptop will use <to>. <from> is kept for when you switch back."`
     - `<to>` is `a separate production kiosk`, `a separate dev kiosk` or
       `a separate kiosk for <TYPED_API>`.
     - `<from>` is `Its production kiosk data`, `Its dev kiosk data` or
       `Its kiosk data for <owner, else SAVED_API>`.
  4. If `to_dir` is the custom folder and the non-empty owner differs from
     the trimmed `TYPED_API`, add the clear sentence (separated by one space
     when the move sentence is there too).
- **`parse_args`:**
  - Accept `--api-url`, `--portal-url` and `--channel`, in both the `X V`
    and `X=V` forms, the same way `--env` does today. Store the URLs trimmed.
    A missing value gives "`<flag>` needs a value.".
  - After the loop, check in this order:
    1. `--portal-url` or `--channel` without `--api-url`;
    2. `--api-url` with an `OPT_ENV` other than empty or `custom`;
    3. each URL, through `check_server_url` (prefix the reason with
       "`<flag>`: ");
    4. the channel.
  - Then set `OPT_ENV=typed` when `--api-url` was given.
- **`pick_env`:**
  - `--env` highlights `typed` when `OPT_ENV=typed`.
  - In the `--yes` branch, `typed` sets the `TYPED_*` values:
    - `TYPED_API` = `OPT_API_URL`;
    - `TYPED_PORTAL` = `OPT_PORTAL_URL`, or the derived one, or the error
      above with return 1;
    - `TYPED_CHANNEL` = `OPT_CHANNEL`, else `SAVED_CHANNEL`, else `stable`.

    It then prints the note and sets `CHOSEN_ENV`, as today.
  - Change the unknown-environment message to "choose prod, rc, dev, edge or
    custom." only if it reads wrong. Otherwise leave it alone.
- **`usage`:** add the three flags, one line each:
  - `--api-url URL` "with --env custom: the API address of a server you name (a LAN or test server)"
  - `--portal-url URL` "its portal address (default: the API address with api. changed to portal.)"
  - `--channel NAME` "its app version: stable, beta or edge (default: the laptop's current one, or stable)"

  Update the `--env` line to say custom is either a server you name (with
  `--api-url`) or "keep this laptop's current settings".

- [ ] **Step 4: Run the tests**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_setup_sh.py`
Expected: all PASS.

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/installer/setup.sh kiosk_laptop/installer/tests/test_setup_sh.py
git commit -m "feat(kiosk-setup): Custom server environment, flags and switch notes"
```

---

### Task 3: setup.sh: the Custom server boxes in the picker

**Files:**
- Modify: `kiosk_laptop/installer/setup.sh`: the UI layer (a new
  `ui_input` after `ui_menu`) and the screens (a new `ask_typed` before
  `pick_env`, plus `pick_env`'s interactive loop).
- Test: `kiosk_laptop/installer/tests/test_setup_sh.py`

**Interfaces:**
- Consumes (Task 2): `check_server_url`, `derive_portal`, the `TYPED_*` and
  `OPT_*` globals, and `server_set_note`.
- Produces:
  - `ui_input TITLE TEXT DEFAULT`: prints the answer; 1 on Cancel, Esc or EOF.
  - `ask_typed`: sets the `TYPED_*` values; 1 = back to the picker.

- [ ] **Step 1: Write the failing tests**

- **`test_ui_input_whiptail`:**
  - `ui_init; ui_input T "Say" pre` with answers `["0 typed"]` prints
    `typed`.
  - The whiptail call has `--inputbox`, `Say` and `pre` as its last
    argument, plus `--backtitle`.
  - With no answers (Esc) it returns 1.
- **`test_ui_input_plain`:** with `KIOSK_SETUP_PLAIN=1`:
  - tty `"\nhello\n"` and two calls with default `pre` print `pre` then
    `hello`;
  - tty.out has `"Press Enter to keep: pre"`;
  - with an empty default the line isn't shown;
  - EOF returns 1.
- **`test_ask_typed_takes_three_answers`:** on a prod-stable laptop:
  - answers `["0 http://10.0.0.5:8000/", "0 http://10.0.0.5:5173", "0 beta"]`
    give `TYPED_API=http://10.0.0.5:8000`, `TYPED_PORTAL=http://10.0.0.5:5173`
    and `TYPED_CHANNEL=beta`;
  - the API box's default is empty (last argument `""`);
  - the version menu's `--default-item` is `stable`;
  - its items read `"Stable  released versions"`, `"Beta  release candidates"`
    and `"Edge  every build of main"`;
  - its text is `"Choose the app version for this laptop."`.
- **`test_ask_typed_derives_the_portal_box`:** after the API answer
  `https://api.lab.example.com`, the portal box's default is
  `https://portal.lab.example.com`.
- **`test_ask_typed_bad_address_says_why_and_asks_again`:**
  - answers `["0 10.0.0.5", "0", "0 http://10.0.0.5:8000", "0 http://10.0.0.5:5173", "0 stable"]`;
  - the second call is a `--msgbox` whose text has the "must start" reason;
  - the third call (the API box again) has `10.0.0.5` as its default;
  - it ends with `TYPED_API=http://10.0.0.5:8000`.
- **`test_ask_typed_goes_back`:** `ask_typed; echo rc=$?` gives `rc=1` for
  each of:
  - an empty API answer (`["0 "]`);
  - Cancel in the API box (`["1"]`);
  - Cancel at the version menu (`["0 http://x", "0 http://y", "1"]`).
- **`test_ask_typed_starts_from_a_custom_laptops_settings`:**
  - the config is `http://10.0.0.5:8000`, `http://10.0.0.5:5173`, `edge`
    and the custom folder;
  - `CURRENT_ENV=custom`;
  - the API box's default is `http://10.0.0.5:8000`, the portal box's default
    (API unchanged) is `http://10.0.0.5:5173`, and the version
    `--default-item` is `edge`.
- **`test_ask_typed_starts_from_the_flags`:** `OPT_API_URL=https://api.lab.example.com`
  and `OPT_CHANNEL=edge`, on a prod laptop, are the defaults.
- **`test_picker_offers_custom_server_on_every_laptop`:**
  - on a new laptop and a prod laptop the menu has the tag `typed`, whose
    item reads `"Custom server  Type a server address (a LAN or test server)"`;
  - on a new laptop, answers
    `["0 typed", "0 http://10.0.0.5:8000", "0 http://10.0.0.5:5173", "0 stable"]`
    give `chosen=typed` and no `--yesno`.
- **`test_picker_custom_server_from_prod_shows_the_note`:** on a prod laptop,
  answers `["0 typed", "0 http://10.0.0.5:8000", "0 http://10.0.0.5:5173", "0 stable", "0"]`:
  - the `--yesno` call has
    `"This laptop will use a separate kiosk for http://10.0.0.5:8000."`;
  - `chosen=typed`.
- **`test_picker_back_from_the_custom_server_boxes`:** answers
  `["0 typed", "1", "0 prod"]` give `chosen=prod`, and the menu was shown
  twice.
- **`test_env_option_with_api_url_highlights_custom_server`:**
  `OPT_ENV=typed OPT_API_URL=http://10.0.0.5:8000`, then `pick_env`. The
  menu's `--default-item` is `typed`, and the API box's default is
  `http://10.0.0.5:8000`.
- **`test_plain_custom_server`:** `KIOSK_SETUP_PLAIN=1`, a new laptop and a
  tty that picks Custom server by its number:
  - Custom server is item 5 on a non-custom laptop;
  - the tty lines are `"5\nhttp://10.0.0.5:8000\nhttp://10.0.0.5:5173\n\n"`
    (Enter keeps `stable`);
  - result: `chosen=typed TYPED_CHANNEL=stable`;
  - tty.out has `"Leave it empty to go back."`.

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_setup_sh.py -k "ui_input or ask_typed or custom_server or highlights_custom"`
Expected: FAIL.

- [ ] **Step 3: Implement**

- **`ui_input`:**
  - **whiptail:** `wt --backtitle "$BACKTITLE" --title "$1" --inputbox "$2" $size "$3"`,
    with the size from `wt_size "$2" 8`. Return its rc (Cancel 1, Esc 255
    → return 1).
  - **plain:**
    1. `plain_title`, then `tty_say` the text.
    2. When there's a default, `tty_say "Press Enter to keep: $3"`.
    3. `plain_ask '> '`, then `plain_read`. EOF → `tty_say ''` and return 1.
    4. An empty answer prints the default.
- **`ask_typed`:**
  - **Start values:** each of `TYPED_API`, `TYPED_PORTAL` and
    `TYPED_CHANNEL` keeps its value from an earlier try in this run. If it
    has none, it comes from:
    - the flag (`OPT_*`);
    - for `CURRENT_ENV=custom`, the saved address;
    - for the channel, `SAVED_CHANNEL`;
    - else empty, or `stable` for the channel.
  - **API box:** title `"Custom server"`, text
    `"Type the API address of the server, like http://10.10.48.20:8000. Leave it empty to go back."`.
  - **Portal box:** same title, text
    `"Type the portal address of the server (where its web app opens). Leave it empty to go back."`.
    Its default is the start portal when the API answer (trimmed) equals the
    start API, else `derive_portal` of the answer.
  - **Answers:** each is trimmed of trailing slashes.
    - An empty answer, or a `ui_input` that returns 1, returns 1.
    - A bad answer shows `ui_msg "Custom server" "<reason>"` and asks the
      same box again, with the bad answer as the default.
  - **Version:**
    `ui_menu "Custom server" "Choose the app version for this laptop." <start channel> stable "Stable  released versions" beta "Beta  release candidates" edge "Edge  every build of main"`.
    It returns 1 on cancel.
  - Set the three `TYPED_*` values only when all three answers are in.
- **`pick_env` interactive loop:**
  - The item loop runs over `prod rc dev edge custom typed`. Keep the
    custom-only-when-current rule, and `typed` is always offered.
  - After `ui_menu`, a `typed` answer runs `ask_typed || continue` (back to
    the menu) before the note.
  - Highlight `typed` when `OPT_ENV=typed`.
  - Keep the existing intro text.

- [ ] **Step 4: Run the tests**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_setup_sh.py`
Expected: all PASS. The existing picker tests are unchanged, except that
any test asserting the exact item list must now allow the `typed` item.
Update such an assertion only if it lists every tag.

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/installer/setup.sh kiosk_laptop/installer/tests/test_setup_sh.py
git commit -m "feat(kiosk-setup): Custom server boxes in the environment picker"
```

---

### Task 4: setup.sh: clear step, snapshot/restore, full runs and docs

**Files:**
- Modify: `kiosk_laptop/installer/setup.sh`: `snapshot_config`,
  `restore_config`, `run_setup_step` and a new `clear_custom_step`.
- Modify: `kiosk_laptop/README.md`: the Environment table under step 2, the
  `--yes` example paragraph, and the "On Ubuntu the setup keeps production
  and dev data apart" list.
- Test: `kiosk_laptop/installer/tests/test_setup_sh.py`

**Interfaces:**
- Consumes: the Task 1 step `clear-custom-data`, and from Task 2
  `CUSTOM_DATA_DIR`, `CUSTOM_OWNER_FILE` and `set_engine_args typed`.
- Produces: `clear_custom_step LOG`, which runs `engine_step clear-custom-data LOG`
  only when `ENGINE_DATA_DIR` is `$CUSTOM_DATA_DIR`, else returns 0.

- [ ] **Step 1: Write the failing tests**

- **`test_new_laptop_custom_server_runs_the_clear_step`:**
  - `FLOW + 'main'` with answers
    `["0", "0 typed", "0 http://10.0.0.5:8000", "0 http://10.0.0.5:5173", "0 stable", "1"]`;
  - the engine steps end
    `[…, "move-dev-data", "clear-custom-data", "download", "start", "login-items", "launcher"]`;
  - the `clear-custom-data` and `download` lines both carry
    `--api-url http://10.0.0.5:8000 --portal-url http://10.0.0.5:5173 --channel stable`
    and the data dir `<tmp>/varlib/serversherpa-kiosk-custom`.
- **`test_yes_mode_custom_server_run`:**
  `main --env custom --api-url http://10.0.0.5:8000 --portal-url http://10.0.0.5:5173 --yes`
  runs the same steps with no `wt.log`, and stdout has "Done.".
- **`test_custom_server_with_prods_address_uses_the_prod_folder`:**
  - a `--yes` run with `--api-url https://api.serversherpa.com/ --portal-url https://portal.serversherpa.com`;
  - there's no `clear-custom-data` step;
  - the download's data dir is the prod folder.
- **`test_keep_current_settings_never_clears`:**
  - a laptop on `http://10.0.0.5:8000` with the custom folder;
  - `main --env custom --yes`;
  - there's no `clear-custom-data` step.
- **`test_quit_after_a_failed_custom_switch_restores_the_owner`:**
  - a laptop on typed OLD, custom folder, owner file `OLD\n`;
  - the fake engine's `clear-custom-data` writes NEW to the owner file. Do
    this with a tiny wrapper engine that writes
    `"$KIOSK_DIR/custom-data-api"` when the step is `clear-custom-data`,
    then delegates to the stub.
  - `engine.fail` = `start`;
  - interactive answers pick typed NEW and Continue at the note, then
    Quit;
  - after the run the owner file reads `OLD\n` again, and config.env is the
    old one.
- **`test_restore_removes_an_owner_the_snapshot_did_not_have`:**
  - a prod laptop with no owner file, switching to typed NEW;
  - the wrapper engine writes the owner, and `start` fails, then Quit;
  - after the run there is no owner file.
- **`test_snapshot_keeps_the_owner_file`:**
  `snapshot_config` copies `custom-data-api` into `setup-snapshot/` when it
  exists, and doesn't create one when it doesn't.

- [ ] **Step 2: Run them to see them fail**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests/test_setup_sh.py -k "custom_server_run or clear_step or prods_address or never_clears or owner"`
Expected: FAIL.

- [ ] **Step 3: Implement**

- **`run_setup_step` download:**
  `engine_step move-dev-data "$2" && snapshot_config && clear_custom_step "$2" && engine_step download "$2"`.
- **`snapshot_config`:** when `$CUSTOM_OWNER_FILE` exists, also
  `as_root cp -p` it to `$snap/custom-data-api`. This happens inside the
  existing `if [ -f config.env ]` block.
- **`restore_config`:** before `run_engine restart`, either
  `as_root cp -p "$snap/custom-data-api" "$CUSTOM_OWNER_FILE"` when the
  snapshot has it, or `as_root rm -f "$CUSTOM_OWNER_FILE"` when it doesn't.
  Return 1 on a failed copy.
- **README:**
  - **Environment table:** add a row `| Custom server | The API and portal addresses you type | The version you pick (stable, beta or edge) |`
    under "Custom (keep current settings)". Add one sentence: "Custom server
    is for a LAN or test server; it asks for the API address, the portal
    address (filled in when the API address starts with `api.`) and the app
    version, then checks that the server answers."
  - **`--yes` example:** add
    `… | bash -s -- --env custom --api-url http://10.10.48.20:8000 --portal-url http://10.10.48.20:5173 --yes`
    with one line saying `--portal-url` can be left out when the API
    address starts with `api.`.
  - **Data folders list:** add "custom server data (Custom server):
    `/var/lib/serversherpa-kiosk-custom`". Then add: "All typed servers
    share it: when a laptop moves to a different custom address, the setup
    empties it first (the kiosk's identity, sign-ins and any unsent scans are
    dropped) and the laptop starts as a new kiosk on that server. Going back
    to the same address keeps it. `/opt/serversherpa-kiosk/custom-data-api`
    records which address the folder belongs to."

- [ ] **Step 4: Run the whole installer suite**

Run: `python3 -m pytest -q kiosk_laptop/installer/tests`
Expected: all PASS, and `bash -n kiosk_laptop/installer/setup.sh kiosk_laptop/installer/install.sh`
is silent.

- [ ] **Step 5: Commit**

```bash
git add kiosk_laptop/installer/setup.sh kiosk_laptop/installer/tests/test_setup_sh.py kiosk_laptop/README.md
git commit -m "feat(kiosk-setup): clear a Custom server folder on address change; snapshot keeps its owner"
```

---

## After the branch merges (controller, not a subagent task)

- **Wiki:** update the laptop kiosk guide on the dev wiki (node
  `7424d592-de1b-44aa-8d9f-a4f4c5ea0689`, last published as v6 by the
  `guide_v6.py` script pattern). Add a short Custom server section with the
  same facts as the README.
- **Rebuild:** the kiosk image (so `/opt/kiosk-installer` carries the new
  setup.sh and install.sh) and the Devices server (which serves
  `/laptop/kiosk-setup.sh` from the repo copy). Follow the deploy steps in
  memory `laptop-installer-devices`.
- **Memory:** update `kiosk-installer.md`.
