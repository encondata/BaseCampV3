# ServerSherpa Kiosk — Laptop Edition

## What it is

The ServerSherpa kiosk running on a laptop. Today it prints labels over WebUSB
and scans; FX9600 RFID support comes next. After one online sign-in and Kiosk
Setup it keeps working without a network connection and uploads its scans when
the cloud is reachable again.

## Requirements

- Windows 10 22H2 (build 19045) or Windows 11, macOS 13 or later, or a Linux
  system that runs systemd. The guided setup (see Install) needs Ubuntu 22.04
  or newer (amd64) and 10 GB free on `/var/lib`.
- Docker. On Windows and macOS the installer installs Docker Desktop for you.
  On Linux it installs Docker Engine if it is missing.
- Chrome or Edge (WebUSB label printing does not work in other browsers).
- Docker Desktop licensing: it is free only for organizations with fewer than
  250 employees and less than $10M in annual revenue. Above that, each Windows
  or macOS laptop needs a paid Docker seat. Linux uses Docker Engine, which
  has no such limit.

## Install

### Ubuntu (recommended)

On Ubuntu 22.04 or newer, run the guided setup:

```
wget -qO- https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/setup.sh | bash
```

It uses `wget` because a fresh Ubuntu has no `curl`. It asks for your password
(it needs `sudo`) and then shows three screens:

1. **What this laptop has.** A checklist, each row marked `[ OK ]` (nothing to
   do), `[ ADD ]` (the setup installs it) or `[ FIX ]` (a problem you must fix
   first, such as too little disk space; fix it, then choose Check again).
2. **Environment.** Pick where this kiosk connects:

   | Environment | Servers | Channel |
   | --- | --- | --- |
   | Prod | Production | `stable` (released versions) |
   | RC | Production | `beta` (release candidates) |
   | Dev | Dev | `beta` (release candidates) |
   | Edge | Dev | `edge` (every build of `main`) |
   | Custom (keep current settings) | This laptop's current settings | Unchanged |
   | Custom server | The API and portal addresses you type | The version you pick (stable, beta or edge) |

   A new laptop starts on Prod. Custom keeps whatever server addresses and
   channel are already in `config.env`. Custom server is for a LAN or test
   server; it asks for the API address, the portal address (filled in when
   the API address starts with `api.`) and the app version, then checks that
   the server answers.
3. **Installing.** Each step shows its progress. If one fails, choose
   **Try again** (re-runs only that step), **Show details** (the end of the
   log) or **Quit**. The log is `/var/log/serversherpa-kiosk-setup.log`.
   Quit after a failed switch puts the laptop back on its previous
   environment.

Run the same command again to update in place: it preselects the laptop's
current environment.

To run it without questions, name the environment and add `--yes`; it stops on
any problem:

```
wget -qO- https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/setup.sh | bash -s -- --env edge --yes
```

For a Custom server, add its addresses. `--portal-url` can be left out when
the API address starts with `api.`:

```
wget -qO- https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/setup.sh | bash -s -- --env custom --api-url http://10.10.48.20:8000 --portal-url http://10.10.48.20:5173 --yes
```

The setup also puts a **Set up kiosk** icon on the desktop. It runs the
`setup.sh` in the install folder, which came out of the kiosk image and which
the nightly update keeps current, and downloads nothing. If that file is
missing, it says to download `kiosk-setup.sh` from the Devices page.

`install.sh` (below) remains the command for macOS and other Linux, and has
the flags for per-laptop settings.

### Windows, macOS and other Linux

Windows (PowerShell):

```
irm https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.ps1 | iex
```

macOS and Linux:

```
curl -fsSL https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.sh | bash
```

To pass flags on macOS or Linux, use
`curl -fsSL .../install.sh | bash -s -- --channel edge`. On Windows, use the
scriptblock form, which accepts the flags:

```
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.ps1))) -Channel edge
```

You can also run `install.ps1` or `install.sh` from a checkout with the same
flags.

On macOS and Linux, `install.sh` takes its companion files (the compose
template, `update.sh`, `launch.sh`, `hostnet.sh`, `kiosk_session.py`,
`setup.sh` and itself) out of the kiosk image's `/opt/kiosk-installer` once
the image is pulled, so they always match the app the laptop runs. `setup.sh`
and `install.sh` land in the install folder too. An image without that folder
(built before it existed) means they are downloaded instead, from
`KIOSK_INSTALLER_BASE` when it is set (a URL such as the Devices page's
`https://devices.serversherpa.com/laptop`; files are `BASE/NAME`, and
`setup.sh` is `kiosk-setup.sh` under a base ending in `/laptop`), else from
GitHub at `KIOSK_INSTALLER_REF`. A base that doesn't start with `https://` or
`http://`, or has quotes, spaces or control characters, is ignored with a
warning. The install log says which source was used.

| macOS / Linux | Windows | Meaning |
| --- | --- | --- |
| `--api-url URL` | `-ApiUrl URL` | Cloud API (default `https://api.serversherpa.com`). |
| `--portal-url URL` | `-PortalUrl URL` | Portal address (default: the API URL with `api.` replaced by `portal.`). |
| `--channel NAME` | `-Channel NAME` | The release channel (see below): `stable` (default), `beta` or `edge`. Windows takes `stable` or `edge` only for now. |
| `--yes` | `-Yes` | Never prompt. |
| `--start-fresh` | `-StartFresh` | Don't copy an earlier (manually installed) kiosk's data; this laptop gets a new identity. |

Channels (each moves when the `kiosk-laptop-image` workflow publishes):

| Channel | Image tag | What it gets |
| --- | --- | --- |
| `stable` (default) | `:stable` | Releases only: a `kiosk-laptop-vX.Y.Z` tag. |
| `beta` | `:beta` | Release candidates (a `kiosk-laptop-vX.Y.Z-rcN` tag) and every release, so it is never older than `stable`. For laptops that try a release first. macOS and Linux only for now. |
| `edge` | `:edge` | Every build of `main`. For test laptops. |

What it does: installs Docker if needed, saves your settings in
`config.env`, writes `docker-compose.yml`, downloads the kiosk image, starts
it, schedules the nightly update, and makes the kiosk open in Chrome or Edge
at sign-in (and from a shortcut or menu entry). It ends with a summary. The
same command repairs and updates an existing install, and it keeps the
settings you gave it before.

Where things go:

| | Install folder | Data folder |
| --- | --- | --- |
| Windows | `C:\ProgramData\ServerSherpaKiosk` | `C:\ProgramData\ServerSherpaKiosk\data` |
| macOS | `/Library/Application Support/ServerSherpaKiosk` | `/Users/Shared/ServerSherpaKiosk/data` |
| Linux | `/opt/serversherpa-kiosk` | `/var/lib/serversherpa-kiosk` |

Override them with the `KIOSK_DIR` and `KIOSK_DATA_DIR` environment variables.

A laptop that ran the earlier, manually installed kiosk (Docker Compose project
`serversherpa-kiosk-laptop`) keeps its identity: the installer stops that
kiosk and copies its data folder (the one its container mounts at `/data`)
into the new, empty data folder, once. If the installer can't read that folder
(on Windows, for example, a folder inside WSL such as
`\\wsl$\<distro>\home\<you>\ServerSherpaKiosk`), it stops and tells you where
the data is: copy it into the data folder yourself and run the command again,
or run it with `--start-fresh` (Windows: `-StartFresh`) to start without it.
On Ubuntu, a Custom server setup that uses the custom data folder
(`/var/lib/serversherpa-kiosk-custom`) always starts fresh: the earlier
kiosk's data, unsent scans included, stays in `~/ServerSherpaKiosk`.

Windows notes:

- Windows may need a restart to turn on WSL2. The install continues by itself
  when an administrator signs in. If the PC's everyday user isn't an
  administrator, sign in as an administrator once, or run the install command
  again after the restart.
- If the installer adds you to the `docker-users` group, sign out and back in
  before Docker Desktop works for you. The install then continues the same way.

## First run

1. Sign in while online. The laptop registers itself with the cloud.
2. Open Kiosk Setup and pick the move. Its data downloads to the laptop.
3. From then on the kiosk works offline.

Open it at `http://localhost:8090`, or from the ServerSherpa Kiosk shortcut or
menu entry.

## Changing environment

Settings › This Kiosk shows the environment the kiosk is on (for example
UAT). To move it, choose **Change…**, type the environment password, pick a
name from the list and confirm. A Custom URL option is there too. For a
kiosk that has been registered it needs a developer, founder or super admin
to be signed in.

- The choice is saved in the data folder as `environment.json`. It wins over
  `EDGE_CLOUD_API_URL` and `EDGE_PORTAL_URL`, the addresses the installer
  set. If `environment.json` can't be read or isn't valid, the kiosk uses the
  installer's addresses instead.
- To go back to the installer's addresses, stop the kiosk, delete
  `environment.json` from the data folder and start it again.
- A switch wipes the laptop's move data, the same as Wipe, and signs the
  kiosk out of the old server. It keeps the laptop's name and serial. If
  scans are waiting to upload, the kiosk says how many and asks you to
  confirm; throwing them away needs an admin sign-in.
- The list of names comes from the status site. The data folder keeps the
  last good copy as `environments-cache.json`, and the kiosk has a built-in
  list for when there is none. `registered.json` records that a server has
  registered this kiosk. Leave it alone.

## Using the kiosk from other devices

The kiosk also answers on the laptop's network address, so a phone, tablet or
another computer on the same network can use it:

```
http://<laptop-ip>:8090
```

- `<laptop-ip>` is the laptop's address on the local network, for example
  `10.10.48.57`. The kiosk only answers on the laptop's own current addresses
  (it learns them from `host-network.json`, below), plus `localhost`.
- The connection is **not encrypted** (plain HTTP). Passwords and scans cross
  the network as readable text, and the sign-in page says so. Use it only on a
  network you trust. TLS is planned.
- On Linux, ports that Docker publishes bypass ufw and firewalld, so 8090 and
  8091 are open to the network whatever those firewalls say. That is one more
  reason to use the kiosk only on a trusted network.
- Another device uses **the laptop's own setup**: Kiosk Setup belongs to the
  laptop, not to each browser. A phone that signs in starts with the move,
  site, scan type and station the laptop was last set up for, and running
  Kiosk Setup from a phone changes the laptop's setup (the page says so).
- **Label printing** works only on the laptop itself: Chrome only lets a page
  reach a USB printer over `localhost`.
- If another device can't connect, check that the laptop's firewall allows
  incoming connections on ports 8090 and 8091 (Windows and macOS).
- **Existing installs:** a kiosk installed before this release keeps
  `127.0.0.1:8090` (this laptop only) and doesn't publish 8091 until you run
  the install command again. The nightly update changes only the kiosk image
  and the helper scripts (see Updates), not the ports or the jobs.

## RFID station

A kiosk can be an **RFID station** with a Zebra FX9600 reader instead of a
label station. Pair the reader from **Kiosk Setup**: choose RFID Station, then
pick the reader the kiosk finds on the laptop's network (or type its address),
and the kiosk points the reader's tag data at this laptop.

- The reader must run its **IoT Connector (ZIOTC) in Local REST mode**. Set
  that in the reader's web console before pairing. The kiosk signs in to it
  with the reader's admin account.
- Port **8091** is published on every network interface for the reader's tag
  data. The kiosk listens there (in the same process as the kiosk on 8090) and
  stores every tag read on the laptop, in `raw_tag_reads` in `edge.db`.
  Wipe clears those reads. Only the paired reader, with its secret in the
  address, is answered; anything else gets a 404.
- The reader and the laptop must be on the same network. The kiosk scans the
  laptop's own subnets for readers, on port 443 (HTTPS) and port 80 (HTTP).
  It sends no password to a device until that device looks like a Zebra
  reader, and then only the password that worked there before; a reader the
  kiosk hasn't signed in to yet shows as "Zebra reader found — select it to
  connect", and selecting it signs in.
- Pairing and connecting need the cloud: an offline sign-in can scan, but not
  connect or pair.
- The installer adds a small job that writes the laptop's current network
  addresses to `host-network.json` in the data folder every minute:
  - Windows: the scheduled task `ServerSherpa Kiosk Host Network`, as SYSTEM,
    at startup and every minute.
  - macOS: the launch agent `com.serversherpa.kiosk.hostnet`, as the signed-in
    user, at sign-in and every minute.
  - Linux: `serversherpa-kiosk-hostnet.timer`, as root, at boot and every
    minute. Only real adapters count: ones with a device under
    `/sys/class/net`, so not `virbr0`, `tailscale0` and the like. That filter
    also drops bridges, bonds and VLAN interfaces (`br0`, `bond0`,
    `eth0.20`), even when they carry the laptop's real address. On such a
    laptop, enter the laptop's IP by hand in Kiosk Setup's Pair step.

  The installer runs the job once and waits for the file (up to 10 seconds,
  30 on Windows). If none appears, it warns that RFID setup may not find
  readers; the job keeps retrying every minute. The kiosk
  treats addresses older than 5 minutes as unknown, and then can't look for
  readers. An existing install gets the job by running the install command
  again.

## Unattended stations

- Windows and macOS start the kiosk only after someone signs in. For a station
  nobody signs in to, turn on automatic sign-in:
  - Windows: Sysinternals Autologon, or `netplwiz`.
  - macOS: System Settings › Users & Groups › "Automatically log in as".
- Run the installer while signed in as the account that will sign in
  automatically. The nightly update, the launcher and (on macOS) Docker
  Desktop are set up for that account, and the install summary names it
  ("Set up for:").
- Windows: when the install needs a restart, it continues by itself only when
  an administrator signs in. If the automatic sign-in account isn't an
  administrator, run the install command again as that account after the
  restart.
- Linux starts the kiosk at boot (Docker starts it); the browser opens when
  someone signs in to the desktop.

## Kiosk lockdown (Linux)

On Linux the kiosk takes over the screen. Windows and macOS are unchanged:
the kiosk opens in a Chrome app window there.

- At sign-in a **Connecting to ServerSherpa…** screen shows until the cloud
  answers. It tries every 15 seconds and never gives up, and it shows the time
  of the last try and the network (Wi-Fi name, wired, or no network).
  A **Choose Wi-Fi network** button on that screen lists the Wi-Fi networks
  and joins one. When the network has a sign-in page, an **Open sign-in page**
  button opens it in its own window. The kiosk window closes while that window
  is open and comes back once you're signed in or you close it.
- Then Chrome opens the kiosk full screen (`--kiosk`): no address bar, no
  tabs, and F11 does nothing. If Chrome closes (Alt+F4, a crash), it opens
  again within a few seconds.
- While the kiosk runs, these GNOME shortcuts are off for the desktop user:
  - the Super key and the overview;
  - Alt+Tab and the other window switchers;
  - the Activities hot corner;
  - workspace switching (there is one workspace).
- **Esc** opens a PIN pad (when no dialog is open; Esc closes a dialog
  first). The PIN **csg** closes the kiosk and turns the shortcuts back on.
- **Start Kiosk** on the desktop, signing in again, or a reboot brings the
  kiosk back.
- The kiosk's top bar shows the battery and the Wi-Fi network. Tap the
  network to see the wired connection or join a Wi-Fi network. When the
  network asks you to sign in, the network button says so and the Network
  dialog offers **Open sign-in page**.

How it works:
- `kiosk_session.py` is installed next to `launch.sh`, and `launch.sh` runs
  it as the desktop user at sign-in.
- It serves the waiting page and a small helper on `127.0.0.1:8092`.
  - The helper only answers the kiosk page: the page must come from
    `http://localhost:8090` and carry a token that changes every session.
  - A Wi-Fi password goes to NetworkManager (`nmcli`) and is never logged.
- The kiosk Chrome has its own profile: `~/.local/share/serversherpa-kiosk/chrome`,
  or `~/snap/chromium/common/serversherpa-kiosk` for snap Chromium. The first
  time, sign in to the kiosk again and pick the label printer once.
- For a network with a sign-in page, the helper opens a separate Chrome window
  on a throw-away profile: `~/.local/share/serversherpa-kiosk/chrome-signin`,
  or `~/snap/chromium/common/serversherpa-kiosk-signin` for snap Chromium. It
  closes the kiosk window until that window closes, and closes the window
  itself once NetworkManager reports full connectivity.
- The shortcut values from before the lock are saved in
  `~/.local/state/serversherpa-kiosk/desktop-lock.json`. The session's log is
  `session.log`, next to it.

Getting it: run the install command once (an existing laptop's nightly update
can't add a new file). From then on the nightly update keeps `kiosk_session.py`
current.

Not blocked:
- Ctrl+Alt+F1–F12 (text consoles), the power button, and Ctrl+Alt+Del;
- the touchpad's three-finger swipe to the overview.

If the shortcuts stay off: sign in, wait for the kiosk, press Esc and type
`csg`. A crash or power loss can't lose them, because the next session puts
the saved values back on exit. Uninstalling puts them back too: right away if
the desktop user is signed in, otherwise at their next sign-in.

## Updates

- The kiosk updates itself every night at 03:00 local time, to the newest
  image on its channel (`stable` by default; `beta` adds release candidates;
  `edge` follows every build of `main`).
- It skips the update while scans are uploading, and tries again the next
  night.
- It waits up to 2 minutes for the new version to be healthy. If it isn't, the
  previous version is put back. A version that failed its health check isn't
  tried again until a newer one is published, or (macOS and Linux) until
  the installer is run again.
- The nightly update also refreshes the helper scripts (`hostnet` and
  `launch`, `.sh` or `.ps1`, and on Linux `kiosk_session.py`). A copy
  that isn't a sound script is skipped and logged, and never changes the
  update's result.
  - Where from, on macOS and Linux: `/opt/kiosk-installer` in the image the
    kiosk container runs (by its image ID, through a stopped copy that is
    removed again; never the container's own files, which the app could
    change), copied out after the image update or rollback, so the scripts
    match the app the laptop runs. The compose file isn't taken. From there, `setup.sh`,
    `install.sh` and `update.sh` itself are refreshed too (each swapped in
    with a rename, so replacing the running `update.sh` is safe). Each file
    must pass `bash -n` (or, for `kiosk_session.py`, a Python compile check).
    On macOS the job
    can't write the root-owned install folder, so those three are left for
    the next install command run.
  - An image without `/opt/kiosk-installer` (built before it existed): the
    exact commit the running kiosk
    image was built from (the image's `org.opencontainers.image.revision`
    label), read after the image update or rollback, so the scripts always
    match the app the laptop runs on its channel. An image without that label (built before
    it existed, or a local build) means `main`. A developer can pin another
    ref with `KIOSK_INSTALLER_REF` in `config.env`; any value but `main`
    (the default the installer writes) wins over the label and the image's
    folder, and always downloads from GitHub. Only a plain git
    ref is accepted, else `main`. `update.log` says which ref was used and
    why.
  - Linux: the update job (root) does it, each night.
  - macOS: the update job runs as the desktop user, who owns only `hostnet.sh`
    and `launch.sh` in the install folder; the installer sets that, so it
    works from the next installer run on. Where it isn't set up, the log says
    to re-run the install command.
  - Windows: the install folder is read-only for the signed-in user, so the
    host-network task (which runs as SYSTEM) does it, at most once a day
    (`helpers-refresh.json` in the install folder records the last attempt),
    from the next installer run on. A refreshed `hostnet.ps1` takes effect on
    its next run, within a minute. Windows refreshes from
    `KIOSK_INSTALLER_REF` (`main` by default), not from the image's commit.
  - Laptops installed before this change need one run of the install command
    on macOS and Windows.
  - Linux laptops set up before the image carried `/opt/kiosk-installer`
    need one run of **Set up kiosk** (or the install command) to get the
    new `update.sh`, `setup.sh` and runner: the old `update.sh` never
    refreshes itself.
- It logs to `update.log` in the install folder.
- Windows: the job (the scheduled task `ServerSherpa Kiosk Update`) runs only
  while the user is signed in, hidden, and also on battery. A run that was
  missed starts at the next sign-in.
- macOS: the launch agent `com.serversherpa.kiosk.update` runs the update.
- Linux: `serversherpa-kiosk-update.timer` runs it, and a missed run happens at
  the next boot.
- To update right now, run the install command again.

## Offline

- Who can sign in offline: anyone who signed in online on this laptop in the
  last 14 days (`EDGE_OFFLINE_LOGIN_DAYS`), and the set-up move's password.
  A person whose account is disabled or whose sessions are revoked loses
  offline sign-in the next time the laptop reaches the cloud.
- What works offline: scanning and the label printer tools.
- What needs the cloud: RFID enroll, packing containers, loading trucks, clock
  in/out, Kiosk Setup and link with phone.
- "Offline" means the cloud can't be reached, or it answers 502, 503 or 504
  (a gateway with nothing behind it, or a deploy in progress).
- An offline sign-in keeps working after the internet comes back: scanning
  and the cached move data carry on, and nobody is signed out. Actions that
  need the cloud say "Sign in again while online". Signing out and back in
  while online fixes that, and uploads any scans that were waiting for that
  person.
- Scans waiting to upload are never dropped: when the cloud is busy or
  failing, the laptop keeps retrying (at most every 15 minutes). Only a scan
  the cloud refuses outright is marked failed, and Edge settings can retry
  it.

## Docker and Chrome on Ubuntu

- Docker comes from Docker's apt repository. When Docker doesn't serve a new
  Ubuntu release yet, the install falls back to Ubuntu's `docker.io` and
  `docker-compose-v2`.
- Chrome comes from Google's apt repository (amd64 only). Snap Chromium is
  left installed.

## Label printers on Linux

Nothing needs doing by hand. So Chrome can print to USB Zebra label printers,
the installer:

- adds a udev rule that lets Chrome open Zebra printers
  (`/etc/udev/rules.d/60-serversherpa-label-printers.rules`);
- blocks the `usblp` printer driver, which otherwise claims the printers
  (`/etc/modprobe.d/serversherpa-no-usblp.conf`);
- removes the system printer queues Ubuntu sets up for USB Zebras, and the
  `system-config-printer-udev` package that makes them (other printers are
  left alone);
- lets snap Chromium use USB devices (`snap connect chromium:raw-usb`) when
  that is the browser.

The host network job checks all of this every minute and puts back anything
that changed. Uninstalling removes the two files; it doesn't reinstall the
package.

## Windows label printers

Label printers need the WinUSB driver. Chrome can only print to a USB printer
that no Windows driver has claimed. If the Zebra driver (ZDesigner) is
installed for the printer, Chrome can't connect to it. For each label printer
on the laptop:

1. Plug the printer in and turn it on.
2. Run [Zadig](https://zadig.akeo.ie/), choose Options › List All Devices,
   and select the Zebra printer.
3. Set the driver to **WinUSB** and click Replace Driver.
4. Unplug the printer and plug it back in, then connect it from Label
   Printing › Printers in the kiosk.

That printer then prints only through the kiosk, not through Windows print
dialogs. To undo it, uninstall the device in Device Manager (tick "Delete the
driver software") and reinstall the Zebra driver.

## Data and backups

The data folder (see the table under [Install](#install)) is a normal folder
on the laptop, not a Docker volume. It holds:

- `identity.json` — the kiosk's permanent serial and name.
- `edge.key` — the key that protects cached sign-in data.
- `edge.db` — settings, cached data and scans waiting to upload.
- `environment.json` — the environment chosen in Settings › This Kiosk (see
  [Changing environment](#changing-environment)); absent until someone
  switches.
- `environments-cache.json` and `registered.json` — the last good environment
  list and the "a server has registered this kiosk" flag.
- `host-network.json` — the laptop's network addresses, rewritten every minute
  (see [RFID station](#rfid-station)); nothing to back up.

On Ubuntu the setup keeps production and dev data apart:

- production data: `/var/lib/serversherpa-kiosk`;
- dev data (the Dev and Edge environments): `/var/lib/serversherpa-kiosk-dev`;
- custom server data (Custom server): `/var/lib/serversherpa-kiosk-custom`.

Typed servers share it (Prod's or Dev's own address uses that server's
folder, and a laptop that types the address it already uses keeps its
folder). When a laptop moves to a different custom address, the setup empties
the custom folder first (the kiosk's identity, sign-ins and any unsent scans
are dropped) and the laptop starts as a new kiosk on that server. Going back
to the same address keeps it. `/opt/serversherpa-kiosk/custom-data-api`
records which address the folder belongs to.

Switching between server sets keeps the production and dev folders. A laptop
that was already on the dev servers has its data moved, once, from the
production folder to the dev folder; production data is never moved. A custom
`KIOSK_DATA_DIR` is never moved.

Back this folder up. Deleting it creates a brand-new kiosk, and any scans that
had not uploaded are lost. Stop the kiosk first so the copy of `edge.db` is
consistent, then copy the whole folder, then start it again:

```
docker compose -f <install folder>/docker-compose.yml stop
docker compose -f <install folder>/docker-compose.yml start
```

Use the install folder for your system from the table above, for example
`/opt/serversherpa-kiosk/docker-compose.yml` on Linux. On Windows that is
`C:\ProgramData\ServerSherpaKiosk\docker-compose.yml`.

## Uninstall

macOS and Linux:

```
curl -fsSL https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.sh | bash -s -- --uninstall
```

Windows:

```
& ([scriptblock]::Create((irm https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.ps1))) -Uninstall
```

(Or run `install.ps1 -Uninstall` from a checkout.)

It removes the update job, the host network job, the launcher and the Set up
kiosk icon first, then
stops the kiosk. If
Docker isn't running, it stops and asks you to start Docker and run the
command again. It keeps the data folder, `install.log` and `update.log`, and
it never uninstalls Docker.

On the Ubuntu test laptop, its own `update-kiosk.sh` and `install-kiosk.sh`
are left alone.

To delete the data folder too, add `--purge-data` (Windows: `-PurgeData`). It
asks you to type `DELETE`. For a scripted run, set `KIOSK_CONFIRM_PURGE=DELETE`
instead.

## Troubleshooting

- Install log: `install.log` in the install folder. Update log: `update.log`
  in the same folder.
- Linux, "error while creating mount source path ... read-only file system":
  snap Docker was installed next to Docker Engine. The installer and the host
  network job remove snap Docker and restart Docker Engine on their own; if
  only snap Docker was there, the installer installs Docker Engine first.
  Removing the snap deletes a kiosk container it ran, so the host network job
  then starts the kiosk on Docker Engine from the image already there, or
  starts the update job when the image has to be downloaded.
- macOS and Linux, "skipping ... it failed its health check before" in
  `update.log`: re-running the installer tries that version again. If it
  still isn't healthy, the installer goes back to the previous version (or
  starts the kept previous image when no kiosk was running), rejects the
  version again, and exits with an error.
- Kiosk logs: `docker compose -f <install folder>/docker-compose.yml logs -f edge`
- Health: `docker compose -f <install folder>/docker-compose.yml ps` shows the
  container as healthy once the kiosk answers.
- "edge.key is unreadable": stop the kiosk first (it holds an exclusive lock
  on `edge.db`), reset the key, then start it again:

  ```
  docker compose -f <install folder>/docker-compose.yml stop edge
  docker compose -f <install folder>/docker-compose.yml run --rm edge python -m edge reset-key
  docker compose -f <install folder>/docker-compose.yml up -d
  ```

  Everyone then signs in online again; scans waiting to upload are kept and
  go up once their owner signs in online.

## For developers

`kiosk_laptop/docker-compose.yml` builds the image locally from this
repository:

```
EDGE_CLOUD_API_URL=https://api.serversherpa.com \
  docker compose -f kiosk_laptop/docker-compose.yml up -d --build
```

Optional settings: `EDGE_PORTAL_URL`, `EDGE_DATA_HOST_DIR` (default
`~/ServerSherpaKiosk`), `EDGE_OFFLINE_LOGIN_DAYS` (default `14`),
`EDGE_SYNC_INTERVAL_S` (default `300`), and `EDGE_ALLOWED_HOSTS` (extra host
names, comma separated; `localhost`, `127.0.0.1`, `[::1]` and the laptop's
fresh addresses from `host-network.json` are always allowed, any other `Host`
gets 400).

Like the installed kiosk, it publishes the UI (8090) and the reader port
(8091) on every interface; set `EDGE_BIND=127.0.0.1` to keep both on this
machine. See [Using the kiosk from other devices](#using-the-kiosk-from-other-devices)
for what that means (plain HTTP, label printing on the laptop only).

No job writes `host-network.json` in a development setup. To use LAN access or
RFID reader setup, write it yourself (it goes stale after 5 minutes, so loop
it while you work):

```
KIOSK_DATA_DIR=~/ServerSherpaKiosk bash kiosk_laptop/installer/hostnet.sh
```

## Maintainers

Images are published to `ghcr.io/encondata/serversherpa-kiosk-laptop` by the
`kiosk-laptop-image` workflow.

- `main` builds publish `:edge` (and `:sha-<sha7>`). Only a release tag moves
  `:stable`, the installers' default channel.
- A release candidate tag `kiosk-laptop-vX.Y.Z-rcN` (N from 1) publishes
  `:X.Y.Z-rcN` and moves `:beta`. A release tag `kiosk-laptop-vX.Y.Z`
  publishes `:X.Y.Z` and moves both `:stable` and `:beta`. Any other
  `kiosk-laptop-v*` tag fails the workflow.
- Every image is labeled `org.opencontainers.image.revision` with the full
  commit it was built from (the Dockerfile's `KIOSK_REVISION` build arg sets
  it for a local build too). Every image also carries the laptop installer's
  files in `/opt/kiosk-installer` (not its tests); the macOS and Linux
  installer and nightly update take the helper scripts from there, and fall
  back to that commit on GitHub for images built before the folder existed.
- Cut a release candidate, then the release:

  ```
  git tag kiosk-laptop-vX.Y.Z-rc1 && git push origin kiosk-laptop-vX.Y.Z-rc1
  git tag kiosk-laptop-vX.Y.Z && git push origin kiosk-laptop-vX.Y.Z
  ```

  Use your remote's name in place of `origin` (`git remote -v` shows it; some
  checkouts call it `github`).

- The encondata organization must allow GitHub Actions to create packages
  (Organization settings › Packages), or the first publish fails.
- After the first publish, make the package public, because the installers
  pull it without signing in: GitHub › encondata › Packages ›
  serversherpa-kiosk-laptop › Package settings › Change visibility › Public.
  Also link it to the BaseCampV3 repository.
