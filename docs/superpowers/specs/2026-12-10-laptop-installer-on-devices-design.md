# Laptop kiosk installer on the Devices page

**Status:** approved by Jimmy 2026-12-10 ("make it and no more questions"). Approach B.

## Why

Setting up a laptop today means typing a long `wget …raw.githubusercontent.com… | bash` command from the wiki. Jimmy wants the installer on the Devices page (devices.<env>.serversherpa.com), next to the Android and iOS apps: the person setting up a laptop downloads a script there and runs it on the laptop.

The second reason is that the laptop installer downloads everything from raw.githubusercontent.com: the first command, the install's companion files, and the nightly helper refresh. That stops working when the repo goes private. This change removes those GitHub downloads.

## Decisions (Jimmy)

- Download a script and run it on the laptop. One terminal line (`bash ~/Downloads/kiosk-setup.sh`) for the first run is acceptable. Later runs use the existing **Set up kiosk** desktop icon.
- The installer files are served **publicly**, with no sign-in. They hold no secrets.
- **Approach B:** Devices serves the first download. The kiosk app image carries the rest of the installer files, from the commit it was built from, so scripts always match the app the laptop runs (stable, RC and edge keep their current behavior).

## Approaches considered

- **A. Devices serves every installer file, and the nightly update downloads from Devices.** Simplest, but a laptop's scripts follow the Devices server's version, not the kiosk app it runs, so RC laptops lose their matching scripts.
- **B. Devices serves the first download, and the image carries the rest (picked).** A bit more work in install.sh and update.sh. Scripts and app always match, and update.sh finally updates itself.
- **C. Devices keeps installer files per release.** Keeps per-channel versions, but adds an upload step to every release and a release list in Devices.

## Design

### Devices
- **Public routes** at the app root: `GET /laptop/<name>`, for a fixed list of files:
  - `kiosk-setup.sh` (served from `setup.sh`);
  - `install.sh`, `update.sh`, `hostnet.sh`, `launch.sh`, `kiosk_session.py` and `docker-compose.yml`.

  Any other name is a 404. Files are served as attachments with no-cache.
- **The served `kiosk-setup.sh` has two values filled in** (my call), on marked lines in setup.sh:
  - **the installer base URL:** `<DEVICES_PUBLIC_URL>/laptop`;
  - **the suggested environment, from the Devices public URL's host:** `devices.dev.serversherpa.com` gives `dev`, `devices.serversherpa.com` gives `prod`, and anything else leaves it empty.
- **The files come with the Devices image** (copied from `kiosk_laptop/installer/` at build). Local dev reads the repo folder. Vite proxies `/laptop` to the API.
- **The Apps page has a Laptop Kiosk (Ubuntu) card** for everyone who can open Devices. It has:
  - a "Download kiosk-setup.sh" button;
  - the line `bash ~/Downloads/kiosk-setup.sh` with a Copy button;
  - a note that later runs use the Set up kiosk desktop icon.

  There is nothing to upload.

### setup.sh
- **The installer base** defaults to GitHub raw at `KIOSK_INSTALLER_REF`, as today. When the served base is filled in, setup.sh downloads `install.sh` from there instead, and passes the base on to install.sh.
- **The environment picker** preselects the suggested environment on a new laptop. On a laptop that's already set up, the current environment still wins.
- **Run from the install folder** (the Set up kiosk icon): it uses the `install.sh` beside it and downloads nothing.

### Kiosk image
- **The image carries the installer files** under `/opt/kiosk-installer/`: setup.sh, install.sh, update.sh, hostnet.sh, launch.sh, kiosk_session.py and docker-compose.yml.

### install.sh
- **Companion files** (update.sh, hostnet.sh, launch.sh, kiosk_session.py, docker-compose.yml, and now setup.sh too) **come out of the kiosk image** once it's pulled.
- **Fallback:** when the image has no `/opt/kiosk-installer`, as with images built before this change, companions are downloaded from the installer base. That is the Devices base when given, else GitHub.
- **The Set up kiosk runner** runs `$KIOSK_DIR/setup.sh`, the copy from the image. It no longer downloads anything.

### update.sh
- **After the image step settles,** the helpers are copied out of the running kiosk container's `/opt/kiosk-installer/`. Each file is checked (`bash -n` for shell scripts, a Python compile check for kiosk_session.py) and swapped in atomically.
- **This now includes update.sh, setup.sh and install.sh,** so update.sh updates itself.
- **When the running image has no folder,** today's revision-label GitHub refresh runs instead, unchanged.
- **A `KIOSK_INSTALLER_REF` pinned to something other than main** still wins and uses GitHub, for developers.

### Moving existing laptops over
- **This must ship before the repo goes private.** Existing laptops get the new update.sh through tonight's GitHub-based refresh (which today skips update.sh itself). So the refresh that runs from the old update.sh must fetch update.sh too, or laptops need one Set up kiosk run.
- **My call:** document "run Set up kiosk once" in the guide. The old update.sh can't be changed retroactively.

## Not in scope
- Windows (`install.ps1`), which still downloads from GitHub.
- A `.deb` package.
- The ghcr.io image's visibility. It must stay public after the repo goes private, or laptops need a pull login. That's an operator step for Jimmy.

## Left to the builder
- Exact copy, card layout (match AppCard), and test layout.
- How the image extraction is done (`docker create` + `docker cp`, or `docker cp` from the running container).
