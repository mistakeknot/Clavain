#!/usr/bin/env bash
# next-goal-gather.sh — Deterministic candidate gathering & Remontoire promotion merge for /clavain:next-goal.
#
# Runs next-goal-candidates.sh and remontoire-attention.sh --format=json, merges
# local candidates + verified remontoire-promotion entries with unique_by(.id),
# projects candidates to ranking fields, and emits compact clavain.next-goal-gather/v1
# JSON with metadata keys BEFORE candidates so decisive fields stay visible under truncation.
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
using unique_by(.id). Emits compact clavain.next-goal-gather/v1 JSON with
metadata keys first and candidates projected to ranking fields.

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
  local root=""
  if [[ -n "${CLAUDE_PLUGIN_ROOT+x}" ]]; then
    root="$CLAUDE_PLUGIN_ROOT"
  fi
  local c
  # Check explicit CLAUDE_PLUGIN_ROOT first, then sibling scripts next to this script
  # (DEFAULT_PLUGIN_ROOT), then legacy $HOME Codex/Sylveste fallbacks (M2).
  for c in \
    "${root:+$root/$rel}" \
    "$DEFAULT_PLUGIN_ROOT/$rel" \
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
  local scope="" scope_set=false

  while [[ $# -gt 0 ]]; do
    case "$1" in
      --scope)
        [[ $# -ge 2 ]] || { echo "next-goal-gather: --scope requires a value" >&2; return 2; }
        if $scope_set; then
          echo "next-goal-gather: duplicate scope argument" >&2
          return 2
        fi
        scope="$2"
        scope_set=true
        shift 2
        ;;
      --scope=*)
        if $scope_set; then
          echo "next-goal-gather: duplicate scope argument" >&2
          return 2
        fi
        scope="${1#--scope=}"
        scope_set=true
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
          if $scope_set; then
            echo "next-goal-gather: duplicate scope argument" >&2
            return 2
          fi
          scope="$1"
          scope_set=true
        fi
        break
        ;;
      -*)
        echo "next-goal-gather: unknown option: $1" >&2
        return 2
        ;;
      *)
        if $scope_set; then
          echo "next-goal-gather: duplicate scope argument: $1" >&2
          return 2
        fi
        scope="$1"
        scope_set=true
        shift
        ;;
    esac
  done

  if ! command -v jq >/dev/null 2>&1; then
    echo "next-goal-gather: jq is required" >&2
    return 1
  fi

  local tmpdir
  tmpdir="$(mktemp -d)"
  # shellcheck disable=SC2064
  trap "rm -rf '$tmpdir'" RETURN

  local local_file="$tmpdir/local.json"
  local promo_file="$tmpdir/promo.json"
  local fail_file="$tmpdir/failures.json"
  local roadmap_file="$tmpdir/roadmap.json"
  local serving_file="$tmpdir/serving.json"

  printf '[]\n' > "$local_file"
  printf '[]\n' > "$promo_file"
  printf '[]\n' > "$fail_file"
  printf '{"status":"missing"}\n' > "$roadmap_file"
  printf '{"status":"missing"}\n' > "$serving_file"

  local candidates_helper remontoire_helper
  candidates_helper="$(_resolve_helper "${NEXT_GOAL_CANDIDATES_HELPER:-}" "scripts/next-goal-candidates.sh")"
  remontoire_helper="$(_resolve_helper "${NEXT_GOAL_REMONTOIRE_HELPER:-}" "scripts/remontoire-attention.sh")"

  local tracker_reachable="false"
  local cand_out="$tmpdir/cand_raw.json"

  if [[ -z "$candidates_helper" ]]; then
    printf '[{"root":"next-goal-candidates.sh","reason":"helper not found"}]\n' > "$fail_file"
  else
    local cand_rc=0
    if [[ -n "$scope" ]]; then
      bash "$candidates_helper" "$scope" </dev/null >"$cand_out" 2>/dev/null || cand_rc=$?
    else
      bash "$candidates_helper" </dev/null >"$cand_out" 2>/dev/null || cand_rc=$?
    fi
    # Require exactly ONE JSON object document (catches multi-doc streams, empty, or non-object output).
    if [[ -s "$cand_out" ]] && jq -se 'length == 1 and (.[0] | type == "object")' "$cand_out" >/dev/null 2>&1; then
      if jq -e '(.candidates == null) or (.candidates | type == "array")' "$cand_out" >/dev/null 2>&1; then
        jq -c '.candidates // []' "$cand_out" > "$local_file"
      else
        printf '[]\n' > "$local_file"
        printf '[{"root":"next-goal-candidates.sh","reason":"candidates field is not an array"}]\n' > "$fail_file"
      fi
      tracker_reachable="$(jq -r 'if (.tracker_reachable | type) == "boolean" then (.tracker_reachable | tostring) else "false" end' "$cand_out")"
      if jq -e '(.lookup_failures | type) == "array"' "$cand_out" >/dev/null 2>&1; then
        local lf_tmp="$tmpdir/lf_merge.json"
        jq -cn --slurpfile a "$fail_file" --slurpfile b <(jq -c '.lookup_failures' "$cand_out") '$a[0] + $b[0]' > "$lf_tmp"
        mv "$lf_tmp" "$fail_file"
      fi
      if jq -e '(.roadmap | type) == "object"' "$cand_out" >/dev/null 2>&1; then
        jq -c '.roadmap' "$cand_out" > "$roadmap_file"
      fi
      if jq -e '(.serving | type) == "object"' "$cand_out" >/dev/null 2>&1; then
        jq -c '.serving' "$cand_out" > "$serving_file"
      fi
    else
      local reason="helper returned invalid or empty JSON"
      [[ "$cand_rc" -ne 0 ]] && reason="helper exited ${cand_rc} without valid JSON"
      jq -cn --arg r "$reason" '[{"root":"next-goal-candidates.sh","reason":$r}]' > "$fail_file"
    fi
  fi

  local remontoire_available="false"
  local rem_out="$tmpdir/rem_raw.json"
  if [[ -n "$remontoire_helper" ]]; then
    bash "$remontoire_helper" --format=json </dev/null >"$rem_out" 2>/dev/null || : > "$rem_out"
    if [[ -s "$rem_out" ]] && jq -se 'length == 1 and (.[0] | type == "object" and .schema_version == "clavain.remontoire-attention/v1")' "$rem_out" >/dev/null 2>&1; then
      if jq -e '.available == true' "$rem_out" >/dev/null 2>&1; then
        remontoire_available="true"
        if ! jq -ce '
          [(if (.promotions | type) == "array" then .promotions else [] end)[]
           | select(type == "object" and ((.labels // []) | type == "array") and ((.labels // []) | index("remontoire-promotion")))]
        ' "$rem_out" > "$promo_file" 2>/dev/null; then
          printf '[]\n' > "$promo_file"
        fi
      fi
    fi
  fi

  # Emit compact JSON via --slurpfile (avoids ARG_MAX limits on large payloads; M1)
  # with decisive metadata keys (including serving) BEFORE candidates, trimming
  # non-fresh roadmaps and hoisting repeated _root paths so real 40-candidate runs
  # stay well under Claude Code's ~10 KB Bash output limit (I1).
  jq -cn \
    --slurpfile local "$local_file" \
    --slurpfile promoted "$promo_file" \
    --slurpfile failures "$fail_file" \
    --slurpfile roadmap "$roadmap_file" \
    --slurpfile serving "$serving_file" \
    --argjson reachable "$tracker_reachable" \
    --argjson rem_avail "$remontoire_available" \
    '
    def trim_roadmap:
      if (.status // "") == "fresh" then .
      else
        {
          status: (.status // "missing"),
          age_days: .age_days,
          generated_at: .generated_at,
          stale_after_days: .stale_after_days,
          reason: .reason
        }
        | with_entries(select(.value != null))
      end;
    def project_candidate($roots):
      ._root as $rt
      | (if ($rt | type) == "string" then ($roots | index($rt)) else null end) as $ri
      | (if (.title | type) == "string" and (.title | length) > 120 then (.title[:117] + "...") else .title end) as $t
      | {
          id: .id,
          title: $t,
          priority: .priority,
          issue_type: .issue_type,
          dependent_count: .dependent_count,
          labels: (if (.labels | type) == "array" and (.labels | length) > 0 then .labels else null end),
          status: (if (.status // "open") == "open" then null else .status end),
          r: $ri
        }
      | with_entries(select(.value != null));
    ([$local[0][] | select(type == "object")]) as $loc
    | ([$promoted[0][] | select(type == "object")]) as $pro
    | (($loc + $pro) | unique_by(.id)) as $merged
    | ([$merged[] | ._root | select(type == "string")] | unique) as $roots
    | {
        schema_version: "clavain.next-goal-gather/v1",
        tracker_reachable: $reachable,
        local_count: ($loc | length),
        promotions_count: ($pro | length),
        remontoire_available: $rem_avail,
        lookup_failures: $failures[0],
        serving: $serving[0],
        roadmap: ($roadmap[0] | trim_roadmap),
        roots: $roots,
        candidates: ($merged | map(project_candidate($roots)))
      }
    '
}

main "$@"
