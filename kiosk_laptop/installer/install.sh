#!/usr/bin/env bash
# ServerSherpa kiosk installer (laptop edition) for macOS and Linux.
#
#   curl -fsSL https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.sh | bash
#   bash kiosk_laptop/installer/install.sh          # from a checkout
#
# Options:
#   --api-url URL      cloud API URL (default https://api.serversherpa.com)
#   --portal-url URL   portal URL (default: the API URL with api. -> portal.)
#   --channel NAME     stable (default), beta or edge
#   --yes              never prompt
#   --uninstall        remove the kiosk (the data folder is kept)
#   --purge-data       with --uninstall, also delete the data folder (asks you to type DELETE)
#   --start-fresh      don't look for a phase-1 kiosk's data (it gets a new identity)
#   --step NAME        run one setup step (used by setup.sh on Ubuntu)
#   --help             show this help
#
# Environment overrides:
#   KIOSK_DIR              install folder (default: see default_dirs)
#   KIOSK_DATA_DIR         data folder    (default: see default_dirs)
#   KIOSK_IMAGE            full image reference (tests and CI)
#   KIOSK_INSTALLER_REF    git ref the companion files are downloaded from (default main),
#                          when the kiosk image doesn't carry them; a ref other than
#                          main also pins update.sh's helper refresh
#   KIOSK_INSTALLER_BASE   URL the companion files are downloaded from instead of GitHub,
#                          when the kiosk image doesn't carry them (setup.sh passes the
#                          Devices page's .../laptop); files are BASE/NAME
#   KIOSK_NONINTERACTIVE   1 = never prompt
#
# Testing hooks (not for normal use):
#   KIOSK_TTY              file to read answers from instead of /dev/tty
#   KIOSK_TEMPLATE_DIR     read companion files from this folder instead of the image
#                          or a download
#   KIOSK_INSTALL_LIB=1    define the functions without running main
#   KIOSK_OS_RELEASE       os-release file (default /etc/os-release)
#   KIOSK_APT_KEYRINGS     apt keyring folder (default /etc/apt/keyrings)
#   KIOSK_APT_SOURCES      apt sources folder (default /etc/apt/sources.list.d)
#
# Companion files (docker-compose.yml, update.sh, launch.sh, hostnet.sh,
# kiosk_session.py, setup.sh and this script) come out of the kiosk image's
# /opt/kiosk-installer once it is pulled, so they match the app the laptop
# runs; an image without that folder (built before it existed) means they are
# downloaded from KIOSK_INSTALLER_BASE, else from GitHub.
#
# On Ubuntu, Docker Engine and Google Chrome come from the vendors' own apt
# repositories (Docker's, falling back to Ubuntu's docker.io when Docker's
# doesn't serve the release yet); other Linux uses get.docker.com.
#
# Written for bash 3.2 (macOS's bash).
# shellcheck disable=SC2034  # globals set here are read by later steps of the installer
set -euo pipefail

# ── Output helpers ────────────────────────────────────────────────────
if [ -t 1 ]; then
  C_BOLD=$'\033[1m'; C_BLUE=$'\033[34m'; C_YEL=$'\033[33m'; C_RED=$'\033[31m'; C_OFF=$'\033[0m'
else
  C_BOLD=''; C_BLUE=''; C_YEL=''; C_RED=''; C_OFF=''
fi
info() { printf '%s==>%s %s\n' "$C_BLUE$C_BOLD" "$C_OFF" "$*"; }
warn() { printf '%sWarning:%s %s\n' "$C_YEL$C_BOLD" "$C_OFF" "$*" >&2; }
die()  { printf '%sError:%s %s\n' "$C_RED$C_BOLD" "$C_OFF" "$*" >&2; exit 1; }

# ── Globals ───────────────────────────────────────────────────────────
OS=''            # Darwin | Linux
ARCH=''          # amd64 | arm64
OS_VERSION=''
# Remember what the environment set before default_dirs fills the blanks, so a
# saved custom data folder can win over the OS default (but not over the env).
ENV_DATA_DIR_SET=0
[ -z "${KIOSK_DATA_DIR:-}" ] || ENV_DATA_DIR_SET=1
# The folders as the environment gave them (forwarded through sudo as-is).
ORIG_KIOSK_DIR="${KIOSK_DIR:-}"
ORIG_KIOSK_DATA_DIR="${KIOSK_DATA_DIR:-}"
KIOSK_DIR="${KIOSK_DIR:-}"
KIOSK_DATA_DIR="${KIOSK_DATA_DIR:-}"
CFG_API_URL=''
CFG_PORTAL_URL=''
CFG_CHANNEL=''
CFG_DATA_DIR=''
CFG_INSTALLER_REF=''
OPT_API_URL="${OPT_API_URL:-}"
OPT_PORTAL_URL="${OPT_PORTAL_URL:-}"
OPT_CHANNEL="${OPT_CHANNEL:-}"
DO_UNINSTALL=0
STEP=''          # --step NAME: run one setup step (setup.sh, Ubuntu)
PURGE_DATA=0
START_FRESH=0    # --start-fresh: skip a phase-1 kiosk's data knowingly
LEGACY_DIR=''         # phase-1 data to copy (find_legacy_data)
LEGACY_UNREADABLE=''  # a phase-1 container's /data folder this script can't read
TTY_PATH="${KIOSK_TTY:-/dev/tty}"
DOCKER=(docker)
TMP_FILES=()     # temp files to remove on exit (see cleanup)
TMP_DIRS=()      # temp folders to remove on exit (see cleanup)
HAS_SYSTEMD="${HAS_SYSTEMD:-}"   # 1/0; detected by check_minimums when blank
BROWSER_BIN=''                   # Chrome/Chromium/Edge (a .app path on macOS)
KIOSK_IDENTITY=''                # /edge/identity JSON, read by start_kiosk
ADDED_DOCKER_GROUP=0
CHROME_INSTALLED=0              # 1 once ensure_chrome installed Chrome this run
DOCKER_NET_ERR=75                # install_docker_engine_apt: Docker's repository unreachable
HEALTH_POLL_S="${HEALTH_POLL_S:-3}"
HEALTH_TIMEOUT_S="${HEALTH_TIMEOUT_S:-120}"
ENGINE_POLL_S="${ENGINE_POLL_S:-3}"

DEFAULT_API_URL='https://api.serversherpa.com'
DEV_API_URL='https://api.dev.serversherpa.com'
# Each server set keeps its own data folder (KIOSK_VAR_LIB is a testing hook).
PROD_DATA_DIR="${KIOSK_VAR_LIB:-/var/lib}/serversherpa-kiosk"
DEV_DATA_DIR="${KIOSK_VAR_LIB:-/var/lib}/serversherpa-kiosk-dev"
CUSTOM_DATA_DIR="${KIOSK_VAR_LIB:-/var/lib}/serversherpa-kiosk-custom"
LEGACY_PROJECT='serversherpa-kiosk-laptop'
LEGACY_FILTER="label=com.docker.compose.project=$LEGACY_PROJECT"
KIOSK_CONTAINER='serversherpa-kiosk-edge-1'   # project "serversherpa-kiosk", service "edge"
PREVIOUS_TAG='serversherpa-kiosk-laptop:previous'   # kept by update.sh
KIOSK_URL='http://localhost:8090'

DMG_MOUNT=''     # Docker Desktop disk image mount point while attached

cleanup() {
  local f
  if [ -n "$DMG_MOUNT" ]; then
    hdiutil detach -quiet "$DMG_MOUNT" >/dev/null 2>&1 || true
    rmdir "$DMG_MOUNT" 2>/dev/null || true
  fi
  for f in ${TMP_FILES[@]+"${TMP_FILES[@]}"}; do rm -f "$f"; done
  for f in ${TMP_DIRS[@]+"${TMP_DIRS[@]}"}; do rm -rf "$f"; done
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

is_root() { [ "$(id -u)" -eq 0 ]; }

# Run a command as root: directly when root, else through sudo.
as_root() {
  if is_root; then
    "$@"
  else
    command -v sudo >/dev/null 2>&1 || die "This step needs root and sudo is not installed: $*"
    sudo "$@"
  fi
}

# True when we may prompt: not forced non-interactive and the tty opens.
interactive() {
  [ "${KIOSK_NONINTERACTIVE:-0}" != 1 ] || return 1
  { : <"$TTY_PATH"; } 2>/dev/null
}

# Answers come from fd 3 and prompts go to fd 4, both opened once on the tty
# (in tests, fd 3 is KIOSK_TTY and fd 4 is stderr), so stdin and stdout can be
# a curl pipe and a log file while the person still sees the prompts.
open_tty() {
  exec 3<"$TTY_PATH"
  if [ -n "${KIOSK_TTY:-}" ]; then exec 4>&2; else exec 4>"$TTY_PATH"; fi
}
close_tty() { exec 3<&- 4>&-; }

die_eof() { die "Input ended before the prompts were answered. Run the installer in a terminal, or pass --yes."; }

ask() {  # ask VAR "prompt"  -> visible answer; returns 1 on EOF
  local _a
  printf '%s' "$2" >&4
  IFS= read -r -u 3 _a || return 1
  eval "$1=\$_a"
}

usage() {
  cat <<'EOF'
ServerSherpa kiosk installer (laptop edition) for macOS and Linux.

  curl -fsSL https://raw.githubusercontent.com/encondata/BaseCampV3/main/kiosk_laptop/installer/install.sh | bash
  curl -fsSL .../install.sh | bash -s -- --channel edge
  bash kiosk_laptop/installer/install.sh          # from a checkout

Options:
  --api-url URL      cloud API URL (default https://api.serversherpa.com)
  --portal-url URL   portal URL (default: the API URL with api. -> portal.)
  --channel NAME     stable (default), beta or edge
  --yes              never prompt
  --uninstall        remove the kiosk (the data folder is kept)
  --purge-data       with --uninstall, also delete the data folder (asks you to type DELETE)
  --start-fresh      don't look for a phase-1 kiosk's data (it gets a new identity)
  --step NAME        run one setup step (used by setup.sh on Ubuntu)
  --help             show this help

On Ubuntu, Docker Engine and Google Chrome are installed from the vendors'
apt repositories (Docker's, or Ubuntu's docker.io when Docker's doesn't serve
the release yet). Other Linux gets Docker from get.docker.com.

Environment: KIOSK_DIR, KIOSK_DATA_DIR, KIOSK_IMAGE, KIOSK_INSTALLER_REF,
KIOSK_INSTALLER_BASE, KIOSK_NONINTERACTIVE.
EOF
}

# ── Companion files ───────────────────────────────────────────────────
# safe_ref REF: REF when it is a plain git ref (letters, digits, . _ / -, no
# ".."), else main with a warning. A ref goes into a download URL and config.env.
safe_ref() {
  case "$1" in
    ''|*[!A-Za-z0-9._/-]*|*..*)
      [ -z "$1" ] || warn "Ignoring the installer ref '$1' (letters, digits, . _ / - only); using main."
      printf 'main' ;;
    *) printf '%s' "$1" ;;
  esac
}

# installer_base_ok URL: 0 when URL starts with https:// or http:// and has
# no quotes, spaces or control characters (setup.sh checks the same).
installer_base_ok() {
  case "$1" in https://*|http://*) ;; *) return 1 ;; esac
  case "$1" in *[\"\'\ ]*|*[[:cntrl:]]*) return 1 ;; esac
  return 0
}

# BASE_URL: where companion files are downloaded from when the kiosk image
# doesn't carry them. KIOSK_INSTALLER_BASE when it is a sound URL, else GitHub
# at KIOSK_INSTALLER_REF.
BASE_URL="https://raw.githubusercontent.com/encondata/BaseCampV3/$(safe_ref "${KIOSK_INSTALLER_REF:-main}")/kiosk_laptop/installer"
if [ -n "${KIOSK_INSTALLER_BASE:-}" ]; then
  if installer_base_ok "$KIOSK_INSTALLER_BASE"; then
    BASE_URL="${KIOSK_INSTALLER_BASE%/}"
  else
    warn "Ignoring KIOSK_INSTALLER_BASE (it must start with https:// or http:// and have no quotes, spaces or control characters); downloading from GitHub instead."
  fi
fi

# The installer files the kiosk image carries, in this folder.
IMAGE_INSTALLER_DIR='/opt/kiosk-installer'
INSTALLER_FILES='setup.sh install.sh update.sh hostnet.sh launch.sh kiosk_session.py docker-compose.yml'
COMPANION_DIR=''     # the image's installer files, copied out (prepare_companions)
COMPANIONS_FROM=''   # template | image | download, once prepare_companions ran

# extract_installer IMAGE DEST_DIR: copy IMAGE's /opt/kiosk-installer into
# DEST_DIR (docker create + docker cp + docker rm; nothing runs). docker cp
# streams a tar that this script unpacks (without the archive's owners),
# because on macOS docker runs as the desktop user, who can't write root's
# temp folder. The container is always removed. The image is never pulled
# here (--pull never). Non-zero when the image or the folder is missing, or a
# file in INSTALLER_FILES isn't in it.
extract_installer() {
  local image="$1" dest="$2" cid f rc=0
  cid=$("${DOCKER[@]}" create --pull never "$image" 2>/dev/null | tail -n 1) || return 1
  [ -n "$cid" ] || return 1
  "${DOCKER[@]}" cp "$cid:$IMAGE_INSTALLER_DIR/." - 2>/dev/null | tar --no-same-owner -xf - -C "$dest" 2>/dev/null || rc=1
  "${DOCKER[@]}" rm -f "$cid" >/dev/null 2>&1 || true
  [ "$rc" = 0 ] || return 1
  for f in $INSTALLER_FILES; do
    [ -f "$dest/$f" ] || return 1
  done
  return 0
}

# prepare_companions: decide, once, where companion files come from, and say
# so: KIOSK_TEMPLATE_DIR (tests and CI), else the kiosk image (pulled by then),
# else a download from BASE_URL.
prepare_companions() {
  local dir image
  [ -z "$COMPANIONS_FROM" ] || return 0
  if [ -n "${KIOSK_TEMPLATE_DIR:-}" ]; then
    COMPANIONS_FROM=template
    info "Using the installer files in $KIOSK_TEMPLATE_DIR."
    return 0
  fi
  image=$(image_ref)
  dir=$(mktemp -d "${TMPDIR:-/tmp}/kiosk-installer.XXXXXX") || dir=''
  if [ -n "$dir" ]; then
    TMP_DIRS+=("$dir")
    if extract_installer "$image" "$dir"; then
      COMPANION_DIR="$dir"
      COMPANIONS_FROM=image
      info "Using the installer files from the kiosk image $image."
      return 0
    fi
  fi
  COMPANIONS_FROM=download
  info "The kiosk image $image has no installer files; downloading them from $BASE_URL."
}

# remote_name NAME: the file's name at BASE_URL. The Devices page (a base
# ending in /laptop) serves setup.sh as kiosk-setup.sh.
remote_name() {
  case "$1:$BASE_URL" in
    setup.sh:*/laptop) printf 'kiosk-setup.sh' ;;
    *) printf '%s' "$1" ;;
  esac
}

# download_companion NAME DEST: download NAME from BASE_URL.
download_companion() {
  local url
  url="$BASE_URL/$(remote_name "$1")"
  curl -fsSL "$url" -o "$2" || die "Couldn't download $url"
}

# fetch_companion NAME DEST: copy from KIOSK_TEMPLATE_DIR, else from the kiosk
# image, else download (prepare_companions).
fetch_companion() {
  local name="$1" dest="$2"
  if [ -n "${KIOSK_TEMPLATE_DIR:-}" ]; then
    [ -f "$KIOSK_TEMPLATE_DIR/$name" ] || die "Missing $KIOSK_TEMPLATE_DIR/$name"
    cp "$KIOSK_TEMPLATE_DIR/$name" "$dest"
    return 0
  fi
  prepare_companions
  if [ -n "$COMPANION_DIR" ] && [ -f "$COMPANION_DIR/$name" ]; then
    cp "$COMPANION_DIR/$name" "$dest"
  else
    download_companion "$name" "$dest"
  fi
}

# ── Platform ──────────────────────────────────────────────────────────
detect_os() {
  OS=$(uname -s)
  case "$OS" in
    Darwin) OS_VERSION=$(sw_vers -productVersion 2>/dev/null || echo unknown) ;;
    Linux)
      OS_VERSION=unknown
      if [ -r /etc/os-release ]; then
        # shellcheck disable=SC1091  # runtime file, not a script to lint
        OS_VERSION=$(. /etc/os-release && printf '%s' "${VERSION_ID:-unknown}")
      fi
      ;;
    *) die "Unsupported OS '$OS'. This installer supports macOS and Linux." ;;
  esac
  case "$(uname -m)" in
    x86_64|amd64) ARCH=amd64 ;;
    arm64|aarch64) ARCH=arm64 ;;
    *) die "Unsupported CPU architecture '$(uname -m)'." ;;
  esac
  # Under Rosetta, uname -m says x86_64 on Apple silicon.
  if [ "$OS" = Darwin ] && [ "$(sysctl -n hw.optional.arm64 2>/dev/null || true)" = 1 ]; then
    ARCH=arm64
  fi
}

# Ubuntu's vendor apt repositories (keys in APT_KEYRINGS, each source line
# signed-by its key, as Docker and Google document).
OS_RELEASE_FILE="${KIOSK_OS_RELEASE:-/etc/os-release}"
APT_KEYRINGS="${KIOSK_APT_KEYRINGS:-/etc/apt/keyrings}"
APT_SOURCES="${KIOSK_APT_SOURCES:-/etc/apt/sources.list.d}"
DOCKER_APT_URL='https://download.docker.com/linux/ubuntu'
CHROME_KEY_URL='https://dl.google.com/linux/linux_signing_key.pub'
CHROME_APT_URL='https://dl.google.com/linux/chrome/deb/'

# os_release_value KEY: KEY's value in OS_RELEASE_FILE, surrounding quotes
# stripped; read as text, never sourced. Empty when the file or key is missing.
os_release_value() {
  local v
  [ -r "$OS_RELEASE_FILE" ] || return 0
  v=$(awk -v k="$1" 'index($0, k "=") == 1 { print substr($0, length(k) + 2); exit }' "$OS_RELEASE_FILE" 2>/dev/null) || v=''
  case "$v" in
    \"*\") v=${v#\"}; v=${v%\"} ;;
    \'*\') v=${v#\'}; v=${v%\'} ;;
  esac
  printf '%s' "$v"
}

is_ubuntu() { [ "$(os_release_value ID)" = ubuntu ]; }

# ubuntu_codename: UBUNTU_CODENAME, else VERSION_CODENAME (e.g. noble).
ubuntu_codename() {
  local c
  c=$(os_release_value UBUNTU_CODENAME)
  [ -n "$c" ] || c=$(os_release_value VERSION_CODENAME)
  printf '%s' "$c"
}

default_dirs() {
  if [ "$OS" = Darwin ]; then
    : "${KIOSK_DIR:=/Library/Application Support/ServerSherpaKiosk}"
    # /Users/Shared: Docker Desktop shares /Users by default, not /Library.
    : "${KIOSK_DATA_DIR:=/Users/Shared/ServerSherpaKiosk/data}"
  else
    : "${KIOSK_DIR:=/opt/serversherpa-kiosk}"
    : "${KIOSK_DATA_DIR:=/var/lib/serversherpa-kiosk}"
  fi
}

# ── Configuration ─────────────────────────────────────────────────────
# derive_portal_url API_URL: replace a leading api. host label with portal.
derive_portal_url() {
  local u="${1%/}" scheme rest
  case "$u" in
    https://api.*) scheme=https:// ; rest=${u#https://api.} ;;
    http://api.*)  scheme=http:// ; rest=${u#http://api.} ;;
    *) return 0 ;;
  esac
  [ -n "$rest" ] || return 0
  printf '%sportal.%s' "$scheme" "$rest"
}

# load_config FILE: read the keys without executing the file.
load_config() {
  local file="$1"
  CFG_API_URL=''; CFG_PORTAL_URL=''; CFG_CHANNEL=''; CFG_DATA_DIR=''; CFG_INSTALLER_REF=''
  [ -f "$file" ] || return 0
  CFG_API_URL=$(config_value "$file" EDGE_CLOUD_API_URL)
  CFG_PORTAL_URL=$(config_value "$file" EDGE_PORTAL_URL)
  CFG_CHANNEL=$(config_value "$file" KIOSK_CHANNEL)
  CFG_DATA_DIR=$(config_value "$file" KIOSK_DATA_DIR)
  CFG_INSTALLER_REF=$(config_value "$file" KIOSK_INSTALLER_REF)
}

config_value() {  # config_value FILE KEY -> value of the first KEY= line
  local line
  line=$(grep -E "^$2=" "$1" | head -n 1 || true)
  printf '%s' "${line#*=}"
}

check_url_scheme() {  # check_url_scheme LABEL URL
  case "$2" in
    http://?*|https://?*) ;;
    *) die "$1 must start with http:// or https:// (got '$2')." ;;
  esac
}

# uninstall_data_dir: the data folder uninstall works on (environment, then the
# saved config, then the OS default). Nothing else is read or checked, so a
# damaged setting can't block uninstall. Call after default_dirs and load_config.
uninstall_data_dir() {
  if [ "$ENV_DATA_DIR_SET" = 1 ] || [ -z "$CFG_DATA_DIR" ]; then
    printf '%s' "$KIOSK_DATA_DIR"
  else
    printf '%s' "$CFG_DATA_DIR"
  fi
}

# merge_config: flags/env beat the saved config beat the defaults.
merge_config() {
  local opt_api="$OPT_API_URL" saved_api="$CFG_API_URL" changed=0
  while [ "${opt_api%/}" != "$opt_api" ]; do opt_api="${opt_api%/}"; done
  while [ "${saved_api%/}" != "$saved_api" ]; do saved_api="${saved_api%/}"; done
  [ -z "$opt_api" ] || [ "$opt_api" = "$saved_api" ] || changed=1
  CFG_API_URL="${opt_api:-$saved_api}"
  [ -n "$CFG_API_URL" ] || CFG_API_URL="$DEFAULT_API_URL"
  CFG_PORTAL_URL="${CFG_PORTAL_URL%/}"
  if [ -n "$OPT_PORTAL_URL" ]; then
    CFG_PORTAL_URL="${OPT_PORTAL_URL%/}"
  elif [ "$changed" = 1 ] || [ -z "$CFG_PORTAL_URL" ]; then
    # Re-derive only when the API URL changed (or nothing was saved).
    CFG_PORTAL_URL=$(derive_portal_url "$CFG_API_URL")
    [ -n "$CFG_PORTAL_URL" ] \
      || warn "Can't derive a portal URL from $CFG_API_URL; links to the portal won't work until you pass --portal-url."
  fi
  check_url_scheme "The API URL" "$CFG_API_URL"
  [ -z "$CFG_PORTAL_URL" ] || check_url_scheme "The portal URL" "$CFG_PORTAL_URL"
  [ -z "$OPT_CHANNEL" ] || CFG_CHANNEL="$OPT_CHANNEL"
  [ -n "$CFG_CHANNEL" ] || CFG_CHANNEL=stable
  case "$CFG_CHANNEL" in
    stable|beta|edge) ;;
    *) die "Unknown channel '$CFG_CHANNEL' (use stable, beta or edge)." ;;
  esac
  # Data folder: environment, then saved config, then the OS default.
  if [ "$ENV_DATA_DIR_SET" = 1 ] || [ -z "$CFG_DATA_DIR" ]; then
    CFG_DATA_DIR="$KIOSK_DATA_DIR"
  else
    KIOSK_DATA_DIR="$CFG_DATA_DIR"
  fi
  return 0
}

# A value goes into an env file read by compose: no newline, quote or $.
check_config_value() {  # check_config_value NAME VALUE
  case "$2" in
    *$'\n'*|*$'\r'*|*"'"*|*'"'*|*'$'*) die "$1 contains a newline, quote or \$ character, which isn't allowed." ;;
  esac
}

# The data folder also lands in a YAML string and a host:/data volume spec.
check_data_dir() {
  check_config_value "Data folder" "$1"
  case "$1" in
    *\\*|*:*) die "The data folder can't contain a backslash or colon: $1" ;;
  esac
}

# write_config FILE: the settings plus the browser launch.sh opens, KEY=value,
# mode 644 (no secrets in it).
write_config() {
  local file="$1" tmp ref
  ref=$(safe_ref "${KIOSK_INSTALLER_REF:-${CFG_INSTALLER_REF:-main}}")
  check_config_value "Installer ref" "$ref"
  check_config_value "API URL" "$CFG_API_URL"
  check_config_value "Portal URL" "$CFG_PORTAL_URL"
  check_config_value "Channel" "$CFG_CHANNEL"
  check_config_value "Browser" "$BROWSER_BIN"
  check_data_dir "$CFG_DATA_DIR"
  tmp=$(mktemp "$file.XXXXXX")
  TMP_FILES+=("$tmp")
  chmod 644 "$tmp"   # URLs only; the macOS update job runs as the signed-in user
  {
    printf 'EDGE_CLOUD_API_URL=%s\n' "$CFG_API_URL"
    printf 'EDGE_PORTAL_URL=%s\n' "$CFG_PORTAL_URL"
    printf 'KIOSK_CHANNEL=%s\n' "$CFG_CHANNEL"
    printf 'KIOSK_DATA_DIR=%s\n' "$CFG_DATA_DIR"
    printf 'KIOSK_BROWSER=%s\n' "$BROWSER_BIN"
    printf 'KIOSK_INSTALLER_REF=%s\n' "$ref"   # where update.sh refreshes the helper scripts from
  } >"$tmp"
  mv "$tmp" "$file"
}

# set_config_line FILE KEY VALUE: replace KEY's line (or append it), keeping
# every other line; written atomically, mode 644. When KEY appears more than
# once, the first line is replaced and the later duplicates are dropped, so
# the value written is the one config_value (first KEY= line) reads back.
set_config_line() {
  local file="$1" tmp
  check_config_value "$2" "$3"
  tmp=$(mktemp "$file.XXXXXX") || die "Couldn't write $file."
  TMP_FILES+=("$tmp")
  # ENVIRON, not awk -v, so a backslash in the value stays literal.
  CFG_K="$2" CFG_V="$3" awk '
    BEGIN { k = ENVIRON["CFG_K"]; v = ENVIRON["CFG_V"] }
    index($0, k "=") == 1 { if (!done) print k "=" v; done = 1; next }
    { print }
    END { if (!done) print k "=" v }
  ' "$file" >"$tmp" || die "Couldn't write $file."
  { chmod 644 "$tmp" && mv -f "$tmp" "$file"; } || die "Couldn't write $file."
}

image_ref() {
  printf '%s' "${KIOSK_IMAGE:-ghcr.io/encondata/serversherpa-kiosk-laptop:$CFG_CHANNEL}"
}

# render_compose FILE: the runtime compose file from the template. A copy
# from the kiosk image that isn't the template (no __IMAGE__) is replaced by
# a download (BASE_URL), as if the image had no installer files.
render_compose() {
  local file="$1" tpl image data
  tpl=$(mktemp "${TMPDIR:-/tmp}/kiosk-compose.XXXXXX")
  TMP_FILES+=("$tpl")
  fetch_companion docker-compose.yml "$tpl"
  if [ "$COMPANIONS_FROM" = image ] && ! grep -q '__IMAGE__' "$tpl"; then
    info "The kiosk image's docker-compose.yml isn't the template (no __IMAGE__); downloading it from $BASE_URL."
    download_companion docker-compose.yml "$tpl"
  fi
  image=$(image_ref)
  data="$KIOSK_DATA_DIR"
  check_config_value "Image" "$image"
  check_data_dir "$data"
  # Substitute with awk (ENVIRON) so '&', '/' and '\' in paths stay literal.
  IMG="$image" DATA="$data" awk '
    {
      while ((i = index($0, "__IMAGE__")) > 0)
        $0 = substr($0, 1, i - 1) ENVIRON["IMG"] substr($0, i + 9)
      while ((i = index($0, "__DATA_DIR__")) > 0)
        $0 = substr($0, 1, i - 1) ENVIRON["DATA"] substr($0, i + 12)
      print
    }
  ' "$tpl" >"$file"
  chmod 644 "$file"   # read by the macOS update job, which runs as the signed-in user
}

# ── Phase-1 data migration ────────────────────────────────────────────
# Home of the person who ran sudo, else the current user's.
home_of_user() {
  local h=''
  if [ -n "${SUDO_USER:-}" ]; then
    case "$SUDO_USER" in
      *[!A-Za-z0-9._-]*) ;;
      *) h=$(eval "printf '%s' ~$SUDO_USER" 2>/dev/null || true) ;;
    esac
    case "$h" in "~"*) h='' ;; esac
  fi
  printf '%s' "${h:-$HOME}"
}

# The phase-1 kiosk's containers, found by their compose project label (not
# `compose -p … stop`, which depends on the folder it runs in).
legacy_container_ids() {
  "${DOCKER[@]}" ps -a -q --filter "$LEGACY_FILTER" 2>/dev/null || true
}

# legacy_mount_source ID: the host folder that container mounts at /data.
legacy_mount_source() {
  "${DOCKER[@]}" inspect -f '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Source}}{{end}}{{end}}' "$1" 2>/dev/null || true
}

# The phase-1 kiosk holds port 8090; stop it (nothing to stop is fine).
stop_legacy_kiosk() {
  local ids
  ids=$(legacy_container_ids)
  [ -n "$ids" ] || return 0
  # shellcheck disable=SC2086  # one container id per word
  "${DOCKER[@]}" stop $ids >/dev/null 2>&1 || true
}

# find_legacy_data: sets LEGACY_DIR to the phase-1 data folder if it holds
# identity.json. The old container's /data mount wins over the home-folder
# guess (the guess is only for when no old container exists); a mount this
# script can't read sets LEGACY_UNREADABLE instead.
find_legacy_data() {
  local ids id src=''
  LEGACY_DIR=''; LEGACY_UNREADABLE=''
  if [ -n "${EDGE_DATA_HOST_DIR:-}" ]; then
    [ ! -f "$EDGE_DATA_HOST_DIR/identity.json" ] || LEGACY_DIR="$EDGE_DATA_HOST_DIR"
    return 0
  fi
  ids=$(legacy_container_ids)
  for id in $ids; do
    src=$(legacy_mount_source "$id")
    [ -z "$src" ] || break
  done
  if [ -n "$src" ]; then
    # Older Docker Desktop for Mac reports host folders under /host_mnt.
    case "$src" in /host_mnt/*) [ -d "$src" ] || src="${src#/host_mnt}" ;; esac
    if [ -d "$src" ]; then
      [ ! -f "$src/identity.json" ] || LEGACY_DIR="$src"
    else
      LEGACY_UNREADABLE="$src"
    fi
    return 0
  fi
  src="${HOME_OF_USER:-$(home_of_user)}/ServerSherpaKiosk"
  [ ! -f "$src/identity.json" ] || LEGACY_DIR="$src"
}

# migrate_legacy_data: one-time copy into an empty data folder. Stops before
# the new kiosk starts when the old data can't be read (unless --start-fresh).
migrate_legacy_data() {
  local legacy
  find_legacy_data
  legacy="${LEGACY_DIR:-$LEGACY_UNREADABLE}"
  [ -n "$legacy" ] || return 0
  if [ "$START_FRESH" = 1 ]; then
    warn "Starting fresh (--start-fresh): the earlier kiosk's data in $legacy was not copied."
    return 0
  fi
  # Only into a missing or completely empty folder; never overwrite anything.
  if [ -d "$KIOSK_DATA_DIR" ] && [ -n "$(ls -A "$KIOSK_DATA_DIR" 2>/dev/null)" ]; then
    info "Keeping the existing data in $KIOSK_DATA_DIR (earlier kiosk data in $legacy was not copied)."
    return 0
  fi
  if [ -n "$LEGACY_UNREADABLE" ]; then
    stop_legacy_kiosk
    die "The earlier kiosk keeps its data in $LEGACY_UNREADABLE, which this installer can't read. The old kiosk was stopped. Copy everything in that folder into $KIOSK_DATA_DIR, then re-run this command. To start without it (the kiosk gets a new identity, and scans the old one hadn't uploaded stay behind), re-run with --start-fresh."
  fi
  info "Found the earlier kiosk data in $legacy; copying it to $KIOSK_DATA_DIR"
  stop_legacy_kiosk
  mkdir -p "$KIOSK_DATA_DIR"
  cp -Rp "$legacy"/. "$KIOSK_DATA_DIR"/
  info "The old folder $legacy was left in place; you can delete it once the kiosk works."
}

# ── Preflight ─────────────────────────────────────────────────────────
# ensure_root ARGS...: re-run this script through sudo (once) unless root.
# Under `curl | bash` there is no script file, so fetch a copy to run.
self_script() { printf '%s' "${BASH_SOURCE[0]:-}"; }  # this file, if it is one

ensure_root() {
  is_root && return 0
  command -v sudo >/dev/null 2>&1 || die "This installer needs root. Run it as root, or install sudo and re-run."
  local script v rc=0
  local envs=()
  script=$(self_script)
  if [ -z "$script" ] || [ ! -f "$script" ]; then
    [ -n "${KIOSK_INSTALLER_REF:-}" ] \
      || info "Using the installer from the main branch (set KIOSK_INSTALLER_REF to use another)."
    script=$(mktemp "${TMPDIR:-/tmp}/kiosk-install.XXXXXX")
    TMP_FILES+=("$script")
    # Docker isn't set up yet, so never from the image.
    if [ -n "${KIOSK_TEMPLATE_DIR:-}" ]; then
      fetch_companion install.sh "$script"
    else
      download_companion install.sh "$script"
    fi
  fi
  for v in KIOSK_INSTALLER_REF KIOSK_INSTALLER_BASE KIOSK_IMAGE KIOSK_NONINTERACTIVE KIOSK_TEMPLATE_DIR \
           KIOSK_CONFIRM_PURGE KIOSK_TTY EDGE_DATA_HOST_DIR; do
    [ -z "${!v:-}" ] || envs+=("$v=${!v}")
  done
  [ -z "$ORIG_KIOSK_DIR" ] || envs+=("KIOSK_DIR=$ORIG_KIOSK_DIR")
  [ -z "$ORIG_KIOSK_DATA_DIR" ] || envs+=("KIOSK_DATA_DIR=$ORIG_KIOSK_DATA_DIR")
  info "Administrator rights are needed; sudo may ask for your password."
  # stdin from /dev/null: under curl | bash it is the script pipe. Prompts use the tty.
  sudo env ${envs[@]+"${envs[@]}"} bash "$script" "$@" </dev/null || rc=$?
  exit "$rc"
}

# check_minimums: macOS 13+ (Docker Desktop), Linux with systemd.
check_minimums() {
  local major
  case "$OS" in
    Darwin)
      major="${OS_VERSION%%.*}"
      case "$major" in ''|*[!0-9]*) major=0 ;; esac
      [ "$major" -ge 13 ] || die "macOS 13 or later is required (this Mac has $OS_VERSION). Update macOS, then re-run."
      ;;
    Linux)
      if [ -z "$HAS_SYSTEMD" ]; then
        if [ -d /run/systemd/system ]; then HAS_SYSTEMD=1; else HAS_SYSTEMD=0; fi
      fi
      [ "$HAS_SYSTEMD" = 1 ] || die "This Linux system doesn't run systemd, which the kiosk needs to start Docker and its nightly update."
      ;;
  esac
}

# find_browser: sets BROWSER_BIN to Chrome, then Chromium/Edge; warns if none.
find_browser() {
  local c
  BROWSER_BIN=''
  if [ "$OS" = Darwin ]; then
    for c in "/Applications/Google Chrome.app" "/Applications/Microsoft Edge.app" "/Applications/Chromium.app"; do
      if [ -d "$c" ]; then BROWSER_BIN="$c"; break; fi
    done
  else
    for c in google-chrome google-chrome-stable chromium chromium-browser microsoft-edge; do
      if command -v "$c" >/dev/null 2>&1; then BROWSER_BIN=$(command -v "$c"); break; fi
    done
  fi
  [ -n "$BROWSER_BIN" ] \
    || warn "No Chrome, Chromium or Edge found. Install Google Chrome (https://www.google.com/chrome/) so the kiosk opens at sign-in."
  return 0
}

preflight() {
  ensure_root "$@"
  check_minimums
  find_browser
}

# The signed-in person Docker Desktop and the login items belong to.
desktop_user() {
  local u="${SUDO_USER:-}"
  if [ -z "$u" ] || [ "$u" = root ]; then
    u=''
    if [ "$OS" = Darwin ]; then
      u=$(stat -f %Su /dev/console 2>/dev/null || true)
      [ "$u" != root ] || u=''
    fi
  fi
  printf '%s' "$u"
}

# ── Settings ──────────────────────────────────────────────────────────
# prompt_settings: ask for the URLs nobody has set yet (between load and merge).
prompt_settings() {
  local ans derived need_api=0 need_portal=0
  [ -n "$OPT_API_URL" ] || [ -n "$CFG_API_URL" ] || need_api=1
  [ -n "$OPT_PORTAL_URL" ] || [ -n "$CFG_PORTAL_URL" ] || need_portal=1
  [ "$need_api$need_portal" != 00 ] || return 0
  interactive || return 0
  open_tty
  if [ "$need_api" = 1 ]; then
    ask ans "ServerSherpa API URL [$DEFAULT_API_URL]: " || die_eof
    OPT_API_URL="${ans:-$DEFAULT_API_URL}"
  fi
  if [ "$need_portal" = 1 ]; then
    derived=$(derive_portal_url "${OPT_API_URL:-${CFG_API_URL:-$DEFAULT_API_URL}}")
    ask ans "Portal URL [${derived:-none}]: " || die_eof
    [ -z "$ans" ] || OPT_PORTAL_URL="$ans"
  fi
  close_tty
}

check_api_reachable() {
  if curl -fsS --max-time 5 "$CFG_API_URL/system/status" >/dev/null 2>&1; then
    info "ServerSherpa answers at $CFG_API_URL"
  else
    warn "Couldn't reach $CFG_API_URL/system/status. Continuing; the kiosk works offline and connects once the network is up."
  fi
}

# ── Docker ────────────────────────────────────────────────────────────
DOCKER_APP='/Applications/Docker.app'
DOCKER_DESKTOP_BIN="$DOCKER_APP/Contents/Resources/bin"

# setup_docker_cli: how this script runs docker. Linux: as root. macOS: as the
# Docker Desktop user, whose ~/.docker holds the compose plugin path and
# credential helpers (root's CLI has neither, and must not litter that folder).
setup_docker_cli() {
  local user
  if [ "$OS" = Darwin ]; then
    PATH="$PATH:/usr/local/bin:$DOCKER_DESKTOP_BIN"
    export PATH
    user=$(desktop_user)
    [ -n "$user" ] || die "No signed-in user found. Sign in to this Mac and run the command from your own account."
    DOCKER=(sudo -u "$user" -H env "PATH=$PATH" docker)
  else
    DOCKER=(docker)
  fi
}

docker_answers() { "${DOCKER[@]}" version >/dev/null 2>&1; }

# The label-printer block reports through these.
lp_say() { info "$@"; }
lp_warn() { warn "$@"; }
# start_kiosk starts the kiosk right after the upkeep, after its own pull.
lp_kiosk_after_snap_removal() { :; }

# >>> USB label printers (Linux). This block is the same in install.sh and
# hostnet.sh; tests/test_install_sh.py checks the two copies match. Every
# step is best-effort, returns 0, and acts only when something is off: it
# reports each change through lp_say and each failure through lp_warn, which
# each script defines (install.sh: info/warn; hostnet.sh: silent).
# Testing hooks: KIOSK_UDEV_RULES_DIR, KIOSK_MODPROBE_DIR, KIOSK_DOCKERD_BIN,
# KIOSK_RUN_DIR replace /etc/udev/rules.d, /etc/modprobe.d, /usr/bin/dockerd, /run.
LP_UDEV_RULES="${KIOSK_UDEV_RULES_DIR:-/etc/udev/rules.d}/60-serversherpa-label-printers.rules"
LP_MODPROBE_CONF="${KIOSK_MODPROBE_DIR:-/etc/modprobe.d}/serversherpa-no-usblp.conf"
LP_DOCKERD_BIN="${KIOSK_DOCKERD_BIN:-/usr/bin/dockerd}"
# Present while a snap Docker removal waits for Docker Engine's restart.
LP_SNAP_MARKER="${KIOSK_RUN_DIR:-/run}/serversherpa-kiosk-snap-docker-removed"

# lp_udev_rule: Zebra (USB vendor 0a5f) printers open to Chrome's WebUSB, for
# whoever is signed in at the screen (uaccess) only, never world-writable.
lp_udev_rule() {
  printf '%s\n' '# ServerSherpa kiosk: Chrome prints to USB Zebra label printers over WebUSB.' \
    'SUBSYSTEM=="usb", ATTR{idVendor}=="0a5f", TAG+="uaccess"'
}

# lp_modprobe_conf: keeps the usblp printer driver off the label printers
# (it claims them, and WebUSB then gets "Access denied").
lp_modprobe_conf() {
  printf '%s\n' '# ServerSherpa kiosk: usblp claims USB label printers, which blocks WebUSB.' \
    'blacklist usblp'
}

# lp_write FILE CONTENT: 0 when FILE was written, 1 when it already held
# CONTENT, 2 when it couldn't be written. Mode 644.
lp_write() {
  local file="$1" want="$2"
  if [ -f "$file" ] && [ "$(cat "$file" 2>/dev/null)" = "$want" ]; then return 1; fi
  if mkdir -p "$(dirname "$file")" 2>/dev/null && printf '%s\n' "$want" >"$file" 2>/dev/null \
     && chmod 644 "$file" 2>/dev/null; then
    return 0
  fi
  return 2
}

lp_ensure_udev_rule() {
  local rc=0
  lp_write "$LP_UDEV_RULES" "$(lp_udev_rule)" || rc=$?
  case "$rc" in
    0)
      lp_say "Wrote $LP_UDEV_RULES so Chrome can open USB Zebra label printers."
      if command -v udevadm >/dev/null 2>&1; then
        udevadm control --reload >/dev/null 2>&1 || true
        udevadm trigger --subsystem-match=usb --attr-match=idVendor=0a5f >/dev/null 2>&1 || true
      fi ;;
    2) lp_warn "Couldn't write $LP_UDEV_RULES; Chrome may not be able to open USB label printers." ;;
  esac
  return 0
}

lp_usblp_loaded() {
  command -v lsmod >/dev/null 2>&1 || return 1
  lsmod 2>/dev/null | awk '$1 == "usblp" { found = 1 } END { exit !found }'
}

lp_ensure_no_usblp() {
  local rc=0
  lp_write "$LP_MODPROBE_CONF" "$(lp_modprobe_conf)" || rc=$?
  case "$rc" in
    0) lp_say "Wrote $LP_MODPROBE_CONF (the usblp driver no longer claims label printers)." ;;
    2) lp_warn "Couldn't write $LP_MODPROBE_CONF." ;;
  esac
  if lp_usblp_loaded && command -v modprobe >/dev/null 2>&1; then
    if modprobe -r usblp >/dev/null 2>&1; then
      lp_say "Unloaded the usblp driver."
    else
      lp_warn "Couldn't unload the usblp driver (it is blocked from the next start on)."
    fi
  fi
  return 0
}

# lp_zebra_queues: `lpstat -v` on stdin -> the names of the CUPS queues whose
# device URI starts with usb://Zebra, one per line.
lp_zebra_queues() {
  awk '$1 == "device" && $2 == "for" && index($4, "usb://Zebra") == 1 { q = $3; sub(/:$/, "", q); print q }'
}

# lp_remove_zebra_queues: the USB Zebra queues Ubuntu sets up on its own; CUPS
# holding the printer blocks WebUSB. Other printers are never touched.
lp_remove_zebra_queues() {
  local q
  command -v lpstat >/dev/null 2>&1 && command -v lpadmin >/dev/null 2>&1 || return 0
  for q in $(LC_ALL=C lpstat -v 2>/dev/null | lp_zebra_queues); do
    if lpadmin -x "$q" >/dev/null 2>&1; then
      lp_say "Removed the CUPS printer queue $q (the kiosk prints to USB Zebras itself)."
    else
      lp_warn "Couldn't remove the CUPS printer queue $q."
    fi
  done
  return 0
}

lp_snap_has() { command -v snap >/dev/null 2>&1 && snap list "$1" >/dev/null 2>&1; }

# lp_engine_present: Docker Engine (docker-ce or docker.io), not the snap.
lp_engine_present() {
  [ -x "$LP_DOCKERD_BIN" ] && return 0
  command -v systemctl >/dev/null 2>&1 || return 1
  systemctl cat docker.service 2>/dev/null | awk '
    /^ExecStart=/ { exec = 1 } /\/snap\// { snap = 1 } END { exit !(exec && !snap) }'
}

# lp_restart_engine: restart whichever of docker.socket and docker.service
# exist (docker.io may ship no socket unit).
lp_restart_engine() {
  local u units=()
  for u in docker.socket docker.service; do
    [ -z "$(systemctl list-unit-files --no-legend "$u" 2>/dev/null)" ] || units+=("$u")
  done
  if [ "${#units[@]}" = 0 ]; then
    lp_warn "Couldn't restart Docker Engine: systemd has no docker.service."
  elif systemctl restart "${units[@]}" >/dev/null 2>&1; then
    lp_say "Restarted Docker Engine."
  else
    lp_warn "Couldn't restart Docker Engine (systemctl restart ${units[*]})."
  fi
}

# lp_finish_snap_removal [restart]: the marker goes first, so a restart that
# fails or is cut short is never retried every minute (each one would bounce
# the kiosk). Docker Engine restarts when asked to (right after the purge) or
# when it isn't running. Then lp_kiosk_after_snap_removal, which each script
# defines: the purge deletes a kiosk container the snap ran (install.sh: no-op,
# start_kiosk follows; hostnet.sh: starts the kiosk on Docker Engine if it
# isn't running, never pulling, else hands over to the update job). That
# can't live in this block: install.sh must not start the kiosk before its
# own pull and start.
lp_finish_snap_removal() {
  rm -f "$LP_SNAP_MARKER" 2>/dev/null || true
  if [ "${1:-}" = restart ] || ! systemctl is-active --quiet docker.service 2>/dev/null; then
    lp_restart_engine
  fi
  lp_kiosk_after_snap_removal
  return 0
}

# lp_remove_snap_docker: snap Docker next to Docker Engine fights it for
# /var/run/docker.sock and can't write the data folder ("read-only file
# system"), so the snap goes. Only when Docker Engine is there to take over.
# The marker finishes the job on a later run if this one is cut short during
# the purge; while the snap is still there it is only the purge that's retried.
lp_remove_snap_docker() {
  if lp_snap_has docker; then
    lp_engine_present || return 0
    : >"$LP_SNAP_MARKER" 2>/dev/null || true
    if snap remove --purge docker >/dev/null 2>&1; then
      lp_say "Removed snap Docker (Docker Engine runs the kiosk)."
      lp_finish_snap_removal restart
    else
      lp_warn "Couldn't remove snap Docker (snap remove --purge docker)."
    fi
  elif [ -e "$LP_SNAP_MARKER" ]; then
    lp_finish_snap_removal
  fi
  return 0
}

# lp_chromium_raw_usb: snap Chromium reaches USB devices only through its
# raw-usb interface, which is off by default.
lp_chromium_raw_usb() {
  lp_snap_has chromium || return 0
  if snap connections chromium 2>/dev/null \
       | awk '$2 == "chromium:raw-usb" && $3 != "-" { found = 1 } END { exit !found }'; then
    return 0
  fi
  if snap connect chromium:raw-usb >/dev/null 2>&1; then
    lp_say "Let snap Chromium use USB devices (snap connect chromium:raw-usb)."
  else
    lp_warn "Couldn't let snap Chromium use USB devices (snap connect chromium:raw-usb)."
  fi
  return 0
}

# lp_upkeep: every check above, cheapest first.
lp_upkeep() {
  lp_ensure_no_usblp
  lp_remove_zebra_queues
  lp_ensure_udev_rule
  lp_chromium_raw_usb
  lp_remove_snap_docker
  return 0
}
# <<< USB label printers

# dpkg_recover: once per run (as root), finish a package install that was cut
# off (Ctrl+C or a closed window during apt), or every apt-get after it stops
# with "dpkg was interrupted". dpkg has no lock timeout, so a locked dpkg is
# retried every 2 s for up to DPKG_LOCK_WAIT_S (120 s, like apt's
# DPkg::Lock::Timeout). Best effort: a failure is a warning, never a stop.
DPKG_RECOVERED=0
DPKG_LOCK_WAIT_S=120
dpkg_recover() {
  local out rc waited=0
  [ "$DPKG_RECOVERED" = 0 ] || return 0
  DPKG_RECOVERED=1
  is_root && command -v dpkg >/dev/null 2>&1 || return 0
  while :; do
    rc=0
    out=$(DEBIAN_FRONTEND=noninteractive dpkg --configure -a 2>&1 </dev/null) || rc=$?
    [ -z "$out" ] || printf '%s\n' "$out"
    [ "$rc" != 0 ] || return 0
    case "$out" in *lock*) ;; *) break ;; esac
    [ "$waited" -lt "$DPKG_LOCK_WAIT_S" ] || break
    sleep 2
    waited=$((waited + 2))
  done
  warn "dpkg --configure -a didn't finish (exit $rc); apt-get may stop with \"dpkg was interrupted\"."
  return 0
}

# One apt idiom: wait up to 120 s for another apt (unattended-upgrades) to let go.
pkg_installed() {  # pkg_installed PKG: 0 when dpkg says it is installed
  dpkg-query -W -f='${Status}' "$1" 2>/dev/null | grep -q 'install ok installed'
}
apt_update() { dpkg_recover; apt-get -o DPkg::Lock::Timeout=120 update; }
apt_install() { dpkg_recover; DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 install -y "$@"; }
apt_remove() { DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=120 remove -y "$@"; }

# ensure_download_tools (Ubuntu): curl, ca-certificates and gpg, which the
# Docker and Chrome repositories need; only the missing ones are installed.
ensure_download_tools() {
  local missing=''
  command -v curl >/dev/null 2>&1 || missing="$missing curl"
  pkg_installed ca-certificates || missing="$missing ca-certificates"
  command -v gpg >/dev/null 2>&1 || missing="$missing gpg"
  missing="${missing# }"
  if [ -z "$missing" ]; then
    info "curl, ca-certificates and gpg are installed."
    return 0
  fi
  info "Installing $missing"
  # shellcheck disable=SC2086  # one word per package
  { apt_update && apt_install $missing; } \
    || die "Couldn't install $missing (apt-get install). See the messages above, then try again."
}

# remove_printer_autoconfig: system-config-printer-udev makes a CUPS queue for
# every USB printer plugged in, and CUPS then holds the label printers.
remove_printer_autoconfig() {
  local pkg=system-config-printer-udev
  command -v dpkg-query >/dev/null 2>&1 || return 0
  pkg_installed "$pkg" || return 0
  if apt_remove "$pkg" >/dev/null 2>&1; then
    info "Removed $pkg (it set up USB label printers as system printers, which blocks the kiosk)."
  else
    warn "Couldn't remove $pkg (apt-get remove -y $pkg); the kiosk removes the printer queues it makes every minute."
  fi
  return 0
}

# setup_label_printers (Linux): USB label printers open to Chrome over WebUSB.
# The host network job (hostnet.sh) keeps all of it in place from then on.
setup_label_printers() {
  [ "$OS" = Linux ] || return 0
  remove_printer_autoconfig
  lp_upkeep
}

# printers_ok (Linux, setup checklist): 0 when the udev rule and the modprobe
# file hold exactly what the upkeep writes, usblp isn't loaded and CUPS has no
# USB Zebra queue (no lpstat: nothing to check there).
printers_ok() {
  [ -f "$LP_UDEV_RULES" ] && [ "$(cat "$LP_UDEV_RULES" 2>/dev/null)" = "$(lp_udev_rule)" ] || return 1
  [ -f "$LP_MODPROBE_CONF" ] && [ "$(cat "$LP_MODPROBE_CONF" 2>/dev/null)" = "$(lp_modprobe_conf)" ] || return 1
  ! lp_usblp_loaded || return 1
  command -v lpstat >/dev/null 2>&1 || return 0
  [ -z "$(LC_ALL=C lpstat -v 2>/dev/null | lp_zebra_queues)" ]
}

# remove_label_printer_files (Linux, uninstall): the two files the installer
# wrote. Packages it removed are not put back.
remove_label_printer_files() {
  [ "$OS" = Linux ] || return 0
  rm -f "$LP_UDEV_RULES" "$LP_MODPROBE_CONF" 2>/dev/null || true
  if command -v udevadm >/dev/null 2>&1; then udevadm control --reload >/dev/null 2>&1 || true; fi
  return 0
}

# ensure_docker: install Docker Desktop (macOS) or Docker Engine (Linux) if
# missing. On Linux snap Docker doesn't count: Docker Engine is installed next
# to it, then the snap is removed (lp_remove_snap_docker).
ensure_docker() {
  local rc=0
  if [ "$OS" = Darwin ]; then
    if docker_answers || [ -d /Applications/Docker.app ]; then
      info "Docker Desktop is installed."
      return 0
    fi
    install_docker_desktop
  else
    if lp_engine_present; then
      info "Docker Engine is installed."
    else
      ! lp_snap_has docker || info "Snap Docker can't run the kiosk; installing Docker Engine to replace it."
      install_docker_engine || rc=$?
      [ "$rc" != "$DOCKER_NET_ERR" ] \
        || die "Couldn't reach Docker's apt repository ($DOCKER_APT_URL). Check the network connection, then re-run."
      [ "$rc" = 0 ] || die "Docker Engine didn't install. See the messages above, then re-run."
    fi
    ensure_compose_plugin
    lp_remove_snap_docker
    if [ -n "${SUDO_USER:-}" ] && [ "$SUDO_USER" != root ] && getent group docker >/dev/null 2>&1; then
      if ! id -nG "$SUDO_USER" 2>/dev/null | tr ' ' '\n' | grep -qx docker; then
        if usermod -aG docker "$SUDO_USER"; then
          ADDED_DOCKER_GROUP=1
        else
          warn "Couldn't add $SUDO_USER to the docker group; the kiosk still works, but docker needs sudo."
        fi
      fi
    fi
  fi
}

# docker_repo_serves CODENAME: 0 when Docker's apt repository has a release
# for it, 1 when it answers with an HTTP error (a 404: not served), 2 when it
# can't be reached at all (DNS, timeout, captive portal).
docker_repo_serves() {
  local rc=0
  curl -fsSI --max-time 15 "$DOCKER_APT_URL/dists/$1/Release" >/dev/null 2>&1 || rc=$?
  case "$rc" in
    0) return 0 ;;
    22) return 1 ;;
    *) return 2 ;;
  esac
}

# install_docker_engine_apt (Ubuntu): Docker's documented apt steps. A new
# Ubuntu release Docker doesn't serve yet gets Ubuntu's own docker.io and
# docker-compose-v2, and any Docker source (docker.list, or the deb822
# docker.sources) is removed: a source for a missing release makes every later
# apt-get update fail. Writing docker.list removes a docker.sources too, so
# there is only ever one Docker source. When the repository can't be reached
# it returns DOCKER_NET_ERR and changes nothing.
install_docker_engine_apt() {
  local codename key="$APT_KEYRINGS/docker.asc" list="$APT_SOURCES/docker.list" served=0
  codename=$(ubuntu_codename)
  [ -n "$codename" ] || { warn "Couldn't read this Ubuntu's codename from $OS_RELEASE_FILE."; return 1; }
  docker_repo_serves "$codename" || served=$?
  [ "$served" != 2 ] || return "$DOCKER_NET_ERR"
  if [ "$served" = 0 ]; then
    install -m 0755 -d "$APT_KEYRINGS" || return 1
    rm -f "$APT_SOURCES/docker.sources"
    curl -fsSL "$DOCKER_APT_URL/gpg" -o "$key" || return 1
    chmod a+r "$key"
    printf 'deb [arch=%s signed-by=%s] %s %s stable\n' "$(dpkg --print-architecture)" "$key" \
      "$DOCKER_APT_URL" "$codename" >"$list" || return 1
    apt_update && apt_install docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  else
    info "Docker's apt repository doesn't serve Ubuntu $codename yet; installing Ubuntu's docker.io and docker-compose-v2 instead."
    rm -f "$list" "$APT_SOURCES/docker.sources"
    apt_update && apt_install docker.io docker-compose-v2
  fi
}

# install_docker_engine (Linux): Docker's apt repository on Ubuntu, else get.docker.com.
install_docker_engine() {
  if is_ubuntu; then
    info "Installing Docker Engine (Docker's apt repository)"
    install_docker_engine_apt
  else
    info "Installing Docker Engine (get.docker.com)"
    curl -fsSL https://get.docker.com | sh
  fi
}

# ensure_compose_plugin (Ubuntu): an engine without `docker compose` gets the
# compose package that matches it. A failure is only a warning: check_compose
# reports it.
ensure_compose_plugin() {
  local pkg=docker-compose-v2
  is_ubuntu || return 0
  lp_engine_present || return 0
  ! "${DOCKER[@]}" compose version >/dev/null 2>&1 || return 0
  ! pkg_installed docker-ce || pkg=docker-compose-plugin
  info "Installing $pkg (docker compose)"
  { apt_update && apt_install "$pkg"; } || warn "Couldn't install $pkg (apt-get update, then apt-get install -y $pkg)."
  return 0
}

install_docker_desktop() {
  local user dmg
  user=$(desktop_user)
  [ -n "$user" ] || die "Run this installer from your own account (with sudo), not as root, so Docker Desktop is set up for you."
  dmg=$(mktemp "${TMPDIR:-/tmp}/Docker.XXXXXX")
  TMP_FILES+=("$dmg")
  info "Downloading Docker Desktop ($ARCH)"
  curl -fL --progress-bar "https://desktop.docker.com/mac/main/$ARCH/Docker.dmg" -o "$dmg" \
    || die "Couldn't download Docker Desktop. Check the network, then re-run."
  DMG_MOUNT=$(mktemp -d "${TMPDIR:-/tmp}/kiosk-docker-dmg.XXXXXX")   # cleanup detaches it
  hdiutil attach -nobrowse -quiet -mountpoint "$DMG_MOUNT" "$dmg" || die "Couldn't open the Docker Desktop disk image."
  info "Installing Docker Desktop for $user"
  "$DMG_MOUNT/Docker.app/Contents/MacOS/install" --accept-license --user="$user" \
    || die "Docker Desktop didn't install. See the messages above, then re-run."
  hdiutil detach -quiet "$DMG_MOUNT" || true
  rmdir "$DMG_MOUNT" 2>/dev/null || true
  DMG_MOUNT=''
}

# python3 path for JSON, but not macOS's /usr/bin/python3 stub when the
# command line tools are missing (it pops an install dialog instead).
python_bin() {
  local py
  py=$(command -v python3 2>/dev/null) || return 1
  if [ "$OS" = Darwin ] && [ "$py" = /usr/bin/python3 ]; then
    xcode-select -p >/dev/null 2>&1 || return 1
  fi
  printf '%s' "$py"
}

# set_docker_autostart FILE [USER]: "AutoStart": true, every other key kept,
# written as USER (when given) so the file and its folder stay theirs.
# Without python3 the file is only created when missing, never rewritten.
set_docker_autostart() {
  local file="$1" py
  local as_user=()
  local manual="In Docker Desktop › Settings › General, turn on Start Docker Desktop when you sign in."
  [ -z "${2:-}" ] || as_user=(sudo -u "$2" -H)
  ${as_user[@]+"${as_user[@]}"} mkdir -p "$(dirname "$file")" || { warn "Couldn't create $(dirname "$file"). $manual"; return 0; }
  if py=$(python_bin); then
    ${as_user[@]+"${as_user[@]}"} "$py" - "$file" <<'PY' || warn "Couldn't update $file. $manual"
import json, os, sys
path = sys.argv[1]
try:
    with open(path) as f:
        data = json.load(f)
except FileNotFoundError:
    data = {}
if not isinstance(data, dict):
    sys.exit(3)
data["AutoStart"] = True
tmp = path + ".kiosk-tmp"
try:
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)
except BaseException:
    if os.path.exists(tmp):
        os.unlink(tmp)
    raise
PY
  elif [ ! -e "$file" ]; then
    printf '{\n  "AutoStart": true\n}\n' | ${as_user[@]+"${as_user[@]}"} tee "$file" >/dev/null \
      || warn "Couldn't create $file. $manual"
  else
    warn "Python 3 isn't available to edit Docker Desktop's settings. $manual"
  fi
  return 0
}

# enable_docker_autostart: Docker starts on its own from now on, and now.
enable_docker_autostart() {
  local user home uid
  if [ "$OS" = Linux ]; then
    systemctl enable --now docker >/dev/null || die "Couldn't start Docker (systemctl enable --now docker)."
    return 0
  fi
  user=$(desktop_user)
  if [ -z "$user" ]; then
    warn "No signed-in user found; open Docker Desktop once yourself."
    return 0
  fi
  home=$(SUDO_USER="$user" home_of_user)
  set_docker_autostart "$home/Library/Group Containers/group.com.docker/settings-store.json" "$user"
  if ! docker_answers; then
    info "Starting Docker Desktop"
    uid=$(id -u "$user")
    launchctl asuser "$uid" sudo -u "$user" open -a Docker \
      || warn "Couldn't start Docker Desktop; open it from Applications."
  fi
}

# wait_for_engine SECONDS: until `docker version` answers.
wait_for_engine() {
  local deadline=$((SECONDS + $1))
  info "Waiting for the Docker engine (up to $(($1 / 60)) minutes)"
  while ! docker_answers; do
    if [ "$SECONDS" -ge "$deadline" ]; then
      if [ "$OS" = Darwin ]; then
        die "Docker didn't start — open Docker Desktop once, accept any prompt, then re-run this command."
      fi
      die "Docker didn't start — check 'systemctl status docker', then re-run this command."
    fi
    sleep "$ENGINE_POLL_S"
  done
}

# check_compose: Docker Compose v2 is there for the docker we run.
check_compose() {
  "${DOCKER[@]}" compose version >/dev/null 2>&1 && return 0
  if [ "$OS" = Darwin ]; then
    die "Docker Compose isn't available to Docker Desktop. Reinstall or update Docker Desktop, then re-run."
  fi
  die "Docker Compose v2 is missing. Install the docker-compose-plugin package, then re-run."
}

# ── Start ─────────────────────────────────────────────────────────────
compose() { "${DOCKER[@]}" compose -f "$KIOSK_DIR/docker-compose.yml" "$@"; }

identity_check() { curl -fsS --max-time 5 "http://127.0.0.1:8090/edge/identity"; }

# update-state.json, shared with update.sh (same keys and format).
UPD_PREVIOUS=''
UPD_REJECTED=''

update_state_value() {  # update_state_value KEY
  local f="$KIOSK_DIR/update-state.json"
  [ -f "$f" ] || return 0
  sed -n "s/.*\"$1\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" "$f" 2>/dev/null | head -n 1
}

read_update_state() {
  UPD_PREVIOUS=$(update_state_value previous_image)
  UPD_REJECTED=$(update_state_value rejected_image)
}

# write_update_state: phase=done, previous_image and rejected_image kept.
# Written in place (not renamed), so on macOS the file stays the desktop
# user's (install_login_items makes it theirs).
write_update_state() {
  { printf '{"previous_image": "%s", "image": "%s", "rejected_image": "%s", "phase": "%s", "updated_at": "%s"}\n' \
      "$UPD_PREVIOUS" "$(image_ref)" "$UPD_REJECTED" "done" \
      "$(date '+%Y-%m-%dT%H:%M:%S%z')" >"$KIOSK_DIR/update-state.json"; } 2>/dev/null \
    || warn "Couldn't write $KIOSK_DIR/update-state.json."
}

# pull_image: docker pull of the image the compose file runs (image_ref),
# shown as it runs, with a clear message when the channel's image isn't
# published (or its package isn't public) yet. Not compose pull: the compose
# file is rendered from the template the image carries, so it comes after.
pull_image() {
  local out rc=0 hint='try --channel edge, or ask your administrator'
  out=$(mktemp "${TMPDIR:-/tmp}/kiosk-pull.XXXXXX")
  TMP_FILES+=("$out")
  "${DOCKER[@]}" pull "$(image_ref)" 2>&1 | tee "$out" || rc=$?
  [ "$rc" != 0 ] || return 0
  [ "$CFG_CHANNEL" != edge ] || hint='ask your administrator'
  if grep -qiE 'manifest unknown|not found|denied|unauthorized' "$out"; then
    die "The $CFG_CHANNEL image isn't published yet, or its package isn't public — $hint."
  fi
  die "Couldn't download the kiosk image. Check the network, then re-run."
}

image_id() { "${DOCKER[@]}" image inspect -f '{{.Id}}' "$1" 2>/dev/null || true; }

# Docker Desktop's containerd image store can't find an image by its ID once
# it has no name left, even while a container runs it, so the running image
# is named :previous before the pull moves the channel tag, and images are
# put back by name (as update.sh does).

# keep_previous ID REF: tag image ID as :previous, from REF while REF still
# names it (before the pull), else by ID (classic store).
keep_previous() {
  local id="$1" ref="$2"
  if [ "$(image_id "$ref")" = "$id" ]; then
    "${DOCKER[@]}" tag "$ref" "$PREVIOUS_TAG" && return 0
  fi
  "${DOCKER[@]}" tag "$id" "$PREVIOUS_TAG" && return 0
  warn "Couldn't tag the running image $id as $PREVIOUS_TAG (continuing)."
  return 1
}

# retag ID REF: put image ID back on REF, from :previous when it holds that
# image, else by ID (saying why).
retag() {
  local id="$1" ref="$2" kept
  kept=$(image_id "$PREVIOUS_TAG")
  if [ "$kept" = "$id" ]; then
    "${DOCKER[@]}" tag "$PREVIOUS_TAG" "$ref" && return 0
    warn "Couldn't tag $ref from $PREVIOUS_TAG; trying $id by ID."
  elif [ -n "$kept" ]; then
    warn "$PREVIOUS_TAG holds $kept, not $id; tagging $id by ID."
  else
    warn "$PREVIOUS_TAG doesn't exist; tagging $id by ID."
  fi
  "${DOCKER[@]}" tag "$id" "$ref"
}

KIOSK_STATUS=''   # the last health status wait_kiosk_healthy saw

# wait_kiosk_healthy: checked at least once, then every HEALTH_POLL_S until HEALTH_TIMEOUT_S.
wait_kiosk_healthy() {
  local deadline=$((SECONDS + HEALTH_TIMEOUT_S))
  while :; do
    KIOSK_STATUS=$("${DOCKER[@]}" inspect -f '{{.State.Health.Status}}' "$KIOSK_CONTAINER" 2>/dev/null || true)
    [ "$KIOSK_STATUS" != healthy ] || return 0
    [ "$SECONDS" -lt "$deadline" ] || return 1
    sleep "$HEALTH_POLL_S"
  done
}

# retry_rejected_image: running the installer is an explicit retry, so a
# version the nightly update set aside after a failed health check
# (rejected_image) is tried again. Only that key is cleared, in place.
retry_rejected_image() {
  [ -n "$UPD_REJECTED" ] || return 0
  info "A version failed its health check on this laptop before; running the installer retries it."
  put_rejected_image ''
}

# put_rejected_image ID: set rejected_image to ID in update-state.json in
# place, every other key (phase included) kept; the file is written whole
# when it doesn't exist or has no such key.
put_rejected_image() {
  local f="$KIOSK_DIR/update-state.json" text
  UPD_REJECTED="$1"
  if [ -f "$f" ] && grep -q '"rejected_image"' "$f" 2>/dev/null; then
    if text=$(sed "s/\"rejected_image\"[[:space:]]*:[[:space:]]*\"[^\"]*\"/\"rejected_image\": \"$1\"/" "$f" 2>/dev/null) \
       && { printf '%s\n' "$text" >"$f"; } 2>/dev/null; then
      return 0
    fi
    warn "Couldn't update $f."
    return 0
  fi
  write_update_state
}

# start_kept_previous REF NEW LOGS: no kiosk container ran before and NEW
# didn't get healthy. Start the kept :previous image when there is one other
# than NEW (as update.sh's start_without_container does); dies once it tried.
start_kept_previous() {
  local ref="$1" new="$2" logs="$3" kept
  kept=$(image_id "$PREVIOUS_TAG")
  [ -n "$kept" ] && [ "$kept" != "$new" ] || return 0
  warn "The new version didn't become healthy (status: ${KIOSK_STATUS:-unknown}); starting the kept previous version $kept."
  if "${DOCKER[@]}" tag "$PREVIOUS_TAG" "$ref" && compose up -d && wait_kiosk_healthy; then
    write_update_state
    die "The new kiosk version didn't become healthy, so the installer started the previous version, which is running. $logs"
  fi
  die "The new kiosk version didn't become healthy, and the previous version isn't healthy either (status: ${KIOSK_STATUS:-unknown}). $logs"
}

RUNNING_IMAGE=''   # the kiosk container's image ID before the pull (keep_running_image)
IMAGE_PULLED=0     # 1 once prepare_kiosk_image kept the running image and pulled

# keep_running_image REF: stop a phase-1 kiosk, then keep the running kiosk's
# image as :previous. Called before the pull, while the channel tag REF still
# names the running image. Sets RUNNING_IMAGE (empty when none runs).
keep_running_image() {
  stop_legacy_kiosk
  RUNNING_IMAGE=$("${DOCKER[@]}" inspect -f '{{.Image}}' "$KIOSK_CONTAINER" 2>/dev/null || true)
  [ -z "$RUNNING_IMAGE" ] || keep_previous "$RUNNING_IMAGE" "$1" || true
}

# start_kiosk: pull (unless prepare_kiosk_image just did, in this run),
# start, wait until healthy, read the identity. Uses update-state.json like
# the nightly update, except that a version rejected before is tried again
# (retry_rejected_image); a new version that doesn't get healthy is rolled
# back and rejected.
start_kiosk() {
  local ref prev new logs rejected_before
  ref=$(image_ref)
  logs="See: docker compose -f \"$KIOSK_DIR/docker-compose.yml\" logs edge"
  if [ "$IMAGE_PULLED" != 1 ]; then
    keep_running_image "$ref"
    info "Downloading the kiosk image"
    pull_image
  fi
  prev="$RUNNING_IMAGE"
  new=$("${DOCKER[@]}" image inspect -f '{{.Id}}' "$ref" 2>/dev/null || true)
  read_update_state
  rejected_before="$UPD_REJECTED"
  retry_rejected_image
  info "Starting the kiosk"
  if ! { compose up -d && wait_kiosk_healthy; }; then
    if [ -n "$prev" ] && [ "$prev" != "$new" ]; then
      warn "The new version didn't become healthy (status: ${KIOSK_STATUS:-unknown}); going back to the previous one."
      [ -z "$new" ] || UPD_REJECTED="$new"   # the nightly update won't try it again
      if retag "$prev" "$ref" && compose up -d && wait_kiosk_healthy; then
        write_update_state
        die "The new kiosk version didn't become healthy, so the installer rolled back to the previous version, which is running. $logs"
      fi
      write_update_state
      die "The new kiosk version didn't become healthy, and the previous version isn't healthy either (status: ${KIOSK_STATUS:-unknown}). $logs"
    fi
    # No earlier container to go back to: the version that failed stays
    # rejected (so the retry above doesn't undo the nightly update's
    # rejection), then the kept :previous image gets its chance.
    if [ -n "$new" ] && { [ -z "$prev" ] || [ -n "$rejected_before" ]; }; then
      put_rejected_image "$new"
    fi
    [ -n "$prev" ] || start_kept_previous "$ref" "$new" "$logs"
    die "The kiosk didn't become healthy in time (status: ${KIOSK_STATUS:-unknown}). $logs"
  fi
  # A re-run ends any update a crash left half done.
  write_update_state
  KIOSK_IDENTITY=$(identity_check 2>/dev/null || true)
  [ -n "$KIOSK_IDENTITY" ] || warn "The kiosk is running but didn't answer $KIOSK_URL/edge/identity yet."
  info "The kiosk is running."
}

# prepare_kiosk_image (main, and --step download): keep the running image as
# :previous while the channel tag still names it, then pull, so the compose
# template and the other companion files can come out of the new image.
# Starts nothing. start_kiosk in the same run doesn't pull again; setup.sh's
# start step (another run) does (cached, so quick), which also moves the
# channel tag back to the new image on a retry after a rollback.
prepare_kiosk_image() {
  keep_running_image "$(image_ref)"
  info "Downloading the kiosk image"
  pull_image
  IMAGE_PULLED=1
}

# ── Login items ───────────────────────────────────────────────────────
# Linux: root systemd timers run update.sh (nightly) and hostnet.sh (every
# 60 s); an autostart entry (and a menu entry) runs launch.sh at sign-in.
# macOS: three launch agents in the desktop user's account (the update and
# host-network jobs run as that user, like Docker Desktop, who owns the data
# folder there) and a small app in /Applications.
UPDATE_LABEL='com.serversherpa.kiosk.update'
LAUNCH_LABEL='com.serversherpa.kiosk.launch'
HOSTNET_LABEL='com.serversherpa.kiosk.hostnet'
UPDATE_UNIT='serversherpa-kiosk-update'
HOSTNET_UNIT='serversherpa-kiosk-hostnet'
DESKTOP_FILE='serversherpa-kiosk.desktop'
SYSTEMD_UNIT_DIR='/etc/systemd/system'
MAC_APP_DIR='/Applications/ServerSherpa Kiosk.app'

# Linux kiosk lockdown (kiosk_session.py): the session, the Start Kiosk icon on
# the desktop, and the one-shot restore an uninstall leaves when the desktop
# user isn't signed in.
SESSION_PY='kiosk_session.py'
START_ICON_FILE='serversherpa-start-kiosk.desktop'
RESTORE_AUTOSTART='serversherpa-kiosk-restore.desktop'
SESSION_STOP_WAIT_S="${SESSION_STOP_WAIT_S:-10}"
RUN_USER_DIR='/run/user'   # XDG_RUNTIME_DIR's parent: /run/user/UID/bus is a session's D-Bus

have_python3() { command -v python3 >/dev/null 2>&1; }

# ensure_python3 (Linux): the kiosk session runs on python3, which every
# Ubuntu desktop has; installed with apt when it is missing.
ensure_python3() {
  have_python3 && return 0
  if command -v apt-get >/dev/null 2>&1 \
     && apt_install python3 >/dev/null 2>&1 \
     && have_python3; then
    info "Installed python3 (the kiosk lockdown runs on it)."
  else
    warn "python3 isn't installed, so the kiosk opens in a normal window, without the lockdown."
  fi
  return 0
}

# render_start_icon FILE: Start Kiosk on the desktop. kiosk_session.py's
# start_icon_text writes the same text at every session start
# (tests/test_install_sh.py checks they match).
render_start_icon() {
  cat >"$1" <<EOF
[Desktop Entry]
Type=Application
Name=Start Kiosk
Comment=Open the ServerSherpa kiosk
Exec=$(exec_path "$KIOSK_DIR/launch.sh")
Icon=web-browser
Terminal=false
EOF
}

# user_desktop_dir USER HOME: their desktop folder (xdg-user-dir), else ~/Desktop.
user_desktop_dir() {
  local d
  d=$(as_user "$1" xdg-user-dir DESKTOP 2>/dev/null || true)
  if [ -z "$d" ] || [ "$d" = "$2" ]; then d="$2/Desktop"; fi
  printf '%s' "$d"
}

# install_desktop_icon USER HOME FILE RENDER_FN LABEL: FILE on USER's desktop,
# as RENDER_FN writes it; written as USER, executable, and trusted so the
# desktop launches it on a double-click (best-effort: gio needs their session;
# the kiosk session marks Start Kiosk again when it starts).
install_desktop_icon() {
  local user="$1" home="$2" file="$3" render="$4" label="$5" d tmp uid
  d=$(user_desktop_dir "$user" "$home")
  tmp=$(mktemp "${TMPDIR:-/tmp}/kiosk-icon.XXXXXX")
  TMP_FILES+=("$tmp")
  "$render" "$tmp"
  if ! { as_user "$user" mkdir -p "$d" && write_as_user "$user" "$tmp" "$d/$file" \
         && as_user "$user" chmod 755 "$d/$file"; }; then
    warn "Couldn't put the $label icon on $user's desktop."
    return 0
  fi
  uid=$(id -u "$user" 2>/dev/null || true)
  # Only on the user's real session bus (as session_restore): without it gio can
  # report success and save nothing.
  if [ -n "$uid" ] && [ -S "$RUN_USER_DIR/$uid/bus" ]; then
    as_user "$user" env "DBUS_SESSION_BUS_ADDRESS=unix:path=$RUN_USER_DIR/$uid/bus" \
      "XDG_RUNTIME_DIR=$RUN_USER_DIR/$uid" \
      gio set "$d/$file" metadata::trusted true >/dev/null 2>&1 || true
  fi
  return 0
}

# install_start_icon USER HOME: the Start Kiosk icon.
install_start_icon() {
  install_desktop_icon "$1" "$2" "$START_ICON_FILE" render_start_icon "Start Kiosk"
}

# render_restore_entry PY: the one-shot autostart entry that puts the desktop
# shortcuts back at the next sign-in, then deletes itself and PY.
render_restore_entry() {
  printf '%s\n' '[Desktop Entry]' 'Type=Application' 'Name=ServerSherpa Kiosk desktop restore' \
    "Exec=python3 $(exec_path "$1") restore --cleanup" 'Terminal=false' 'NoDisplay=true' \
    'X-GNOME-Autostart-enabled=true'
}

# session_restore USER UID: kiosk_session.py restore in USER's desktop session
# (its D-Bus), so gsettings reaches their settings. Only when that session's
# bus is there: without it gsettings can fall back to its memory backend,
# report success and save nothing. 1 = not run, or restore couldn't confirm.
session_restore() {
  local run="$RUN_USER_DIR/$2"
  [ -S "$run/bus" ] || return 1
  as_user "$1" env "DBUS_SESSION_BUS_ADDRESS=unix:path=$run/bus" "XDG_RUNTIME_DIR=$run" \
    python3 "$KIOSK_DIR/$SESSION_PY" restore >/dev/null 2>&1
}

# restore_desktop_lock USER HOME (Linux, uninstall): a running kiosk session is
# stopped (SIGTERM: it closes Chrome and puts the GNOME shortcuts back). If they
# are still off, restore runs in the user's session; when they aren't signed
# in, a copy of kiosk_session.py and a one-shot autostart entry do it at their
# next sign-in. Never fails the uninstall.
restore_desktop_lock() {
  local user="$1" home="$2" state lock uid i=0 auto
  state="$home/.local/state/serversherpa-kiosk"
  lock="$state/desktop-lock.json"
  if command -v pkill >/dev/null 2>&1; then
    pkill -TERM -u "$user" -f "$KIOSK_DIR/$SESSION_PY" >/dev/null 2>&1 || true
  fi
  while [ -f "$lock" ] && [ "$i" -lt "$SESSION_STOP_WAIT_S" ]; do sleep 1; i=$((i + 1)); done
  [ -f "$lock" ] || return 0
  uid=$(id -u "$user" 2>/dev/null || true)
  if [ -n "$uid" ] && [ -f "$KIOSK_DIR/$SESSION_PY" ] && have_python3 \
     && session_restore "$user" "$uid" && [ ! -f "$lock" ]; then
    info "Put $user's desktop shortcuts back."
    return 0
  fi
  [ -f "$KIOSK_DIR/$SESSION_PY" ] || { warn "Couldn't put $user's desktop shortcuts back ($SESSION_PY is missing)."; return 0; }
  auto="$home/.config/autostart/$RESTORE_AUTOSTART"
  if as_user "$user" mkdir -p "$state" "$home/.config/autostart" \
     && write_as_user "$user" "$KIOSK_DIR/$SESSION_PY" "$state/$SESSION_PY" \
     && render_restore_entry "$state/$SESSION_PY" | as_user "$user" tee "$auto" >/dev/null; then
    info "$user's desktop shortcuts come back at their next sign-in."
  else
    warn "Couldn't put $user's desktop shortcuts back. While signed in as $user: python3 $KIOSK_DIR/$SESSION_PY restore"
  fi
  return 0
}

user_home() { SUDO_USER="$1" home_of_user; }

# as_user USER CMD...: run CMD as USER, so the files it makes are theirs.
as_user() {
  local u="$1"
  shift
  if [ "$(id -un)" = "$u" ]; then "$@"; else sudo -u "$u" -H "$@"; fi
}

xml_escape() { printf '%s' "$1" | sed -e 's/&/\&amp;/g' -e 's/</\&lt;/g' -e 's/>/\&gt;/g'; }

# A path on an Exec=/ExecStart= line: % doubled (systemd), quoted when it has spaces.
exec_path() {
  local p
  p=$(printf '%s' "$1" | sed 's/%/%%/g')
  case "$p" in *[[:space:]]*) printf '"%s"' "$p" ;; *) printf '%s' "$p" ;; esac
}

# render_systemd_units DIR: the nightly update service and its 03:00 timer,
# and the host-network helper (as root, which owns the data folder on Linux)
# 10 s after boot and every 60 s.
render_systemd_units() {
  local dir="$1"
  cat >"$dir/$UPDATE_UNIT.service" <<EOF
[Unit]
Description=ServerSherpa kiosk nightly update
After=docker.service network-online.target
Wants=network-online.target

[Service]
Type=oneshot
TimeoutStartSec=30min
ExecStart=$(exec_path "$KIOSK_DIR/update.sh")
EOF
  cat >"$dir/$UPDATE_UNIT.timer" <<'EOF'
[Unit]
Description=ServerSherpa kiosk nightly update at 03:00

[Timer]
OnCalendar=*-*-* 03:00:00
Persistent=true

[Install]
WantedBy=timers.target
EOF
  cat >"$dir/$HOSTNET_UNIT.service" <<EOF
[Unit]
Description=ServerSherpa kiosk host network addresses (host-network.json)

[Service]
Type=oneshot
ExecStart=$(exec_path "$KIOSK_DIR/hostnet.sh")
# A hung run is stopped well before the next one is due (every 60 s).
TimeoutStartSec=30
# Every minute: keep systemd's Starting/Finished lines out of the journal.
LogLevelMax=notice
EOF
  cat >"$dir/$HOSTNET_UNIT.timer" <<'EOF'
[Unit]
Description=ServerSherpa kiosk host network addresses, every 60 seconds

[Timer]
OnBootSec=10s
OnUnitActiveSec=60s
AccuracySec=1s

[Install]
WantedBy=timers.target
EOF
  chmod 644 "$dir/$UPDATE_UNIT.service" "$dir/$UPDATE_UNIT.timer" "$dir/$HOSTNET_UNIT.service" "$dir/$HOSTNET_UNIT.timer"
}

# The host-network helper's first run is confirmed by a host-network.json
# written after it was started: HOSTNET_WAIT_TRIES polls, HOSTNET_POLL_S apart.
HOSTNET_WAIT_TRIES="${HOSTNET_WAIT_TRIES:-10}"
HOSTNET_POLL_S="${HOSTNET_POLL_S:-1}"

host_network_fresh() {  # host_network_fresh SINCE: written at or after SINCE (epoch s)
  local f="$KIOSK_DATA_DIR/host-network.json" m
  [ -f "$f" ] || return 1
  m=$(stat -c %Y "$f" 2>/dev/null || stat -f %m "$f" 2>/dev/null) || return 1
  [ -n "$m" ] && [ "$m" -ge "$1" ]
}

# wait_for_host_network SINCE: until a fresh file appears (about 10 s at most).
wait_for_host_network() {
  local i=0
  while ! host_network_fresh "$1"; do
    [ "$i" -lt "$HOSTNET_WAIT_TRIES" ] || return 1
    i=$((i + 1))
    sleep "$HOSTNET_POLL_S"
  done
}

confirm_host_network() {  # confirm_host_network SINCE
  wait_for_host_network "$1" \
    || warn "Couldn't confirm the network helper is running (it retries every minute) — RFID setup may not find readers."
  return 0
}

# render_desktop_entry FILE: runs launch.sh (autostart and the app menu).
render_desktop_entry() {
  cat >"$1" <<EOF
[Desktop Entry]
Type=Application
Name=ServerSherpa Kiosk
Comment=Open the ServerSherpa kiosk
Exec=$(exec_path "$KIOSK_DIR/launch.sh")
Terminal=false
Categories=Utility;
X-GNOME-Autostart-enabled=true
EOF
}

# render_launch_agent LABEL FILE calendar|runatload|interval PROGRAM
# (interval: at load and every 60 seconds)
render_launch_agent() {
  local label="$1" file="$2" mode="$3" program="$4" when
  case "$mode" in
    calendar)  when='  <key>StartCalendarInterval</key>
  <dict>
    <key>Hour</key>
    <integer>3</integer>
    <key>Minute</key>
    <integer>0</integer>
  </dict>' ;;
    runatload) when='  <key>RunAtLoad</key>
  <true/>' ;;
    interval)  when='  <key>StartInterval</key>
  <integer>60</integer>
  <key>RunAtLoad</key>
  <true/>' ;;
    *) die "render_launch_agent: unknown mode '$mode'" ;;
  esac
  cat >"$file" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key>
  <string>$(xml_escape "$label")</string>
  <key>ProgramArguments</key>
  <array>
    <string>$(xml_escape "$program")</string>
  </array>
$when
</dict>
</plist>
EOF
}

# render_app_bundle DIR: a minimal app whose executable runs launch.sh.
render_app_bundle() {
  local dir="$1" exe="$1/Contents/MacOS/ServerSherpa Kiosk"
  case "$KIOSK_DIR" in
    *'"'*|*'$'*|*'`'*|*\\*) die "The install folder can't contain a quote, \$, backquote or backslash: $KIOSK_DIR" ;;
  esac
  mkdir -p "$dir/Contents/MacOS"
  cat >"$dir/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleName</key>
  <string>ServerSherpa Kiosk</string>
  <key>CFBundleDisplayName</key>
  <string>ServerSherpa Kiosk</string>
  <key>CFBundleExecutable</key>
  <string>ServerSherpa Kiosk</string>
  <key>CFBundleIdentifier</key>
  <string>com.serversherpa.kiosk</string>
  <key>CFBundlePackageType</key>
  <string>APPL</string>
  <key>CFBundleVersion</key>
  <string>1</string>
  <key>LSUIElement</key>
  <true/>
</dict>
</plist>
EOF
  printf '#!/bin/sh\nexec "%s/launch.sh"\n' "$KIOSK_DIR" >"$exe"
  chmod 755 "$exe"
  chmod -R a+rX "$dir"
}

# write_as_user USER SRC DEST: copy SRC to DEST as USER (DEST ends up theirs).
write_as_user() {
  as_user "$1" tee "$3" <"$2" >/dev/null
}

install_launch_agent() {  # USER UID LABEL FILE MODE PROGRAM
  local user="$1" uid="$2" label="$3" file="$4" tmp
  tmp=$(mktemp "${TMPDIR:-/tmp}/kiosk-agent.XXXXXX")
  TMP_FILES+=("$tmp")
  render_launch_agent "$label" "$tmp" "$5" "$6"
  launchctl bootout "gui/$uid/$label" >/dev/null 2>&1 || true
  if ! write_as_user "$user" "$tmp" "$file"; then
    warn "Couldn't write $file."
    return 0
  fi
  launchctl bootstrap "gui/$uid" "$file" \
    || warn "Couldn't load $label now; it loads the next time $user signs in."
}

install_login_items_macos() {
  local user uid home agents f since
  user=$(desktop_user)
  if [ -z "$user" ]; then
    warn "No signed-in user found, so the nightly update and the kiosk opening at sign-in weren't set up. Re-run the installer from your own account."
    return 0
  fi
  uid=$(id -u "$user")
  home=$(user_home "$user")
  # The update job runs as $user, so its log and state files are theirs.
  for f in update.log update-state.json; do
    [ -e "$KIOSK_DIR/$f" ] || : >"$KIOSK_DIR/$f"
    chown "$user" "$KIOSK_DIR/$f" || warn "Couldn't make $user the owner of $KIOSK_DIR/$f."
    chmod 644 "$KIOSK_DIR/$f"
  done
  # hostnet.sh and launch.sh run as $user too, so the nightly update (also
  # $user) can refresh them in place. The folder and every other file stay root's.
  for f in hostnet.sh launch.sh; do
    chown "$user" "$KIOSK_DIR/$f" || warn "Couldn't make $user the owner of $KIOSK_DIR/$f."
  done
  agents="$home/Library/LaunchAgents"
  as_user "$user" mkdir -p "$agents" || warn "Couldn't create $agents."
  install_launch_agent "$user" "$uid" "$UPDATE_LABEL" "$agents/$UPDATE_LABEL.plist" calendar "$KIOSK_DIR/update.sh"
  install_launch_agent "$user" "$uid" "$LAUNCH_LABEL" "$agents/$LAUNCH_LABEL.plist" runatload "$KIOSK_DIR/launch.sh"
  # As $user, who owns the data folder on macOS (create_data_dir), so it can
  # write host-network.json there. RunAtLoad runs it as soon as it loads.
  since=$(date +%s)
  install_launch_agent "$user" "$uid" "$HOSTNET_LABEL" "$agents/$HOSTNET_LABEL.plist" interval "$KIOSK_DIR/hostnet.sh"
  confirm_host_network "$since"
  render_app_bundle "$MAC_APP_DIR"
  info "Nightly update scheduled (03:00); the kiosk opens when $user signs in, or from Applications › ServerSherpa Kiosk."
}

install_login_items_linux() {
  local user home d tmp since
  ensure_python3
  render_systemd_units "$SYSTEMD_UNIT_DIR"
  if systemctl daemon-reload && systemctl enable --now "$UPDATE_UNIT.timer"; then
    info "Nightly update scheduled (03:00, $UPDATE_UNIT.timer)."
  else
    warn "Couldn't schedule the nightly update; check: systemctl status $UPDATE_UNIT.timer"
  fi
  since=$(date +%s)
  systemctl enable --now "$HOSTNET_UNIT.timer" \
    || warn "Couldn't start the host network job (RFID reader setup needs it); check: systemctl status $HOSTNET_UNIT.timer"
  systemctl start "$HOSTNET_UNIT.service" >/dev/null 2>&1 || true   # one run now
  confirm_host_network "$since"
  user=$(desktop_user)
  if [ -z "$user" ]; then
    warn "No desktop user found (run the installer with sudo from your own account), so the kiosk won't open at sign-in. Run $KIOSK_DIR/launch.sh to open it."
    return 0
  fi
  home=$(user_home "$user")
  tmp=$(mktemp "${TMPDIR:-/tmp}/kiosk-desktop.XXXXXX")
  TMP_FILES+=("$tmp")
  render_desktop_entry "$tmp"
  for d in "$home/.config/autostart" "$home/.local/share/applications"; do
    if ! { as_user "$user" mkdir -p "$d" && write_as_user "$user" "$tmp" "$d/$DESKTOP_FILE"; }; then
      warn "Couldn't write $d/$DESKTOP_FILE."
    fi
  done
  install_start_icon "$user" "$home"
  # The kiosk is back: its own session restores; an uninstall's one-shot
  # restore must not race it.
  rm -f "$home/.config/autostart/$RESTORE_AUTOSTART"
  info "The kiosk opens when $user signs in, or from the app menu (ServerSherpa Kiosk)."
  info "Esc then the PIN csg closes the kiosk; Start Kiosk on the desktop opens it again."
}

# install_login_items: copy update.sh/launch.sh/hostnet.sh (and on Linux
# kiosk_session.py) in, then schedule them. setup.sh and install.sh come in
# too: the Set up kiosk runner runs that setup.sh, which uses that install.sh.
install_login_items() {
  local f files='update.sh launch.sh hostnet.sh setup.sh install.sh'
  [ "$OS" = Darwin ] || files="$files $SESSION_PY"
  for f in $files; do
    fetch_companion "$f" "$KIOSK_DIR/$f"
    chmod 755 "$KIOSK_DIR/$f"
  done
  if [ "$OS" = Darwin ]; then install_login_items_macos; else install_login_items_linux; fi
}

# remove_login_items: undo install_login_items; anything missing is skipped.
remove_login_items() {
  local user home uid label unit
  user=$(desktop_user)
  if [ "$OS" = Darwin ]; then
    if [ -n "$user" ]; then
      uid=$(id -u "$user" 2>/dev/null || true)
      home=$(user_home "$user")
      for label in "$UPDATE_LABEL" "$LAUNCH_LABEL" "$HOSTNET_LABEL"; do
        [ -z "$uid" ] || launchctl bootout "gui/$uid/$label" >/dev/null 2>&1 || true
        rm -f "$home/Library/LaunchAgents/$label.plist"
      done
    else
      warn "No signed-in user found; remove ~/Library/LaunchAgents/$UPDATE_LABEL.plist, $LAUNCH_LABEL.plist and $HOSTNET_LABEL.plist from that account yourself."
    fi
    case "$MAC_APP_DIR" in
      /*.app) rm -rf "${MAC_APP_DIR:?}" ;;
    esac
  else
    for unit in "$UPDATE_UNIT" "$HOSTNET_UNIT"; do
      systemctl disable --now "$unit.timer" >/dev/null 2>&1 || true
      systemctl stop "$unit.service" >/dev/null 2>&1 || true   # a run in progress
      rm -f "$SYSTEMD_UNIT_DIR/$unit.service" "$SYSTEMD_UNIT_DIR/$unit.timer"
    done
    systemctl daemon-reload >/dev/null 2>&1 || true
    if [ -n "$user" ]; then
      home=$(user_home "$user")
      restore_desktop_lock "$user" "$home"
      rm -f "$(user_desktop_dir "$user" "$home")/$START_ICON_FILE"
      rm -f "$(user_desktop_dir "$user" "$home")/$SETUP_ICON_FILE"
      rm -f "$home/.config/autostart/$DESKTOP_FILE" "$home/.local/share/applications/$DESKTOP_FILE"
    else
      warn "No desktop user found; remove ~/.config/autostart/$DESKTOP_FILE and ~/.local/share/applications/$DESKTOP_FILE from that account yourself."
    fi
  fi
  return 0
}

# ── Summary ───────────────────────────────────────────────────────────
json_field() {  # json_field JSON KEY -> a top-level string value
  printf '%s' "$1" | sed -n "s/.*\"$2\"[[:space:]]*:[[:space:]]*\"\([^\"]*\)\".*/\1/p" | head -n 1
}

kiosk_version() {
  json_field "$(curl -fsS --max-time 5 http://127.0.0.1:8090/edge/status 2>/dev/null || true)" version
}

summary() {
  local serial name version user
  serial=$(json_field "$KIOSK_IDENTITY" serial)
  name=$(json_field "$KIOSK_IDENTITY" name)
  version=$(kiosk_version || true)
  echo
  info "The ServerSherpa kiosk is installed."
  echo "  Serial:   ${serial:-unknown}"
  echo "  Name:     ${name:-unknown}"
  echo "  Open:     $KIOSK_URL"
  echo "  Channel:  $CFG_CHANNEL (version ${version:-unknown}); updates nightly at 03:00"
  echo "  Log:      $KIOSK_DIR/install.log"
  if [ "$OS" = Darwin ]; then
    user=$(desktop_user)
    [ -z "$user" ] || echo "  Set up for: $user (the kiosk opens when this account signs in)"
  fi
  echo
  echo "Next: sign in online on the kiosk, then open Kiosk Setup."
  if [ "$OS" = Darwin ]; then
    echo "The kiosk opens when someone signs in. For an unattended station, turn on"
    echo "System Settings › Users & Groups › Automatically log in as."
  fi
  if [ "$ADDED_DOCKER_GROUP" = 1 ]; then
    echo "You were added to the docker group: sign out and back in to use docker without sudo."
  fi
  [ -n "$BROWSER_BIN" ] || echo "Install Google Chrome so the kiosk opens at sign-in: https://www.google.com/chrome/"
  return 0
}

# ── Uninstall ─────────────────────────────────────────────────────────
# check_rm_target LABEL PATH: refuse paths it would be dangerous to remove:
# empty, relative, /, fewer than two components, or with . or .. parts.
check_rm_target() {
  local label="$1" p="$2" part n=0 rest
  [ -n "$p" ] || die "$label is empty; refusing to continue."
  case "$p" in /*) ;; *) die "$label must be an absolute path (got '$p'); refusing to continue." ;; esac
  rest="$p"
  while [ -n "$rest" ]; do
    part="${rest%%/*}"
    case "$rest" in */*) rest="${rest#*/}" ;; *) rest='' ;; esac
    case "$part" in
      '') ;;
      .|..) die "$label can't contain . or .. parts ($p); refusing to continue." ;;
      *) n=$((n + 1)) ;;
    esac
  done
  [ "$n" -ge 2 ] || die "$label '$p' is too close to the top of the disk; refusing to continue."
}

# A folder only counts as kiosk data when it is empty or holds kiosk files.
looks_like_kiosk_data() {
  local d="$1"
  [ -z "$(ls -A "$d" 2>/dev/null)" ] || [ -e "$d/identity.json" ] || [ -e "$d/edge.db" ] || [ -e "$d/edge.key" ]
}

confirm_purge() {
  local ans="${KIOSK_CONFIRM_PURGE:-}"
  if [ -z "$ans" ]; then
    interactive || die "Deleting the data folder needs confirmation: run in a terminal, or set KIOSK_CONFIRM_PURGE=DELETE."
    open_tty
    printf 'This deletes %s: the kiosk identity and any scans not yet uploaded.\n' "$KIOSK_DATA_DIR" >&4
    ask ans "Type DELETE to delete it: " || die_eof
    close_tty
  fi
  [ "$ans" = DELETE ] || die "Not confirmed; nothing was removed."
}

# stop_kiosk_for_uninstall: compose down, or stop before any file is removed
# if the container may still be there (it would come back with Docker).
# Without Docker no engine can bring the container back, so there is nothing to stop.
docker_installed() {
  if [ "$OS" = Darwin ]; then
    [ -d "$DOCKER_APP" ]
  else
    command -v "${DOCKER[0]}" >/dev/null 2>&1
  fi
}

stop_kiosk_for_uninstall() {
  if ! docker_installed; then
    warn "Docker isn't installed, so there is no kiosk container to stop; continuing."
    return 0
  fi
  local removed="The nightly update, the host network job and the launcher were already removed; re-running the installer puts them back."
  compose down >/dev/null 2>&1 && return 0
  if ! docker_answers; then
    if [ "$OS" = Darwin ]; then
      die "Docker isn't running — start Docker Desktop and re-run --uninstall. $removed"
    fi
    die "Docker isn't running — run 'sudo systemctl start docker' and re-run --uninstall. $removed"
  fi
  if "${DOCKER[@]}" inspect "$KIOSK_CONTAINER" >/dev/null 2>&1; then
    die "Couldn't remove the kiosk container $KIOSK_CONTAINER. Check Docker, then re-run --uninstall. $removed"
  fi
  return 0
}

uninstall() {
  local f d
  check_rm_target "The install folder (KIOSK_DIR)" "$KIOSK_DIR"
  check_rm_target "The data folder (KIOSK_DATA_DIR)" "$KIOSK_DATA_DIR"
  if [ "$PURGE_DATA" = 1 ] && [ -d "$KIOSK_DATA_DIR" ]; then
    looks_like_kiosk_data "$KIOSK_DATA_DIR" \
      || die "$KIOSK_DATA_DIR doesn't look like kiosk data (no identity.json or edge.db); refusing to delete it."
    confirm_purge
  fi
  info "Removing the ServerSherpa kiosk"
  # The update job first, so it can't restart the container in between.
  remove_login_items
  if [ -f "$KIOSK_DIR/docker-compose.yml" ]; then
    stop_kiosk_for_uninstall
  fi
  for f in docker-compose.yml config.env update.sh launch.sh hostnet.sh "$SESSION_PY" "$SETUP_RUNNER" \
           setup.sh install.sh install-state.json update-state.json; do
    rm -f "${KIOSK_DIR:?}/$f"
  done
  rm -rf "${KIOSK_DIR:?}/setup-snapshot"
  remove_label_printer_files
  info "Removed the kiosk from $KIOSK_DIR (install.log and update.log were kept). Docker stays installed."
  if [ "$PURGE_DATA" = 1 ]; then
    if [ -d "$KIOSK_DATA_DIR" ]; then
      rm -rf "${KIOSK_DATA_DIR:?}"
      info "Deleted the data folder $KIOSK_DATA_DIR."
      # The custom folder's owner file names whose data it held: gone with it.
      d="$KIOSK_DATA_DIR"
      while [ "${d%/}" != "$d" ]; do d="${d%/}"; done
      [ "$d" != "$CUSTOM_DATA_DIR" ] || rm -f "${KIOSK_DIR:?}/custom-data-api"
    fi
  else
    info "Kept the data folder $KIOSK_DATA_DIR. It holds the kiosk's identity (its serial and key) and any scans not yet uploaded; reinstalling picks it up again. To delete it too: --uninstall --purge-data."
  fi
}

# ── Arguments ─────────────────────────────────────────────────────────
parse_args() {
  while [ "$#" -gt 0 ]; do
    case "$1" in
      --api-url)    [ "$#" -ge 2 ] || die "--api-url needs a value."; OPT_API_URL="$2"; shift 2 ;;
      --portal-url) [ "$#" -ge 2 ] || die "--portal-url needs a value."; OPT_PORTAL_URL="$2"; shift 2 ;;
      --channel)    [ "$#" -ge 2 ] || die "--channel needs a value."; OPT_CHANNEL="$2"; shift 2 ;;
      --yes|-y)     KIOSK_NONINTERACTIVE=1; shift ;;
      --uninstall)  DO_UNINSTALL=1; shift ;;
      --purge-data) PURGE_DATA=1; shift ;;
      --start-fresh) START_FRESH=1; shift ;;
      --step)       [ "$#" -ge 2 ] || die "--step needs a value."; STEP="$2"; shift 2 ;;
      --help|-h)    usage; exit 0 ;;
      *) die "Unknown option '$1'. Try --help." ;;
    esac
  done
}

# start_log ARGS...: append everything from here on to install.log.
start_log() {
  [ -d "$KIOSK_DIR" ] || return 0
  exec > >(tee -a "$KIOSK_DIR/install.log") 2>&1
  echo "---- $(date '+%Y-%m-%d %H:%M:%S') install.sh $* ----"
}

path_owner() {  # path_owner PATH -> user name of the owner
  if [ "$OS" = Darwin ]; then stat -f %Su "$1" 2>/dev/null; else stat -c %U "$1" 2>/dev/null; fi
}

# check_mac_data_parent: /Users/Shared is writable by everyone, so a folder
# there may have been set up by someone else: no symbolic links, and the
# parent (/Users/Shared/ServerSherpaKiosk by default) is made root:wheel 755,
# or must already belong to root or the desktop user.
check_mac_data_parent() {
  local user="$1" parent powner
  parent=$(dirname "$KIOSK_DATA_DIR")
  [ ! -L "$KIOSK_DATA_DIR" ] \
    || die "The data folder $KIOSK_DATA_DIR is a symbolic link; the installer won't use it. Remove the link (or set KIOSK_DATA_DIR to another folder), then re-run."
  [ ! -L "$parent" ] \
    || die "$parent is a symbolic link; the installer won't keep the kiosk's data under it. Remove the link (or set KIOSK_DATA_DIR to another folder), then re-run."
  if [ -e "$parent" ]; then
    powner=$(path_owner "$parent")
    if [ "$powner" != root ] && { [ -z "$user" ] || [ "$powner" != "$user" ]; }; then
      die "$parent belongs to ${powner:-an unknown user}, not to root${user:+ or $user}, so the installer won't keep the kiosk's data there. Move it aside (or set KIOSK_DATA_DIR to another folder), then re-run."
    fi
  else
    mkdir -p "$parent"
    chown root:wheel "$parent" || die "Couldn't make root the owner of $parent."
    chmod 755 "$parent" || die "Couldn't set the permissions of $parent."
  fi
}

# create_data_dir: made once, mode 700, never touched again. Linux: owned by
# root (the engine runs as root). macOS: owned by the Docker Desktop user,
# because Docker Desktop's file sharing reads the folder as that user.
create_data_dir() {
  local owner=0 user=''
  if [ "$OS" = Darwin ]; then
    user=$(desktop_user)
    check_mac_data_parent "$user"
    [ -z "$user" ] || owner="$user"
  fi
  [ ! -d "$KIOSK_DATA_DIR" ] || return 0
  mkdir -p "$KIOSK_DATA_DIR"
  chown "$owner" "$KIOSK_DATA_DIR" || die "Couldn't make $owner the owner of $KIOSK_DATA_DIR."
  chmod 700 "$KIOSK_DATA_DIR" || die "Couldn't set the permissions of $KIOSK_DATA_DIR."
}

# ── Ubuntu setup (setup.sh): checklist rows and the Set up kiosk launcher ──
SETUP_ICON_FILE='serversherpa-setup-kiosk.desktop'
SETUP_RUNNER='setup-kiosk.sh'

# check_row ID STATE NOTE: one checklist line for setup.sh. NOTE never has a |.
check_row() {
  printf 'row|%s|%s|%s\n' "$1" "$2" "$(printf '%s' "$3" | tr '|' '/')"
}

# docker_running: the engine is active and enabled at boot, and compose answers.
docker_running() {
  systemctl is-active --quiet docker.service 2>/dev/null </dev/null \
    && systemctl is-enabled --quiet docker.service 2>/dev/null </dev/null \
    && "${DOCKER[@]}" compose version >/dev/null 2>&1 </dev/null
}

# check_rows (--step check): what setup.sh's checklist shows, one
# row|ID|STATE|NOTE line per row (STATE ok, add or fix), in setup's order.
check_rows() {
  local status
  if ! lp_engine_present; then
    check_row docker add "will be installed"
  elif docker_running; then
    check_row docker ok "running"
  else
    check_row docker add "installed; will be started"
  fi
  if lp_snap_has docker; then
    check_row snapdocker add "will be replaced"
  else
    check_row snapdocker ok "not installed"
  fi
  if chrome_installed; then
    check_row chrome ok "installed"
  elif [ "$ARCH" != amd64 ]; then
    check_row chrome fix "Google Chrome isn't available for this processor."
  else
    check_row chrome add "will be installed"
  fi
  if have_python3; then check_row python3 ok "installed"; else check_row python3 add "will be installed"; fi
  if printers_ok; then check_row printers ok "set up"; else check_row printers add "will be set up"; fi
  if [ ! -f "$KIOSK_DIR/docker-compose.yml" ]; then
    check_row kiosk add "will be installed"
    return 0
  fi
  # Ask Docker only when the engine is already active: with socket-activated
  # docker.io, docker inspect would start it.
  if ! systemctl is-active --quiet docker.service 2>/dev/null </dev/null; then
    check_row kiosk add "installed, stopped (Docker isn't running); will be started"
    return 0
  fi
  if ! status=$("${DOCKER[@]}" inspect -f '{{.State.Health.Status}}' "$KIOSK_CONTAINER" 2>&1 </dev/null); then
    case "$status" in
      *[Pp]ermission\ denied*)
        # Not root and not in the docker group (setup.sh has only ok/add/fix).
        check_row kiosk add "installed, not checked (no permission to ask Docker); will be started"
        return 0 ;;
    esac
    status=''
  fi
  if [ "$status" = healthy ]; then
    check_row kiosk ok "running"
  else
    check_row kiosk add "installed, not healthy (${status:-stopped}); will be started"
  fi
  return 0
}

# sq TEXT: TEXT single-quoted for a shell script.
sq() { printf "'%s'" "$(printf '%s' "$1" | sed "s/'/'\\\\''/g")"; }

# render_setup_runner FILE: the Set up kiosk icon's script. It runs setup.sh
# from the install folder (the copy from the kiosk image, which the nightly
# update keeps current) and downloads nothing. setup.sh gets this install's
# installer ref, so a pinned ref stays pinned.
render_setup_runner() {
  local ref
  ref=$(safe_ref "${KIOSK_INSTALLER_REF:-main}")
  cat >"$1" <<EOF
#!/usr/bin/env bash
# Set up kiosk (desktop launcher): runs setup.sh from the install folder.
setup=$(sq "$KIOSK_DIR/setup.sh")
kiosk_dir=$(sq "$KIOSK_DIR")
rc=0
if [ -f "\$setup" ]; then
  KIOSK_DIR="\$kiosk_dir" KIOSK_INSTALLER_REF='$ref' bash "\$setup" "\$@" || rc=\$?
else
  echo "The kiosk setup isn't on this laptop (\$setup is missing). Download kiosk-setup.sh from the Devices page, then run: bash ~/Downloads/kiosk-setup.sh"
  rc=1
fi
if [ "\$rc" != 0 ] && [ -t 1 ]; then printf 'Press Enter to close this window.'; read -r _ </dev/tty; fi
exit "\$rc"
EOF
}

# render_setup_icon FILE: Set up kiosk on the desktop (opens in a terminal).
render_setup_icon() {
  cat >"$1" <<EOF
[Desktop Entry]
Type=Application
Name=Set up kiosk
Comment=Install, update or switch the ServerSherpa kiosk
Exec=$(exec_path "$KIOSK_DIR/$SETUP_RUNNER")
Icon=system-software-install
Terminal=true
EOF
}

# install_setup_launcher (--step launcher): the runner in KIOSK_DIR (root's,
# mode 755) and the Set up kiosk icon on the desktop user's desktop.
install_setup_launcher() {
  local runner="$KIOSK_DIR/$SETUP_RUNNER" tmp user
  tmp=$(mktemp "$KIOSK_DIR/.setup-runner.XXXXXX") || die "Couldn't write $runner."
  TMP_FILES+=("$tmp")
  render_setup_runner "$tmp"
  { chmod 755 "$tmp" && mv -f "$tmp" "$runner"; } || die "Couldn't write $runner."
  user=$(desktop_user)
  if [ -z "$user" ]; then
    warn "No desktop user found, so the Set up kiosk icon wasn't added. Run $runner to set up again."
    return 0
  fi
  install_desktop_icon "$user" "$(user_home "$user")" "$SETUP_ICON_FILE" render_setup_icon "Set up kiosk"
}
# move_dev_data (--step move-dev-data): a laptop already on the dev servers
# keeps its data in the production folder; move it, once, to the dev folder.
# It goes by the *saved* environment (no merge_config). Production data, and a
# custom KIOSK_DATA_DIR, are never moved. Order:
#   1. render the new compose file to a temp file (this can fail offline), so
#      a failure there changes nothing;
#   2. stop the kiosk, then mv (one rename between sibling folders, so atomic);
#   3. mv the rendered compose file into place, then config.env last.
# A run cut short after the mv leaves the data in the dev folder with the
# config still naming the (now missing) production folder; the next run sees
# exactly that and finishes the update, so the data is never lost track of.
# A config that already names the dev folder while compose still mounts the
# production one (an older run cut short) gets its compose file re-rendered.
# It starts nothing: the start step brings the kiosk back.
move_dev_data() {
  local cfg="$KIOSK_DIR/config.env" file="$KIOSK_DIR/docker-compose.yml"
  local api="$CFG_API_URL" dir="$CFG_DATA_DIR" finishing=0 tmp
  [ -f "$cfg" ] || return 0
  while [ "${api%/}" != "$api" ]; do api="${api%/}"; done
  while [ "${dir%/}" != "$dir" ]; do dir="${dir%/}"; done
  [ "$api" = "$DEV_API_URL" ] || return 0
  if [ "$dir" = "$DEV_DATA_DIR" ]; then
    [ -f "$file" ] && grep -qF "\"$PROD_DATA_DIR:/data\"" "$file" || return 0
    KIOSK_DATA_DIR="$DEV_DATA_DIR"
    move_dev_compose
    info "Pointed the kiosk's compose file at its data in $DEV_DATA_DIR."
    return 0
  fi
  [ -z "$dir" ] || [ "$dir" = "$PROD_DATA_DIR" ] || return 0
  if [ -L "$PROD_DATA_DIR" ]; then
    die "$PROD_DATA_DIR is a symbolic link (to $(readlink "$PROD_DATA_DIR")), so the installer won't move the dev kiosk's data. Replace the link with the folder it points to (or move that folder to $DEV_DATA_DIR and remove the link), then try again."
  fi
  if [ ! -e "$PROD_DATA_DIR" ]; then
    # Nothing to move, unless an earlier run moved it and stopped short.
    [ -d "$DEV_DATA_DIR" ] && [ -n "$(ls -A "$DEV_DATA_DIR" 2>/dev/null)" ] || return 0
    finishing=1
    info "Finishing the earlier move of the dev kiosk's data to $DEV_DATA_DIR."
  elif [ -d "$DEV_DATA_DIR" ] && [ -n "$(ls -A "$DEV_DATA_DIR" 2>/dev/null)" ]; then
    die "Both $PROD_DATA_DIR and $DEV_DATA_DIR hold kiosk data. Move one of them aside, then try again."
  fi
  check_data_dir "$DEV_DATA_DIR"
  KIOSK_DATA_DIR="$DEV_DATA_DIR"
  tmp=$(mktemp "$file.XXXXXX") || die "Couldn't write $file."
  TMP_FILES+=("$tmp")
  render_compose "$tmp"
  if [ "$finishing" = 0 ]; then
    if [ -f "$file" ] && docker_answers; then
      compose stop >/dev/null 2>&1 \
        || die "Couldn't stop the kiosk to move its data. Check 'systemctl status docker', then try again."
    fi
    rmdir "$DEV_DATA_DIR" 2>/dev/null || true
    # An existing DEV_DATA_DIR would make mv put the data inside it.
    if [ -e "$DEV_DATA_DIR" ] || [ -L "$DEV_DATA_DIR" ]; then
      die "Couldn't clear the empty folder $DEV_DATA_DIR to move the dev kiosk's data there. Remove it, then try again."
    fi
    mv "$PROD_DATA_DIR" "$DEV_DATA_DIR" \
      || die "Couldn't move $PROD_DATA_DIR to $DEV_DATA_DIR. The kiosk's data is still in $PROD_DATA_DIR."
  fi
  mv -f "$tmp" "$file" || die "Couldn't write $file."
  CFG_DATA_DIR="$DEV_DATA_DIR"
  set_config_line "$cfg" KIOSK_DATA_DIR "$DEV_DATA_DIR"
  if [ "$finishing" = 1 ]; then
    info "Finished moving the dev kiosk's data to $DEV_DATA_DIR."
  else
    info "Moved the dev kiosk's data from $PROD_DATA_DIR to $DEV_DATA_DIR (production and dev kiosks now keep separate data)."
  fi
}

# move_dev_compose: render the compose file (KIOSK_DATA_DIR already set) to a
# temp file beside it, then mv it into place, so a failed render leaves the
# old file as it was.
move_dev_compose() {
  local file="$KIOSK_DIR/docker-compose.yml" tmp
  tmp=$(mktemp "$file.XXXXXX") || die "Couldn't write $file."
  TMP_FILES+=("$tmp")
  render_compose "$tmp"
  mv -f "$tmp" "$file" || die "Couldn't write $file."
}

# clear_custom_data (--step clear-custom-data): every typed (Custom) server
# shares one data folder, $CUSTOM_DATA_DIR. When the laptop moves to a different
# typed address, that folder is emptied first, unsent scans included (on
# purpose: they belong to the old server). $KIOSK_DIR/custom-data-api names the
# server the folder's data belongs to. KIOSK_DATA_DIR (the folder) and
# OPT_API_URL (--api-url, the new address) come from the caller; no merge_config.
#   - any folder but $CUSTOM_DATA_DIR, or a symbolic link, is refused;
#   - the same address: nothing is touched;
#   - otherwise, if the folder holds anything, stop the kiosk whenever its
#     compose file exists and docker answers, whatever that file mounts (it may
#     name the wrong folder, or a container may still run on this one), remove
#     the owner file, empty the folder (the folder itself stays), then write
#     the new owner.
# A failed stop deletes nothing and leaves the owner file as it was; a delete
# that fails or is cut short leaves no owner file, so an owner file always
# means the folder's data belongs to that address. The owner
# line is compared without a carriage return, surrounding spaces or trailing
# slashes; an address with spaces in it is refused.
clear_custom_data() {
  local dir="$KIOSK_DATA_DIR" api="$OPT_API_URL" marker="$KIOSK_DIR/custom-data-api"
  local file="$KIOSK_DIR/docker-compose.yml" owner='' tmp
  while [ "${dir%/}" != "$dir" ]; do dir="${dir%/}"; done
  while [ "${api%/}" != "$api" ]; do api="${api%/}"; done
  [ "$dir" = "$CUSTOM_DATA_DIR" ] \
    || die "The clear-custom-data step only clears $CUSTOM_DATA_DIR (got '$dir')."
  [ -n "$api" ] || die "The clear-custom-data step needs --api-url."
  check_url_scheme "The API URL" "$api"
  check_config_value "API URL" "$api"
  case "$api" in
    *[[:space:]]*) die "The API URL can't contain spaces." ;;
  esac
  if [ -f "$marker" ]; then
    IFS= read -r owner < "$marker" || true
    owner="${owner//$'\r'/}"
    owner="${owner#"${owner%%[![:space:]]*}"}"
    owner="${owner%"${owner##*[![:space:]]}"}"
    while [ "${owner%/}" != "$owner" ]; do owner="${owner%/}"; done
  fi
  if [ "$owner" = "$api" ]; then
    info "The kiosk data in $dir is already for $api."
    return 0
  fi
  if [ -L "$dir" ]; then
    die "$dir is a symbolic link, so the installer won't clear it. Replace the link with a folder, then try again."
  fi
  if [ -d "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ]; then
    if [ -f "$file" ] && docker_answers; then
      compose stop >/dev/null 2>&1 \
        || die "Couldn't stop the kiosk to clear its data. Check 'systemctl status docker', then try again."
    fi
    # The owner goes before the delete: a delete that fails or is cut short
    # leaves data with no owner, which the next clear empties.
    rm -f "$marker" || die "Couldn't remove $marker."
    find "$dir" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} + \
      || die "Couldn't clear $dir."
    info "Cleared the kiosk data kept for ${owner:-another server} from $dir, unsent scans included."
  fi
  tmp=$(mktemp "$marker.XXXXXX") || die "Couldn't write $marker."
  TMP_FILES+=("$tmp")
  { printf '%s\n' "$api" > "$tmp" && chmod 644 "$tmp" && mv -f "$tmp" "$marker"; } \
    || die "Couldn't write $marker."
}

# ── Google Chrome (Ubuntu) ────────────────────────────────────────────
chrome_installed() { command -v google-chrome-stable >/dev/null 2>&1; }

# install_chrome_apt: Google's signing key and apt source, then the browser.
# Chrome's own package keeps its source in the same google-chrome.list, so
# there is never a second, conflicting entry. A failed install leaves the
# source in place (harmless, and rewritten the same way next time).
install_chrome_apt() {
  local key="$APT_KEYRINGS/google-chrome.gpg"
  install -m 0755 -d "$APT_KEYRINGS" || return 1
  curl -fsSL "$CHROME_KEY_URL" | gpg --dearmor --yes -o "$key" || return 1
  chmod a+r "$key"
  printf 'deb [arch=amd64 signed-by=%s] %s stable main\n' "$key" "$CHROME_APT_URL" \
    >"$APT_SOURCES/google-chrome.list" || return 1
  if ! { apt_update && apt_install google-chrome-stable; }; then
    info "Google's apt source stays in $APT_SOURCES/google-chrome.list; a re-run will retry the install."
    return 1
  fi
}

# ensure_chrome warn|strict (Linux): Google Chrome from Google's apt repository
# on Ubuntu (amd64 only). strict (setup.sh's chrome step) dies when it can't;
# warn (install.sh on its own) carries on with whatever browser there is.
ensure_chrome() {
  local mode="$1"
  [ "$OS" = Linux ] || return 0
  if chrome_installed; then
    info "Google Chrome is installed."
    return 0
  fi
  if ! is_ubuntu; then
    [ "$mode" = warn ] || die "This setup supports Ubuntu 22.04 and newer."
    return 0
  fi
  if [ "$ARCH" != amd64 ]; then
    [ "$mode" = warn ] || die "Google Chrome isn't available for this processor."
    warn "Google Chrome isn't available for this processor."
    return 0
  fi
  info "Installing Google Chrome (Google's apt repository)"
  if install_chrome_apt; then
    CHROME_INSTALLED=1
    return 0
  fi
  [ "$mode" = warn ] || die "Google Chrome didn't install. See the messages above, then try again."
  warn "Couldn't install Google Chrome; the kiosk uses another browser if one is installed."
  return 0
}

# restart_kiosk (--step restart): start the kiosk from the docker-compose.yml
# in place and wait until it is healthy.
restart_kiosk() {
  if ! { compose up -d && wait_kiosk_healthy; }; then
    die "The kiosk didn't become healthy (status: ${KIOSK_STATUS:-unknown}). See: docker compose -f \"$KIOSK_DIR/docker-compose.yml\" logs edge"
  fi
  info "The kiosk is running."
}

# run_step NAME ARGS...: one setup step for setup.sh. ARGS are install.sh's
# own arguments, so ensure_root re-runs the same command under sudo.
# Exit 0 means the step is done; a failure goes through die.
run_step() {
  local name="$1"
  shift
  [ "$OS" = Linux ] || die "--step is for the Ubuntu setup (setup.sh)."
  KIOSK_NONINTERACTIVE=1
  case "$name" in
    check) setup_docker_cli; check_rows ;;   # no root, no log
    tools|docker|docker-start|chrome|python3|printers|move-dev-data|clear-custom-data|download|start|login-items|launcher|restart) ;;
    *) die "Unknown step '$name'. Steps: check tools docker docker-start chrome python3 printers move-dev-data clear-custom-data download start login-items launcher restart." ;;
  esac
  [ "$name" != check ] || return 0
  ensure_root "$@"
  check_minimums
  mkdir -p "$KIOSK_DIR"
  chmod 755 "$KIOSK_DIR"
  start_log "$@"
  case "$name" in
    tools) ensure_download_tools ;;
    docker) setup_docker_cli; ensure_docker ;;
    docker-start) setup_docker_cli; enable_docker_autostart; wait_for_engine 180; check_compose ;;
    chrome) ensure_chrome strict ;;
    python3)
      ensure_python3
      have_python3 || die "python3 didn't install, so kiosk mode can't run. See the messages above, then try again."
      ;;
    printers) setup_label_printers ;;
    move-dev-data) setup_docker_cli; move_dev_data ;;
    clear-custom-data) setup_docker_cli; clear_custom_data ;;
    download)
      merge_config
      setup_docker_cli
      find_browser
      create_data_dir
      write_config "$KIOSK_DIR/config.env"
      migrate_legacy_data
      prepare_kiosk_image
      render_compose "$KIOSK_DIR/docker-compose.yml"
      ;;
    start) merge_config; setup_docker_cli; start_kiosk ;;
    login-items) install_login_items ;;
    launcher) install_setup_launcher ;;
    restart) setup_docker_cli; restart_kiosk ;;
  esac
  return 0
}

main() {
  parse_args "$@"
  detect_os
  default_dirs
  load_config "$KIOSK_DIR/config.env"
  if [ -n "$STEP" ]; then
    [ "$DO_UNINSTALL" = 0 ] || die "--step and --uninstall can't be used together."
    run_step "$STEP" "$@"
    return 0
  fi
  if [ "$DO_UNINSTALL" = 1 ]; then
    ensure_root "$@"
    # Only the data folder from the saved config: a damaged setting elsewhere must not block uninstall.
    KIOSK_DATA_DIR=$(uninstall_data_dir)
    start_log "$@"
    # Without a compose file there is no container to stop (and on macOS no
    # signed-in user needs to be found for docker).
    [ ! -f "$KIOSK_DIR/docker-compose.yml" ] || setup_docker_cli
    uninstall
    return 0
  fi
  preflight "$@"
  mkdir -p "$KIOSK_DIR"
  chmod 755 "$KIOSK_DIR"
  start_log "$@"
  # Settings before Docker, so the person answers before the long steps.
  prompt_settings
  merge_config
  check_api_reachable
  setup_docker_cli
  ensure_docker
  enable_docker_autostart
  wait_for_engine 180
  check_compose
  setup_label_printers
  ensure_chrome warn
  # Again only after a Chrome install, so the saved config records it (and the
  # no-browser warning from preflight isn't repeated).
  [ "$CHROME_INSTALLED" = 0 ] || find_browser
  create_data_dir
  write_config "$KIOSK_DIR/config.env"
  migrate_legacy_data
  # The image first: the compose template comes out of it.
  prepare_kiosk_image
  render_compose "$KIOSK_DIR/docker-compose.yml"
  start_kiosk
  install_login_items
  summary
}

# Called on the last line so a partially downloaded script runs nothing.
if [ "${KIOSK_INSTALL_LIB:-0}" != "1" ]; then
  main "$@"
fi
