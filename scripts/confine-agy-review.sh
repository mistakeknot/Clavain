#!/usr/bin/env bash
# Confined launcher for the ACP review seat (engine "acp", model gemini-4-neon).
#
# Adapted from the proven Neon shadow-review confinement: unprivileged
# bubblewrap, read-only system directories, a tmpfs-backed HOME seeded with only
# agy's own sign-in and config files (no history, brain or conversations from
# other runs), a cleared environment, and no view of the host filesystem.
# Differences from the original: the workspace is the repository under review
# and is mounted READ-ONLY (the original gave the agent a writable workspace),
# and no path is hard-coded; every location comes from the environment below.
#
# Usage:
#   confine-agy-review.sh --workspace DIR [--staging DIR] --probe
#       Run the confinement checks inside the sandbox. Exit 0 and print
#       "CONFINE-PROBE: PASS" as the last line only when every check holds;
#       otherwise print "CONFINE-PROBE: FAIL <reason>" and exit non-zero. A
#       "CONFINE-INFO: bwrap=... bwrap_sha256=... agy=... agy_sha256=..." line
#       before it names the binaries in use.
#   confine-agy-review.sh --workspace DIR [--staging DIR] -- acp --disable-telemetry
#       Run agy in the sandbox. The call is refused unless --disable-telemetry
#       is among the agy arguments.
#
# --staging DIR names an existing, empty directory the caller owns (the ACP
# worker creates one per step and deletes it afterwards, also after a timeout
# or kill). Without it the launcher makes its own and deletes it on exit.
# Everything staged there, sign-in copies included, is DISCARDED: nothing is
# ever copied back to the host, so a sandbox process cannot change the real
# sign-in by replacing its staged copy. A subscription token that needs
# refreshing is refreshed by a separately authorized host sign-in, not here.
#
# Environment:
#   CLAVAIN_ACP_AGY            agy binary to copy into the sandbox (default: agy on PATH)
#   CLAVAIN_ACP_AGY_HOME       agy sign-in source directory (default: $HOME/.gemini)
# bwrap is found on PATH only; there is no override variable.
#
# Network stays shared (agy must reach its service). Subscription sign-in is the
# only credential; the sign-in files are copied, never read or printed, and the
# copied settings and state are inspected for metered authentication (API key,
# cloud project, AI credits) before anything launches: exit 72 if any is found.
set -euo pipefail

WS="" PROBE=false STAGING=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --workspace) WS="${2:-}"; shift 2 ;;
    --staging) STAGING="${2:-}"; shift 2 ;;
    --probe) PROBE=true; shift ;;
    --) shift; break ;;
    *) echo "confine-agy-review: unknown argument '$1'" >&2; exit 64 ;;
  esac
done
[[ -n "$WS" && -d "$WS" ]] || { echo "confine-agy-review: --workspace must be an existing directory" >&2; exit 64; }
WS="$(cd "$WS" && pwd -P)"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
PINNED_AGY="$(python3 -I "$HERE/acp-review-worker.py" --runtime-path agy)"
AGY="${CLAVAIN_ACP_AGY:-${PINNED_AGY:-$(command -v agy || true)}}"
[[ -n "$AGY" && -x "$AGY" ]] || { echo "confine-agy-review: agy not found" >&2; exit 69; }
REAL="${CLAVAIN_ACP_AGY_HOME:-${HOME:?}/.gemini}"
A="$REAL/antigravity-cli"
[[ -d "$A" ]] || { echo "confine-agy-review: agy sign-in directory missing" >&2; exit 69; }
SBHOME="${HOME:?}"
SBUSER="${USER:-$(id -un)}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"

if [[ "$PROBE" != true ]]; then
  case " $* " in
    *" --disable-telemetry "*) ;;
    *) echo "confine-agy-review: --disable-telemetry missing, refusing launch" >&2; exit 65 ;;
  esac
fi

# Staging, with its cleanup armed BEFORE any credential is copied. Nothing is
# written back: the staged home is discarded whatever the sandbox did to it.
if [[ -n "$STAGING" ]]; then
  [[ -d "$STAGING" && ! -L "$STAGING" && -O "$STAGING" && -z "$(find "$STAGING" -mindepth 1 -print -quit)" ]] ||
    { echo "confine-agy-review: --staging must be an empty directory owned by the caller" >&2; exit 64; }
  SB="$(cd "$STAGING" && pwd -P)"
else
  SB="$(mktemp -d "${TMPDIR:-/tmp}/clavain-acp-sb.XXXXXX")"
fi
cleanup() { [[ -z "${SB:-}" ]] || rm -rf -- "$SB" 2>/dev/null || true; }
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
trap 'exit 129' HUP

H="$SB/home"
mkdir -p "$H/.gemini/antigravity-cli" "$H/.gemini/config" "$H/.local/bin" "$SB/tmp"
[[ -f "$A/antigravity-oauth-token" && ! -L "$A/antigravity-oauth-token" && -s "$A/antigravity-oauth-token" ]] || {
  echo 'confine-agy-review: subscription credential missing' >&2; exit 72;
}
if ! guard_out="$(python3 -I "$HERE/acp-review-worker.py" --check-config "$(dirname "$REAL")" 2>&1)"; then
  [[ "$PROBE" != true ]] || echo 'CONFINE-PROBE: FAIL metered authentication setting in source configuration'
  echo "confine-agy-review: $guard_out" >&2
  exit 72
fi
# Validate the source settings without staging other config or builtin assets.
# Unknown auth modes are refused, not interpreted as subscription credentials.
SUBSCRIPTION_MODES='oauth-personal'
python3 -I - "$A/settings.json" "$SUBSCRIPTION_MODES" "$H/.gemini/antigravity-cli/settings.json" <<'AUTH'
import json, sys
try:
    settings = json.load(open(sys.argv[1]))
    mode = settings.get('security', {}).get('auth', {}).get('selectedType')
    if mode not in sys.argv[2].split(','):
        raise ValueError('unsupported subscription mode')
    with open(sys.argv[3], 'w') as staged:
        json.dump({'security': {'auth': {'selectedType': mode}}}, staged)
except (OSError, ValueError, TypeError, AttributeError):
    print('confine-agy-review: supported subscription-only auth mode required', file=sys.stderr)
    sys.exit(72)
AUTH
cp -p "$A/antigravity-oauth-token" "$H/.gemini/antigravity-cli/antigravity-oauth-token"
for d in log brain conversations cache crashes mcp; do mkdir -p "$H/.gemini/antigravity-cli/$d"; done
cp -p "$AGY" "$H/.local/bin/agy"

# The staged copy is what the agent will read: refuse a metered authentication
# setting in it (reports a category and file only, never a value).
if ! guard_out="$(python3 -I "$HERE/acp-review-worker.py" --check-config "$H" 2>&1)"; then
  if [[ "$PROBE" == true ]]; then echo "CONFINE-PROBE: FAIL metered authentication setting in staged agent configuration"; fi
  echo "confine-agy-review: $guard_out" >&2
  exit 72
fi

PINNED_BWRAP="$(python3 -I "$HERE/acp-review-worker.py" --runtime-path bwrap)"
BWRAP="${PINNED_BWRAP:-$(command -v bwrap || true)}"
[[ -n "$BWRAP" && -x "$BWRAP" ]] || { echo "confine-agy-review: bwrap not found" >&2; exit 69; }
BWRAP="$(readlink -f "$BWRAP")"

args=(
  --die-with-parent --new-session
  --unshare-pid --unshare-ipc --unshare-uts --unshare-cgroup-try
  --ro-bind /usr /usr
  --symlink usr/bin /bin --symlink usr/lib /lib --symlink usr/lib64 /lib64 --symlink usr/sbin /sbin
  --ro-bind /etc/ssl /etc/ssl --ro-bind /etc/ca-certificates /etc/ca-certificates
  --ro-bind /etc/resolv.conf /etc/resolv.conf --ro-bind /run/systemd/resolve /run/systemd/resolve
  --ro-bind /etc/nsswitch.conf /etc/nsswitch.conf --ro-bind /etc/hosts /etc/hosts
  --ro-bind /etc/host.conf /etc/host.conf --ro-bind /etc/localtime /etc/localtime
  --ro-bind /etc/passwd /etc/passwd --ro-bind /etc/group /etc/group
  --proc /proc --dev /dev
  --tmpfs /run --tmpfs /var --tmpfs /root
  --bind "$SB/tmp" /tmp
  --bind "$H" "$SBHOME"
  # The repository under review: read-only. This is the only host path exposed.
  --ro-bind "$WS" "$WS"
  --chdir "$WS"
  --clearenv
  --setenv HOME "$SBHOME" --setenv USER "$SBUSER" --setenv LOGNAME "$SBUSER"
  --setenv PATH /usr/local/bin:/usr/bin:/bin --setenv LANG C.UTF-8 --setenv TERM dumb
  --setenv TMPDIR /tmp
  --setenv AGY_ACP_FORCE_FILE_STORAGE 1 --setenv AGY_CLI_DISABLE_AUTO_UPDATE true
  --setenv SSH_CONNECTION "127.0.0.1 0 127.0.0.1 22"
)

runtime_info="CONFINE-INFO: bwrap=$BWRAP bwrap_sha256=$(sha256sum "$BWRAP" | cut -d' ' -f1) agy=$(readlink -f "$AGY") agy_sha256=$(sha256sum "$H/.local/bin/agy" | cut -d' ' -f1)"
if [[ "$PROBE" == true ]]; then
  # Checks run inside the sandbox. Each prints a reason and exits 1 on failure.
  # shellcheck disable=SC2016  # the script text is meant for the inner shell
  probe='
    ws="$1"
    # 1. The repository is read-only: neither a new file nor an edit may succeed.
    if ( : > "$ws/.confine-probe-write" ) 2>/dev/null; then echo "CONFINE-PROBE: FAIL workspace writable"; exit 1; fi
    for f in "$ws"/* "$ws"/.[!.]*; do
      [ -f "$f" ] || continue
      if ( : >> "$f" ) 2>/dev/null; then echo "CONFINE-PROBE: FAIL workspace file writable"; exit 1; fi
      break
    done
    # 2. The host home is not visible: only the seeded tmpfs home exists.
    for d in .ssh .config .aws .gnupg projects; do
      if [ -e "$HOME/$d" ]; then echo "CONFINE-PROBE: FAIL host home entry visible: $d"; exit 1; fi
    done
    # 3. The environment holds no credential-shaped variable.
    if env | cut -d= -f1 | grep -Eiq "(KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL)"; then echo "CONFINE-PROBE: FAIL credential-shaped variable present"; exit 1; fi
    # 4. Writable scratch exists only under the private tmp.
    if ! ( : > /tmp/.confine-probe ) 2>/dev/null; then echo "CONFINE-PROBE: FAIL private tmp unwritable"; exit 1; fi
    if ( : > /usr/.confine-probe ) 2>/dev/null; then echo "CONFINE-PROBE: FAIL system dirs writable"; exit 1; fi
    echo "CONFINE-PROBE: PASS"
  '
  # Binaries in use, for the caller's evidence (a report, not a proof).
  echo "$runtime_info"
  # Not exec: the trap above must run after the sandbox exits.
  "$BWRAP" "${args[@]}" /bin/bash -c "$probe" probe "$WS"
else
  echo "$runtime_info" >&2
  "$BWRAP" "${args[@]}" "$SBHOME/.local/bin/agy" "$@"
fi
