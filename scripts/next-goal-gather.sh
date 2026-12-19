#!/usr/bin/env bash
# next-goal-gather.sh — Deterministic candidate gathering & Remontoire promotion merge for /clavain:next-goal.
#
# Runs next-goal-candidates.sh and remontoire-attention.sh --format=json, merges
# local candidates + verified remontoire-promotion entries with unique_by(.id),
# and emits a single schema-versioned JSON payload (clavain.next-goal-gather/v1).
#
# Exit codes:
#   0  JSON payload emitted (check .tracker_reachable and .lookup_failures for degradation)
#   1  Required tool (jq) unavailable or JSON emission failed
#   2  Invalid CLI arguments

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DEFAULT_PLUGIN_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"

_usage() {
  cat <<'EOF'
Usage: next-goal-gather.sh [--scope <path-or-prefix>] [scope]

Gathers ready candidates via next-goal-candidates.sh and merges verified
remontoire-promotion entries from remontoire-attention.sh --format=json
using unique_by(.id). Always emits clavain.next-goal-gather/v1 JSON on stdout.

Options:
  --scope <arg>   Optional repo path or bead prefix to pass to next-goal-candidates.sh
  -h, --help      Show this help message and exit 0
EOF
}

_resolve_helper() {
  local override="$1" rel="$2" home_dir="${HOME:-}"
  if [[ -n "$override" ]]; then
    [[ -f "$override" ]] && printf '%s' "$override"
    return 0
  fi
  local root
  if [[ -n "${CLAUDE_PLUGIN_ROOT+x}" ]]; then
    root="$CLAUDE_PLUGIN_ROOT"
  else
    root="$DEFAULT_PLUGIN_ROOT"
  fi
  local c
  for c in \
    "${root:+$root/$rel}" \
    "${home_dir:+$home_dir/.codex/clavain/$rel}" \
    "${home_dir:+$home_dir/projects/Sylveste/os/Clavain/$rel}"; do
    if [[ -n "$c" && -f "$c" ]]; then
      printf '%s' "$c"
      return 0
    fi
  done
  return 0
}

main() {
  local scope="" positional_set=false

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --scope)
        [[ $# -ge 2 ]] || { echo "next-goal-gather: --scope requires a value" >&2; return 2; }
        scope="$2"
        shift 2
        ;;
      --scope=*)
        scope="${1#--scope=}"
        shift
        ;;
      -h|--help)
        _usage
        return 0
        ;;
      --)
        shift
        if [[ $# -gt 1 ]]; then
          echo "next-goal-gather: unexpected extra positional arguments" >&2
          return 2
        fi
        if [[ $# -eq 1 ]]; then
          if $positional_set; then
            echo "next-goal-gather: duplicate scope argument" >&2
            return 2
          fi
          scope="$1"
          positional_set=true
        fi
        break
        ;;
      -*)
        echo "next-goal-gather: unknown option: $1" >&2
        return 2
        ;;
      *)
        if $positional_set; then
          echo "next-goal-gather: unexpected positional argument: $1" >&2
          return 2
        fi
        scope="$1"
        positional_set=true
        shift
        ;;
    esac
  done

  if ! command -v jq >/dev/null 2>&1; then
    echo "next-goal-gather: jq is required" >&2
    return 1
  fi

  local candidates_helper remontoire_helper
  candidates_helper="$(_resolve_helper "${NEXT_GOAL_CANDIDATES_HELPER:-}" "scripts/next-goal-candidates.sh")"
  remontoire_helper="$(_resolve_helper "${NEXT_GOAL_REMONTOIRE_HELPER:-}" "scripts/remontoire-attention.sh")"

  local local_ready_json="[]"
  local tracker_reachable="false"
  local lookup_failures="[]"
  local roadmap_json='{"status":"missing"}'
  local serving_json='{"status":"missing"}'

  if [[ -z "$candidates_helper" ]]; then
    lookup_failures='[{"root":"next-goal-candidates.sh","reason":"helper not found"}]'
  else
    local cand_raw="" cand_rc=0
    if [[ -n "$scope" ]]; then
      cand_raw="$(bash "$candidates_helper" "$scope" </dev/null 2>/dev/null)" || cand_rc=$?
    else
      cand_raw="$(bash "$candidates_helper" </dev/null 2>/dev/null)" || cand_rc=$?
    fi
    if [[ -n "$cand_raw" ]] && jq -e 'type == "object"' >/dev/null 2>&1 <<<"$cand_raw"; then
      if jq -e '(.candidates == null) or (.candidates | type == "array")' >/dev/null 2>&1 <<<"$cand_raw"; then
        local_ready_json="$(jq -c '.candidates // []' <<<"$cand_raw")"
      else
        local_ready_json="[]"
        lookup_failures='[{"root":"next-goal-candidates.sh","reason":"candidates field is not an array"}]'
      fi
      local tr_val
      tr_val="$(jq -r 'if (.tracker_reachable | type) == "boolean" then (.tracker_reachable | tostring) else "false" end' <<<"$cand_raw")"
      tracker_reachable="$tr_val"
      if jq -e '(.lookup_failures | type) == "array"' >/dev/null 2>&1 <<<"$cand_raw"; then
        local lf_raw
        lf_raw="$(jq -c '.lookup_failures' <<<"$cand_raw")"
        if [[ "$lookup_failures" == "[]" ]]; then
          lookup_failures="$lf_raw"
        else
          lookup_failures="$(jq -cn --argjson a "$lookup_failures" --argjson b "$lf_raw" '$a + $b')"
        fi
      fi
      if jq -e '(.roadmap | type) == "object"' >/dev/null 2>&1 <<<"$cand_raw"; then
        roadmap_json="$(jq -c '.roadmap' <<<"$cand_raw")"
      fi
      if jq -e '(.serving | type) == "object"' >/dev/null 2>&1 <<<"$cand_raw"; then
        serving_json="$(jq -c '.serving' <<<"$cand_raw")"
      fi
    else
      local reason="helper returned invalid or empty JSON"
      [[ "$cand_rc" -ne 0 ]] && reason="helper exited ${cand_rc} without valid JSON"
      lookup_failures="$(jq -cn --arg r "$reason" '[{"root":"next-goal-candidates.sh","reason":$r}]')"
    fi
  fi

  local promotions_json="[]" remontoire_available="false"
  if [[ -n "$remontoire_helper" ]]; then
    local rem_raw=""
    rem_raw="$(bash "$remontoire_helper" --format=json </dev/null 2>/dev/null)" || rem_raw=""
    if [[ -n "$rem_raw" ]] && jq -e 'type == "object" and .schema_version == "clavain.remontoire-attention/v1"' >/dev/null 2>&1 <<<"$rem_raw"; then
      if jq -e '.available == true' >/dev/null 2>&1 <<<"$rem_raw"; then
        remontoire_available="true"
        promotions_json="$(jq -ce '
          [(if (.promotions | type) == "array" then .promotions else [] end)[]
           | select(type == "object" and ((.labels // []) | type == "array") and ((.labels // []) | index("remontoire-promotion")))]
        ' <<<"$rem_raw" 2>/dev/null)" || promotions_json="[]"
      fi
    fi
  fi

  jq -n \
    --argjson local "$local_ready_json" \
    --argjson promoted "$promotions_json" \
    --argjson reachable "$tracker_reachable" \
    --argjson failures "$lookup_failures" \
    --argjson roadmap "$roadmap_json" \
    --argjson serving "$serving_json" \
    --argjson rem_avail "$remontoire_available" \
    '{
      schema_version: "clavain.next-goal-gather/v1",
      candidates: (([$local[] | select(type == "object")] + [$promoted[] | select(type == "object")]) | unique_by(.id)),
      local_count: ([$local[] | select(type == "object")] | length),
      promotions_count: ($promoted | length),
      tracker_reachable: $reachable,
      lookup_failures: $failures,
      roadmap: $roadmap,
      serving: $serving,
      remontoire_available: $rem_avail
    }'
}

main "$@"
