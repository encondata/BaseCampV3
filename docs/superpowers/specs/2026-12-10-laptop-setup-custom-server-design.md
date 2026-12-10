# Laptop setup: a Custom server choice

**Status:** design, waiting for Jimmy's approval (2026-12-10).
**Touches:** `kiosk_laptop/installer/setup.sh` (the Ubuntu laptop setup), its
tests, possibly `install.sh` (data folder handling), and the laptop install
guide in the wiki.

## Why

The setup's environment step only offers the ready-made server sets: Prod,
RC, Dev and Edge. Jimmy wants a **Custom** choice where the person setting up
the laptop types a server address, so a laptop can be pointed at a LAN or
test server that isn't on any list.

## What it does

The environment step gets one more entry, **Custom server**, described as
"Type a server address (a LAN or test server)". Picking it asks, in order:

1. **API address:** required. It must start with `http://` or `https://` and
   may carry a port (`http://10.10.48.20:8000`). Trailing slashes are
   dropped. Anything install.sh would refuse (spaces, quotes, control
   characters) is refused here first, with the reason, and asked again.
2. **Portal address:** pre-filled by swapping a leading `api.` for `portal.`
   in the API address. When that doesn't fit (a bare IP, say) the box starts
   empty. It's required, with the same rules as the API address.
3. **App version:** Stable, Beta or Edge.

Then the setup's existing server check runs against the typed API address
(`/system/status`), with its Try again, Pick another environment and Quit.
The rest of the setup runs as it does for any other environment.

**No password.** The setup already needs the laptop's admin (sudo) password,
which is a stronger check than the kiosk Settings' environment password, and
anyone who has it can edit the kiosk's settings file by hand anyway.
*(Jimmy, 2026-12-10.)*

**Scripted runs:** `--env custom --api-url URL [--portal-url URL]
[--channel stable|beta|edge] --yes` does the same without questions. Without
`--portal-url` the portal is derived as above, and the run fails if it can't
be. `--env custom` with no `--api-url` keeps today's meaning: keep this
laptop's current custom settings.

## Where the kiosk data goes

Every typed server shares **one** data folder,
`/var/lib/serversherpa-kiosk-custom`, beside the production and dev folders.
The setup remembers which API address that folder belongs to. When a laptop
moves to a **different** custom address, the setup empties the folder before
the kiosk starts: unsent scans, saved sign-ins, the kiosk's identity and any
reader pairing are all dropped, and the laptop comes up as a new kiosk on the
new server. There is no "you have unsent scans" stop. *(Jimmy: "drop any
unsent scans".)* Going back to the same custom address keeps the folder.

The Prod/RC folder and the Dev/Edge folder are never touched by any of this,
so moving from Prod to a test server and back finds Prod's data as it was.

## Approaches considered

1. **A folder per typed server.** Nothing is ever dropped, but a folder is
   left behind for every server tried.
2. **One shared folder for all typed servers, emptied when the address
   changes.** Picked: Jimmy chose to drop unsent scans rather than keep
   them.
3. **The laptop's current folder.** Ruled out: Prod's unsent scans and saved
   sign-ins would go to the test server, which is the problem the prod/dev
   folder split already fixed.

## Calls I made (check these)

- **Today's "Custom (keep current settings)" entry stays.** It still shows
  only on a laptop whose current settings are custom, and it keeps them
  (including a data folder someone set by hand with install.sh flags). The
  new Custom server entry is offered on every laptop. On a laptop already on
  a typed server, its boxes start with the current addresses and version.
- **The switch note:** moving to a different custom address shows the same
  kind of Continue/Back note that moving between prod and dev shows today,
  saying that the data kept for the old address is cleared, unsent scans
  included. It's a note like the existing one, not an unsent-scans check.
- **Typing Prod's or Dev's own address counts as Prod or Dev.** The setup
  uses that server's folder, as its detection does today, so its data isn't
  split across two folders.
- **App version default:** the laptop's current version, or Stable on a new
  laptop.
- **The portal address is required,** although install.sh would accept none
  (it only warns that portal links won't work).

## Not included

- The Windows installer (it has no environment picker today) and macOS.
- The kiosk's own Settings › Environment, including its Custom URL and
  password rules: unchanged.
- A known gap that exists today: once someone switches environments in the
  kiosk's Settings, that saved choice wins over the setup's choice for that
  data folder. A newly emptied custom folder has no saved choice, so Custom
  server always takes effect. The Prod and Dev folders behave as they do now.

## Left to the builder

- Whether the folder is emptied by setup.sh itself or by a new install.sh
  step, and where the "which address owns the folder" marker lives (it must
  be root-owned and outside the data folder the container can write).
- The text-entry dialog (whiptail `--inputbox` plus a plain prompt for the
  plain mode, read from the tty like the other dialogs).
- Making the setup's data-folder rules treat the custom folder as a standard
  folder. Today any non-standard folder is taken as hand-set and kept for
  every environment.

## Shipping

setup.sh reaches laptops three ways: GitHub, the kiosk image
(`/opt/kiosk-installer`, used by the Set up kiosk runner) and the Devices
server's `/laptop/kiosk-setup.sh`. After the merge, the Devices server and the
kiosk image both need rebuilding. The wiki's laptop install guide gets a short
Custom server section.
