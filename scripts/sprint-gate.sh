#!/usr/bin/env bash
# sprint-gate.sh — Deterministic fail-closed gates for /clavain:sprint.
#
# Subcommands:
#   step6-vetting       Step 6 test-pass-sha artifact and vetting state write
#   step7-gate          Step 7 fail-closed strict gate, verdict evaluation, advance, atomic vetting stamp
#   step10-reflect-gate Step 10 fail-closed reflection artifact + >=3 substantive lines check
#   step10-ship-close   Step 10 runtime-evidence collect, terminal reflect advance, canonical bead-close.sh
#
# Exit codes:
#   0  Gate/step passed
#   1  Fail-closed gate refusal, state clear error, or missing prerequisite
#   2  Invalid CLI arguments or unknown subcommand
#   3  Step 7 unverifiable / non-hard-fail verdict block (stamp cleared cleanly)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Trusted root for security-critical hooks/lib-verdict.sh and scripts/gates/bead-close.sh:
# ignore ambient CLAVAIN_SOURCE_DIR / CLAVAIN_DIR; honor CLAUDE_PLUGIN_ROOT when set,
# otherwise use this script's own plugin root.
_resolve_trusted_plugin_root() {
  if [[ -n "${CLAUDE_PLUGIN_ROOT+x}" ]]; then
    printf '%s' "$CLAUDE_PLUGIN_ROOT"
  else
    printf '%s' "$DEFAULT_PLUGIN_ROOT"
  fi
}

_usage() {
  cat <<'EOF'
Usage: sprint-gate.sh <subcommand> [options]

Subcommands:
  step6-vetting        Persist Step 6 test-pass-sha and vetting signals (only when TESTS_PASSED=1|skip)
  step7-gate           Run Step 7 strict gate + verdict evaluation + shipping advance + atomic vetting refresh
  step10-reflect-gate  Verify reflection artifact exists with >= 3 substantive body lines
  step10-ship-close    Collect required runtime evidence, advance reflect, and close via scripts/gates/bead-close.sh

Options:
  -h, --help           Show this help message and exit 0
EOF
}

cmd_step6_vetting() {
  local bead_id="${CLAVAIN_BEAD_ID:-}"
  local tests_passed="${TESTS_PASSED:-0}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --bead-id) [[ $# -ge 2 ]] || { echo "sprint-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      --tests-passed) [[ $# -ge 2 ]] || { echo "sprint-gate: --tests-passed requires a value" >&2; return 2; }; tests_passed="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "sprint-gate: unknown step6-vetting option: $1" >&2; return 2 ;;
    esac
  done

  [[ -n "$bead_id" ]] || return 0

  if [[ "$tests_passed" == "1" || "$tests_passed" == "skip" ]]; then
    local head_sha _tp
    head_sha="$(git rev-parse HEAD 2>/dev/null || true)"
    if [[ "$tests_passed" == "1" && -n "$head_sha" ]] && command -v clavain-cli >/dev/null 2>&1; then
      clavain-cli set-artifact "$bead_id" "test-pass-sha" "$head_sha" 2>/dev/null || true
    fi
    _tp="$([[ "$tests_passed" == "skip" ]] && echo skipped || echo true)"
    bd set-state "$bead_id" vetted_at="$(date +%s)" --reason "sprint step 6 tests passed" 2>/dev/null || true
    bd set-state "$bead_id" vetted_sha="$head_sha" --reason "sprint step 6 tests passed" 2>/dev/null || true
    bd set-state "$bead_id" tests_passed="$_tp" --reason "sprint step 6 tests passed" 2>/dev/null || true
    bd set-state "$bead_id" sprint_or_work_flow="true" --reason "sprint step 6 tests passed" 2>/dev/null || true
  else
    bd set-state "$bead_id" tests_passed="false" --reason "sprint step 6 tests failed" 2>/dev/null || true
  fi
  return 0
}

cmd_step7_gate() {
  local bead_id="${CLAVAIN_BEAD_ID:-}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --bead-id) [[ $# -ge 2 ]] || { echo "sprint-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "sprint-gate: unknown step7-gate option: $1" >&2; return 2 ;;
    esac
  done

  _clear_vetting_stamp() {
    local reason="$1" rc=0
    [[ -n "$bead_id" ]] || return 0
    bd set-state "$bead_id" vetted_at="" --reason "$reason" || rc=1
    bd set-state "$bead_id" vetted_sha="" --reason "$reason" || rc=1
    [[ "$rc" -eq 0 ]] || echo "ERROR: failed to clear vetting stamp on ${bead_id}" >&2
    return "$rc"
  }

  local root verdict_lib
  root="$(_resolve_trusted_plugin_root)"
  verdict_lib="${root}/hooks/lib-verdict.sh"
  if [[ -z "$root" || ! -r "$verdict_lib" ]]; then
    echo "ERROR: missing lib-verdict.sh at ${verdict_lib}" >&2
    local missing_clear_rc=0
    _clear_vetting_stamp "sprint step 7 missing lib-verdict.sh" || missing_clear_rc=$?
    [[ "$missing_clear_rc" -eq 0 ]] || return 1
    return 3
  fi
  # shellcheck disable=SC1090
  source "$verdict_lib"

  local head_sha="" head_rc=0 gate_rc=0 verdict_rc=3 verdict_summary="UNVERIFIABLE: missing HEAD SHA"
  head_sha="$(git rev-parse HEAD 2>/dev/null)" || head_rc=$?
  clavain-cli enforce-gate --strict "$bead_id" "shipping" "" || gate_rc=$?
  if [[ "$head_rc" -eq 0 && -n "$head_sha" ]]; then
    verdict_rc=0
    verdict_summary="$(verdict_evaluate_gate --expected-sha="$head_sha" --consume-invocation)" || verdict_rc=$?
  fi

  if [[ "$head_rc" -eq 0 && -n "$head_sha" && "$gate_rc" -eq 0 && "$verdict_rc" -eq 0 ]]; then
    local adv_rc=0
    clavain-cli sprint-advance "$bead_id" "shipping" || adv_rc=$?
    if [[ "$adv_rc" -ne 0 ]]; then
      _clear_vetting_stamp "sprint step 7 sprint-advance failed (rc=${adv_rc})" || true
      return "$adv_rc"
    fi
    if [[ -n "$bead_id" ]]; then
      _clear_vetting_stamp "sprint step 7 refreshing reviewed vetting stamp" || return 1
      # tests_passed belongs to step 6. A clean review says nothing about tests,
      # so step 7 leaves true, skipped, false or a missing value as it found it.
      local stamp_reason="sprint step 7 gates clean (${verdict_summary})"
      if ! bd set-state "$bead_id" vetted_sha="$head_sha" --reason "$stamp_reason" \
        || ! bd set-state "$bead_id" sprint_or_work_flow="true" --reason "$stamp_reason" \
        || ! bd set-state "$bead_id" vetted_at="$(date +%s)" --reason "$stamp_reason"; then
        _clear_vetting_stamp "sprint step 7 partial vetting write failed" || true
        return 1
      fi
    fi
    printf 'GATE_PASSED=1\n'
    return 0
  else
    echo "Gate/verdict blocked (head_rc=${head_rc}, gate_rc=${gate_rc}, verdict_rc=${verdict_rc}: ${verdict_summary})." >&2
    local clear_rc=0
    _clear_vetting_stamp "sprint step 7 gate/verdict not clean (${verdict_summary})" || clear_rc=$?
    if [[ "$clear_rc" -ne 0 || "$gate_rc" -eq 1 || "$verdict_rc" -eq 1 ]]; then
      return 1
    fi
    return 3
  fi
}

cmd_step10_reflect_gate() {
  local bead_id="${CLAVAIN_BEAD_ID:-}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --bead-id) [[ $# -ge 2 ]] || { echo "sprint-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "sprint-gate: unknown step10-reflect-gate option: $1" >&2; return 2 ;;
    esac
  done

  if [[ -z "$bead_id" ]]; then
    echo "ERROR: CLAVAIN_BEAD_ID is required for Step 10 reflect gate." >&2
    return 1
  fi

  local reflect_artifact="" body_lines=0
  reflect_artifact="$(clavain-cli get-artifact "$bead_id" "reflection" 2>/dev/null)" || reflect_artifact=""
  if [[ -z "$reflect_artifact" || ! -f "$reflect_artifact" ]]; then
    echo "ERROR: Step 10 requires a reflect artifact. Run /reflect first." >&2
    return 1
  fi
  body_lines="$(awk 'BEGIN{fm=0; count=0} {sub(/\r$/, "")} /^---$/{fm++; next} fm>=2 && /[^ \t]/{count++} END{print count}' "$reflect_artifact")"
  if [[ "$body_lines" -lt 3 ]]; then
    echo "ERROR: Reflect artifact has $body_lines substantive lines (minimum: 3)." >&2
    return 1
  fi
  return 0
}

cmd_step10_ship_close() {
  local bead_id="${CLAVAIN_BEAD_ID:-}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --bead-id) [[ $# -ge 2 ]] || { echo "sprint-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "sprint-gate: unknown step10-ship-close option: $1" >&2; return 2 ;;
    esac
  done

  if [[ -z "$bead_id" ]]; then
    echo "ERROR: CLAVAIN_BEAD_ID is required for Step 10 ship close." >&2
    return 1
  fi

  # Verify the canonical close gate exists BEFORE advancing phase to reflect
  # so a missing/non-executable close gate never leaves a half-finished state.
  local root close_gate
  root="$(_resolve_trusted_plugin_root)"
  close_gate="${root}/scripts/gates/bead-close.sh"
  if [[ -z "$root" || ! -x "$close_gate" ]]; then
    echo "ERROR: canonical close gate missing or not executable: ${close_gate}" >&2
    return 1
  fi

  local runtime_required="" runtime_config=""
  runtime_required="$(clavain-cli runtime-evidence required "$bead_id")" || {
    echo "ERROR: runtime-evidence lookup failed" >&2
    return 1
  }
  if [[ "$runtime_required" == "true" ]]; then
    runtime_config="$(bd state "$bead_id" runtime_evidence_config 2>/dev/null)" || runtime_config=""
    [[ "$runtime_config" == "null" || "$runtime_config" == \(no\ * ]] && runtime_config=""
    [[ -z "$runtime_config" && -f .clavain/runtime-evidence.json ]] && runtime_config=.clavain/runtime-evidence.json
    if [[ -z "$runtime_config" ]]; then
      echo "ERROR: missing runtime_evidence_config" >&2
      return 1
    fi
    clavain-cli runtime-evidence collect "$bead_id" --config="$runtime_config" || return 1
  elif [[ "$runtime_required" != "false" ]]; then
    echo "ERROR: unexpected runtime-evidence result: $runtime_required" >&2
    return 1
  fi

  # Terminal reflect advance is fail-closed (never best-effort).
  clavain-cli sprint-advance "$bead_id" "reflect" || exit 1

  "$close_gate" "$bead_id" "Shipped and runtime-verified" || return 1

  local head_sha
  head_sha="$(git rev-parse HEAD 2>/dev/null || true)"
  if [[ -n "$head_sha" ]]; then
    clavain-cli set-artifact "$bead_id" "closed" "$head_sha" 2>/dev/null || true
  fi
  return 0
}

main() {
  if [[ $# -eq 0 ]]; then
    _usage >&2
    return 2
  fi
  local sub="$1"
  shift
  case "$sub" in
    -h|--help) _usage; return 0 ;;
    step6-vetting) cmd_step6_vetting "$@" ;;
    step7-gate) cmd_step7_gate "$@" ;;
    step10-reflect-gate) cmd_step10_reflect_gate "$@" ;;
    step10-ship-close) cmd_step10_ship_close "$@" ;;
    *) echo "sprint-gate: unknown subcommand: $sub" >&2; _usage >&2; return 2 ;;
  esac
}

main "$@"
