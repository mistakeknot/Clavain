#!/usr/bin/env bash
# quality-gates-gate.sh — Deterministic fail-closed gates for /clavain:quality-gates.
#
# Subcommands:
#   analyze          Phase 1 diff metrics, ship-class decision (fail-closed), fd-quality routing
#   phase2-guard     Phase 2 synthesis freshness + FLUX_DRIVE_STATUS + ship-class fd-safety guard
#   verify-seal      Phase 2b acceptance-criteria seal verification (writes FAILED verdict on mismatch)
#   plan-conformance Phase 2b plan-conformance.json verdict writer (fail-closed UNKNOWN on missing identity/verdict)
#   ground           Phase 3a0 corroborating-signal check (writes/clears grounding.json)
#   finalize         Phase 3a0b fail-closed verdict_finalize_invocation at HEAD
#   enforce          Phase 3b quality-verdict artifact, enforce-gate, advance-phase, detached shadow callback
#
# Exit codes:
#   0  Gate/step passed
#   1  Fail-closed gate refusal or required input/dependency missing
#   2  Invalid CLI arguments or unknown subcommand

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

# Honor explicit env overrides (including intentionally empty/broken overrides in
# fail-closed tests) for Phase 1/2 libraries; default to this script's plugin root
# when none of CLAVAIN_SOURCE_DIR, CLAVAIN_DIR, or CLAUDE_PLUGIN_ROOT is set.
_resolve_plugin_root() {
  if [[ -n "${CLAVAIN_SOURCE_DIR+x}" || -n "${CLAVAIN_DIR+x}" || -n "${CLAUDE_PLUGIN_ROOT+x}" ]]; then
    printf '%s' "${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}"
  else
    printf '%s' "$DEFAULT_PLUGIN_ROOT"
  fi
}

# Trusted root for security-critical verdict library: ignore ambient
# CLAVAIN_SOURCE_DIR / CLAVAIN_DIR and use only CLAUDE_PLUGIN_ROOT (when set)
# or this script's own plugin root.
_resolve_trusted_plugin_root() {
  if [[ -n "${CLAUDE_PLUGIN_ROOT+x}" ]]; then
    printf '%s' "$CLAUDE_PLUGIN_ROOT"
  else
    printf '%s' "$DEFAULT_PLUGIN_ROOT"
  fi
}

_usage() {
  cat <<'EOF'
Usage: quality-gates-gate.sh <subcommand> [options]

Subcommands:
  analyze           Phase 1 diff metrics, ship-class path decision, and fd-quality model routing
  phase2-guard      Phase 2 synthesis freshness, FLUX_DRIVE_STATUS, and ship-class fd-safety guard
  verify-seal       Phase 2b verify acceptance-criteria seal; write FAILED verdict on mismatch
  plan-conformance  Phase 2b plan-conformance.json verdict writer
  ground            Phase 3a0 grounding verification (test-pass-sha@HEAD or fresh criteria-results)
  finalize          Phase 3a0b fail-closed verdict_finalize_invocation at HEAD
  enforce           Phase 3b enforce-gate, advance-phase, and detached review_exit_shadow callback

Options:
  -h, --help        Show this help message and exit 0
EOF
}

cmd_analyze() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown analyze option: $1" >&2; return 2 ;;
    esac
  done

  local diff_lines=0 changed_files=0 review_tokens=0 review_depth=2
  local unstaged_diff="" staged_diff="" unstaged_names="" staged_names=""
  local has_head=true

  if ! git rev-parse --verify HEAD >/dev/null 2>&1; then
    has_head=false
  else
    unstaged_diff="$(git diff HEAD 2>/dev/null)" || has_head=false
    staged_diff="$(git diff --cached 2>/dev/null)" || has_head=false
    unstaged_names="$(git diff --name-only HEAD 2>/dev/null)" || has_head=false
    staged_names="$(git diff --cached --name-only 2>/dev/null)" || has_head=false
  fi

  if $has_head; then
    local ul=0 sl=0 uf=0 sf=0
    [[ -n "$unstaged_diff" ]] && ul="$(printf '%s\n' "$unstaged_diff" | wc -l | tr -d ' ')"
    [[ -n "$staged_diff" ]] && sl="$(printf '%s\n' "$staged_diff" | wc -l | tr -d ' ')"
    [[ -n "$unstaged_names" ]] && uf="$(printf '%s\n' "$unstaged_names" | wc -l | tr -d ' ')"
    [[ -n "$staged_names" ]] && sf="$(printf '%s\n' "$staged_names" | wc -l | tr -d ' ')"
    diff_lines=$(( ul + sl ))
    changed_files=$(( uf + sf ))
  fi

  review_tokens=$(( diff_lines * 4 ))
  local DIFF_LINES="$diff_lines" CHANGED_FILES="$changed_files" REVIEW_TOKENS="$review_tokens" REVIEW_DEPTH="$review_depth"
  export CLAVAIN_REVIEW_TOKENS="$REVIEW_TOKENS"
  export CLAVAIN_REVIEW_FILE_COUNT="$CHANGED_FILES"
  export CLAVAIN_REVIEW_DEPTH="$REVIEW_DEPTH"

  printf 'DIFF_LINES=%s\n' "$DIFF_LINES"
  printf 'CHANGED_FILES=%s\n' "$CHANGED_FILES"
  printf 'REVIEW_TOKENS=%s\n' "$REVIEW_TOKENS"
  printf 'REVIEW_DEPTH=%s\n' "$REVIEW_DEPTH"

  local root ship_class_lib
  root="$(_resolve_plugin_root)"
  ship_class_lib="${root}/scripts/lib-ship-class.sh"

  if ! $has_head; then
    echo "REVIEW_PATH=full"
    echo "REVIEW_PATH_REASON=cannot inspect git HEAD — failing closed"
  elif [[ -n "$root" && -r "$ship_class_lib" ]]; then
    # shellcheck disable=SC1090
    source "$ship_class_lib"
    {
      if [[ -n "$unstaged_names" ]]; then printf '%s\n' "$unstaged_names"; fi
      if [[ -n "$staged_names" ]]; then printf '%s\n' "$staged_names"; fi
    } | review_path_decision
  else
    echo "REVIEW_PATH=full"
    echo "REVIEW_PATH_REASON=cannot resolve lib-ship-class.sh at ${ship_class_lib} — failing closed"
  fi

  local routing_lib fd_quality_route fd_quality_model="sonnet"
  routing_lib="${root}/scripts/lib-routing.sh"
  if [[ -n "$root" && -f "$routing_lib" ]]; then
    # shellcheck disable=SC1090
    source "$routing_lib"
    declare -F _routing_load_cache >/dev/null && _routing_load_cache || true
    # shellcheck disable=SC2034
    _ROUTING_CX_MODE="${CLAVAIN_QG_COMPLEXITY_MODE:-shadow}"
    fd_quality_route="$(routing_resolve_agents --phase "quality-gates" --agents "fd-quality" --prompt-tokens "$REVIEW_TOKENS" --file-count "$CHANGED_FILES" --reasoning-depth "$REVIEW_DEPTH" 2>/dev/null)" || fd_quality_route="{}"
    fd_quality_model="$(printf '%s' "$fd_quality_route" | jq -r '."fd-quality" // "sonnet"' 2>/dev/null || echo sonnet)"
    [[ -n "$fd_quality_model" && "$fd_quality_model" != "null" ]] || fd_quality_model="sonnet"
  fi
  printf 'FD_QUALITY_MODEL=%s\n' "$fd_quality_model"
}

cmd_phase2_guard() {
  local project_root="${PROJECT_ROOT:-}"
  local diff_path="${DIFF_PATH:-}"
  local flux_status="${FLUX_DRIVE_STATUS:-1}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --project-root) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --project-root requires a value" >&2; return 2; }; project_root="$2"; shift 2 ;;
      --diff-path) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --diff-path requires a value" >&2; return 2; }; diff_path="$2"; shift 2 ;;
      --flux-status) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --flux-status requires a value" >&2; return 2; }; flux_status="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown phase2-guard option: $1" >&2; return 2 ;;
    esac
  done

  if [[ -z "$project_root" || -z "$diff_path" || ! -f "$diff_path" ]]; then
    echo "quality-gates: PROJECT_ROOT and existing DIFF_PATH are required." >&2
    return 1
  fi

  local diff_stem output_dir _f
  diff_stem="$(basename "$diff_path" .txt)"
  output_dir="${project_root}/.clavain/quality-gates"
  mkdir -p "$output_dir"
  for _f in synthesis.md synthesis.json; do
    cp -p "${project_root}/docs/research/flux-drive/${diff_stem}/$_f" "$output_dir/$_f" 2>/dev/null || true
  done

  local synth_md="$output_dir/synthesis.md"
  local synth_json="$output_dir/synthesis.json"
  if [[ "$flux_status" != "0" || ! -f "$synth_md" || ! -f "$synth_json" || "$synth_md" -ot "$diff_path" || "$synth_json" -ot "$diff_path" ]]; then
    echo "quality-gates: flux-drive failed or synthesis missing/stale." >&2
    return 1
  fi

  local root ship_class_lib
  root="$(_resolve_plugin_root)"
  ship_class_lib="${root}/scripts/lib-ship-class.sh"
  if [[ -z "$root" || ! -r "$ship_class_lib" ]]; then
    echo "quality-gates: missing lib-ship-class.sh." >&2
    return 1
  fi
  # shellcheck disable=SC1090
  source "$ship_class_lib"

  local diff_paths
  diff_paths="$(grep -E '^\+\+\+ b/' "$diff_path" 2>/dev/null | sed 's|^+++ b/||' || true)"
  # Use a here-string (not a pipe) so an early grep -q exit on large diffs never
  # causes SIGPIPE (141) under pipefail and bypasses the ship-class guard.
  if [[ -n "$diff_paths" ]] && grep -Eq "$CLAVAIN_SHIP_CLASS_RE" <<<"$diff_paths"; then
    if [[ -n "${CLAVAIN_SKIP_SECURITY:-}" ]]; then
      echo "quality-gates: [WARNING] fd-safety bypassed via CLAVAIN_SKIP_SECURITY." >&2
      local verdict_dir="${CLAVAIN_VERDICT_DIR:-${project_root}/.clavain/verdicts}"
      mkdir -p "$verdict_dir" 2>/dev/null || true
      local tmp_skip="${verdict_dir}/.fd-safety.json.tmp.$$"
      if jq -n \
        --arg reason "$CLAVAIN_SKIP_SECURITY" \
        --arg ts "$(date -u +%FT%TZ)" \
        '{agent:"fd-safety",status:"SKIPPED_SHIP_CLASS",findings_count:0,model:"none",reason:$reason,ts:$ts}' \
        > "$tmp_skip" 2>/dev/null; then
        mv "$tmp_skip" "${verdict_dir}/fd-safety.json" 2>/dev/null || rm -f "$tmp_skip"
      else
        rm -f "$tmp_skip" 2>/dev/null || true
      fi
    else
      local fd_safety_md="$output_dir/fd-safety.md"
      if [[ ! -f "$fd_safety_md" || "$fd_safety_md" -ot "$diff_path" ]]; then
        echo "quality-gates: ship-class diff needs fresh fd-safety." >&2
        return 1
      fi
    fi
  fi
  return 0
}

cmd_verify_seal() {
  local crit_path="${criteria_path:-${CRITERIA_PATH:-}}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --criteria-path) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --criteria-path requires a value" >&2; return 2; }; crit_path="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown verify-seal option: $1" >&2; return 2 ;;
    esac
  done

  if [[ -z "$crit_path" ]]; then
    echo "quality-gates: criteria_path is required for verify-seal." >&2
    return 1
  fi

  if command -v clavain-cli >/dev/null 2>&1 && clavain-cli verify-seal "$crit_path"; then
    return 0
  fi

  # Seal mismatch or verifier unavailable: fail closed and write a blocking FAILED verdict.
  local verdict_dir="${CLAVAIN_VERDICT_DIR:-.clavain/verdicts}"
  mkdir -p "$verdict_dir"
  local head_sha tmp_out
  head_sha="$(git rev-parse HEAD 2>/dev/null || echo "")"
  tmp_out="${verdict_dir}/.plan-conformance.json.tmp.$$"
  if jq -n \
    --arg d "$crit_path" \
    --arg h "$head_sha" \
    '{type:"plan-conformance", status:"FAILED", model:"none", policy_hash:"",
      tokens_spent:null, files_changed:0, findings_count:1,
      summary:"GATE FAIL: acceptance criteria seal mismatch (tampered or missing seal)",
      detail_path:$d, timestamp:(now|todate),
      session_id:(env.CLAUDE_SESSION_ID // "unknown")}
    + (if ($h | length) > 0 then {git_sha:$h} else {} end)' \
    > "$tmp_out"; then
    mv "$tmp_out" "${verdict_dir}/plan-conformance.json"
  else
    rm -f "$tmp_out"
  fi
  echo "quality-gates: GATE FAIL — acceptance criteria seal mismatch for ${crit_path}." >&2
  return 1
}

cmd_plan_conformance() {
  local crit_path="${criteria_path:-${CRITERIA_PATH:-}}"
  local bead_id="${CLAVAIN_BEAD_ID:-}"
  local val_model="${VALIDATOR_MODEL:-}"
  local val_policy_hash="${VALIDATOR_POLICY_HASH:-}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --criteria-path) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --criteria-path requires a value" >&2; return 2; }; crit_path="$2"; shift 2 ;;
      --bead-id) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      --validator-model) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --validator-model requires a value" >&2; return 2; }; val_model="$2"; shift 2 ;;
      --validator-policy-hash) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --validator-policy-hash requires a value" >&2; return 2; }; val_policy_hash="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown plan-conformance option: $1" >&2; return 2 ;;
    esac
  done

  if [[ -z "$crit_path" ]]; then
    echo "quality-gates: criteria_path is required for plan-conformance." >&2
    return 1
  fi
  local results_path="${crit_path%.criteria.md}.criteria-results.md"
  if [[ ! -f "$results_path" ]]; then
    echo "quality-gates: criteria results missing at ${results_path}." >&2
    return 1
  fi

  if [[ -n "$bead_id" ]] && command -v clavain-cli >/dev/null 2>&1; then
    clavain-cli set-artifact "$bead_id" "criteria-results" "$results_path" 2>/dev/null || true
  fi

  # Fail-closed conformance parsing: require explicit CONFORMANCE: PASS to mark CLEAN;
  # CONFORMANCE: FAIL -> NEEDS_ATTENTION; empty/malformed/ambiguous -> UNKNOWN.
  local conf_status="UNKNOWN" conf_findings=1
  if grep -q 'CONFORMANCE: FAIL' "$results_path"; then
    conf_status="NEEDS_ATTENTION"
    conf_findings="$(grep -c '| *fail' "$results_path" || true)"
    [[ "${conf_findings:-0}" -ge 1 ]] || conf_findings=1
  elif grep -q 'CONFORMANCE: PASS' "$results_path"; then
    conf_status="CLEAN"
    conf_findings=0
  fi

  local verdict_dir="${CLAVAIN_VERDICT_DIR:-.clavain/verdicts}"
  mkdir -p "$verdict_dir"
  local conf_head_sha tmp_out
  conf_head_sha="$(git rev-parse HEAD 2>/dev/null || echo "")"
  tmp_out="${verdict_dir}/.plan-conformance.json.tmp.$$"
  if ! jq -n \
    --arg s "$conf_status" \
    --argjson f "$conf_findings" \
    --arg d "$results_path" \
    --arg vm "$val_model" \
    --arg ph "$val_policy_hash" \
    --arg h "$conf_head_sha" \
    '(($vm|test("\\S")) and ($ph|test("\\S"))) as $identified
      | (if $identified then $s else "UNKNOWN" end) as $status
      | {type:"plan-conformance", status:$status, model:$vm, policy_hash:$ph,
         tokens_spent:null, files_changed:0, findings_count:$f,
         summary:("plan conformance: " + $status), detail_path:$d,
         timestamp:(now|todate), session_id:(env.CLAUDE_SESSION_ID // "unknown")}
      + (if ($h | length) > 0 then {git_sha:$h} else {} end)' \
    > "$tmp_out"; then
    rm -f "$tmp_out"
    echo "quality-gates: failed to write plan-conformance.json." >&2
    return 1
  fi
  mv "$tmp_out" "${verdict_dir}/plan-conformance.json"
  printf 'RESULTS_PATH=%s\n' "$results_path"
  return 0
}

cmd_ground() {
  local bead_id="${CLAVAIN_BEAD_ID:-}"
  local diff_path="${DIFF_PATH:-}"
  local res_path="${results_path:-${RESULTS_PATH:-}}"

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --bead-id) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      --diff-path) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --diff-path requires a value" >&2; return 2; }; diff_path="$2"; shift 2 ;;
      --results-path) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --results-path requires a value" >&2; return 2; }; res_path="$2"; shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown ground option: $1" >&2; return 2 ;;
    esac
  done

  local grounded="" head_sha="" test_sha=""
  head_sha="$(git rev-parse HEAD 2>/dev/null)" || head_sha=""
  if [[ -n "$bead_id" ]] && command -v clavain-cli >/dev/null 2>&1; then
    test_sha="$(clavain-cli get-artifact "$bead_id" "test-pass-sha" 2>/dev/null)" || test_sha=""
    if [[ -n "$test_sha" && -n "$head_sha" && "$test_sha" == "$head_sha" ]]; then
      grounded="test-pass-sha@HEAD"
    fi
  fi
  if [[ -z "$grounded" && -n "$res_path" && -f "$res_path" ]] \
    && grep -q 'CONFORMANCE: PASS' "$res_path" 2>/dev/null \
    && [[ -n "$diff_path" && -f "$diff_path" && ! "$res_path" -ot "$diff_path" ]]; then
    grounded="criteria-results"
  fi

  local verdict_dir="${CLAVAIN_VERDICT_DIR:-.clavain/verdicts}"
  if [[ -z "$grounded" ]]; then
    mkdir -p "$verdict_dir"
    local tmp_g="${verdict_dir}/.grounding.json.tmp.$$"
    if ! jq -n \
      --arg h "${head_sha:-unknown}" \
      '{type:"grounding", status:"NEEDS_VERIFICATION", verification_state:"UNVERIFIABLE",
        model:"none", findings_count:0,
        summary:"review verdict has no corroborating signal: no test-pass-sha at HEAD, no fresh criteria-results",
        head_sha:$h, timestamp:(now|todate)}' \
      > "$tmp_g"; then
      rm -f "$tmp_g"
      echo "quality-gates: failed to write grounding.json." >&2
      return 1
    fi
    mv "$tmp_g" "${verdict_dir}/grounding.json"
  else
    rm -f "${verdict_dir}/grounding.json"
  fi

  printf 'GROUNDED=%s\n' "$grounded"
  return 0
}

cmd_finalize() {
  while [[ $# -gt 0 ]]; do
    case "$1" in
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown finalize option: $1" >&2; return 2 ;;
    esac
  done

  local head_sha root verdict_lib
  head_sha="$(git rev-parse --verify HEAD 2>/dev/null)" || {
    echo "quality-gates: no HEAD. Gate FAILS CLOSED." >&2
    return 1
  }
  root="$(_resolve_trusted_plugin_root)"
  verdict_lib="${root}/hooks/lib-verdict.sh"
  if [[ -z "$root" || ! -r "$verdict_lib" ]]; then
    echo "quality-gates: missing lib-verdict.sh. Gate FAILS CLOSED." >&2
    return 1
  fi
  # shellcheck disable=SC1090
  source "$verdict_lib"
  verdict_finalize_invocation "$head_sha" >/dev/null || {
    echo "quality-gates: finalize failed. Gate FAILS CLOSED." >&2
    return 1
  }
  return 0
}

cmd_enforce() {
  local bead_id="${BEAD_ID:-${CLAVAIN_BEAD_ID:-}}"
  local grounded="${GROUNDED:-}"
  local output_dir="${OUTPUT_DIR:-.clavain/quality-gates}"
  local loop_id="${REVIEW_EXIT_LOOP_ID:-}"
  local -a verdict_files=()

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --bead-id) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --bead-id requires a value" >&2; return 2; }; bead_id="$2"; shift 2 ;;
      --grounded) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --grounded requires a value" >&2; return 2; }; grounded="$2"; shift 2 ;;
      --output-dir) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --output-dir requires a value" >&2; return 2; }; output_dir="$2"; shift 2 ;;
      --loop-id) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --loop-id requires a value" >&2; return 2; }; loop_id="$2"; shift 2 ;;
      --verdict-file) [[ $# -ge 2 ]] || { echo "quality-gates-gate: --verdict-file requires a value" >&2; return 2; }; verdict_files+=("$2"); shift 2 ;;
      -h|--help) _usage; return 0 ;;
      *) echo "quality-gates-gate: unknown enforce option: $1" >&2; return 2 ;;
    esac
  done

  local review_exit_native="continue"
  if [[ -z "$grounded" ]]; then
    echo "quality-gates: NEEDS_VERIFICATION — no signal at HEAD." >&2
  fi
  if [[ -n "$bead_id" ]]; then
    clavain-cli set-artifact "$bead_id" "quality-verdict" "${output_dir}/synthesis.md" 2>/dev/null || true
    if [[ -z "$grounded" ]]; then
      :
    elif ! clavain-cli enforce-gate "$bead_id" "shipping" ""; then
      echo "Gate blocked: re-run /clavain:quality-gates or set CLAVAIN_SKIP_GATE='reason'." >&2
    else
      if clavain-cli advance-phase "$bead_id" "shipping" "Quality gates passed (grounded: ${grounded})" ""; then
        review_exit_native="exit"
      fi
    fi
  fi

  local effective_loop="${loop_id:-$bead_id}"
  if [[ -n "$effective_loop" && -n "$review_exit_native" ]]; then
    local root shadow_script
    root="$(_resolve_plugin_root)"
    shadow_script="${root}/scripts/review_exit_shadow.py"
    if [[ -n "$root" && -f "$shadow_script" ]]; then
      local -a verdict_args=()
      local vf
      if [[ ${#verdict_files[@]} -gt 0 ]]; then
        for vf in "${verdict_files[@]}"; do
          verdict_args+=(--verdict-file "$vf")
        done
      fi
      ( python3 "$shadow_script" --project "$PWD" --loop "$effective_loop" --native "$review_exit_native" ${verdict_args[@]+"${verdict_args[@]}"} </dev/null >/dev/null 2>&1 & ) || true
    fi
  fi

  printf 'REVIEW_EXIT_NATIVE=%s\n' "$review_exit_native"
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
    analyze) cmd_analyze "$@" ;;
    phase2-guard) cmd_phase2_guard "$@" ;;
    verify-seal) cmd_verify_seal "$@" ;;
    plan-conformance) cmd_plan_conformance "$@" ;;
    ground) cmd_ground "$@" ;;
    finalize) cmd_finalize "$@" ;;
    enforce) cmd_enforce "$@" ;;
    *) echo "quality-gates-gate: unknown subcommand: $sub" >&2; _usage >&2; return 2 ;;
  esac
}

main "$@"
