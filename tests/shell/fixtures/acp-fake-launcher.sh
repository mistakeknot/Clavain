#!/usr/bin/env bash
# Offline stand-in for scripts/confine-agy-review.sh. Same contract: --probe
# prints "CONFINE-PROBE: PASS" last, otherwise it serves ACP on stdio.
# It provides NO confinement: a receipt written through it is marked ineligible
# for ordinary gates, and it exists only to exercise the worker and dispatch.
# CLAVAIN_ACP_FAKE_MODE=probe-fail|probe-noline changes the probe result;
# probe-slow passes only after CLAVAIN_ACP_FAKE_PROBE_SECONDS (default 8).
# CLAVAIN_ACP_FAKE_STAGE exercises credential staging and process cleanup. In
# the chosen step (probe-hang, probe-orphan or session) the launcher writes a
# fake sign-in copy under its --staging directory and starts two descendants
# (one in its own session); their pids go to $CLAVAIN_ACP_FAKE_LOG/descendant-pids.
# probe-hang then sleeps, probe-orphan passes and exits at once leaving them,
# session continues into the fake agent.
set -u
here="$(cd "$(dirname "$0")" && pwd)"
mode="${CLAVAIN_ACP_FAKE_MODE:-ok}"
stage_mode="${CLAVAIN_ACP_FAKE_STAGE:-}"
[[ "${1:-}" == --workspace ]] || exit 64
ws="$2"; shift 2
stage=""
if [[ "${1:-}" == --staging ]]; then stage="$2"; shift 2; fi
if [[ -n "${CLAVAIN_ACP_FAKE_LOG:-}" ]]; then
  printf '%s | %s\n' "$ws" "$*" >> "$CLAVAIN_ACP_FAKE_LOG/launcher-calls"
  printf '%s\n' "$stage" >> "$CLAVAIN_ACP_FAKE_LOG/staging-paths"
fi
stage_credentials() {
  [[ -n "$stage" ]] || return 0
  mkdir -p "$stage/home/.gemini/antigravity-cli"
  echo "FAKE-TOKEN-$$" > "$stage/home/.gemini/antigravity-cli/antigravity-oauth-token"
  sleep 300 >/dev/null 2>&1 </dev/null &
  echo $! >> "${CLAVAIN_ACP_FAKE_LOG:-/dev/null}/descendant-pids"
  setsid sleep 300 >/dev/null 2>&1 </dev/null &
  echo $! >> "${CLAVAIN_ACP_FAKE_LOG:-/dev/null}/descendant-pids"
}
if [[ "${1:-}" == --probe ]]; then
  case "$stage_mode" in
    probe-hang) stage_credentials; sleep 300; exit 1 ;;
    probe-orphan) stage_credentials ;;
  esac
  case "$mode" in
    probe-fail) echo "CONFINE-PROBE: FAIL workspace writable"; exit 1 ;;
    probe-noline) echo "something else"; exit 0 ;;
    probe-slow) sleep "${CLAVAIN_ACP_FAKE_PROBE_SECONDS:-8}" ;;
    probe-pass-nonzero) echo "CONFINE-PROBE: PASS"; exit 1 ;;
  esac
  echo "CONFINE-PROBE: PASS"
  exit 0
fi
[[ "${1:-}" == -- ]] && shift
[[ "$stage_mode" != session ]] || stage_credentials
exec python3 -I "$here/acp-fake-agent.py" "$@"
