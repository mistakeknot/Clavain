#!/usr/bin/env bash
# Offline stand-in for scripts/confine-agy-review.sh. Same contract: --probe
# prints "CONFINE-PROBE: PASS" last, otherwise it serves ACP on stdio.
# CLAVAIN_ACP_FAKE_MODE=probe-fail|probe-noline changes the probe result;
# probe-slow passes only after CLAVAIN_ACP_FAKE_PROBE_SECONDS (default 8).
set -u
here="$(cd "$(dirname "$0")" && pwd)"
mode="${CLAVAIN_ACP_FAKE_MODE:-ok}"
[[ "${1:-}" == --workspace ]] || exit 64
ws="$2"; shift 2
if [[ -n "${CLAVAIN_ACP_FAKE_LOG:-}" ]]; then
  printf '%s | %s\n' "$ws" "$*" >> "$CLAVAIN_ACP_FAKE_LOG/launcher-calls"
fi
if [[ "${1:-}" == --probe ]]; then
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
exec python3 -I "$here/acp-fake-agent.py" "$@"
