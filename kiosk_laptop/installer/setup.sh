#!/usr/bin/env bash
# ServerSherpa kiosk setup for Ubuntu: a guided front end over install.sh.
#
#   wget -qO- https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/setup.sh | bash
#   bash kiosk_laptop/installer/setup.sh          # from a checkout
#
# It shows what's installed and what's missing, lets you pick the environment,
# then runs install.sh one step at a time with progress and Try again.
# Answers are read from /dev/tty, because stdin is the script when piped.
#
# Environment overrides:
#   KIOSK_DIR              install folder (default /opt/serversherpa-kiosk)
#   KIOSK_INSTALLER_REF    git ref install.sh is fetched from (default main)
#
# install.sh comes from the install folder when this script runs from one
# (the Set up kiosk runner), else from the Devices server that served this
# script as kiosk-setup.sh (KIOSK_SERVED_BASE below), else from GitHub.
#
# Testing hooks (not for normal use):
#   KIOSK_SETUP_ENGINE     use this install.sh instead of downloading one
#   KIOSK_VAR_LIB          replaces /var/lib in the data folder paths
#   KIOSK_OS_RELEASE       read this file instead of /etc/os-release
#   KIOSK_SETUP_LOG        log file (default /var/log/serversherpa-kiosk-setup.log)
#   KIOSK_TTY, KIOSK_TTY_OUT  files to read answers from and write prompts to
#   KIOSK_TEMPLATE_DIR     passed on to install.sh (companion files folder)
#   KIOSK_SETUP_LIB=1      define the functions without running main
#   KIOSK_SETUP_OWNER_UID  owner uid the install folder's install.sh must have (default 0, root)
#
# Written for bash 3.2 (macOS's bash).
# shellcheck disable=SC2034  # globals set here are read by later parts of the setup
set -u -o pipefail

# ── Hooks and globals ─────────────────────────────────────────────────
KIOSK_DIR="${KIOSK_DIR:-/opt/serversherpa-kiosk}"
VAR_LIB="${KIOSK_VAR_LIB:-/var/lib}"
PROD_DATA_DIR="$VAR_LIB/serversherpa-kiosk"
DEV_DATA_DIR="$VAR_LIB/serversherpa-kiosk-dev"
# Every Custom server (a typed API address) shares one data folder; the owner
# file names the API address its data belongs to (install.sh writes it).
CUSTOM_DATA_DIR="$VAR_LIB/serversherpa-kiosk-custom"
CUSTOM_OWNER_FILE="$KIOSK_DIR/custom-data-api"
OS_RELEASE_FILE="${KIOSK_OS_RELEASE:-/etc/os-release}"
SETUP_LOG="${KIOSK_SETUP_LOG:-/var/log/serversherpa-kiosk-setup.log}"
TTY_IN="${KIOSK_TTY:-/dev/tty}"
TTY_OUT="${KIOSK_TTY_OUT:-/dev/tty}"
ENGINE="${KIOSK_SETUP_ENGINE:-}"
KIOSK_SETUP_YES="${KIOSK_SETUP_YES:-0}"   # 1 = --yes: no dialogs at all
OPT_ENV=''                                # --env ENV (typed with --api-url)
OPT_API_URL=''                            # --api-url URL (no surrounding spaces or trailing slashes)
OPT_PORTAL_URL=''                         # --portal-url URL (no surrounding spaces or trailing slashes)
OPT_CHANNEL=''                            # --channel NAME
MIN_FREE_KIB=10485760   # 10 GB

# The Custom server (environment tag typed): the addresses and app version
# the person typed or passed.
TYPED_API=''
TYPED_PORTAL=''
TYPED_CHANNEL=''
# The Custom server addresses typed last in this run, kept even when the
# person went back before all three answers were in.
LAST_API=''
LAST_PORTAL=''

HAVE_CONFIG=0
SAVED_API=''
SAVED_PORTAL=''
SAVED_CHANNEL=''
SAVED_DATA_DIR=''

ENGINE_ARGS=()
ENGINE_DATA_DIR=''

# ── Environment table ─────────────────────────────────────────────────
PROD_API="https://api.serversherpa.com"
PROD_PORTAL="https://portal.serversherpa.com"
DEV_API="https://api.dev.serversherpa.com"
DEV_PORTAL="https://portal.dev.serversherpa.com"

env_api() {
  case "$1" in
    prod|rc) printf '%s' "$PROD_API" ;;
    dev|edge) printf '%s' "$DEV_API" ;;
    custom) printf '%s' "$SAVED_API" ;;
    typed) printf '%s' "$TYPED_API" ;;
  esac
}

env_portal() {
  case "$1" in
    prod|rc) printf '%s' "$PROD_PORTAL" ;;
    dev|edge) printf '%s' "$DEV_PORTAL" ;;
    custom) printf '%s' "$SAVED_PORTAL" ;;
    typed) printf '%s' "$TYPED_PORTAL" ;;
  esac
}

env_channel() {
  case "$1" in
    prod) printf 'stable' ;;
    rc|dev) printf 'beta' ;;
    edge) printf 'edge' ;;
    custom) printf '%s' "$SAVED_CHANNEL" ;;
    typed) printf '%s' "$TYPED_CHANNEL" ;;
  esac
}

env_label() {
  case "$1" in
    prod) printf 'Prod' ;;
    rc) printf 'RC' ;;
    dev) printf 'Dev' ;;
    edge) printf 'Edge' ;;
    custom) printf 'Custom (keep current settings)' ;;
    typed) printf 'Custom server' ;;
    none) printf 'Not set up' ;;
  esac
}

# env_short_label ENV: the label for use inside a sentence ("Custom").
env_short_label() {
  case "$1" in
    custom|typed) printf 'Custom' ;;
    *) env_label "$1" ;;
  esac
}

# env_desc ENV: the picker's description of ENV.
env_desc() {
  case "$1" in
    prod) printf 'Production servers, released versions (stable)' ;;
    rc) printf 'Production servers, release candidates (beta)' ;;
    dev) printf 'Dev servers, release candidates (beta)' ;;
    edge) printf 'Dev servers, every build of main (edge)' ;;
    custom) printf '%s, %s' "$SAVED_API" "$SAVED_CHANNEL" ;;
    typed) printf 'Type a server address (a LAN or test server)' ;;
  esac
}

# trim_slashes VALUE: VALUE without trailing slashes ("/" stays "/").
trim_slashes() {
  local v="$1"
  while [ "${#v}" -gt 1 ] && [ "${v%/}" != "$v" ]; do v="${v%/}"; done
  printf '%s' "$v"
}

# trim_space VALUE: VALUE without leading or trailing whitespace.
trim_space() {
  local v="$1"
  v="${v#"${v%%[![:space:]]*}"}"
  printf '%s' "${v%"${v##*[![:space:]]}"}"
}

# start_channel: the app version a Custom server starts on: --channel, else
# the saved one when it is stable, beta or edge, else stable.
start_channel() {
  local c="${OPT_CHANNEL:-$SAVED_CHANNEL}"
  case "$c" in stable|beta|edge) printf '%s' "$c" ;; *) printf 'stable' ;; esac
}

# url_server_set URL: prod, dev or other.
url_server_set() {
  case "$(trim_slashes "$1")" in
    "$PROD_API") printf 'prod' ;;
    "$DEV_API") printf 'dev' ;;
    *) printf 'other' ;;
  esac
}

# env_server_set ENV: prod, dev or other.
env_server_set() {
  case "$1" in
    prod|rc) printf 'prod' ;;
    dev|edge) printf 'dev' ;;
    custom) url_server_set "$SAVED_API" ;;
    typed) url_server_set "$TYPED_API" ;;
    *) printf 'other' ;;
  esac
}

# check_server_url URL: 0 and silent when URL is a usable server address;
# else prints why not and returns 1. It must name a host right after the
# scheme (a name, an IP, [IPv6] or user@host). Anything install.sh would refuse
# (spaces, quotes, control characters) is refused here first, and so are # and
# ? (a fragment or query would break the /system/status check).
check_server_url() {
  if [ -z "$1" ]; then
    printf 'Type an address, like http://10.10.48.20:8000.'
    return 1
  fi
  case "$1" in
    http://[!/:@?#]*|https://[!/:@?#]*) ;;
    *) printf 'The address must start with http:// or https:// and a server name or IP, like http://10.10.48.20:8000.'
       return 1 ;;
  esac
  case "$1" in
    *[[:space:][:cntrl:]\'\"\$\\\`#?]*)
      printf '%s' "The address can't contain spaces, quotes, #, ?, \$ or \\ characters."
      return 1 ;;
  esac
  return 0
}

# derive_portal API: the portal address for API, a leading api. host label
# changed to portal. (install.sh's derive_portal_url rule); else nothing.
derive_portal() {
  local u scheme rest
  u=$(trim_slashes "$1")
  case "$u" in
    https://api.*) scheme=https:// ; rest=${u#https://api.} ;;
    http://api.*) scheme=http:// ; rest=${u#http://api.} ;;
    *) return 0 ;;
  esac
  [ -n "$rest" ] || return 0
  printf '%sportal.%s' "$scheme" "$rest"
}

# ── Saved configuration ───────────────────────────────────────────────
config_value() {  # config_value FILE KEY -> value of the first KEY= line
  local line
  line=$(grep "^$2=" "$1" 2>/dev/null | head -n 1)
  printf '%s' "${line#*=}"
}

# load_saved_config: read $KIOSK_DIR/config.env without sourcing it.
load_saved_config() {
  local file="$KIOSK_DIR/config.env"
  HAVE_CONFIG=0; SAVED_API=''; SAVED_PORTAL=''; SAVED_CHANNEL=''; SAVED_DATA_DIR=''
  [ -f "$file" ] || return 0
  HAVE_CONFIG=1
  SAVED_API=$(config_value "$file" EDGE_CLOUD_API_URL)
  SAVED_PORTAL=$(config_value "$file" EDGE_PORTAL_URL)
  SAVED_CHANNEL=$(config_value "$file" KIOSK_CHANNEL)
  SAVED_DATA_DIR=$(config_value "$file" KIOSK_DATA_DIR)
}

# detect_env API PORTAL CHANNEL: prod, rc, dev, edge or custom.
detect_env() {
  local api portal set=''
  api=$(trim_slashes "$1"); portal=$(trim_slashes "$2")
  if [ "$api" = "$PROD_API" ] && [ "$portal" = "$PROD_PORTAL" ]; then set=prod
  elif [ "$api" = "$DEV_API" ] && [ "$portal" = "$DEV_PORTAL" ]; then set=dev
  fi
  case "$set:$3" in
    prod:stable) printf 'prod' ;;
    prod:beta) printf 'rc' ;;
    dev:beta) printf 'dev' ;;
    dev:edge) printf 'edge' ;;
    *) printf 'custom' ;;
  esac
}

current_env() {
  if [ "$HAVE_CONFIG" != 1 ]; then printf 'none'; return 0; fi
  detect_env "$SAVED_API" "$SAVED_PORTAL" "$SAVED_CHANNEL"
}

# ── Data folders ──────────────────────────────────────────────────────
# saved_custom_data_dir: the hand-set folder: the saved data folder when it is
# none of the standard folders (prod, dev or custom; set with install.sh
# flags; never moved), else nothing.
saved_custom_data_dir() {
  local d
  d=$(trim_slashes "$SAVED_DATA_DIR")
  [ -n "$d" ] || return 0
  [ "$d" = "$PROD_DATA_DIR" ] || [ "$d" = "$DEV_DATA_DIR" ] || [ "$d" = "$CUSTOM_DATA_DIR" ] || printf '%s' "$d"
}

# data_dir_for ENV: the KIOSK_DATA_DIR to pass to install.sh for ENV. A
# Custom server on Prod's or Dev's own address uses that server's folder; on
# the address this laptop already uses (a LAN laptop set up by hand), the
# laptop keeps its current folder; any other address uses the custom folder.
data_dir_for() {
  local custom set
  [ "$1" != custom ] || return 0
  custom=$(saved_custom_data_dir)
  if [ -n "$custom" ]; then printf '%s' "$custom"; return 0; fi
  set=$(env_server_set "$1")
  if [ "$set" = dev ]; then printf '%s' "$DEV_DATA_DIR"
  elif [ "$1" = typed ] && [ "$set" = other ]; then
    if [ "$HAVE_CONFIG" = 1 ] && [ "$(trim_slashes "$TYPED_API")" = "$(trim_slashes "$SAVED_API")" ]; then
      current_data_dir
    else
      printf '%s' "$CUSTOM_DATA_DIR"
    fi
  else printf '%s' "$PROD_DATA_DIR"
  fi
}

# current_data_dir: the folder the laptop's kiosk data is in now. A dev laptop
# on the prod folder counts as on the dev folder: install.sh's move-dev-data
# step moves it there before anything else runs.
current_data_dir() {
  local d
  d=$(trim_slashes "$SAVED_DATA_DIR")
  if { [ -z "$d" ] || [ "$d" = "$PROD_DATA_DIR" ]; } && [ "$(url_server_set "$SAVED_API")" = dev ]; then
    printf '%s' "$DEV_DATA_DIR"
    return 0
  fi
  printf '%s' "${d:-$PROD_DATA_DIR}"
}

# custom_owner [FILE]: the API address the custom folder's data belongs to
# (the owner file's first line without carriage returns, surrounding spaces or
# trailing slashes, as install.sh reads it), or nothing. FILE defaults to the
# owner file (the snapshot's copy is read the same way).
custom_owner() {
  local owner='' file="${1:-$CUSTOM_OWNER_FILE}"
  [ -f "$file" ] || return 0
  { IFS= read -r owner <"$file"; } 2>/dev/null || true
  owner="${owner//$'\r'/}"
  owner="${owner#"${owner%%[![:space:]]*}"}"
  owner="${owner%"${owner##*[![:space:]]}"}"
  while [ "${owner%/}" != "$owner" ]; do owner="${owner%/}"; done
  printf '%s' "$owner"
}

# dir_kiosk DIR / dir_data DIR: a data folder, named for the switch note.
dir_kiosk() {
  case "$1" in
    "$PROD_DATA_DIR") printf 'a separate production kiosk' ;;
    "$DEV_DATA_DIR") printf 'a separate dev kiosk' ;;
    *) printf 'a separate kiosk for %s' "$(trim_slashes "$TYPED_API")" ;;
  esac
}
dir_data() {
  local name
  case "$1" in
    "$PROD_DATA_DIR") printf 'Its production kiosk data' ;;
    "$DEV_DATA_DIR") printf 'Its dev kiosk data' ;;
    *) name=$(custom_owner)
       [ -n "$name" ] || name=$(trim_slashes "$SAVED_API")
       if [ -n "$name" ]; then printf 'Its kiosk data for %s' "$name"; else printf 'Its current kiosk data'; fi ;;
  esac
}

# lan_data DIR: when DIR is the prod or dev folder of a laptop on another
# server (a LAN laptop set up by hand), that data named for the switch note;
# else 1. No picker choice leads back to it once the laptop leaves: typing
# that address again uses the custom folder, and Prod or Dev would take it
# over.
lan_data() {
  local name
  case "$1" in "$PROD_DATA_DIR"|"$DEV_DATA_DIR") ;; *) return 1 ;; esac
  [ "$(url_server_set "$SAVED_API")" = other ] || return 1
  name=$(trim_slashes "$SAVED_API")
  if [ -n "$name" ]; then printf 'The kiosk data for %s' "$name"; else printf "This laptop's current kiosk data"; fi
}

# server_set_note FROM TO: what the switch does to the kiosk data, when it
# moves the kiosk to another data folder or clears the custom folder for a
# new Custom server address; else nothing. A hand-set folder never moves.
# With no config (FROM none) nothing moves, but the custom folder can still
# hold data kept for another address (after an uninstall).
server_set_note() {
  local from_dir to_dir owner='' typed lan new=0 cleared=0 move='' clear=''
  [ -z "$(saved_custom_data_dir)" ] || return 0
  if [ "$2" = custom ]; then to_dir=$(current_data_dir); else to_dir=$(data_dir_for "$2"); fi
  typed=$(trim_slashes "$TYPED_API")
  # A Custom server on the custom folder starts a new kiosk unless the folder
  # is already this address's, and clears data kept there for another address.
  # A folder that is gone (an uninstall can delete it) holds nothing to clear.
  # Keeping the current settings (custom) never clears anything.
  if [ "$2" = typed ] && [ "$to_dir" = "$CUSTOM_DATA_DIR" ]; then
    [ ! -d "$CUSTOM_DATA_DIR" ] || owner=$(custom_owner)
    [ "$owner" = "$typed" ] || new=1
    [ -z "$owner" ] || [ "$owner" = "$typed" ] || cleared=1
  fi
  if [ "$1" != none ]; then
    from_dir=$(current_data_dir)
    if [ "$from_dir" != "$to_dir" ]; then
      move="This laptop will use $(dir_kiosk "$to_dir")."
      if lan=$(lan_data "$from_dir"); then
        if [ "$cleared" = 1 ]; then
          printf '%s %s is left behind, the kiosk data kept for %s is cleared (unsent scans included in both), and this laptop starts as a new kiosk on %s.' \
            "$move" "$lan" "$owner" "$typed"
        elif [ "$new" = 1 ]; then
          printf '%s %s is left behind, unsent scans included, and this laptop starts as a new kiosk on %s.' "$move" "$lan" "$typed"
        else
          printf '%s %s is left behind, unsent scans included.' "$move" "$lan"
        fi
        return 0
      fi
      move="$move $(dir_data "$from_dir") is kept for when you switch back."
    fi
  fi
  if [ "$cleared" = 1 ]; then
    clear="The kiosk data kept for $owner is cleared, unsent scans included, and this laptop starts as a new kiosk on $typed."
  fi
  printf '%s%s%s' "$move" "${move:+${clear:+ }}" "$clear"
}

# set_engine_args ENV: the install.sh flags and data folder for ENV.
set_engine_args() {
  if [ "$1" = custom ]; then
    ENGINE_ARGS=(); ENGINE_DATA_DIR=''
    # Its own folder, as install.sh reads it from config.env.
    [ "$(current_data_dir)" != "$CUSTOM_DATA_DIR" ] || ENGINE_ARGS=(--start-fresh)
    return 0
  fi
  ENGINE_ARGS=(--api-url "$(env_api "$1")" --portal-url "$(env_portal "$1")" --channel "$(env_channel "$1")")
  ENGINE_DATA_DIR=$(data_dir_for "$1")
  # The custom folder is emptied for each new address: install.sh must never
  # refill it with a phase-1 kiosk's data (--start-fresh skips only that copy,
  # so it is harmless when the folder holds data).
  [ "$ENGINE_DATA_DIR" != "$CUSTOM_DATA_DIR" ] || ENGINE_ARGS+=(--start-fresh)
}

# ── System helpers ────────────────────────────────────────────────────
# safe_ref REF: REF when it is a plain git ref (letters, digits, . _ / -, no
# ".."), else main. A ref goes into a download URL.
safe_ref() {
  case "$1" in
    ''|*[!ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789._/-]*|*..*)
      [ -z "$1" ] || printf "Ignoring the installer ref '%s' (letters, digits, . _ / - only); using main.\n" "$1" >&2
      printf 'main' ;;
    *) printf '%s' "$1" ;;
  esac
}

INSTALLER_REF=$(safe_ref "${KIOSK_INSTALLER_REF:-main}")
BASE_URL="https://raw.githubusercontent.com/encondata/BaseCampV3/$INSTALLER_REF/kiosk_laptop/installer"

# The Devices server fills these in when it serves this script as
# kiosk-setup.sh: the address it serves the installer files from, and the
# environment it belongs to. Empty in a checkout, on GitHub and in the image.
KIOSK_SERVED_BASE=''   # filled in by the Devices server
KIOSK_SERVED_ENV=''    # filled in by the Devices server

# installer_base_ok URL: 0 when URL starts with https:// or http:// and has
# no quotes, spaces or control characters (install.sh checks the same).
installer_base_ok() {
  case "$1" in https://*|http://*) ;; *) return 1 ;; esac
  case "$1" in *[\"\'\ ]*|*[[:cntrl:]]*) return 1 ;; esac
  return 0
}

# installer_source_init: set INSTALLER_BASE (the served base when it is a
# sound URL, else nothing) and ENGINE_URL, where install.sh is downloaded from.
installer_source_init() {
  INSTALLER_BASE=''
  if [ -n "$KIOSK_SERVED_BASE" ]; then
    if installer_base_ok "$KIOSK_SERVED_BASE"; then
      INSTALLER_BASE="$KIOSK_SERVED_BASE"
      while [ "${INSTALLER_BASE%/}" != "$INSTALLER_BASE" ]; do INSTALLER_BASE="${INSTALLER_BASE%/}"; done
    else
      printf 'Ignoring the served installer address (it must start with https:// or http:// and have no quotes, spaces or control characters); downloading from GitHub instead.\n' >&2
    fi
  fi
  ENGINE_URL="${INSTALLER_BASE:-$BASE_URL}/install.sh"
}
installer_source_init

# served_env: KIOSK_SERVED_ENV when it is prod, rc, dev or edge, else nothing.
served_env() {
  case "$KIOSK_SERVED_ENV" in prod|rc|dev|edge) printf '%s' "$KIOSK_SERVED_ENV" ;; esac
}

# owned_safe PATH: 0 when PATH is owned by OWNER_UID (root) and is neither
# group- nor world-writable. find's -user/-perm work alike on GNU and BSD.
OWNER_UID="${KIOSK_SETUP_OWNER_UID:-0}"
owned_safe() {
  [ -n "$(find "$1" -maxdepth 0 -user "$OWNER_UID" ! -perm -0020 ! -perm -0002 2>/dev/null)" ]
}

# local_engine: the install folder's install.sh when this script runs from a
# file in the install folder (the Set up kiosk runner runs
# $KIOSK_DIR/setup.sh) and the folder and install.sh are root-owned and not
# group- or world-writable; else nothing, and install.sh is downloaded. So a
# stray install.sh beside a downloaded kiosk-setup.sh (say in ~/Downloads)
# never runs as root. Piped (wget -qO- … | bash), bash has no source file;
# with bash <(…) the source is a pipe, not a file.
local_engine() {
  local src="${BASH_SOURCE[0]:-}" dir kdir
  [ -n "$src" ] && [ -f "$src" ] || return 0
  dir=$(cd "$(dirname "$src")" 2>/dev/null && pwd -P) || return 0
  kdir=$(cd "$KIOSK_DIR" 2>/dev/null && pwd -P) || return 0
  [ -n "$dir" ] && [ "$dir" = "$kdir" ] || return 0
  [ -f "$dir/install.sh" ] && [ ! -L "$dir/install.sh" ] || return 0
  owned_safe "$dir" && owned_safe "$dir/install.sh" || return 0
  printf '%s' "$dir/install.sh"
}
LOCAL_ENGINE=$(local_engine)

is_root() { [ "$(id -u)" -eq 0 ]; }

# as_root CMD...: run directly when root, else through sudo without prompting.
as_root() {
  if is_root; then "$@"; else sudo -n "$@"; fi
}

have_cmd() { command -v "$1" >/dev/null 2>&1; }

# tty_ok: the answer tty opens for reading and the prompt tty for writing.
# ([ -r /dev/tty ] is true even with no controlling terminal, so open them.)
tty_ok() { { : <"$TTY_IN" >>"$TTY_OUT"; } 2>/dev/null; }

# tty_say TEXT: one line on the prompt tty, or on stderr when it won't open.
tty_say() {
  { printf '%s\n' "$1" >>"$TTY_OUT"; } 2>/dev/null || printf '%s\n' "$1" >&2
}

pkg_installed() {
  dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'
}

# free_kib PATH: KiB available on PATH's file system (/ when PATH is missing).
free_kib() {
  local p="$1"
  [ -e "$p" ] || p=/
  df -Pk "$p" 2>/dev/null | awk 'NR == 2 { print $4 }'
}

# net_ok URL: 0 when URL gives any HTTP answer.
net_ok() {
  local rc
  if have_cmd curl; then
    curl -sS -o /dev/null --max-time 10 "$1" >/dev/null 2>&1
  else
    wget -q --spider --timeout=10 --tries=1 "$1" >/dev/null 2>&1; rc=$?
    [ "$rc" -eq 0 ] || [ "$rc" -eq 8 ]
  fi
}

# download URL DEST
download() {
  if have_cmd curl; then curl -fsSL --max-time 60 "$1" -o "$2"
  else wget -qO "$2" "$1"
  fi
}

os_release_value() {  # os_release_value KEY -> unquoted value
  local v
  v=$(config_value "$OS_RELEASE_FILE" "$1")
  v=${v#\"}; v=${v%\"}; v=${v#\'}; v=${v%\'}
  printf '%s' "$v"
}

# ubuntu_version_ok VERSION: 22.04 or newer.
ubuntu_version_ok() {
  local v="$1" major rest minor
  case "$v" in ''|*[!0123456789.]*) return 1 ;; esac
  case "$v" in *.*) ;; *) return 1 ;; esac
  major=${v%%.*}; rest=${v#*.}; minor=${rest%%.*}
  [ -n "$major" ] && [ -n "$minor" ] || return 1
  [ "$((10#$major))" -gt 22 ] && return 0
  [ "$((10#$major))" -eq 22 ] && [ "$((10#$minor))" -ge 4 ]
}

# ── Checklist rows ────────────────────────────────────────────────────
ROW_IDS=(ubuntu admin internet disk tools docker snapdocker chrome python3 printers kiosk)
ROW_LABELS=("Ubuntu version" "Administrator rights" "Internet" "Disk space" "Download tools"
            "Docker Engine" "Snap Docker" "Google Chrome" "python3" "USB label printers" "Kiosk")
ROW_STATES=(-- -- -- -- -- -- -- -- -- -- --)
ROW_NOTES=('' '' '' '' '' '' '' '' '' '' '')
ENGINE_ROWS="docker snapdocker chrome python3 printers kiosk"

row_index() {  # row_index ID -> index into the row arrays
  local i=0
  while [ "$i" -lt "${#ROW_IDS[@]}" ]; do
    if [ "${ROW_IDS[$i]}" = "$1" ]; then printf '%s' "$i"; return 0; fi
    i=$((i + 1))
  done
  return 1
}

row_set() {  # row_set ID STATE NOTE
  local i
  i=$(row_index "$1") || return 1
  ROW_STATES[i]="$2"; ROW_NOTES[i]="$3"
}

row_state() { local i; i=$(row_index "$1") || return 1; printf '%s' "${ROW_STATES[$i]}"; }
row_note() { local i; i=$(row_index "$1") || return 1; printf '%s' "${ROW_NOTES[$i]}"; }

row_marker() {
  case "$1" in
    ok) printf '[ OK ]' ;;
    add) printf '[ ADD ]' ;;
    fix) printf '[ FIX ]' ;;
    *) printf '[ -- ]' ;;
  esac
}

# ── Checks ────────────────────────────────────────────────────────────
check_ubuntu() {
  local id version
  id=$(os_release_value ID); version=$(os_release_value VERSION_ID)
  if [ "$id" = ubuntu ] && ubuntu_version_ok "$version"; then
    row_set ubuntu ok "Ubuntu $version"
  else
    row_set ubuntu fix "This setup supports Ubuntu 22.04 and newer."
  fi
}

check_admin() {
  if is_root; then row_set admin ok "running as root"; return 0; fi
  if sudo -n true >/dev/null 2>&1; then row_set admin ok "sudo"; return 0; fi
  if [ "$KIOSK_SETUP_YES" != 1 ] && tty_ok; then
    tty_say 'Administrator rights are needed; sudo may ask for your password.'
    # shellcheck disable=SC2024  # the redirects are ours: sudo reads the password from the tty
    { sudo -v <"$TTY_IN" >>"$TTY_OUT" 2>&1; } 2>/dev/null
    if sudo -n true >/dev/null 2>&1; then row_set admin ok "sudo"; return 0; fi
  fi
  row_set admin fix "This account can't use sudo. Sign in as an administrator, then run the setup again."
}

check_internet() {
  local host down=''
  for host in download.docker.com dl.google.com raw.githubusercontent.com; do
    net_ok "https://$host/" || down="${down:+$down, }$host"
  done
  if [ -z "$down" ]; then row_set internet ok "online"
  else row_set internet fix "Can't reach $down. Check the network connection."
  fi
}

check_disk() {
  local kib
  kib=$(free_kib "$VAR_LIB")
  case "$kib" in ''|*[!0123456789]*) kib=0 ;; esac
  if [ "$kib" -ge "$MIN_FREE_KIB" ]; then
    row_set disk ok "$((kib / 1048576)) GB free"
  else
    row_set disk fix "Only $((kib / 1048576)) GB free on /var/lib; the kiosk needs at least 10 GB."
  fi
}

check_tools() {
  local missing=''
  have_cmd curl || missing="$missing curl"
  have_cmd gpg || missing="$missing gpg"
  pkg_installed ca-certificates || missing="$missing ca-certificates"
  if [ -n "$missing" ]; then row_set tools add "will be installed:$missing"
  else row_set tools ok "curl, ca-certificates, gpg"
  fi
}

# fetch_engine: make ENGINE a readable install.sh: the KIOSK_SETUP_ENGINE
# hook, else the install folder's (LOCAL_ENGINE), else one downloaded from
# ENGINE_URL (the Devices server, or GitHub).
fetch_engine() {
  local tmp
  # The install folder's copy, when it passes bash -n as a download must.
  if [ -z "$ENGINE" ] && [ -n "$LOCAL_ENGINE" ] && bash -n "$LOCAL_ENGINE" 2>/dev/null; then
    ENGINE="$LOCAL_ENGINE"
  fi
  if [ -n "$ENGINE" ]; then [ -f "$ENGINE" ] && [ -r "$ENGINE" ]; return $?; fi
  tmp=$(mktemp "${TMPDIR:-/tmp}/serversherpa-install.XXXXXX") || return 1
  if download "$ENGINE_URL" "$tmp" >/dev/null 2>&1 \
     && [ "$(head -n 1 "$tmp")" = '#!/usr/bin/env bash' ] && bash -n "$tmp" 2>/dev/null; then
    chmod 644 "$tmp"
    ENGINE="$tmp"
    return 0
  fi
  rm -f "$tmp"
  return 1
}

# engine_env: the environment install.sh runs with, in ENGINE_ENV.
engine_env() {
  ENGINE_ENV=(KIOSK_NONINTERACTIVE=1 "KIOSK_DIR=$KIOSK_DIR" "KIOSK_INSTALLER_REF=$INSTALLER_REF")
  [ -z "$ENGINE_DATA_DIR" ] || ENGINE_ENV+=("KIOSK_DATA_DIR=$ENGINE_DATA_DIR")
  [ -z "${KIOSK_TEMPLATE_DIR:-}" ] || ENGINE_ENV+=("KIOSK_TEMPLATE_DIR=$KIOSK_TEMPLATE_DIR")
  # install.sh downloads what the kiosk image lacks from the same place.
  [ -z "$INSTALLER_BASE" ] || ENGINE_ENV+=("KIOSK_INSTALLER_BASE=$INSTALLER_BASE")
}

# engine_checks: fill the engine-backed rows from install.sh --step check.
engine_checks() {
  local id tag state note out
  for id in $ENGINE_ROWS; do row_set "$id" -- "Not checked"; done
  [ "$(row_state admin)" != fix ] && [ "$(row_state internet)" != fix ] || return 0
  if ! fetch_engine; then
    row_set internet fix "Couldn't download the installer from $ENGINE_URL."
    return 0
  fi
  engine_env
  # The admin row is ok here: check_admin sets only ok or fix.
  out=$(as_root env "${ENGINE_ENV[@]}" bash "$ENGINE" --step check --yes </dev/null 2>/dev/null)
  while IFS='|' read -r tag id state note; do
    [ "$tag" = row ] || continue
    case " $ENGINE_ROWS " in *" $id "*) ;; *) continue ;; esac
    case "$state" in ok|add|fix) row_set "$id" "$state" "$note" ;; esac
  done <<EOF
$out
EOF
  if [ "$(row_state kiosk)" = ok ] && [ "$HAVE_CONFIG" = 1 ]; then
    row_set kiosk ok "$(row_note kiosk) ($(env_short_label "$(current_env)"))"
  fi
}

run_checks() {
  check_ubuntu
  check_admin
  check_internet
  check_disk
  check_tools
  engine_checks
}

has_problems() {
  local s
  for s in "${ROW_STATES[@]}"; do [ "$s" != fix ] || return 0; done
  return 1
}

# run_engine STEP LOG: run one install.sh step as root, stdout and stderr
# appended to LOG. stdin is /dev/null: when piped, bash is reading this script
# from stdin. The output goes through a pipe read to EOF: install.sh logs with
# `exec > >(tee …)`, which can still be writing after install.sh exits.
# It runs in a process group of its own (sudo, install.sh and all they start),
# whose id is in engine_pgid_file while it runs, so stop_step can stop it.
run_engine() {
  local cmd pgf rc
  engine_env
  cmd=(env "${ENGINE_ENV[@]}" bash "$ENGINE" --step "$1" --yes ${ENGINE_ARGS[@]+"${ENGINE_ARGS[@]}"})
  is_root || cmd=(sudo -n "${cmd[@]}")
  pgf=$(engine_pgid_file)
  in_own_group "$pgf" "${cmd[@]}" </dev/null 2>&1 | cat >>"$2"
  rc=${PIPESTATUS[0]}
  [ "$pgf" = /dev/null ] || rm -f "$pgf"
  return "$rc"
}

# engine_pgid_file: where run_engine notes the running step's group id.
engine_pgid_file() {
  if [ -n "$STEP_LOG_DIR" ]; then printf '%s' "$STEP_LOG_DIR/engine.pgid"; else printf '/dev/null'; fi
}

# in_own_group PIDFILE CMD...: exec CMD as the leader of a new process group,
# its pid (= the group id) written to PIDFILE first. bash 3.2 has no setpgid
# and macOS no setsid; perl is on every Ubuntu (perl-base is essential).
in_own_group() {
  perl -e 'open(my $f, ">", shift) or die "group id file: $!\n"; print $f "$$\n"; close $f;
    setpgrp(0, 0) or die "setpgrp: $!\n"; exec { $ARGV[0] } @ARGV or die "exec $ARGV[0]: $!\n"' "$@"
}

# ── UI layer ──────────────────────────────────────────────────────────
# whiptail when it is installed and there is a terminal to answer from,
# else plain numbered prompts on the same tty. Dialogs read /dev/tty: stdin
# is this script when it is piped into bash.
UI=plain
BACKTITLE='ServerSherpa kiosk setup'
TITLE_CHECK='1 of 3: What this laptop has'
TITLE_ENV='2 of 3: Environment'
TITLE_PROGRESS='3 of 3: Installing'
PLAIN_FD_OPEN=0   # plain mode reads answers through fd 7, opened once

ui_init() {
  UI=plain
  if [ "${KIOSK_SETUP_PLAIN:-0}" != 1 ] && command -v whiptail >/dev/null 2>&1 && tty_ok; then
    UI=whiptail
  fi
  # Open the answers here, in the main shell, so screens that read inside
  # $(...) (the picker, the Custom server boxes) share one read position.
  if [ "$UI" = plain ] && [ "$KIOSK_SETUP_YES" != 1 ]; then plain_open || true; fi
}

# wt ARGS...: run whiptail on the tty; prints its answer, returns its rc.
wt() {
  local tmp rc
  tmp=$(mktemp "${TMPDIR:-/tmp}/serversherpa-wt.XXXXXX") || return 255
  { whiptail "$@" <"$TTY_IN" >"$TTY_OUT" 2>"$tmp"; } 2>/dev/null
  rc=$?
  cat "$tmp"
  rm -f "$tmp"
  return "$rc"
}

# wt_size TEXT EXTRA: "HEIGHT WIDTH" for a box holding TEXT plus EXTRA lines.
wt_size() {
  local rows=24 cols=80 size h w
  size=$({ stty size <"$TTY_IN"; } 2>/dev/null) || size=''
  case "$size" in
    *[!0123456789\ ]*|'') ;;
    *) rows=${size% *}; cols=${size#* } ;;
  esac
  w=78; [ "$w" -le $((cols - 2)) ] || w=$((cols - 2))
  # Wrapped lines, not just newlines: each line takes ceil(len / (w - 4)) rows.
  h=$(( $(printf '%s\n' "$1" | awk -v c=$((w - 4)) '{ n += (length($0) > c) ? int((length($0) + c - 1) / c) : 1 } END { print n + 0 }') + $2 ))
  [ "$h" -le $((rows - 2)) ] || h=$((rows - 2))
  printf '%s %s' "$h" "$w"
}

# plain_open: open the answer tty on fd 7, once; 1 when it won't open.
plain_open() {
  [ "$PLAIN_FD_OPEN" != 1 ] || return 0
  { : <"$TTY_IN"; } 2>/dev/null || return 1
  exec 7<"$TTY_IN"
  PLAIN_FD_OPEN=1
}

# plain_read VAR: one line from the tty into VAR; 1 on EOF or no tty.
plain_read() {
  local line
  plain_open || return 1
  IFS= read -r line <&7 || [ -n "$line" ] || return 1
  printf -v "$1" '%s' "$line"
}

# plain_ask PROMPT: the prompt without a newline.
plain_ask() { { printf '%s' "$1" >>"$TTY_OUT"; } 2>/dev/null || printf '%s' "$1" >&2; }

plain_title() { tty_say ''; tty_say "== $1 =="; tty_say ''; }

# ui_yesno TITLE TEXT YES_LABEL NO_LABEL [no]: 0 = yes; 1 = no, Esc or EOF.
# With "no", NO_LABEL is the default: Enter picks it.
ui_yesno() {
  local ans size defno=()
  if [ "$UI" = whiptail ]; then
    [ "${5:-}" != no ] || defno=(--defaultno)
    size=$(wt_size "$2" 7)
    # shellcheck disable=SC2086  # size is "HEIGHT WIDTH"
    wt --backtitle "$BACKTITLE" --title "$1" --scrolltext ${defno[@]+"${defno[@]}"} --yes-button "$3" \
      --no-button "$4" --yesno "$2" $size >/dev/null || return 1   # No and Esc (255) are both 1
    return 0
  fi
  plain_title "$1"; tty_say "$2"; tty_say ''
  tty_say "1) $3"
  if [ "${5:-}" = no ]; then tty_say "2) $4 (press Enter)"; else tty_say "2) $4"; fi
  while :; do
    plain_ask 'Choose 1 or 2: '
    plain_read ans || { tty_say ''; return 1; }
    case "$ans" in
      1) return 0 ;;
      2) return 1 ;;
      '') [ "${5:-}" != no ] || return 1 ;;
    esac
    tty_say 'Type 1 or 2.'
  done
}

# ui_menu TITLE TEXT DEFAULT_TAG TAG LABEL [TAG LABEL...]: prints the chosen
# tag; 1 on cancel, Esc or EOF.
ui_menu() {
  local title="$1" text="$2" def="$3" ans n i size tags=() labels=()
  shift 3
  while [ "$#" -ge 2 ]; do tags+=("$1"); labels+=("$2"); shift 2; done
  n=${#tags[@]}
  if [ "$UI" = whiptail ]; then
    size=$(wt_size "$text" $((n + 8)))
    local args=()
    i=0
    while [ "$i" -lt "$n" ]; do args+=("${tags[$i]}" "${labels[$i]}"); i=$((i + 1)); done
    # shellcheck disable=SC2086  # size is "HEIGHT WIDTH"
    wt --backtitle "$BACKTITLE" --title "$title" --notags --default-item "$def" \
      --menu "$text" $size "$n" "${args[@]}"
    return $?
  fi
  plain_title "$title"; tty_say "$text"; tty_say ''
  i=0
  while [ "$i" -lt "$n" ]; do
    if [ "${tags[$i]}" = "$def" ]; then tty_say "$((i + 1))) ${labels[$i]} (press Enter)"
    else tty_say "$((i + 1))) ${labels[$i]}"
    fi
    i=$((i + 1))
  done
  while :; do
    plain_ask "Choose 1-$n: "
    plain_read ans || { tty_say ''; return 1; }
    if [ -z "$ans" ]; then
      i=0
      while [ "$i" -lt "$n" ]; do
        if [ "${tags[$i]}" = "$def" ]; then printf '%s' "$def"; return 0; fi
        i=$((i + 1))
      done
    else
      case "$ans" in
        *[!0123456789]*) ;;
        *) if [ "$((10#$ans))" -ge 1 ] && [ "$((10#$ans))" -le "$n" ]; then
             printf '%s' "${tags[$((10#$ans - 1))]}"; return 0
           fi ;;
      esac
    fi
    tty_say "Type a number from 1 to $n."
  done
}

# ui_input TITLE TEXT DEFAULT: prints the answer, where an empty answer means
# go back (TEXT gets the hint for this mode); 1 on Cancel, Esc, EOF or, in
# plain mode, "back". In plain mode Enter keeps DEFAULT.
ui_input() {
  local ans def="$3" text size
  if [ "$UI" = whiptail ]; then
    text="$2 Leave it empty to go back."
    # whiptail would read a default starting with - as an option.
    case "$def" in -*) def='' ;; esac
    size=$(wt_size "$text" 8)
    # shellcheck disable=SC2086  # size is "HEIGHT WIDTH"
    wt --backtitle "$BACKTITLE" --title "$1" --inputbox "$text" $size "$def" || return 1   # Cancel 1, Esc 255
    return 0
  fi
  plain_title "$1"; tty_say "$2"
  if [ -n "$def" ]; then tty_say "Press Enter to keep: $def, or type back to go back."
  else tty_say 'Leave it empty to go back.'
  fi
  plain_ask '> '
  plain_read ans || { tty_say ''; return 1; }
  case "$(trim_space "$ans")" in back|Back|BACK) return 1 ;; esac
  printf '%s' "${ans:-$def}"
}

# ui_msg TITLE TEXT
ui_msg() {
  local ans size
  if [ "$UI" = whiptail ]; then
    size=$(wt_size "$2" 7)
    # shellcheck disable=SC2086  # size is "HEIGHT WIDTH"
    wt --backtitle "$BACKTITLE" --title "$1" --scrolltext --msgbox "$2" $size >/dev/null
    return 0
  fi
  plain_title "$1"; tty_say "$2"; tty_say ''
  plain_ask 'Press Enter to continue. '
  plain_read ans || tty_say ''
  return 0
}

# ui_textbox TITLE FILE: a scrolling view of FILE.
ui_textbox() {
  local ans rows=24 cols=80 size
  if [ "$UI" = whiptail ]; then
    size=$({ stty size <"$TTY_IN"; } 2>/dev/null) || size=''
    case "$size" in *[!0123456789\ ]*|'') ;; *) rows=${size% *}; cols=${size#* } ;; esac
    wt --backtitle "$BACKTITLE" --title "$1" --scrolltext --textbox "$2" $((rows - 4)) $((cols - 4)) >/dev/null
    return 0
  fi
  plain_title "$1"
  { cat "$2" >>"$TTY_OUT"; } 2>/dev/null || cat "$2" >&2
  tty_say ''
  plain_ask 'Press Enter to continue. '
  plain_read ans || tty_say ''
  return 0
}

# ui_info TEXT [TITLE]: a message that stays up while work runs (no answer).
ui_info() {
  if [ "$KIOSK_SETUP_YES" = 1 ]; then printf '%s\n' "$1"; return 0; fi
  if [ "$UI" = whiptail ]; then
    wt --backtitle "$BACKTITLE" --title "${2:-$TITLE_ENV}" --infobox "$1" 8 70 >/dev/null
    return 0
  fi
  tty_say "$1"
}

# ── Screens ───────────────────────────────────────────────────────────
# checklist_text: one "MARKER  LABEL: NOTE" line per row, then what to do.
checklist_text() {
  local i=0
  while [ "$i" -lt "${#ROW_IDS[@]}" ]; do
    printf '%s  %s: %s\n' "$(row_marker "${ROW_STATES[$i]}")" "${ROW_LABELS[$i]}" "${ROW_NOTES[$i]}"
    i=$((i + 1))
  done
  printf '\n'
  if has_problems; then printf 'Fix the [ FIX ] rows, then choose Check again.\n'
  else printf '[ ADD ] rows are installed in the next steps.\n'
  fi
}

# checklist_screen: 0 = continue, 1 = quit. Check again re-runs the checks.
checklist_screen() {
  local text
  while :; do
    run_checks
    text=$(checklist_text)
    if [ "$KIOSK_SETUP_YES" = 1 ]; then
      printf '%s\n' "$text"
      if has_problems; then return 1; fi
      return 0
    fi
    if ! has_problems; then
      ui_yesno "$TITLE_CHECK" "$text" "Continue" "Quit"
      return $?
    fi
    ui_yesno "$TITLE_CHECK" "$text" "Check again" "Quit" || return 1
  done
}

# ask_address TEXT DEFAULT: one Custom server address box, asked again with
# the reason until the answer is usable. Prints the address without
# surrounding spaces or trailing slashes; 1 = back (an empty answer, Cancel,
# Esc or "back").
ask_address() {
  local def="$2" ans why
  while :; do
    ans=$(ui_input "Custom server" "$1" "$def") || return 1
    ans=$(trim_slashes "$(trim_space "$ans")")
    [ -n "$ans" ] || return 1
    if why=$(check_server_url "$ans"); then printf '%s' "$ans"; return 0; fi
    ui_msg "Custom server" "$why"
    # whiptail shows the bad answer again to edit; plain mode asks with no
    # default, so Enter goes back instead of repeating the bad answer.
    def=''; [ "$UI" != whiptail ] || def=$ans
  done
}

# ask_typed: the Custom server boxes (API address, portal address, app
# version); sets TYPED_API, TYPED_PORTAL and TYPED_CHANNEL once all three are
# in. 1 = back to the picker. The addresses start, as a pair, from the last
# ones typed in this run (LAST_API, LAST_PORTAL, kept when the person went
# back), else the flags, else this laptop's custom settings.
ask_typed() {
  local api0='' portal0='' chan0 api portal chan def
  if [ -n "$LAST_API" ]; then api0=$LAST_API; portal0=$LAST_PORTAL
  elif [ -n "$TYPED_API" ]; then api0=$TYPED_API; portal0=$TYPED_PORTAL
  elif [ -n "$OPT_API_URL" ]; then api0=$OPT_API_URL; portal0=$OPT_PORTAL_URL
  elif [ "${CURRENT_ENV:-none}" = custom ]; then api0=$SAVED_API; portal0=$SAVED_PORTAL
  fi
  api0=$(trim_slashes "$api0"); portal0=$(trim_slashes "$portal0")
  chan0=${TYPED_CHANNEL:-$(start_channel)}
  api=$(ask_address "Type the API address of the server, like http://10.10.48.20:8000." "$api0") || return 1
  # A changed API address (or one with no portal to go with it) suggests its
  # own portal address: a custom laptop's own address its saved portal, else
  # the api. to portal. rule.
  if [ "$api" = "$api0" ] && [ -n "$portal0" ]; then def=$portal0
  elif [ "${CURRENT_ENV:-none}" = custom ] && [ "$api" = "$(trim_slashes "$SAVED_API")" ] && [ -n "$SAVED_PORTAL" ]; then
    def=$(trim_slashes "$SAVED_PORTAL")
  else def=$(derive_portal "$api")
  fi
  LAST_API=$api; LAST_PORTAL=$def
  portal=$(ask_address "Type the portal address of the server (where its web app opens)." "$def") || return 1
  LAST_PORTAL=$portal
  chan=$(ui_menu "Custom server" "Choose the app version for this laptop." "$chan0" \
    stable "Stable  released versions" beta "Beta  release candidates" edge "Edge  every build of main" \
    back "Go back to the environment list") || return 1
  [ "$chan" != back ] || return 1
  TYPED_API=$api; TYPED_PORTAL=$portal; TYPED_CHANNEL=$chan
}

# pick_env: set CHOSEN_ENV (CURRENT_ENV is set by the caller). 1 = quit.
pick_env() {
  local cur="${CURRENT_ENV:-none}" def env desc note items
  # A new laptop starts on the environment the Devices server belongs to.
  def=$cur; [ "$def" != none ] || def=$(served_env); [ -n "$def" ] || def=prod
  # --env highlights that choice (custom only where it is offered).
  case "$OPT_ENV" in
    prod|rc|dev|edge|typed) def=$OPT_ENV ;;
    custom) [ "$cur" != custom ] || def=custom ;;
  esac
  if [ "$KIOSK_SETUP_YES" = 1 ]; then
    env=${OPT_ENV:-$def}
    case "$env" in
      prod|rc|dev|edge) ;;
      typed)
        TYPED_API=$OPT_API_URL
        TYPED_PORTAL=${OPT_PORTAL_URL:-$(derive_portal "$OPT_API_URL")}
        if [ -z "$TYPED_PORTAL" ]; then
          printf "Can't work out the portal address from %s; pass --portal-url.\n" "$OPT_API_URL" >&2
          return 1
        fi
        TYPED_CHANNEL=$(start_channel) ;;
      custom) if [ "$cur" != custom ]; then
                printf "This laptop has no custom settings to keep; pass --api-url for a Custom server, or choose prod, rc, dev or edge.\n" >&2
                return 1
              fi ;;
      *) printf "Unknown environment '%s'; choose prod, rc, dev or edge.\n" "$env" >&2; return 1 ;;
    esac
    note=$(server_set_note "$cur" "$env")
    [ -z "$note" ] || printf '%s\n' "$note"
    CHOSEN_ENV=$env
    return 0
  fi
  while :; do
    items=()
    # Custom (keep current settings) only on a custom laptop; Custom server
    # (typed) on every laptop.
    for env in prod rc dev edge custom typed; do
      [ "$env" != custom ] || [ "$cur" = custom ] || continue
      desc=$(env_desc "$env")
      [ "$env" != "$cur" ] || desc="$desc (current)"
      items+=("$env" "$(env_label "$env")  $desc")
    done
    env=$(ui_menu "$TITLE_ENV" \
      "Choose the servers and app version for this laptop. Press Enter to keep the highlighted choice." \
      "$def" "${items[@]}") || return 1
    # Custom server asks for its addresses before the note (which names the
    # typed API address); going back there shows this menu again.
    if [ "$env" = typed ]; then ask_typed || continue; fi
    note=$(server_set_note "$cur" "$env")
    if [ -z "$note" ] || ui_yesno "Switch servers" "$note" "Continue" "Back"; then
      CHOSEN_ENV=$env
      return 0
    fi
  done
}

# api_ok URL: 0 when URL/system/status answers; else prints the error, 1.
api_ok() {
  local err
  if have_cmd curl; then
    err=$(curl -fsS --max-time 10 "$1/system/status" -o /dev/null 2>&1) && return 0
  else
    err=$(wget -nv --timeout=10 --tries=1 -O /dev/null "$1/system/status" 2>&1) && return 0
  fi
  err=$(printf '%s\n' "$err" | awk 'NF { l = $0 } END { print l }')
  printf '%s' "${err:-no answer}"
  return 1
}

# api_check_screen: 0 = continue, 1 = quit, 2 = pick again.
api_check_screen() {
  local api label err tag
  api=$(trim_slashes "$(env_api "$CHOSEN_ENV")"); label=$(env_short_label "$CHOSEN_ENV")
  while :; do
    ui_info "Checking that the $label servers answer…"
    err=$(api_ok "$api") && return 0
    if [ "$KIOSK_SETUP_YES" = 1 ]; then
      printf "The %s servers didn't answer (%s/system/status): %s\n" "$label" "$api" "$err" >&2
      return 1
    fi
    tag=$(ui_menu "$TITLE_ENV" "$(printf "The %s servers didn't answer (%s/system/status):\n%s" "$label" "$api" "$err")" \
      retry retry "Try again" pick "Pick another environment" quit "Quit") || return 1
    case "$tag" in
      retry) ;;
      pick) return 2 ;;
      *) return 1 ;;
    esac
  done
}

# ── Progress ──────────────────────────────────────────────────────────
STEP_IDS=(tools docker docker-start chrome python3 printers download start finish)
STEP_LABELS=("Install download tools" "Install Docker Engine" "Start Docker and enable it at boot"
             "Install Google Chrome" "Install python3" "Set up USB label printers"
             "Download the kiosk app for the chosen environment"
             "Start the kiosk and wait for it to be healthy"
             "Install kiosk mode, the Start Kiosk icon, sign-in startup and nightly updates")
STEP_STATES=(pending pending pending pending pending pending pending pending pending)
STEP_LOG_DIR=''        # per-step logs; removed on exit
SETUP_STEP_LOG=''      # the log of the step running now
CURRENT_ENV=none
CHOSEN_ENV=''
KEEPALIVE_PID=''
STEP_PID=''            # the running step's background subshell
ACTIVE_STEP=''         # index of the step running or failed, until it is done or quit
SETUP_LOG_READY=0      # 1 once SETUP_LOG exists with mode 600
TTY_GONE=0             # 1 after a hangup: the terminal is gone
RESTORE_CLEARED=''     # the address restore_config cleared the custom folder for, if it did

# setup_log_open: make SETUP_LOG root-only (mode 600) before the first line
# goes in, whenever that is (a Ctrl+C at the checklist logs before main gets
# that far); 1 when it can't, and then nothing is written.
setup_log_open() {
  [ "$SETUP_LOG_READY" != 1 ] || return 0
  { ( umask 077; as_root touch "$SETUP_LOG" ) && as_root chmod 600 "$SETUP_LOG"; } >/dev/null 2>&1 || return 1
  SETUP_LOG_READY=1
}

# log_line TEXT: one timestamped (24-hour) line in SETUP_LOG.
log_line() {
  setup_log_open || return 0
  printf '%s %s\n' "$(date '+%Y-%m-%d %H:%M:%S')" "$1" | as_root tee -a "$SETUP_LOG" >/dev/null 2>&1 || true
}

# log_file FILE: append FILE to SETUP_LOG.
log_file() { setup_log_open || return 0; as_root tee -a "$SETUP_LOG" <"$1" >/dev/null 2>&1 || true; }

# say TEXT / say_part TEXT: progress lines, on stdout with --yes, else the tty.
say() { if [ "$KIOSK_SETUP_YES" = 1 ]; then printf '%s\n' "$1"; else tty_say "$1"; fi; }
say_part() { if [ "$KIOSK_SETUP_YES" = 1 ]; then printf '%s' "$1"; else plain_ask "$1"; fi; }

# step_needed IDX: 0 when step IDX has work to do.
step_needed() {
  case "${STEP_IDS[$1]}" in
    tools) [ "$(row_state tools)" = add ] ;;
    docker) [ "$(row_state docker)" = add ] || [ "$(row_state snapdocker)" = add ] ;;
    chrome|python3) [ "$(row_state "${STEP_IDS[$1]}")" = add ] ;;
    *) return 0 ;;
  esac
}

# snapshot_config: copy config.env, docker-compose.yml and the Custom server
# owner file aside once per run, before the first download (a retry must not
# snapshot a half-written switch). The marker is a file: steps run in a
# background subshell.
snapshot_config() {
  local snap="$KIOSK_DIR/setup-snapshot"
  [ ! -e "$STEP_LOG_DIR/snapshot.taken" ] || return 0
  if [ -f "$KIOSK_DIR/config.env" ]; then
    as_root rm -rf "$snap" || return 1   # never mix in an earlier run's files
    as_root mkdir -p "$snap" || return 1
    as_root cp -p "$KIOSK_DIR/config.env" "$snap/config.env" || return 1
    if [ -f "$KIOSK_DIR/docker-compose.yml" ]; then
      as_root cp -p "$KIOSK_DIR/docker-compose.yml" "$snap/docker-compose.yml" || return 1
    fi
    if [ -f "$CUSTOM_OWNER_FILE" ]; then
      as_root cp -p "$CUSTOM_OWNER_FILE" "$snap/custom-data-api" || return 1
    fi
  fi
  touch "$STEP_LOG_DIR/snapshot.taken"
}

# restore_config: put the snapshot back and restart that kiosk as it was.
# The owner file is never copied back: once this run cleared the custom
# folder for a new address, the new server may have written files there. So
# when the owner changed (or went: a clear that failed drops it), the owner
# file goes and clear-custom-data runs again for the snapshot's address (it
# empties the folder and writes that owner; RESTORE_CLEARED names it). With
# no owner in the snapshot, the owner file goes. Either way, a clear that
# fails or is cut short leaves data with no owner, which the next Custom
# server run clears. So a failed re-clear stops the restore only when the
# laptop's own kiosk is on the custom folder; any other kiosk still restarts.
restore_config() {
  local snap="$KIOSK_DIR/setup-snapshot" old
  ENGINE_ARGS=(); ENGINE_DATA_DIR=''
  as_root cp -p "$snap/config.env" "$KIOSK_DIR/config.env" || return 1
  if [ -f "$snap/docker-compose.yml" ]; then
    as_root cp -p "$snap/docker-compose.yml" "$KIOSK_DIR/docker-compose.yml" || return 1
  fi
  if [ ! -f "$snap/custom-data-api" ]; then
    as_root rm -f "$CUSTOM_OWNER_FILE" || return 1
  else
    # A copy that reads empty names no address to clear for: left alone.
    old=$(custom_owner "$snap/custom-data-api")
    if [ -n "$old" ] && [ "$(custom_owner)" != "$old" ]; then
      as_root rm -f "$CUSTOM_OWNER_FILE" || return 1
      ENGINE_ARGS=(--api-url "$old"); ENGINE_DATA_DIR=$CUSTOM_DATA_DIR
      if run_engine clear-custom-data "$SETUP_STEP_LOG"; then
        RESTORE_CLEARED=$old
      else
        [ "$(current_data_dir)" != "$CUSTOM_DATA_DIR" ] || return 1
        printf "Couldn't clear the Custom server folder for %s. It has no owner now, so the next Custom server run clears it.\n" \
          "$old" >>"$SETUP_STEP_LOG"
      fi
      ENGINE_ARGS=(); ENGINE_DATA_DIR=''
    fi
  fi
  run_engine restart "$SETUP_STEP_LOG"
}

# clear_custom_step LOG: install.sh's clear-custom-data, which empties the
# custom folder when it holds another address's data, only when this run uses
# that folder (a Custom server on a LAN or test address); else nothing.
clear_custom_step() {
  [ "$ENGINE_DATA_DIR" = "$CUSTOM_DATA_DIR" ] || return 0
  engine_step clear-custom-data "$1"
}

# run_setup_step IDX LOG: the install.sh steps behind progress step IDX. The
# install.sh step running now goes in $STEP_LOG_DIR/engine.step (a file:
# steps run in a background subshell).
run_setup_step() {
  case "${STEP_IDS[$1]}" in
    download) engine_step move-dev-data "$2" && snapshot_config && clear_custom_step "$2" \
                && engine_step download "$2" ;;
    finish) engine_step login-items "$2" && engine_step launcher "$2" ;;
    *) engine_step "${STEP_IDS[$1]}" "$2" ;;
  esac
}

# engine_step STEP LOG: run_engine, noting STEP in $STEP_LOG_DIR/engine.step.
engine_step() {
  printf '%s\n' "$1" >"$STEP_LOG_DIR/engine.step"
  run_engine "$1" "$2"
}

# last_engine_step: the install.sh step that ran last.
last_engine_step() { cat "$STEP_LOG_DIR/engine.step" 2>/dev/null; }

# step_reason LOG: the last "Error: " line of LOG without its prefix.
step_reason() {
  local r
  r=$(awk 'index($0, "Error: ") == 1 { l = substr($0, 8) } END { print l }' "$1" 2>/dev/null)
  printf '%s' "${r:-See the details.}"
}

# progress_percent: 100 * (done + skipped) / steps.
progress_percent() {
  local s n=0
  for s in "${STEP_STATES[@]}"; do
    case "$s" in done|skipped) n=$((n + 1)) ;; esac
  done
  printf '%s' $((100 * n / ${#STEP_IDS[@]}))
}

# progress_text: one "MARKER  LABEL" line per step, then the log path.
progress_text() {
  local i=0 m extra
  while [ "$i" -lt "${#STEP_IDS[@]}" ]; do
    extra=''
    case "${STEP_STATES[$i]}" in
      done) m='[ OK ]' ;;
      skipped) m='[ OK ]'; extra=' (already installed)' ;;
      running) m='[ .. ]' ;;
      failed) m='[FAIL]' ;;
      *) m='[    ]' ;;
    esac
    printf '%s  %s%s\n' "$m" "${STEP_LABELS[$i]}" "$extra"
    i=$((i + 1))
  done
  printf '\nLog: %s\n' "$SETUP_LOG"
}

# gauge_feed PID PERCENT: whiptail --gauge updates while PID runs.
gauge_feed() {
  local text
  text=$(progress_text)
  while :; do
    printf 'XXX\n%s\n%s\nXXX\n' "$2" "$text"
    kill -0 "$1" 2>/dev/null && [ ! -e "$STEP_LOG_DIR/step.done" ] || break
    sleep "${KIOSK_SETUP_POLL_S:-1}"
  done
}

# run_one_step IDX: run step IDX in the background with progress; its rc.
run_one_step() {
  local i="$1" log pid rc size pct
  log="$STEP_LOG_DIR/step-${STEP_IDS[$i]}.log"
  SETUP_STEP_LOG=$log
  : >"$log"
  rm -f "$STEP_LOG_DIR/step.done"
  STEP_STATES[i]=running
  # A background job ignores Ctrl+C, and install.sh runs in a group of its
  # own: the INT trap (on_signal) stops the step.
  ( run_setup_step "$i" "$log"; rc=$?; : >"$STEP_LOG_DIR/step.done"; exit "$rc" ) &
  pid=$!
  STEP_PID=$pid
  if [ "$UI" = whiptail ] && [ "$KIOSK_SETUP_YES" != 1 ]; then
    pct=$(progress_percent)
    size=$(wt_size "$(progress_text)" 6)
    # shellcheck disable=SC2086  # size is "HEIGHT WIDTH"
    gauge_feed "$pid" "$pct" | { whiptail --backtitle "$BACKTITLE" --title "$TITLE_PROGRESS" \
      --gauge "$(progress_text)" $size "$pct" >>"$TTY_OUT"; } 2>/dev/null
  else
    say_part "Step $((i + 1)) of ${#STEP_IDS[@]}: ${STEP_LABELS[$i]} ... "
  fi
  wait "$pid"; rc=$?
  STEP_PID=''
  log_line "---- step ${STEP_IDS[$i]} ----"
  log_file "$log"
  if [ "$UI" != whiptail ] || [ "$KIOSK_SETUP_YES" = 1 ]; then
    if [ "$rc" -eq 0 ]; then say "done"; else say "failed"; fi
  fi
  return "$rc"
}

# quit_after_failure IDX: put a failed switch back, say what happened; 1.
quit_after_failure() {
  local id="${STEP_IDS[$1]}" label msg
  ACTIVE_STEP=''
  label=$(env_short_label "$CURRENT_ENV")
  # A snapshot owed a restore wins over everything else: the switch may already
  # have written the new environment's config.
  if { [ "$id" = download ] || [ "$id" = start ]; } && [ -e "$STEP_LOG_DIR/snapshot.taken" ] \
     && [ "$CURRENT_ENV" != none ] && [ "$CHOSEN_ENV" != "$CURRENT_ENV" ]; then
    ui_info "Putting this laptop back on ${label}…" "$TITLE_PROGRESS"
    SETUP_STEP_LOG="$STEP_LOG_DIR/restore.log"
    : >"$SETUP_STEP_LOG"
    if restore_config; then
      msg="The setup put this laptop back on $label, and its kiosk is running again."
      # The custom folder was cleared for the new address, so the old one's data is gone.
      if [ -n "$RESTORE_CLEARED" ] && [ "$(current_data_dir)" = "$CUSTOM_DATA_DIR" ]; then
        msg="$msg Its kiosk data was already cleared, so it starts as a new kiosk on $RESTORE_CLEARED."
      fi
    else
      msg="The setup couldn't restart the $label kiosk. Run the setup again, or see the log."
    fi
    log_line "---- restore $CURRENT_ENV ----"
    log_file "$SETUP_STEP_LOG"
  elif [ "$id" = download ] && [ "$(last_engine_step)" = move-dev-data ]; then
    # install.sh's move-dev-data picks up a move that was cut short.
    msg="The setup stopped while moving this laptop's kiosk data to the dev folder, so the data move didn't finish. Run the setup again to finish it."
  elif { [ "$id" = download ] || [ "$id" = start ]; } && [ "$CURRENT_ENV" != none ]; then
    # Nothing to put back (same environment), but the kiosk may be stopped:
    # move-dev-data stops it before download, and start may have failed.
    ui_info "Restarting the kiosk…" "$TITLE_PROGRESS"
    SETUP_STEP_LOG="$STEP_LOG_DIR/restart.log"
    : >"$SETUP_STEP_LOG"
    ENGINE_ARGS=(); ENGINE_DATA_DIR=''
    if run_engine restart "$SETUP_STEP_LOG"; then
      msg="The setup stopped. The kiosk is running again on its current version. Run the setup again to finish."
    else
      msg="The setup couldn't restart the kiosk. Run the setup again, or see the log."
    fi
    log_line "---- restart $CURRENT_ENV ----"
    log_file "$SETUP_STEP_LOG"
  elif [ "$CURRENT_ENV" = none ]; then
    msg="The setup stopped before the kiosk was installed. Run the setup again to finish."
  else
    msg="The setup stopped. Run the setup again to finish; the kiosk keeps its current version and settings."
  fi
  msg=$(printf '%s\n\nLog: %s' "$msg" "$SETUP_LOG")
  log_line "Stopped: ${msg%%$'\n'*}"
  if [ "$KIOSK_SETUP_YES" = 1 ]; then printf '%s\n' "$msg"
  else ui_msg "Setup stopped" "$msg"
  fi
  return 1
}

# run_steps: 0 = all done, 1 = quit. Try again re-runs only the failed step.
run_steps() {
  local i=0 n=${#STEP_IDS[@]} reason text tag
  while [ "$i" -lt "$n" ]; do
    [ "${STEP_STATES[$i]}" != pending ] || step_needed "$i" || STEP_STATES[i]=skipped
    i=$((i + 1))
  done
  i=0
  while [ "$i" -lt "$n" ]; do
    case "${STEP_STATES[$i]}" in
      done) i=$((i + 1)); continue ;;
      skipped)
        [ "$UI" = whiptail ] && [ "$KIOSK_SETUP_YES" != 1 ] \
          || say "Step $((i + 1)) of $n: ${STEP_LABELS[$i]} (already installed)"
        i=$((i + 1)); continue ;;
    esac
    ACTIVE_STEP=$i   # running, or failed and waiting for Try again / Quit
    if run_one_step "$i"; then STEP_STATES[i]="done"; ACTIVE_STEP=''; i=$((i + 1)); continue; fi
    STEP_STATES[i]=failed
    reason=$(step_reason "$SETUP_STEP_LOG")
    log_line "Step $((i + 1)) failed: ${STEP_LABELS[$i]}: $reason"
    if [ "$KIOSK_SETUP_YES" = 1 ]; then
      printf 'Step %s failed: %s: %s\n' "$((i + 1))" "${STEP_LABELS[$i]}" "$reason" >&2
      quit_after_failure "$i"
      return 1
    fi
    text=$(printf 'Step %s failed: %s\n\n%s\n\nLog: %s' "$((i + 1))" "${STEP_LABELS[$i]}" "$reason" "$SETUP_LOG")
    while :; do
      tag=$(ui_menu "$TITLE_PROGRESS" "$text" retry retry "Try again" details "Show details" quit "Quit") || tag=quit
      case "$tag" in
        retry) break ;;
        details) ui_textbox "Details: ${STEP_LABELS[$i]}" "$SETUP_STEP_LOG" ;;
        *) quit_after_failure "$i"; return 1 ;;
      esac
    done
    STEP_STATES[i]=pending
  done
  return 0
}

# finish_screen: the Done screen; Restart now reboots.
finish_screen() {
  local text
  as_root rm -rf "$KIOSK_DIR/setup-snapshot" >/dev/null 2>&1 || true
  log_line "Done."
  text=$(printf 'Done. Sign out and back in (or restart) to start the kiosk.\n\nLog: %s' "$SETUP_LOG")
  if [ "$KIOSK_SETUP_YES" = 1 ]; then printf '%s\n' "$text"; return 0; fi
  if ui_yesno "Done" "$text" "Restart now" "Close" no; then   # Enter = Close, never a reboot
    log_line "Restarting the laptop."
    as_root systemctl reboot
  fi
  return 0
}

# ── Main ──────────────────────────────────────────────────────────────
OPT_HELP=0

usage() {
  cat <<'EOF'
Usage: setup.sh [--env prod|rc|dev|edge|custom] [--api-url URL]
                [--portal-url URL] [--channel NAME] [--yes] [--help]

Sets up this Ubuntu laptop as a ServerSherpa kiosk: shows what is installed
and what is missing, lets you pick the environment, then installs with
progress and Try again.

  --env NAME        the environment: prod (default on a new laptop), rc, dev,
                    edge, or custom: a server you name (with --api-url), or
                    else keep this laptop's current settings
  --api-url URL     with --env custom: the API address of a server you name (a LAN or test server)
  --portal-url URL  its portal address (default: the API address with api. changed to portal.)
  --channel NAME    its app version: stable, beta or edge (default: the laptop's current one, or stable)
  --yes             no questions: stop on any problem (use with --env)
  --help            show this help

Exit codes: 0 done, 1 quit or failure, 2 bad usage.
EOF
}

# parse_args ARGS...: sets OPT_ENV, OPT_API_URL, OPT_PORTAL_URL, OPT_CHANNEL,
# KIOSK_SETUP_YES and OPT_HELP; 2 = bad usage. --api-url makes OPT_ENV typed
# (a Custom server); --env custom alone keeps this laptop's current settings.
# The addresses lose surrounding spaces and trailing slashes; an empty value
# (--api-url= or --api-url "") is a missing one.
parse_args() {
  local env opt val reason api=0 portal=0 channel=0
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --env|--env=*)
        if [ "$1" = --env ]; then env="${2-}"; [ "$#" -lt 2 ] || shift
        else env="${1#--env=}"
        fi
        case "$env" in
          prod|rc|dev|edge|custom) OPT_ENV=$env ;;
          *) printf "Unknown environment '%s' (use prod, rc, dev, edge or custom).\n" "$env" >&2; return 2 ;;
        esac ;;
      --api-url|--api-url=*|--portal-url|--portal-url=*|--channel|--channel=*)
        opt=${1%%=*}
        if [ "$1" = "$opt" ]; then
          if [ "$#" -lt 2 ]; then printf '%s needs a value.\n' "$opt" >&2; return 2; fi
          val=$2; shift
        else
          val=${1#*=}
        fi
        [ "$opt" = --channel ] || val=$(trim_slashes "$(trim_space "$val")")
        if [ -z "$val" ]; then printf '%s needs a value.\n' "$opt" >&2; return 2; fi
        case "$opt" in
          --api-url) OPT_API_URL=$val; api=1 ;;
          --portal-url) OPT_PORTAL_URL=$val; portal=1 ;;
          *) OPT_CHANNEL=$val; channel=1 ;;
        esac ;;
      --yes|-y) KIOSK_SETUP_YES=1 ;;
      --help|-h) OPT_HELP=1 ;;
      *) printf "Unknown option '%s'. Try --help.\n" "$1" >&2; return 2 ;;
    esac
    shift
  done
  if [ "$api" = 0 ]; then
    if [ "$portal" = 1 ] || [ "$channel" = 1 ]; then
      printf '%s\n' "--portal-url and --channel need --api-url." >&2
      return 2
    fi
    return 0
  fi
  case "$OPT_ENV" in
    ''|custom) ;;
    *) printf '%s\n' "--api-url, --portal-url and --channel go with --env custom." >&2; return 2 ;;
  esac
  if ! reason=$(check_server_url "$OPT_API_URL"); then
    printf -- '--api-url: %s\n' "$reason" >&2
    return 2
  fi
  if [ "$portal" = 1 ] && ! reason=$(check_server_url "$OPT_PORTAL_URL"); then
    printf -- '--portal-url: %s\n' "$reason" >&2
    return 2
  fi
  if [ "$channel" = 1 ]; then
    case "$OPT_CHANNEL" in
      stable|beta|edge) ;;
      *) printf "Unknown channel '%s' (use stable, beta or edge).\n" "$OPT_CHANNEL" >&2; return 2 ;;
    esac
  fi
  OPT_ENV=typed
}

# tty_restore: put the terminal back to normal (a stopped whiptail can leave
# it raw), silently, and only when the answer tty opens.
tty_restore() {
  [ "$TTY_GONE" != 1 ] || return 0
  { : <"$TTY_IN"; } 2>/dev/null || return 0
  { stty sane <"$TTY_IN"; } >/dev/null 2>&1 || true
}

cleanup() {
  tty_restore
  if [ -n "$KEEPALIVE_PID" ]; then
    kill "$KEEPALIVE_PID" 2>/dev/null || true   # its TERM trap stops its sleep too
    wait "$KEEPALIVE_PID" 2>/dev/null || true
    KEEPALIVE_PID=''
  fi
  [ -z "$STEP_LOG_DIR" ] || rm -rf "$STEP_LOG_DIR"
  # An install.sh that fetch_engine downloaded (not the hook's or the install folder's).
  [ -z "$ENGINE" ] || [ "$ENGINE" = "${KIOSK_SETUP_ENGINE:-}" ] || [ "$ENGINE" = "$LOCAL_ENGINE" ] || rm -f "$ENGINE"
}

# engine_pgid: the running install.sh step's process group id, or nothing.
engine_pgid() {
  local pg
  pg=$(cat "$(engine_pgid_file)" 2>/dev/null)
  case "$pg" in ''|*[!0123456789]*) ;; *) printf '%s' "$pg" ;; esac
}

# stop_group PGID: TERM to the whole group. Its root processes need a root
# kill: a user's kill reaches only sudo, which passes it to install.sh alone.
stop_group() {
  kill -TERM -- "-$1" 2>/dev/null
  is_root || as_root kill -TERM -- "-$1" >/dev/null 2>&1
}

# stop_step: stop the running step: its subshell (so no later install.sh step
# starts) and the install.sh step's process group, then wait for them to end
# (up to KIOSK_SETUP_STOP_WAIT_S, default 30 s).
stop_step() {
  local pid="$STEP_PID" pg pg2 n=0 max
  STEP_PID=''
  [ -z "$pid" ] || kill -TERM "$pid" 2>/dev/null
  pg=$(engine_pgid)
  [ -z "$pg" ] || stop_group "$pg"
  [ -z "$pid" ] || { wait "$pid"; } 2>/dev/null
  pg2=$(engine_pgid)   # a step that was just starting when the subshell got TERM
  if [ -n "$pg2" ] && [ "$pg2" != "$pg" ]; then stop_group "$pg2"; pg=$pg2; fi
  [ -n "$pg" ] || return 0
  max=$(( ${KIOSK_SETUP_STOP_WAIT_S:-30} * 5 ))
  while pgrep -g "$pg" >/dev/null 2>&1 && [ "$n" -lt "$max" ]; do
    sleep 0.2; n=$((n + 1))
  done
  rm -f "$(engine_pgid_file)"
}

# on_signal INT|TERM|HUP: stop the running step, put a half-done switch back
# the way Quit does, then exit 130 (INT), 143 (TERM) or 129 (HUP); the EXIT
# trap cleans up. After a hangup (the terminal window closed) there is no tty:
# no dialogs, and what the setup says goes to the log.
on_signal() {
  local code was_running="$STEP_PID" out=''
  case "$1" in INT) code=130 ;; TERM) code=143 ;; *) code=129 ;; esac
  trap '' INT TERM HUP
  if [ "$1" = HUP ]; then
    TTY_GONE=1; UI=plain; KIOSK_SETUP_YES=1
    if [ -n "$STEP_LOG_DIR" ]; then out="$STEP_LOG_DIR/hangup.out"; exec >>"$out" 2>&1
    else exec >/dev/null 2>&1
    fi
  fi
  tty_restore
  stop_step
  log_line "Interrupted ($1)."
  if [ -n "$ACTIVE_STEP" ]; then
    if [ -n "$was_running" ] && { [ "$UI" != whiptail ] || [ "$KIOSK_SETUP_YES" = 1 ]; }; then
      say "stopped"
    fi
    STEP_STATES[ACTIVE_STEP]=failed
    quit_after_failure "$ACTIVE_STEP"
  fi
  [ -z "$out" ] || [ ! -s "$out" ] || log_file "$out"
  exit "$code"
}

# start_sudo_keepalive: keep sudo's cached credentials fresh during the install.
start_sudo_keepalive() {
  ! is_root && [ "$(row_state admin)" = ok ] || return 0
  # The sleep runs in the background and is waited on, so a TERM from cleanup
  # reaches the trap at once and the trap takes its sleep down with it.
  (
    s=''
    trap '[ -z "$s" ] || kill "$s" 2>/dev/null; exit 0' TERM
    while :; do
      sleep "${KIOSK_SUDO_KEEPALIVE_S:-50}" & s=$!
      wait "$s" || exit 0
      s=''
      sudo -n -v >/dev/null 2>&1 || exit 0
    done
  ) </dev/null >/dev/null 2>&1 &
  KEEPALIVE_PID=$!
}

main() {
  local rc
  parse_args "$@" || return 2
  if [ "$OPT_HELP" = 1 ]; then usage; return 0; fi
  if [ "$KIOSK_SETUP_YES" != 1 ] && ! tty_ok; then
    printf 'This setup asks questions on a terminal. Run it in a terminal, or pass --env NAME --yes.\n' >&2
    return 1
  fi
  STEP_LOG_DIR=$(mktemp -d "${TMPDIR:-/tmp}/serversherpa-setup.XXXXXX") || return 1
  trap cleanup EXIT
  trap 'on_signal INT' INT
  trap 'on_signal TERM' TERM
  trap 'on_signal HUP' HUP
  ui_init
  [ "$KIOSK_SETUP_YES" != 1 ] || UI=plain
  load_saved_config
  CURRENT_ENV=$(current_env)
  checklist_screen || return 1
  # Root only: install output can include URLs and settings.
  setup_log_open || true
  log_line "---- setup.sh $* ----"
  start_sudo_keepalive
  while :; do
    pick_env || return 1
    log_line "Environment: $(env_short_label "$CHOSEN_ENV") (was $(env_short_label "$CURRENT_ENV"))"
    set_engine_args "$CHOSEN_ENV"
    api_check_screen; rc=$?
    case "$rc" in
      0) break ;;
      2) ;;
      *) return 1 ;;
    esac
  done
  run_steps || return 1
  finish_screen
}

if [ "${KIOSK_SETUP_LIB:-0}" != 1 ]; then main "$@"; exit $?; fi
