#!/usr/bin/env bash
# shellcheck: sourced library — no set -euo pipefail (would alter caller's error policy)
# Sprint-specific state library for Clavain.
# Sprint beads are type=epic beads with sprint=true state.
# All functions are fail-safe (return 0 on error, never block workflow)
# EXCEPT sprint_claim() which returns 1 on conflict (callers must handle).

# Guard against double-sourcing
[[ -n "${_SPRINT_LOADED:-}" ]] && return 0
_SPRINT_LOADED=1

# Source intercore state primitives (cache invalidation, sentinel checks)
source "${BASH_SOURCE[0]%/*}/lib-intercore.sh" 2>/dev/null || true

# Agency spec loader deferred to first call — not needed at session-start (saves ~5ms + 2 subprocesses)
# Functions that need it (sprint_budget_*, enforce_gate) source it on demand via _SPEC_LIB_SOURCED guard.
_SPRINT_LIB_SPEC_DIR="${BASH_SOURCE[0]%/*}"
_sprint_ensure_spec() {
    [[ -n "${_SPEC_LIB_SOURCED:-}" ]] && return 0
    source "${_SPRINT_LIB_SPEC_DIR}/lib-spec.sh" 2>/dev/null || true
}

# Source compose bridge (C3: dispatch plan generator)
if [[ -f "${BASH_SOURCE[0]%/*}/../scripts/lib-compose.sh" ]]; then
    source "${BASH_SOURCE[0]%/*}/../scripts/lib-compose.sh" 2>/dev/null || true
fi

SPRINT_LIB_PROJECT_DIR="${SPRINT_LIB_PROJECT_DIR:-.}"

# Source interphase phase primitives (via Clavain shim)
_SPRINT_LIB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${_SPRINT_LIB_DIR}/lib.sh" 2>/dev/null || true
SPRINT_CLOSE_GATE="${SPRINT_CLOSE_GATE:-${_SPRINT_LIB_DIR}/../scripts/gates/bead-close.sh}"

# Gate enforcement now uses ic gate check via enforce_gate() → intercore_gate_check.
# lib-gates.sh is deprecated — no longer sourced here.
export GATES_PROJECT_DIR="$SPRINT_LIB_PROJECT_DIR"

# ─── ic availability guard ──────────────────────────────────────
# Sprint operations require intercore. Non-sprint beads workflows are unaffected.
declare -A _SPRINT_RUN_ID_CACHE  # bead_id → run_id
_SPRINT_IC_AVAILABLE=""  # cache: "yes", "no", or "" (unchecked)

sprint_require_ic() {
    # Use sprint-level cache to avoid repeated ic health checks.
    # intercore_available resets INTERCORE_BIN on failure, causing
    # the expensive ic health subprocess on every call. Cache the result.
    if [[ "$_SPRINT_IC_AVAILABLE" == "yes" ]]; then return 0; fi
    if [[ "$_SPRINT_IC_AVAILABLE" == "no" ]]; then return 1; fi
    if intercore_available; then
        _SPRINT_IC_AVAILABLE="yes"
        return 0
    else
        _SPRINT_IC_AVAILABLE="no"
        log_error "Sprint requires intercore (ic). Run install.sh or /clavain:setup"
        return 1
    fi
}

# Invalidate the ic availability cache (call after ic init/setup)
sprint_invalidate_ic_cache() {
    _SPRINT_IC_AVAILABLE=""
}

# Resolve bead_id → ic run_id. Caches result in _SPRINT_RUN_ID_CACHE.
# Call once at sprint_claim or sprint_create. All subsequent functions use the cache.
# Args: $1=bead_id
# Output: run_id on stdout, or "" on failure
_sprint_resolve_run_id() {
    local bead_id="$1"
    [[ -z "$bead_id" ]] && { echo ""; return 1; }

    # Cache hit
    if [[ -n "${_SPRINT_RUN_ID_CACHE[$bead_id]:-}" ]]; then
        echo "${_SPRINT_RUN_ID_CACHE[$bead_id]}"
        return 0
    fi

    # Resolve from bead
    local run_id
    run_id=$(bd state "$bead_id" ic_run_id 2>/dev/null) || run_id=""
    if [[ -z "$run_id" || "$run_id" == "null" ]]; then
        echo ""
        return 1
    fi

    _SPRINT_RUN_ID_CACHE["$bead_id"]="$run_id"
    echo "$run_id"
}

# ─── jq dependency check ─────────────────────────────────────────
# jq is required for all JSON operations. Stub out functions if missing.
if ! command -v jq &>/dev/null; then
    sprint_require_ic() { return 1; }
    sprint_create() { echo ""; return 1; }
    sprint_find_active() { echo "[]"; }
    sprint_read_state() { echo "{}"; }
    sprint_set_artifact() { return 0; }
    sprint_record_phase_completion() { return 0; }
    sprint_claim() { return 0; }
    sprint_release() { return 0; }
    sprint_next_step() { echo "brainstorm"; }
    sprint_invalidate_caches() { return 0; }
    sprint_should_pause() { return 1; }
    sprint_advance() { return 1; }
    sprint_classify_complexity() { echo "3"; }
    sprint_budget_remaining() { echo "0"; }
    checkpoint_write() { return 0; }
    checkpoint_read() { echo "{}"; }
    return 0
fi

# ─── Sprint CRUD ────────────────────────────────────────────────────

# Default token budgets by complexity tier (billing tokens: input + output).
# Override per-sprint with: bd set-state <sprint> token_budget=N
_sprint_default_budget() {
    local complexity="${1:-3}"
    case "$complexity" in
        1) echo "50000" ;;
        2) echo "100000" ;;
        3) echo "250000" ;;
        4) echo "500000" ;;
        5|*) echo "1000000" ;;
    esac
}

# Create a sprint: ic run (required) + bead (tracking, fatal if bd available).
# Returns bead ID to stdout (for CLAVAIN_BEAD_ID).
# REQUIRES: intercore available. Bead creation failure is fatal (when bd installed).
# $1: title, $2: complexity (default 3), $3: lane name (optional)
sprint_create() {
    local title="${1:-Sprint}"
    local lane="${3:-}"

    sprint_require_ic || { echo ""; return 1; }

    # Create bead for tracking (fatal when bd is available)
    local sprint_id=""
    if command -v bd &>/dev/null; then
        sprint_id=$(bd create --title="$title" --type=epic --priority=2 2>/dev/null \
            | awk 'match($0, /[A-Za-z]+-[a-z0-9]+/) { print substr($0, RSTART, RLENGTH); exit }') || sprint_id=""
        if [[ -z "$sprint_id" ]]; then
            echo "sprint_create: bead creation failed" >&2
            echo ""
            return 1
        fi
        bd set-state "$sprint_id" "sprint=true" >/dev/null 2>&1 || true
        local status_err=""
        if ! status_err=$(bd update "$sprint_id" --status=in_progress 2>&1); then
            echo "sprint_create: failed to mark sprint epic $sprint_id in_progress (epic remains open): ${status_err:-unknown error}" >&2
            echo ""
            return 1
        fi
        # Tag with lane label if specified
        if [[ -n "$lane" ]]; then
            bd label add "$sprint_id" "lane:${lane}" >/dev/null 2>&1 || true
            # Inject lane strategic intent into bead state (rsj.1.1)
            # Agents read this via bd show/state to maintain strategic context
            local _lane_intent=""
            _lane_intent=$(ic lane status "$lane" --json 2>/dev/null | jq -r '.intent // empty' 2>/dev/null) || _lane_intent=""
            if [[ -n "$_lane_intent" ]]; then
                bd set-state "$sprint_id" "lane_intent=$_lane_intent" >/dev/null 2>&1 || true
            fi
        fi
    fi

    # Use bead ID as scope_id if available, otherwise generate a placeholder
    local scope_id="${sprint_id:-sprint-$(date +%s)}"

    # Create ic run (required — this is the state backend)
    local phases_json='["brainstorm","brainstorm-reviewed","strategized","strategy-reviewed","planned","plan-reviewed","executing","shipping","reflect","done"]'
    local complexity="${2:-3}"
    local token_budget
    token_budget=$(_sprint_default_budget "$complexity")

    # Default phase actions for kernel-driven routing (matches sprint_next_step fallback table)
    # Keys = phase where you ARE, values = command to run at that phase
    # Args is a string containing a JSON array (ic CLI expects *string, not raw array)
    # Saved names keep the former plugin name /interflux: on purpose, as in sprint.go and
    # config/agency/: sprint_next_step reads both, versions from before the rename only this one.
    local default_actions='{"brainstorm":{"command":"/interflux:flux-review","args":"[\"${artifact:brainstorm}\",\"--quality=balanced\"]","mode":"interactive"},"brainstorm-reviewed":{"command":"/clavain:strategy","mode":"interactive"},"strategized":{"command":"/interflux:flux-drive","args":"[\"${artifact:prd}\"]","mode":"interactive"},"strategy-reviewed":{"command":"/clavain:write-plan","mode":"interactive"},"planned":{"command":"/interflux:flux-drive","args":"[\"${artifact:plan}\"]","mode":"interactive"},"plan-reviewed":{"command":"/clavain:work","args":"[\"${artifact:plan}\"]","mode":"both"},"executing":{"command":"/clavain:quality-gates","mode":"interactive"},"shipping":{"command":"/clavain:reflect","mode":"interactive"}}'

    local run_id
    run_id=$(intercore_run_create "$(pwd)" "$title" "$phases_json" "$scope_id" "$complexity" "$token_budget" "$default_actions") || run_id=""

    if [[ -z "$run_id" ]]; then
        echo "sprint_create: ic run create failed" >&2
        [[ -n "$sprint_id" ]] && bd update "$sprint_id" --status=cancelled >/dev/null 2>&1 || true
        echo ""
        return 1
    fi

    # Verify ic run is at brainstorm phase
    local verify_phase
    verify_phase=$(intercore_run_phase "$run_id") || verify_phase=""
    if [[ "$verify_phase" != "brainstorm" ]]; then
        echo "sprint_create: ic run verification failed (phase=$verify_phase)" >&2
        "$INTERCORE_BIN" run cancel "$run_id" 2>/dev/null || true
        [[ -n "$sprint_id" ]] && bd update "$sprint_id" --status=cancelled >/dev/null 2>&1 || true
        echo ""
        return 1
    fi

    # Store run_id on bead AFTER verification (Amendment D)
    if [[ -n "$sprint_id" ]]; then
        bd set-state "$sprint_id" "ic_run_id=$run_id" >/dev/null 2>&1 || {
            echo "sprint_create: failed to write ic_run_id to bead" >&2
            "$INTERCORE_BIN" run cancel "$run_id" 2>/dev/null || true
            bd update "$sprint_id" --status=cancelled >/dev/null 2>&1 || true
            echo ""
            return 1
        }
        bd set-state "$sprint_id" "token_budget=$token_budget" >/dev/null 2>&1 || true
    fi

    # Load default agency specs if available
    local agency_dir="${CLAVAIN_CONFIG_DIR:-}/agency"
    if [[ -d "$agency_dir" ]]; then
        if ! intercore_agency_load "$run_id" "$agency_dir" >/dev/null 2>&1; then
            echo "warning: agency spec load failed for run $run_id (non-blocking)" >&2
        fi
    fi

    # Cache the run ID for this session
    _SPRINT_RUN_ID_CACHE["$scope_id"]="$run_id"

    echo "$sprint_id"
}

# ─── Sprint Discovery ──────────────────────────────────────────────

# Find active sprint runs. Output: JSON array [{id, title, phase, run_id}] or "[]"
# REQUIRES: intercore available.
sprint_find_active() {
    # Fast-fail via sprint-level cache: avoids subprocess if ic already known unavailable
    if [[ "$_SPRINT_IC_AVAILABLE" == "no" ]]; then echo "[]"; return 0; fi

    local runs_json
    runs_json=$(intercore_run_list "--active") || {
        _SPRINT_IC_AVAILABLE="no"
        echo "[]"
        return 0
    }

    # Fast exit: empty or trivially-empty JSON avoids jq subprocess entirely
    if [[ -z "$runs_json" || "$runs_json" == "[]" || "$runs_json" == "null" ]]; then
        echo "[]"
        return 0
    fi

    # Single jq pass: extract all fields and build result array at once.
    # Items missing scope_id are filtered out; items missing goal get empty title
    # (patched below via bd show). This replaces O(N) subprocess calls with 1.
    local results
    results=$(echo "$runs_json" | jq -c '
        [limit(100; .[]) | select(.scope_id != null and .scope_id != "") |
         {id: .scope_id, title: (.goal // ""), phase: (.phase // ""), run_id: (.id // "")}]
    ' 2>/dev/null) || { echo "[]"; return 0; }

    [[ -z "$results" || "$results" == "[]" || "$results" == "null" ]] && { echo "[]"; return 0; }

    # Patch empty titles via bd show (rare — only when goal is missing).
    # Check with bash string match first to avoid jq subprocess when no titles are empty.
    if [[ "$results" == *'"title":""'* ]]; then
        local count
        count=$(echo "$results" | jq 'length' 2>/dev/null) || count=0
        local i=0
        while [[ $i -lt $count ]]; do
            local title
            title=$(echo "$results" | jq -r ".[$i].title" 2>/dev/null)
            if [[ -z "$title" ]]; then
                local scope_id
                scope_id=$(echo "$results" | jq -r ".[$i].id" 2>/dev/null)
                title=$(bd show "$scope_id" 2>/dev/null | head -1 | sed 's/^[^·]*· //' | sed 's/ *\[.*$//' 2>/dev/null) || title="Untitled"
                results=$(echo "$results" | jq --argjson idx "$i" --arg t "$title" '.[$idx].title = $t')
            fi
            i=$((i + 1))
        done
    fi

    echo "$results"
}

# ─── Sprint State ──────────────────────────────────────────────────

# Read all sprint state fields at once. Output: JSON object.
# REQUIRES: intercore available + run ID cached.
sprint_read_state() {
    local sprint_id="$1"
    [[ -z "$sprint_id" ]] && { echo "{}"; return 0; }

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || { echo "{}"; return 0; }

    local run_json
    run_json=$(intercore_run_status "$run_id") || { echo "{}"; return 0; }

    # Single jq call to extract all fields from run_json (was 4 separate calls)
    local _run_fields
    _run_fields=$(echo "$run_json" | jq -r '
        [(.phase // ""), (.complexity // 3 | tostring), (.auto_advance // true | tostring), (.token_budget // 0 | tostring)]
        | join("\t")' 2>/dev/null) || _run_fields=""
    local phase complexity auto_advance token_budget
    IFS=$'\t' read -r phase complexity auto_advance token_budget <<< "$_run_fields"
    phase="${phase:-}"
    complexity="${complexity:-3}"
    auto_advance="${auto_advance:-true}"
    token_budget="${token_budget:-0}"

    # Canonical one-shot Observe call: `ic situation snapshot --run=<id>`
    # (runs/dispatches/queue/budget/events). It does NOT yet project the
    # artifacts map or phase-advance history sprint_status needs, so those
    # stay as targeted queries below — see sylveste-owjn.2.1 (C1).
    # Launch 3 independent ic queries in parallel (artifacts, events, agents, tokens)
    local _tmp_dir
    _tmp_dir=$(mktemp -d) || { echo "{}"; return 0; }

    # Artifact list
    "$INTERCORE_BIN" run artifact list "$run_id" --json >"$_tmp_dir/artifacts" 2>/dev/null &
    local _pid_art=$!

    # Events
    "$INTERCORE_BIN" run events "$run_id" --json >"$_tmp_dir/events" 2>/dev/null &
    local _pid_evt=$!

    # Agent list (via wrapper that checks intercore_available — already cached)
    intercore_run_agent_list "$run_id" >"$_tmp_dir/agents" 2>/dev/null &
    local _pid_agt=$!

    # Tokens
    "$INTERCORE_BIN" run tokens "$run_id" --json >"$_tmp_dir/tokens" 2>/dev/null &
    local _pid_tok=$!

    # Wait for all
    wait "$_pid_art" "$_pid_evt" "$_pid_agt" "$_pid_tok" 2>/dev/null

    # Process artifacts
    local artifacts="{}"
    local artifact_json
    artifact_json=$(<"$_tmp_dir/artifacts") 2>/dev/null || artifact_json="[]"
    if [[ -n "$artifact_json" && "$artifact_json" != "[]" ]]; then
        artifacts=$(echo "$artifact_json" | jq '[.[] | {(.type): .path}] | add // {}' 2>/dev/null) || artifacts="{}"
    fi

    # Process phase history (Amendment E: correct field names)
    local history="{}"
    local events_json
    events_json=$(<"$_tmp_dir/events") 2>/dev/null || events_json=""
    if [[ -n "$events_json" ]]; then
        history=$(echo "$events_json" | jq '
            [.[] | select(.event_type == "advance") |
             {((.to_phase // "") + "_at"): (.created_at | if type == "number" then todate else (. // "") end)}] | add // {}' 2>/dev/null) || history="{}"
    fi

    # Process active session (agent tracking)
    local active_session=""
    local agents_json
    agents_json=$(<"$_tmp_dir/agents") 2>/dev/null || agents_json="[]"
    if [[ -n "$agents_json" && "$agents_json" != "[]" ]]; then
        active_session=$(echo "$agents_json" | jq -r '[.[] | select(.status == "active")] | .[0].name // ""' 2>/dev/null) || active_session=""
    fi

    # Process tokens
    local tokens_spent="0"
    local token_agg
    token_agg=$(<"$_tmp_dir/tokens") 2>/dev/null || token_agg=""
    if [[ -n "$token_agg" ]]; then
        tokens_spent=$(echo "$token_agg" | jq -r '(.input_tokens // 0) + (.output_tokens // 0)' 2>/dev/null) || tokens_spent="0"
    fi

    rm -rf "$_tmp_dir" 2>/dev/null

    jq -n -c \
        --arg id "$sprint_id" \
        --arg phase "$phase" \
        --argjson artifacts "$artifacts" \
        --argjson history "$history" \
        --arg complexity "$complexity" \
        --arg auto_advance "$auto_advance" \
        --arg active_session "$active_session" \
        --arg token_budget "$token_budget" \
        --arg tokens_spent "$tokens_spent" \
        '{id: $id, phase: $phase, artifacts: $artifacts, history: $history,
          complexity: $complexity, auto_advance: $auto_advance, active_session: $active_session,
          token_budget: ($token_budget | tonumber), tokens_spent: ($tokens_spent | tonumber)}'
}

# Record an artifact for the current phase.
sprint_set_artifact() {
    local sprint_id="$1"
    local artifact_type="$2"
    local artifact_path="$3"
    [[ -z "$sprint_id" || -z "$artifact_type" || -z "$artifact_path" ]] && return 0

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 0

    local phase
    phase=$(intercore_run_phase "$run_id") || phase="unknown"
    intercore_run_artifact_add "$run_id" "$phase" "$artifact_path" "$artifact_type" >/dev/null 2>&1 || true
}

# Publish an interface contract for the current sprint.
# Creates a contract artifact (type=contract) and optionally reserves a write_set
# coordination lock for the declared file patterns.
#
# Contract file format (JSON):
#   {
#     "name": "ast-interface",
#     "version": 1,
#     "owner": "<agent-name>",
#     "patterns": ["src/ast/*.py", "src/ast/types.ts"],
#     "schema": { ... },           # optional: typed interface declaration
#     "dependencies": ["other-contract-name"],  # optional
#     "description": "AST node types for parser/interpreter interface"
#   }
#
# Args: $1=sprint_id, $2=contract_file_path
#       $3=scope (optional, defaults to project name)
#       $4=owner (optional, defaults to CLAUDE_SESSION_ID)
# Returns: 0 on success, 1 on failure (fail-safe: never blocks sprint)
sprint_publish_contract() {
    local sprint_id="$1"
    local contract_path="$2"
    local scope="${3:-}"
    local owner="${4:-${CLAUDE_SESSION_ID:-unknown}}"
    [[ -z "$sprint_id" || -z "$contract_path" ]] && return 0
    [[ ! -f "$contract_path" ]] && return 0

    # Record as contract artifact
    sprint_set_artifact "$sprint_id" "contract" "$contract_path"

    # Extract contract metadata
    if intercore_available && command -v jq &>/dev/null; then
        local patterns_json contract_name contract_version
        patterns_json=$(jq -r '.patterns // [] | join(",")' "$contract_path" 2>/dev/null) || return 0
        [[ -z "$patterns_json" || "$patterns_json" == "" ]] && return 0

        contract_name=$(jq -r '.name // "unnamed"' "$contract_path" 2>/dev/null) || contract_name="unnamed"
        contract_version=$(jq -r '.version // 1' "$contract_path" 2>/dev/null) || contract_version="1"

        if [[ -z "$scope" ]]; then
            scope=$(basename "$(git rev-parse --show-toplevel 2>/dev/null)" 2>/dev/null) || scope="default"
        fi

        # Reserve write_set for each pattern (non-exclusive — contracts are shared declarations)
        local IFS=','
        for pattern in $patterns_json; do
            [[ -z "$pattern" ]] && continue
            "$INTERCORE_BIN" coordination reserve \
                --owner="$owner" \
                --scope="$scope" \
                --pattern="$pattern" \
                --type=write_set \
                --reason="contract:${contract_name}:v${contract_version}" \
                --exclusive=false \
                2>/dev/null || true
        done

        # Notify dependents on revision (version > 1) via Intermute
        if [[ "$contract_version" -gt 1 ]] 2>/dev/null; then
            _sprint_notify_contract_revised "$contract_name" "$contract_version" "$scope" "$owner" "$contract_path"
        fi
    fi

    return 0
}

# Internal: send contract-revised notification via Intermute.
# Fail-safe — never blocks sprint on notification failure.
_sprint_notify_contract_revised() {
    local contract_name="$1"
    local contract_version="$2"
    local scope="$3"
    local owner="$4"
    local contract_path="$5"

    local intermute_url="${INTERMUTE_URL:-http://127.0.0.1:7338}"

    # Check Intermute is reachable (1s timeout)
    curl -sf --connect-timeout 1 --max-time 1 "${intermute_url}/health" >/dev/null 2>&1 || return 0

    # Extract dependency list to target dependents
    local dependents
    dependents=$(jq -r '.dependencies // [] | join(",")' "$contract_path" 2>/dev/null) || dependents=""

    # Broadcast contract-revised event
    curl -sf --connect-timeout 2 --max-time 3 -X POST "${intermute_url}/api/messages" \
        -H 'Content-Type: application/json' \
        -d "$(jq -n \
            --arg id "contract-revised:${contract_name}:v${contract_version}" \
            --arg project "$scope" \
            --arg from "$owner" \
            --arg name "$contract_name" \
            --arg version "$contract_version" \
            '{
                id: $id,
                project: $project,
                from: $from,
                to: ["*"],
                subject: ("[contract-revised] " + $name + " v" + $version),
                topic: "contract-revised",
                body: ("Contract " + $name + " revised to v" + $version + ". Dependents should re-read and adjust.")
            }')" 2>/dev/null || true

    return 0
}

# Query active interface contracts for a sprint.
# Returns JSON array of contract artifacts with coordination lock status.
# Args: $1=sprint_id, $2=scope (optional)
# Output: JSON array to stdout; empty array on failure
sprint_query_contracts() {
    local sprint_id="$1"
    local scope="${2:-}"
    [[ -z "$sprint_id" ]] && echo "[]" && return 0

    if ! intercore_available || ! command -v jq &>/dev/null; then
        echo "[]"
        return 0
    fi

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || { echo "[]"; return 0; }

    # Get all contract artifacts for this run
    local artifacts
    artifacts=$("$INTERCORE_BIN" run artifact list "$run_id" 2>/dev/null) || { echo "[]"; return 0; }

    # Filter to type=contract and enrich with coordination lock info
    if [[ -z "$scope" ]]; then
        scope=$(basename "$(git rev-parse --show-toplevel 2>/dev/null)" 2>/dev/null) || scope="default"
    fi

    local locks
    locks=$("$INTERCORE_BIN" coordination list --scope="$scope" --type=write_set --active 2>/dev/null) || locks="[]"

    echo "$artifacts" | jq --argjson locks "$locks" '
        [.[] | select(.type == "contract")] |
        map(. + {
            locks: ($locks | [.[] | select(.reason | startswith("contract:"))])
        })
    ' 2>/dev/null || echo "[]"
}

# Check if a contract has been revised since a given version.
# Used by dependents before building against a contract to detect TOCTOU.
# Args: $1=sprint_id, $2=contract_name, $3=expected_version
# Returns: 0 if safe (no revision), 1 if revised (version mismatch)
# Output: current version to stdout
sprint_check_contract_conflict() {
    local sprint_id="$1"
    local contract_name="$2"
    local expected_version="$3"
    [[ -z "$sprint_id" || -z "$contract_name" || -z "$expected_version" ]] && return 0

    if ! intercore_available || ! command -v jq &>/dev/null; then
        return 0  # Can't check — assume safe (fail-open for convention phase)
    fi

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 0

    # Get latest contract artifact and extract version from content
    local artifacts current_version
    artifacts=$("$INTERCORE_BIN" run artifact list "$run_id" 2>/dev/null) || return 0

    # Find the contract artifact by path containing the contract name
    local contract_path
    contract_path=$(echo "$artifacts" | jq -r \
        --arg name "$contract_name" \
        '[.[] | select(.type == "contract")] | last | .path // ""' 2>/dev/null) || return 0
    [[ -z "$contract_path" || ! -f "$contract_path" ]] && return 0

    current_version=$(jq -r '.version // 1' "$contract_path" 2>/dev/null) || return 0
    echo "$current_version"

    if [[ "$current_version" != "$expected_version" ]]; then
        return 1  # Contract was revised
    fi
    return 0
}

# Record phase completion. With ic, events are auto-recorded.
# Just invalidates discovery caches.
sprint_record_phase_completion() {
    local sprint_id="$1"
    local phase="$2"
    [[ -z "$sprint_id" || -z "$phase" ]] && return 0
    sprint_invalidate_caches
}

# ─── Token Budget ──────────────────────────────────────────────────

# Estimated billing tokens per phase (used when interstat actuals unavailable).
_sprint_phase_cost_estimate() {
    local phase="${1:-}"

    # Stage 3: read calibration file if available (written by calibrate-phase-costs)
    local cal_file="${SPRINT_LIB_PROJECT_DIR:-.}/.clavain/phase-cost-calibration.json"
    if [[ -f "$cal_file" ]]; then
        local cal_val
        cal_val=$(jq -r --arg p "$phase" '
            .phases[$p] // empty |
            select(.runs >= 3) |
            (.input_tokens + .output_tokens) |
            select(. > 0)
        ' "$cal_file" 2>/dev/null) || cal_val=""
        if [[ -n "$cal_val" && "$cal_val" != "null" ]]; then
            echo "$cal_val"
            return 0
        fi
    fi

    # Stage 4: hardcoded defaults (fallback when no calibration data)
    case "$phase" in
        brainstorm)          echo "30000" ;;
        brainstorm-reviewed) echo "15000" ;;
        strategized)         echo "25000" ;;
        planned)             echo "35000" ;;
        plan-reviewed)       echo "50000" ;;
        executing)           echo "150000" ;;
        shipping)            echo "100000" ;;
        reflect)             echo "10000" ;;
        done)                echo "5000" ;;
        *)                   echo "30000" ;;
    esac
}

# Write token usage for a completed phase to intercore state.
# Tries interstat for actual data first, falls back to estimates.
# Amendment G: uses ic state set (not dispatch create/update which don't exist).
sprint_record_phase_tokens() {
    local sprint_id="$1" phase="$2"
    [[ -z "$sprint_id" || -z "$phase" ]] && return 0

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 0

    # Read cumulative cursor from previous phase (0 if first phase)
    local prev_cursor
    prev_cursor=$(intercore_state_get "token_cursor" "$run_id" 2>/dev/null) || prev_cursor="0"
    [[ -z "$prev_cursor" || "$prev_cursor" == "null" ]] && prev_cursor="0"
    [[ "$prev_cursor" =~ ^[0-9]+$ ]] || prev_cursor="0"

    # Try actual data from interstat (session-scoped cumulative billing tokens)
    local cumulative_tokens=""
    if command -v sqlite3 &>/dev/null; then
        local db_path="${HOME}/.claude/interstat/metrics.db"
        if [[ -f "$db_path" ]]; then
            cumulative_tokens=$(sqlite3 "$db_path" \
                "SELECT COALESCE(SUM(COALESCE(input_tokens,0) + COALESCE(output_tokens,0)), 0) FROM agent_runs WHERE session_id='${CLAUDE_SESSION_ID:-none}'" 2>/dev/null) || cumulative_tokens=""
        fi
    fi

    local in_tokens out_tokens
    if [[ -n "$cumulative_tokens" && "$cumulative_tokens" != "0" ]]; then
        # Delta = current cumulative - previous cursor
        local delta=$(( cumulative_tokens - prev_cursor ))
        [[ $delta -lt 0 ]] && delta=0
        in_tokens=$(( delta * 60 / 100 ))
        out_tokens=$(( delta - in_tokens ))
        # Save new cursor for next phase
        intercore_state_set "token_cursor" "$run_id" "$cumulative_tokens" 2>/dev/null || true
    else
        local estimate
        estimate=$(_sprint_phase_cost_estimate "$phase")
        in_tokens=$(( estimate * 60 / 100 ))
        out_tokens=$(( estimate - in_tokens ))
        # Advance cursor by estimate so fallback doesn't re-count
        local new_cursor=$(( prev_cursor + estimate ))
        intercore_state_set "token_cursor" "$run_id" "$new_cursor" 2>/dev/null || true
    fi

    # Record phase tokens via ic state (keyed by run_id + phase)
    local existing_tokens
    existing_tokens=$(intercore_state_get "phase_tokens" "$run_id" 2>/dev/null) || existing_tokens="{}"
    [[ -z "$existing_tokens" ]] && existing_tokens="{}"
    local updated
    updated=$(echo "$existing_tokens" | jq \
        --arg phase "$phase" \
        --argjson in_tok "$in_tokens" \
        --argjson out_tok "$out_tokens" \
        '.[$phase] = {input_tokens: $in_tok, output_tokens: $out_tok}' 2>/dev/null) || updated="$existing_tokens"
    intercore_state_set "phase_tokens" "$run_id" "$updated" 2>/dev/null || true
}

# Get remaining token budget for a sprint.
# Output: integer (0 if no budget set or beads-only without budget)
sprint_budget_remaining() {
    local sprint_id="$1"
    [[ -z "$sprint_id" ]] && { echo "0"; return 0; }

    local state
    state=$(sprint_read_state "$sprint_id") || { echo "0"; return 0; }

    local budget spent
    budget=$(echo "$state" | jq -r '.token_budget // 0' 2>/dev/null) || budget="0"
    spent=$(echo "$state" | jq -r '.tokens_spent // 0' 2>/dev/null) || spent="0"
    [[ "$budget" == "0" || "$budget" == "null" ]] && { echo "0"; return 0; }

    local remaining=$(( budget - spent ))
    [[ $remaining -lt 0 ]] && remaining=0
    echo "$remaining"
}

# ─── Per-Stage Budget (C1: Agency Spec) ──────────────────────────────

# Get total budget for a sprint (reads token_budget from sprint state).
sprint_budget_total() {
    local sprint_id="$1"
    [[ -z "$sprint_id" ]] && { echo "0"; return 0; }
    local state
    state=$(sprint_read_state "$sprint_id") || { echo "0"; return 0; }
    local budget
    budget=$(echo "$state" | jq -r '.token_budget // 0' 2>/dev/null) || budget="0"
    [[ "$budget" == "null" || -z "$budget" ]] && budget="0"
    echo "$budget"
}

# Private: sum allocations for all 5 stages (for overallocation cap).
_sprint_sum_all_stage_allocations() {
    _sprint_ensure_spec
    local sprint_id="$1"
    local total_budget
    total_budget=$(sprint_budget_total "$sprint_id")
    [[ "$total_budget" == "0" || -z "$total_budget" ]] && { echo "0"; return 0; }
    local sum=0
    local stage
    for stage in discover design build ship reflect; do
        local stage_json share min_tokens alloc
        stage_json=$(spec_get_budget "$stage" 2>/dev/null) || continue
        share=$(echo "$stage_json" | jq -r '.share // 20' 2>/dev/null)
        min_tokens=$(echo "$stage_json" | jq -r '.min_tokens // 1000' 2>/dev/null)
        [[ "$share" =~ ^[0-9]+$ ]] || share=20
        [[ "$min_tokens" =~ ^[0-9]+$ ]] || min_tokens=1000
        alloc=$(( total_budget * share / 100 ))
        [[ $alloc -lt $min_tokens ]] && alloc=$min_tokens
        sum=$(( sum + alloc ))
    done
    echo "$sum"
}

# Get allocated budget for a stage.
sprint_budget_stage() {
    _sprint_ensure_spec
    local sprint_id="$1" stage="$2"
    [[ -z "$sprint_id" || -z "$stage" ]] && { echo "0"; return 0; }
    local total_budget
    total_budget=$(sprint_budget_total "$sprint_id") || { echo "0"; return 0; }
    [[ "$total_budget" == "0" || -z "$total_budget" ]] && { echo "0"; return 0; }

    # Without spec, return total budget (no per-stage breakdown)
    if ! spec_available; then
        echo "$total_budget"
        return 0
    fi

    local stage_budget_json
    stage_budget_json=$(spec_get_budget "$stage") || { echo "$total_budget"; return 0; }
    local share min_tokens
    share=$(echo "$stage_budget_json" | jq -r '.share // 20' 2>/dev/null)
    min_tokens=$(echo "$stage_budget_json" | jq -r '.min_tokens // 1000' 2>/dev/null)

    # Guard non-numeric values
    [[ "$share" =~ ^[0-9]+$ ]] || share=20
    [[ "$min_tokens" =~ ^[0-9]+$ ]] || min_tokens=1000

    local allocated
    allocated=$(( total_budget * share / 100 ))
    [[ $allocated -lt $min_tokens ]] && allocated=$min_tokens

    # Cap: if all stages' min_tokens push total above budget, scale down
    local uncapped_sum
    uncapped_sum=$(_sprint_sum_all_stage_allocations "$sprint_id")
    if [[ $uncapped_sum -gt $total_budget && $uncapped_sum -gt 0 ]]; then
        allocated=$(( allocated * total_budget / uncapped_sum ))
    fi

    echo "$allocated"
}

# Sum tokens spent across all phases belonging to a stage.
sprint_stage_tokens_spent() {
    local sprint_id="$1" stage="$2"
    [[ -z "$sprint_id" || -z "$stage" ]] && { echo "0"; return 0; }
    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || { echo "0"; return 0; }
    local phase_tokens_json
    phase_tokens_json=$(intercore_state_get "phase_tokens" "$run_id" 2>/dev/null) || phase_tokens_json="{}"
    [[ -z "$phase_tokens_json" ]] && phase_tokens_json="{}"
    local total=0
    local phase
    while IFS= read -r phase; do
        [[ -z "$phase" ]] && continue
        local phase_stage
        phase_stage=$(_sprint_phase_to_stage "$phase")
        if [[ "$phase_stage" == "$stage" ]]; then
            local phase_total
            phase_total=$(echo "$phase_tokens_json" | jq -r \
                --arg p "$phase" '(.[($p)].input_tokens // 0) + (.[($p)].output_tokens // 0)' 2>/dev/null) || phase_total=0
            [[ "$phase_total" =~ ^[0-9]+$ ]] || phase_total=0
            total=$(( total + phase_total ))
        fi
    done <<< "$(echo "$phase_tokens_json" | jq -r 'keys[]' 2>/dev/null)"
    echo "$total"
}

# Get remaining budget for a stage.
sprint_budget_stage_remaining() {
    local sprint_id="$1" stage="$2"
    [[ -z "$sprint_id" || -z "$stage" ]] && { echo "0"; return 0; }
    local allocated spent remaining
    allocated=$(sprint_budget_stage "$sprint_id" "$stage")
    spent=$(sprint_stage_tokens_spent "$sprint_id" "$stage")
    [[ "$allocated" =~ ^[0-9]+$ ]] || allocated=0
    [[ "$spent" =~ ^[0-9]+$ ]] || spent=0
    remaining=$(( allocated - spent ))
    [[ $remaining -lt 0 ]] && remaining=0
    echo "$remaining"
}

# Check and warn if stage budget exceeded. Returns 1 if exceeded.
sprint_budget_stage_check() {
    local sprint_id="$1" stage="$2"
    [[ -z "$sprint_id" || -z "$stage" ]] && return 0
    local remaining
    remaining=$(sprint_budget_stage_remaining "$sprint_id" "$stage")
    if [[ "$remaining" -le 0 ]]; then
        log_warn "stage budget depleted" stage="$stage" sprint_id="$sprint_id"
        echo "budget_exceeded|$stage|stage budget depleted" >&2
        return 1
    fi
    return 0
}

# ─── Session Claim ─────────────────────────────────────────────────

# Claim a sprint for this session. Returns 0 if claimed, 1 if conflict.
# REQUIRES: intercore available.
# CORRECTNESS: Serialized via intercore_lock to prevent TOCTOU race.
sprint_claim() {
    local sprint_id="$1"
    local session_id="$2"
    [[ -z "$sprint_id" || -z "$session_id" ]] && return 0

    sprint_require_ic || return 1

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || {
        echo "sprint_claim: no ic run found for $sprint_id" >&2
        return 1
    }

    intercore_lock "sprint-claim" "$sprint_id" "500ms" || return 1

    local agents_json
    agents_json=$(intercore_run_agent_list "$run_id") || agents_json="[]"
    local active_agents
    active_agents=$(echo "$agents_json" | jq '[.[] | select(.status == "active" and .agent_type == "session")]')
    local active_count
    active_count=$(echo "$active_agents" | jq 'length')

    if [[ "$active_count" -gt 0 ]]; then
        local existing_name
        existing_name=$(echo "$active_agents" | jq -r '.[0].name // "unknown"')
        if [[ "$existing_name" == "$session_id" ]]; then
            intercore_unlock "sprint-claim" "$sprint_id"
            return 0  # Already claimed by us
        fi
        local created_at_str now_epoch created_at age_minutes
        created_at_str=$(echo "$active_agents" | jq -r '.[0].created_at // 0')
        # ic emits created_at as epoch seconds. ISO strings are still accepted:
        # GNU date -d with BSD date -j -u -f fallback (macOS has no -d);
        # fractional seconds and Z/+00:00 suffixes normalized first.
        if [[ "$created_at_str" =~ ^[0-9]+$ ]]; then
            created_at="$created_at_str"
        else
            created_at=$(date -d "$created_at_str" +%s 2>/dev/null) || created_at=""
        fi
        if [[ -z "$created_at" ]]; then
            local _created_norm="${created_at_str%%.*}"
            _created_norm="${_created_norm%+00:00}"
            _created_norm="${_created_norm%Z}"
            created_at=$(date -j -u -f "%Y-%m-%dT%H:%M:%S" "$_created_norm" +%s 2>/dev/null) || created_at=0
        fi
        now_epoch=$(date +%s)
        age_minutes=$(( (now_epoch - created_at) / 60 ))
        if [[ $age_minutes -lt 60 ]]; then
            log_warn "sprint claim conflict" sprint_id="$sprint_id" existing_session="${existing_name:0:8}" age_minutes="$age_minutes"
            intercore_unlock "sprint-claim" "$sprint_id"
            return 1
        fi
        local old_agent_id
        old_agent_id=$(echo "$active_agents" | jq -r '.[0].id')
        intercore_run_agent_update "$old_agent_id" "failed" >/dev/null 2>&1 || true
    fi

    if ! intercore_run_agent_add "$run_id" "session" "$session_id" >/dev/null 2>&1; then
        echo "sprint_claim: failed to register session agent for $sprint_id" >&2
        intercore_unlock "sprint-claim" "$sprint_id"
        return 1
    fi
    intercore_unlock "sprint-claim" "$sprint_id"
    # Also set bd claim for cross-session visibility (soft — intercore lock is authoritative)
    bead_claim "$sprint_id" "$session_id" --soft || true
    return 0
}

# Release sprint claim.
sprint_release() {
    local sprint_id="$1"
    [[ -z "$sprint_id" ]] && return 0

    # Release bd claim (keep-status: sprint manages its own status lifecycle)
    bead_release "$sprint_id" --keep-status || true

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 0

    local agents_json agent_ids
    agents_json=$(intercore_run_agent_list "$run_id") || agents_json="[]"
    agent_ids=$(echo "$agents_json" | jq -r '.[] | select(.status == "active" and .agent_type == "session") | .id' 2>/dev/null) || agent_ids=""
    while read -r agent_id; do
        [[ -z "$agent_id" ]] && continue
        intercore_run_agent_update "$agent_id" "completed" >/dev/null 2>&1 || true
    done <<< "$agent_ids"
}

# ─── Agent Tracking ──────────────────────────────────────────────

# Track an agent dispatch against the current sprint run.
sprint_track_agent() {
    local sprint_id="$1"
    local agent_name="$2"
    local agent_type="${3:-claude}"
    local dispatch_id="${4:-}"
    [[ -z "$sprint_id" || -z "$agent_name" ]] && return 0

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 0
    intercore_run_agent_add "$run_id" "$agent_type" "$agent_name" "$dispatch_id"
}

# Mark an agent as completed.
# Args: $1=agent_id, $2=status (default "completed")
sprint_complete_agent() {
    local agent_id="$1"
    local status="${2:-completed}"

    [[ -z "$agent_id" ]] && return 0

    if intercore_available; then
        intercore_run_agent_update "$agent_id" "$status" >/dev/null 2>&1 || true
    fi
}

# ─── Gate Wrapper ──────────────────────────────────────────────────

# Map sprint phase names to macro-stage names.
_sprint_phase_to_stage() {
    case "$1" in
        brainstorm) echo "discover" ;;
        brainstorm-reviewed|strategized|planned|plan-reviewed) echo "design" ;;
        executing) echo "build" ;;
        shipping) echo "ship" ;;
        reflect) echo "reflect" ;;
        done) echo "done" ;;
        *) echo "unknown" ;;
    esac
}

# Evaluate spec-defined gates for a stage.
# Args: $1=gates_json, $2=bead_id, $3=target_phase, $4=artifact_path, $5=mode (enforce|shadow)
# Returns: 0 if all pass, 1 if any fail (in enforce mode)
_sprint_evaluate_spec_gates() {
    local gates_json="$1" bead_id="$2" target_phase="$3" artifact_path="$4" mode="$5"
    local any_failed=0

    local gate_names
    gate_names=$(echo "$gates_json" | jq -r 'keys[]' 2>/dev/null) || return 0

    while IFS= read -r gate_name; do
        [[ -z "$gate_name" ]] && continue

        local gate
        gate=$(echo "$gates_json" | jq -c --arg g "$gate_name" '.[$g]' 2>/dev/null) || continue

        # Skip disabled gates
        local disabled
        disabled=$(echo "$gate" | jq -r '.disabled // false' 2>/dev/null) || disabled="false"
        [[ "$disabled" == "true" ]] && continue

        local gate_type
        gate_type=$(echo "$gate" | jq -r '.type // ""' 2>/dev/null) || gate_type=""

        local passed=true
        case "$gate_type" in
            artifact_reviewed)
                local artifact_name min_agents
                artifact_name=$(echo "$gate" | jq -r '.artifact // ""' 2>/dev/null) || artifact_name=""
                min_agents=$(echo "$gate" | jq -r '.min_agents // 1' 2>/dev/null) || min_agents=1
                [[ "$min_agents" =~ ^[0-9]+$ ]] || min_agents=1

                # Check if artifact exists in sprint state
                local artifacts
                artifacts=$(bd state "$bead_id" sprint_artifacts 2>/dev/null) || artifacts="{}"
                local art_path
                art_path=$(echo "$artifacts" | jq -r --arg a "$artifact_name" '.[$a] // ""' 2>/dev/null) || art_path=""

                if [[ -z "$art_path" ]]; then
                    passed=false
                else
                    # Check verdict count in .clavain/verdicts/
                    local verdict_count=0
                    if [[ -d ".clavain/verdicts" ]]; then
                        verdict_count=$(ls .clavain/verdicts/*.json 2>/dev/null | wc -l) || verdict_count=0
                    fi
                    [[ $verdict_count -lt $min_agents ]] && passed=false
                fi
                ;;
            command)
                local cmd expected_exit
                cmd=$(echo "$gate" | jq -r '.command // ""' 2>/dev/null) || cmd=""
                expected_exit=$(echo "$gate" | jq -r '.exit_code // 0' 2>/dev/null) || expected_exit=0
                [[ "$expected_exit" =~ ^[0-9]+$ ]] || expected_exit=0

                if [[ -n "$cmd" ]]; then
                    # SECURITY: command comes from agency-spec.yaml (admin-controlled config).
                    # eval is required to support shell features in gate commands (pipes, var expansion).
                    # Project overrides at .clavain/agency-spec.yaml are trusted — same trust level as Makefiles.
                    local actual_exit
                    eval "$cmd" >/dev/null 2>&1
                    actual_exit=$?
                    [[ $actual_exit -ne $expected_exit ]] && passed=false
                fi
                ;;
            phase_completed)
                local required_phase
                required_phase=$(echo "$gate" | jq -r '.phase // ""' 2>/dev/null) || required_phase=""
                if [[ -n "$required_phase" && -n "$bead_id" ]]; then
                    local run_id
                    run_id=$(_sprint_resolve_run_id "$bead_id") || run_id=""
                    if [[ -n "$run_id" ]]; then
                        local events
                        events=$("$INTERCORE_BIN" run events "$run_id" --json 2>/dev/null) || events="[]"
                        local phase_reached
                        phase_reached=$(echo "$events" | jq --arg p "$required_phase" \
                            '[.[] | select(.event_type == "advance" and .to_phase == $p)] | length > 0' 2>/dev/null) || phase_reached="false"
                        [[ "$phase_reached" != "true" ]] && passed=false
                    fi
                fi
                ;;
            verdict_clean)
                local max_attention
                max_attention=$(echo "$gate" | jq -r '.max_needs_attention // 0' 2>/dev/null) || max_attention=0
                [[ "$max_attention" =~ ^[0-9]+$ ]] || max_attention=0
                if [[ -d ".clavain/verdicts" ]]; then
                    local attention_count=0
                    local verdict_file
                    for verdict_file in .clavain/verdicts/*.json; do
                        [[ -f "$verdict_file" ]] || continue
                        local status
                        status=$(jq -r '.status // "CLEAN"' "$verdict_file" 2>/dev/null) || status="CLEAN"
                        [[ "$status" == "NEEDS_ATTENTION" ]] && attention_count=$((attention_count + 1))
                    done
                    [[ $attention_count -gt $max_attention ]] && passed=false
                fi
                ;;
            *)
                # Unknown gate type — log and skip (fail-open)
                echo "spec: unknown gate type '$gate_type' for gate '$gate_name'" >&2
                continue
                ;;
        esac

        if [[ "$passed" != "true" ]]; then
            if [[ "$mode" == "shadow" ]]; then
                echo "spec: gate '$gate_name' ($gate_type) would block at $target_phase [shadow mode]" >&2
            else
                echo "spec: gate '$gate_name' ($gate_type) blocked at $target_phase" >&2
                any_failed=1
            fi
        fi
    done <<< "$gate_names"

    return $any_failed
}

# Gate enforcement. Returns 0 if gate passes, 1 if blocked.
# ic gates are mandatory precondition; spec gates are additive.
enforce_gate() {
    _sprint_ensure_spec
    local bead_id="$1"
    local target_phase="$2"
    local artifact_path="${3:-}"

    # Check gate mode from agency spec
    local gate_mode
    gate_mode=$(spec_get_default "gate_mode") || gate_mode="enforce"
    [[ "$gate_mode" == "off" ]] && return 0

    # Map the target phase to a stage up front so the no-run-id path below can
    # decide its fail DIRECTION by safety class.
    local stage
    stage=$(_sprint_phase_to_stage "$target_phase")

    # Safety-critical stages gate code that can advance toward ship: design
    # (plan must be reviewed) and ship (code must be reviewed + tested). These
    # mirror degraded-modes.yaml's critical subsystems (review-fleet, test-suite).
    local is_safety_stage=0
    case "$stage" in
        design|ship) is_safety_stage=1 ;;
    esac

    # ALWAYS run ic gate check first (existing invariant — never bypassed)
    local run_id
    run_id=$(_sprint_resolve_run_id "$bead_id") || {
        # No ic run for this bead. Fail DIRECTION depends on stage safety class
        # (degraded-modes as an active breaker). Safety stages
        # fail CLOSED — a missing kernel run means we cannot prove review/tests
        # ran, so block rather than wave code through. The escape hatch is an
        # explicit, logged CLAVAIN_SKIP_GATE=<reason>. Non-safety stages stay
        # permissive so kernel-absent workflows are not bricked.
        if [[ "$is_safety_stage" == "1" ]]; then
            if [[ -n "${CLAVAIN_SKIP_GATE:-}" ]]; then
                echo "spec: enforce_gate ($stage) FAIL-CLOSED override — no ic run for bead '$bead_id'; bypassed via CLAVAIN_SKIP_GATE='${CLAVAIN_SKIP_GATE}'" >&2
                return 0
            fi
            echo "spec: enforce_gate ($stage) FAILS CLOSED — no ic run for bead '$bead_id'; cannot verify review/tests ran. Create the ic run, or set CLAVAIN_SKIP_GATE='reason' to override (audited)." >&2
            return 1
        fi
        echo "spec: enforce_gate skipped — no ic run for bead '$bead_id' (non-safety stage $stage)" >&2
        return 0
    }
    if ! intercore_gate_check "$run_id"; then
        return 1  # ic gate blocked — spec gates cannot override
    fi

    # Additionally check spec-defined gates if spec loaded successfully
    if ! spec_available; then
        return 0  # No spec — ic gate passed, we're done
    fi

    local gates_json
    gates_json=$(spec_get_stage_gates "$stage") || return 0

    local has_gates
    has_gates=$(echo "$gates_json" | jq 'length > 0' 2>/dev/null) || has_gates="false"
    [[ "$has_gates" != "true" ]] && return 0

    if [[ "$gate_mode" == "shadow" ]]; then
        _sprint_evaluate_spec_gates "$gates_json" "$bead_id" "$target_phase" "$artifact_path" "shadow" || true
        return 0  # Shadow: always pass
    fi

    _sprint_evaluate_spec_gates "$gates_json" "$bead_id" "$target_phase" "$artifact_path" "enforce"
}

# ─── Auto-Advance (Phase 2) ──────────────────────────────────────

# Determine the next command for a sprint based on its current phase.
# Maps current phase → command that handles the next action.
# Phase chain lives in ic (passed at creation time). This just maps phases to commands.
_sprint_reflection_resume_step() {
    local bead_id="$1" reflection="" run_id="" artifacts=""

    run_id=$(_sprint_resolve_run_id "$bead_id" 2>/dev/null) || run_id=""
    if [[ -n "$run_id" ]] && intercore_available && command -v jq &>/dev/null; then
        artifacts=$("$INTERCORE_BIN" run artifact list "$run_id" --json 2>/dev/null) || artifacts="[]"
        reflection=$(echo "$artifacts" | jq -r '
            [.[] | select(.type == "reflection" and ((.status // "active") == "active"))]
            | last | .path // ""' 2>/dev/null) || reflection=""
    fi
    if [[ -z "$reflection" ]] && command -v bd &>/dev/null; then
        reflection=$(bd state "$bead_id" artifact_reflection 2>/dev/null) || reflection=""
        [[ "$reflection" == \(no\ * || "$reflection" == "null" ]] && reflection=""
    fi

    if [[ -n "$reflection" && -f "$reflection" ]]; then
        echo "ship"
    else
        echo "reflect"
    fi
}

sprint_next_step() {
    local phase="$1"

    # Reflection capture is intentionally non-terminal. Once its artifact is
    # local, resume at Step 10 before consulting the phase's /reflect action.
    if [[ "$phase" == "reflect" && -n "${CLAVAIN_BEAD_ID:-}" ]]; then
        _sprint_reflection_resume_step "$CLAVAIN_BEAD_ID"
        return 0
    fi

    # Query kernel for registered phase actions (if run exists)
    if [[ -n "${CLAVAIN_BEAD_ID:-}" ]]; then
        local run_id
        run_id=$(_sprint_resolve_run_id "$CLAVAIN_BEAD_ID" 2>/dev/null) || run_id=""
        if [[ -n "$run_id" ]]; then
            local actions
            actions=$(intercore_run_action_list "$run_id" "$phase" 2>/dev/null) || actions="[]"
            local count
            count=$(echo "$actions" | jq 'length' 2>/dev/null) || count=0
            if [[ "$count" -gt 0 ]]; then
                # Return the highest-priority action's command
                local cmd
                cmd=$(echo "$actions" | jq -r '.[0].command' 2>/dev/null) || cmd=""
                if [[ -n "$cmd" ]]; then
                    # Map command names to sprint step names
                    case "$cmd" in
                        /clavain:brainstorm)       echo "brainstorm" ;;
                        /clavain:strategy)         echo "strategy" ;;
                        /clavain:write-plan)       echo "write-plan" ;;
                        # /interflux: is the former name, still held by older saved sprints.
                        /pollard:flux-drive|/interflux:flux-drive)   echo "flux-drive" ;;
                        /pollard:flux-review|/interflux:flux-review) echo "flux-review" ;;
                        /clavain:work)             echo "work" ;;
                        /clavain:quality-gates)    echo "quality-gates" ;;
                        /clavain:resolve)          echo "resolve" ;;
                        /reflect|/clavain:reflect) echo "reflect" ;;
                        *)                         echo "$cmd" ;;
                    esac
                    return 0
                fi
            fi
        fi
    fi

    # Fallback: static phase→step mapping
    # Three review gates: flux-review after brainstorm, flux-drive after strategy and plan
    case "$phase" in
        brainstorm)          echo "flux-review" ;;
        brainstorm-reviewed) echo "strategy" ;;
        strategized)         echo "flux-drive" ;;
        strategy-reviewed)   echo "write-plan" ;;
        planned)             echo "flux-drive" ;;
        plan-reviewed)       echo "work" ;;
        executing)           echo "quality-gates" ;;
        shipping)            echo "reflect" ;;
        reflect)             echo "ship" ;;
        done)                echo "done" ;;
        *)                   echo "brainstorm" ;;
    esac
}

# Check if sprint should pause before advancing to target_phase.
# Returns 0 WITH STRUCTURED PAUSE REASON ON STDOUT if pause trigger found.
# Returns 1 (no output) if should continue.
sprint_should_pause() {
    local sprint_id="$1"
    local target_phase="$2"
    [[ -z "$sprint_id" || -z "$target_phase" ]] && return 1

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 1
    if ! intercore_gate_check "$run_id" 2>/dev/null; then
        echo "gate_blocked|$target_phase|Gate prerequisites not met"
        return 0
    fi
    return 1
}

# Escalate a strategic contradiction — pauses the lane and records evidence.
# Called when a sprint's plan/output contradicts the lane's strategic_intent.
# Args: $1=sprint_id $2=lane_name $3=reason (human-readable explanation)
# Returns: 0 on success, 1 on error
sprint_escalate_strategic_contradiction() {
    local sprint_id="$1"
    local lane_name="$2"
    local reason="$3"
    [[ -z "$sprint_id" || -z "$lane_name" || -z "$reason" ]] && return 1
    sprint_require_ic || return 1

    # Pause the lane via metadata
    local current_meta
    current_meta=$("$INTERCORE_BIN" lane status "$lane_name" --json 2>/dev/null | jq -r '.metadata // "{}"' 2>/dev/null) || current_meta="{}"
    local updated_meta
    updated_meta=$(echo "$current_meta" | jq \
        --arg reason "$reason" \
        --arg bead "$sprint_id" \
        --arg ts "$(date +%s)" \
        '. + {paused: "true", pause_reason: $reason, pause_bead: $bead, pause_ts: $ts}' \
        2>/dev/null) || return 1

    # Write paused state — ic lane update with metadata
    "$INTERCORE_BIN" lane update "$lane_name" --metadata="$updated_meta" 2>/dev/null || {
        # Fallback: store pause state via bd set-state on the lane's beads
        bd set-state "$sprint_id" "lane_paused=true" 2>/dev/null || true
        bd set-state "$sprint_id" "lane_pause_reason=$reason" 2>/dev/null || true
    }

    # Record Interspect evidence
    local session_id context_json
    session_id="${CLAUDE_SESSION_ID:-unknown}"
    context_json=$(jq -n \
        --arg bead "$sprint_id" \
        --arg lane "$lane_name" \
        --arg reason "$reason" \
        --arg intent "$(bd state "$sprint_id" lane_intent 2>/dev/null || echo '')" \
        '{bead:$bead, lane:$lane, reason:$reason, intent:$intent}' 2>/dev/null) || context_json="{}"

    if type -t _interspect_insert_evidence &>/dev/null; then
        _interspect_insert_evidence \
            "$session_id" "sprint" "strategic_contradiction" \
            "" "$context_json" "sprint-escalation" \
            2>/dev/null || true
    fi

    log_warn "strategic_contradiction: lane=$lane_name paused" bead="$sprint_id" reason="$reason"
    return 0
}

# Advance sprint to the next phase.
# Returns 0 on success, 1 on pause/error (structured reason on stdout).
sprint_advance() {
    local sprint_id="$1"
    local current_phase="$2"
    local artifact_path="${3:-}"
    [[ -z "$sprint_id" || -z "$current_phase" ]] && return 1

    local run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || return 1

    # Budget check (skip with CLAVAIN_SKIP_BUDGET)
    if [[ -z "${CLAVAIN_SKIP_BUDGET:-}" ]]; then
        "$INTERCORE_BIN" run budget "$run_id" 2>/dev/null
        local budget_rc=$?
        if [[ $budget_rc -eq 1 ]]; then
            local token_json spent budget_val
            token_json=$("$INTERCORE_BIN" run tokens "$run_id" --json 2>/dev/null) || token_json="{}"
            spent=$(echo "$token_json" | jq -r '(.input_tokens // 0) + (.output_tokens // 0)' 2>/dev/null) || spent="?"
            budget_val=$(intercore_run_status "$run_id" | jq -r '.token_budget // "?"' 2>/dev/null) || budget_val="?"
            echo "budget_exceeded|$current_phase|${spent}/${budget_val} billing tokens"
            return 1
        fi
    fi

    # Amendment F: handle advance result robustly
    local result
    result=$(intercore_run_advance "$run_id") || true
    local advanced
    advanced=$(echo "$result" | jq -r '.advanced // false' 2>/dev/null) || advanced="false"

    if [[ "$advanced" == "false" || "$advanced" == "null" ]]; then
        local event_type to_phase
        event_type=$(echo "$result" | jq -r '.event_type // ""' 2>/dev/null) || event_type=""
        to_phase=$(echo "$result" | jq -r '.to_phase // ""' 2>/dev/null) || to_phase=""

        case "$event_type" in
            block)
                echo "gate_blocked|$to_phase|Gate prerequisites not met"
                ;;
            pause)
                echo "manual_pause|$to_phase|auto_advance=false"
                ;;
            *)
                if [[ -z "$event_type" ]]; then
                    log_warn "sprint_advance: unexpected result from ic run advance" result="${result:-<empty>}" run_id="$run_id"
                fi
                local actual_phase
                actual_phase=$(intercore_run_phase "$run_id") || actual_phase=""
                if [[ -n "$actual_phase" && "$actual_phase" != "$current_phase" ]]; then
                    echo "stale_phase|$current_phase|Phase already advanced to $actual_phase"
                fi
                ;;
        esac
        return 1
    fi

    local from_phase to_phase
    from_phase=$(echo "$result" | jq -r '.from_phase // ""' 2>/dev/null) || from_phase="$current_phase"
    to_phase=$(echo "$result" | jq -r '.to_phase // ""' 2>/dev/null) || to_phase=""

    sprint_invalidate_caches
    sprint_record_phase_tokens "$sprint_id" "$current_phase" 2>/dev/null || true

    # C3: Export Composer dispatch plan for downstream phase commands
    if [[ -n "${_COMPOSE_LIB_SOURCED:-}" && -n "$to_phase" ]]; then
        export CLAVAIN_COMPOSE_PLAN=$(compose_dispatch "$sprint_id" "$to_phase" 2>/dev/null)
    fi

    log_info "phase advancing" from="$from_phase" to="$to_phase" run_id="$run_id"
    return 0
}

# ─── Tiered Brainstorming ────────────────────────────────────────

# _count_keyword_matches <text> <keyword1> <keyword2> ...
# Returns count of keywords found (case-insensitive) in text.
_count_keyword_matches() {
    local text="$1"; shift
    local count=0
    for kw in "$@"; do
        if echo "$text" | grep -qi "$kw"; then
            ((count++)) || true
        fi
    done
    echo "$count"
}

# _sprint_get_override <sprint_id> <key>
# Check for manual override — try ic run first, then beads state.
_sprint_get_override() {
    local sprint_id="$1" key="$2"
    local override="" run_id
    run_id=$(_sprint_resolve_run_id "$sprint_id") || run_id=""
    if [[ -n "$run_id" ]]; then
        override=$(intercore_run_status "$run_id" | jq -r ".$key // empty" 2>/dev/null) || override=""
    fi
    if [[ -z "$override" || "$override" == "null" ]]; then
        override=$(bd state "$sprint_id" "$key" 2>/dev/null) || override=""
    fi
    echo "$override"
}

# Classify feature complexity from description text.
# Output: integer 1-5 (or legacy string if override is a string)
# Scale: 1=trivial, 2=simple, 3=moderate, 4=complex, 5=research
# Heuristics:
#   - Word count: <5 = 3 (too short to classify), <30 = 2, 30-100 = 3, >100 = 4
#   - Ambiguity signals: "or", "vs", "alternative", "tradeoff" → bump up
#   - Simplicity signals: "like", "similar", "existing", "just" → bump down
#   - Trivial keywords: "rename", "format", "typo", "bump", "fix typo" → floor at 1
#   - Research keywords: "explore", "investigate", "research", "brainstorm" → bump to 5
#   - File count: 0-1 → lower, 10+ → higher
#   - Override: if sprint has complexity state set, use that
sprint_classify_complexity() {
    local sprint_id="${1:-}"
    local description="${2:-}"
    local file_count="${3:-0}"

    # Check for manual override — try ic run first, then beads
    if [[ -n "$sprint_id" ]]; then
        local override
        override=$(_sprint_get_override "$sprint_id" "complexity") || override=""
        if [[ -n "$override" && "$override" != "null" ]]; then
            echo "$override"
            return 0
        fi
    fi

    [[ -z "$description" ]] && { echo "3"; return 0; }

    # Word count
    local word_count
    word_count=$(echo "$description" | wc -w | tr -d ' ')

    # Vacuous descriptions (<5 words) are too short to classify
    if [[ $word_count -lt 5 ]]; then
        echo "3"
        return 0
    fi

    # Trivial keywords — floor at 1
    local trivial_count
    trivial_count=$(_count_keyword_matches "$description" rename format typo bump reformat formatting)

    if [[ $trivial_count -gt 0 && $word_count -lt 20 ]]; then
        echo "1"
        return 0
    fi

    # Research keywords — ceiling at 5
    local research_count
    research_count=$(_count_keyword_matches "$description" explore investigate research brainstorm evaluate survey analyze)

    if [[ $research_count -gt 1 ]]; then
        echo "5"
        return 0
    fi

    # Ambiguity signals
    local ambiguity_count
    ambiguity_count=$(_count_keyword_matches "$description" or vs versus alternative tradeoff trade-off either approach option)

    # Simplicity signals
    local simplicity_count
    simplicity_count=$(_count_keyword_matches "$description" like similar existing just simple straightforward)

    # Score: start with word-count tier, adjust with signals
    local score=0
    if [[ $word_count -lt 30 ]]; then
        score=2  # simple
    elif [[ $word_count -lt 100 ]]; then
        score=3  # moderate
    else
        score=4  # complex
    fi

    # Adjust: >2 signals indicates a real pattern, not noise from common words
    if [[ $ambiguity_count -gt 2 ]]; then
        score=$((score + 1))
    fi
    if [[ $simplicity_count -gt 2 ]]; then
        score=$((score - 1))
    fi

    # File count adjustment
    if [[ $file_count -gt 0 ]]; then
        if [[ $file_count -le 1 ]]; then
            score=$((score - 1))
        elif [[ $file_count -ge 10 ]]; then
            score=$((score + 1))
        fi
    fi

    # Clamp to 1-5
    [[ $score -lt 1 ]] && score=1
    [[ $score -gt 5 ]] && score=5
    echo "$score"
}

# Human-readable label for complexity score.
sprint_complexity_label() {
    local score="${1:-3}"
    case "$score" in
        1) echo "trivial" ;;
        2) echo "simple" ;;
        3) echo "moderate" ;;
        4) echo "complex" ;;
        5) echo "research" ;;
        # Legacy string values
        simple) echo "simple" ;;
        medium) echo "moderate" ;;
        complex) echo "complex" ;;
        *) echo "moderate" ;;
    esac
}

# ─── Checkpointing ───────────────────────────────────────────────

# Write or update a checkpoint after a sprint step completes.
checkpoint_write() {
    local bead="${1:?bead_id required}"
    local phase="${2:?phase required}"
    local step="${3:?step_name required}"
    local plan_path="${4:-}"
    local key_decision="${5:-}"

    local git_sha
    git_sha=$(git rev-parse HEAD 2>/dev/null) || git_sha="unknown"
    local timestamp
    timestamp=$(date -u +%Y-%m-%dT%H:%M:%SZ)

    local run_id
    run_id=$(_sprint_resolve_run_id "$bead") || return 0

    local existing
    existing=$(intercore_state_get "checkpoint" "$run_id") || existing="{}"
    [[ -z "$existing" ]] && existing="{}"

    local checkpoint_json
    checkpoint_json=$(echo "$existing" | jq \
        --arg bead "$bead" --arg phase "$phase" --arg step "$step" \
        --arg plan_path "$plan_path" --arg git_sha "$git_sha" \
        --arg timestamp "$timestamp" --arg key_decision "$key_decision" \
        '
        .bead = $bead | .phase = $phase |
        .plan_path = (if $plan_path != "" then $plan_path else (.plan_path // "") end) |
        .git_sha = $git_sha | .updated_at = $timestamp |
        .completed_steps = ((.completed_steps // []) + [$step] | unique) |
        .key_decisions = (if $key_decision != "" then ((.key_decisions // []) + [$key_decision] | unique | .[-5:]) else (.key_decisions // []) end)
        ')

    intercore_state_set "checkpoint" "$run_id" "$checkpoint_json" 2>/dev/null || true
}

# Read the current checkpoint. Output: JSON or "{}"
checkpoint_read() {
    local bead_id="${1:-}"

    if ! intercore_available; then
        echo "{}"
        return 0
    fi

    local run_id=""
    if [[ -n "$bead_id" ]]; then
        run_id=$(_sprint_resolve_run_id "$bead_id") || run_id=""
    fi
    if [[ -z "$run_id" ]]; then
        run_id=$(intercore_run_current "$(pwd)") || run_id=""
    fi
    if [[ -n "$run_id" ]]; then
        local ckpt
        ckpt=$(intercore_state_get "checkpoint" "$run_id") || ckpt=""
        if [[ -n "$ckpt" ]]; then
            echo "$ckpt"
            return 0
        fi
    fi
    echo "{}"
}

# Validate checkpoint git SHA matches current HEAD.
# Returns: 0 if match (or no checkpoint), 1 if mismatch (prints warning)
checkpoint_validate() {
    local checkpoint
    checkpoint=$(checkpoint_read)
    [[ "$checkpoint" == "{}" ]] && return 0

    local saved_sha
    saved_sha=$(echo "$checkpoint" | jq -r '.git_sha // ""' 2>/dev/null) || saved_sha=""
    [[ -z "$saved_sha" || "$saved_sha" == "unknown" ]] && return 0

    local current_sha
    current_sha=$(git rev-parse HEAD 2>/dev/null) || current_sha="unknown"

    if [[ "$saved_sha" != "$current_sha" ]]; then
        echo "WARNING: Code changed since checkpoint (was ${saved_sha:0:8}, now ${current_sha:0:8})"
        return 1
    fi
    return 0
}

# Get completed steps from checkpoint.
# Output: JSON array of step names, or "[]"
checkpoint_completed_steps() {
    local checkpoint
    checkpoint=$(checkpoint_read)
    [[ "$checkpoint" == "{}" ]] && { echo "[]"; return 0; }
    echo "$checkpoint" | jq -r '(.completed_steps // [])' 2>/dev/null || echo "[]"
}

# Check if a specific step is completed in the checkpoint.
# Usage: checkpoint_step_done <step_name>
# Returns: 0 if done, 1 if not
checkpoint_step_done() {
    local step="${1:?step_name required}"
    local checkpoint
    checkpoint=$(checkpoint_read)
    [[ "$checkpoint" == "{}" ]] && return 1
    echo "$checkpoint" | jq -e --arg s "$step" '(.completed_steps // []) | index($s) != null' &>/dev/null
}

# Clear checkpoint (at sprint start or after shipping).
checkpoint_clear() {
    # Clean up legacy file-based checkpoints if present
    rm -f "${CLAVAIN_CHECKPOINT_FILE:-.clavain/checkpoint.json}" 2>/dev/null || true
}

# ─── Close Sweep ──────────────────────────────────────────────────

_sprint_close_bead() {
    local bead_id="${1:?bead_id required}"
    local reason="${2:-}"
    if [[ ! -x "$SPRINT_CLOSE_GATE" ]]; then
        echo "sprint close: canonical gate unavailable at $SPRINT_CLOSE_GATE" >&2
        return 1
    fi
    "$SPRINT_CLOSE_GATE" "$bead_id" "$reason"
}

# Auto-close open beads that are blocked by a completed epic.
# Prevents the "bulk audit→bead" anti-pattern where child beads stay
# open after the parent epic ships them as part of its plan.
# Usage: sprint_close_children <epic_id> [reason]
# Returns: count of closed beads to stdout
sprint_close_children() {
    local epic_id="${1:?epic_id required}"
    local reason="${2:-Auto-closed: parent epic $epic_id shipped}"
    command -v bd &>/dev/null || { echo "0"; return 0; }

    # Parse BLOCKS section from bd show — only open beads (← ○)
    local blocked_ids
    blocked_ids=$(bd show "$epic_id" 2>/dev/null \
        | awk '/^BLOCKS$/,/^(DEPENDS ON|CHILDREN|LABELS|NOTES|DESCRIPTION|$)/' \
        | grep '← ○' \
        | sed 's/.*← ○ //' \
        | cut -d: -f1 \
        | tr -d ' ' \
        | grep -E '^[A-Za-z]+-[A-Za-z0-9]+$') || blocked_ids=""

    [[ -z "$blocked_ids" ]] && { echo "0"; return 0; }

    local closed=0
    while IFS= read -r child_id; do
        [[ -z "$child_id" ]] && continue
        if _sprint_close_bead "$child_id" "$reason" >/dev/null 2>&1; then
            closed=$((closed + 1))
        else
            echo "sprint_close_children: skipped $child_id; canonical close gate did not clear" >&2
        fi
    done <<< "$blocked_ids"

    # After closing children, try closing parent if all siblings are done
    sprint_close_parent_if_done "$epic_id" "All children completed under epic $epic_id" || true

    echo "$closed"
}

# Auto-close parent bead if all its children are now closed.
# Called after sprint ship to propagate completion upward (one level only).
# Usage: sprint_close_parent_if_done <bead_id> [reason]
# Returns: parent bead ID if closed, empty otherwise
sprint_close_parent_if_done() {
    local bead_id="${1:?bead_id required}"
    local reason="${2:-Auto-closed: all children completed}"
    command -v bd &>/dev/null || return 0

    # Get parent from bd show PARENT section
    local parent_id
    parent_id=$(bd show "$bead_id" 2>/dev/null \
        | awk '/^PARENT$/,/^(DEPENDS|CHILDREN|LABELS|NOTES|BLOCKS|DESCRIPTION|COMMENTS|$)/' \
        | grep '↑' \
        | sed 's/.*↑ [○◐●✓❄] //' \
        | cut -d: -f1 \
        | tr -d ' ' \
        | grep -E '^[A-Za-z]+-[A-Za-z0-9]+$' \
        | head -1) || parent_id=""

    [[ -z "$parent_id" ]] && return 0

    # Check if parent is still open (not already closed/deferred)
    local parent_status
    parent_status=$(bd show "$parent_id" 2>/dev/null | head -1) || return 0
    echo "$parent_status" | grep -qE "OPEN|IN_PROGRESS" || return 0

    # Check if all children of parent are closed
    local open_children
    open_children=$(bd show "$parent_id" 2>/dev/null \
        | awk '/^CHILDREN$/,/^(DEPENDS|PARENT|LABELS|NOTES|BLOCKS|DESCRIPTION|COMMENTS|$)/' \
        | grep -cE '↳ [○◐]' 2>/dev/null) || open_children=0

    if [[ "$open_children" -eq 0 ]]; then
        if _sprint_close_bead "$parent_id" "$reason" >/dev/null 2>&1; then
            echo "$parent_id"
        else
            echo "sprint_close_parent_if_done: skipped $parent_id; canonical close gate did not clear" >&2
        fi
    fi
}

# ─── Bead Claiming ──────────────────────────────────────────────────

# Claim a bead for the current session.
# Usage: bead_claim <bead_id> [session_id] [--soft]
# --soft: skip atomic bd update --claim, write advisory state only
#         (used by sprint_claim which has its own intercore lock)
# Returns: 0 if claimed, 1 if already claimed or lock contention exhausted,
#          2 if permanently refused (e.g. missing thread attribution)
bead_claim() {
    local bead_id="${1:?bead_id required}"
    local session_id="${2:-${CLAUDE_SESSION_ID:-unknown}}"
    local soft=false
    [[ "${3:-}" == "--soft" ]] && soft=true
    command -v bd &>/dev/null || return 0

    local epoch
    epoch=$(date +%s)

    # Strip any existing claimed_by/claimed_at labels so --add-label doesn't duplicate
    local existing_cb existing_ca
    existing_cb=$(bd state "$bead_id" claimed_by 2>/dev/null) || existing_cb=""
    existing_ca=$(bd state "$bead_id" claimed_at 2>/dev/null) || existing_ca=""
    local remove_args=()
    if [[ -n "$existing_cb" && "$existing_cb" != *"no claimed_by"* ]]; then
        remove_args+=(--remove-label "claimed_by:$existing_cb")
    fi
    if [[ -n "$existing_ca" && "$existing_ca" != *"no claimed_at"* ]]; then
        remove_args+=(--remove-label "claimed_at:$existing_ca")
    fi

    if [[ "$soft" == true ]]; then
        # Sprint context: intercore lock is authoritative, write identity in single call
        bd update "$bead_id" "${remove_args[@]}" \
            --add-label "claimed_by:$session_id" \
            --add-label "claimed_at:$epoch" >/dev/null 2>&1 || true
        return 0
    fi

    # Direct claim: atomic --claim + identity labels in single bd update call
    # Eliminates crash window between claim and identity write
    local output retries=2 delay=1
    for (( i=0; i<retries; i++ )); do
        if output=$(bd update "$bead_id" --claim \
                "${remove_args[@]}" \
                --add-label "claimed_by:$session_id" \
                --add-label "claimed_at:$epoch" 2>&1); then
            return 0
        fi
        # Check if actual claim conflict (not lock contention)
        if printf '%s\n' "$output" | grep -qiE '(^|: )(issue )?already claimed( by .+)?[.]?$'; then
            echo "Bead $bead_id already claimed by another agent" >&2
            return 1
        fi
        # Only retry genuine lock/timeout contention; propagate policy refusals
        # (such as missing thread attribution) and other errors immediately with
        # exit code 2 so callers can distinguish refusal from contention.
        if printf '%s\n' "$output" | grep -qiE \
                -e '(^|: )(database (table )?is (locked|busy)|SQLITE_BUSY|lock contention)$' \
                -e '(^|: )lock wait timeout exceeded(; try restarting transaction)?$' \
                -e '(^|: )timed out waiting for claim lock([.] Check running bd writers and retry[.])?$'; then
            if (( i < retries-1 )); then
                sleep "$delay"
                delay=$(( delay * 2 ))
            fi
            continue
        fi
        echo "Bead $bead_id: claim refused: ${output:-unknown error}" >&2
        return 2
    done

    echo "Bead $bead_id: could not acquire claim after $retries attempts (lock contention)" >&2
    return 1
}

# Release a bead claim.
# Usage: bead_release <bead_id> [--keep-status]
# --keep-status: clear assignee/claim but don't reset to open (for sprint context)
# Only releases if we own the claim (or claim is empty/stale).
bead_release() {
    local bead_id="${1:?bead_id required}"
    local keep_status=false
    [[ "${2:-}" == "--keep-status" ]] && keep_status=true
    command -v bd &>/dev/null || return 0

    # Only release if we own the claim (or claim is empty/stale)
    local current_claimer
    current_claimer=$(bd state "$bead_id" claimed_by 2>/dev/null) || current_claimer=""
    local our_session="${CLAUDE_SESSION_ID:-unknown}"
    if [[ -n "$current_claimer" \
          && "$current_claimer" != "(no claimed_by state set)" \
          && "$current_claimer" != "released" \
          && "$current_claimer" != "unknown" \
          && "$current_claimer" != "$our_session" ]]; then
        return 0  # Another session holds this — don't release
    fi

    # Strip existing claim labels for atomic replacement
    local existing_cb existing_ca
    existing_cb=$(bd state "$bead_id" claimed_by 2>/dev/null) || existing_cb=""
    existing_ca=$(bd state "$bead_id" claimed_at 2>/dev/null) || existing_ca=""
    local remove_args=()
    if [[ -n "$existing_cb" && "$existing_cb" != *"no claimed_by"* ]]; then
        remove_args+=(--remove-label "claimed_by:$existing_cb")
    fi
    if [[ -n "$existing_ca" && "$existing_ca" != *"no claimed_at"* ]]; then
        remove_args+=(--remove-label "claimed_at:$existing_ca")
    fi

    # Atomic release: status + assignee + sentinel labels in single bd update call
    if [[ "$keep_status" == false ]]; then
        bd update "$bead_id" --assignee="" --status=open \
            "${remove_args[@]}" \
            --add-label "claimed_by:released" \
            --add-label "claimed_at:0" >/dev/null 2>&1 || true
    else
        bd update "$bead_id" --assignee="" \
            "${remove_args[@]}" \
            --add-label "claimed_by:released" \
            --add-label "claimed_at:0" >/dev/null 2>&1 || true
    fi
}

# ─── Invalidation ─────────────────────────────────────────────────

# Invalidate discovery caches. Called automatically by sprint_record_phase_completion.
sprint_invalidate_caches() {
    _SPRINT_IC_AVAILABLE=""  # re-check ic availability on next call
    if type intercore_state_delete_all &>/dev/null; then
        intercore_state_delete_all "discovery_brief"
    fi
}

# ─── Post-Merge Canary (rsj.1.2) ────────────────────────────────
# Run a lightweight build+test check after push to detect silent failures.
# If canary fails, emits quality_failure to Interspect instead of recording success.
# Args: $1=bead_id
# Returns: 0 on pass, 1 on failure

sprint_canary_check() {
    local bead_id="${1:-}"
    local project_root
    project_root=$(git rev-parse --show-toplevel 2>/dev/null) || return 1

    local canary_passed=true
    local canary_detail=""

    # Detect language and run appropriate checks
    if [[ -f "$project_root/go.mod" ]]; then
        if ! go build ./... 2>/dev/null; then
            canary_passed=false
            canary_detail="go build failed"
        elif ! go test ./... -count=1 -short 2>/dev/null; then
            canary_passed=false
            canary_detail="go test failed"
        fi
    elif [[ -f "$project_root/Cargo.toml" ]]; then
        if ! cargo check 2>/dev/null; then
            canary_passed=false
            canary_detail="cargo check failed"
        fi
    elif [[ -f "$project_root/package.json" ]]; then
        if command -v npm &>/dev/null; then
            if ! npm run build --if-present 2>/dev/null; then
                canary_passed=false
                canary_detail="npm build failed"
            elif ! npm test --if-present 2>/dev/null; then
                canary_passed=false
                canary_detail="npm test failed"
            fi
        fi
    elif [[ -f "$project_root/pyproject.toml" ]] || [[ -f "$project_root/setup.py" ]]; then
        if command -v pytest &>/dev/null || command -v uv &>/dev/null; then
            if ! uv run pytest --tb=no -q 2>/dev/null && ! pytest --tb=no -q 2>/dev/null; then
                canary_passed=false
                canary_detail="pytest failed"
            fi
        fi
    fi

    if [[ "$canary_passed" == "false" ]]; then
        # Emit quality_failure to Interspect (rsj.1.2 + rsj.1.4 quarantine)
        # Source interspect lib if available
        local _interspect_lib=""
        _interspect_lib=$(find ~/.claude/plugins/cache -path '*/interspect/*/hooks/lib-interspect.sh' 2>/dev/null | head -1)
        [[ -z "$_interspect_lib" ]] && _interspect_lib="${_DISPATCH_DIR:+${_DISPATCH_DIR}/../../../interverse/interspect/hooks/lib-interspect.sh}"
        if [[ -n "$_interspect_lib" && -f "$_interspect_lib" ]]; then
            source "$_interspect_lib" 2>/dev/null || true
            _interspect_ensure_db 2>/dev/null || true
            _interspect_insert_evidence \
                "${CLAUDE_SESSION_ID:-unknown}" \
                "canary" \
                "quality_failure" \
                "post_merge_canary_failed" \
                "{\"bead\":\"${bead_id}\",\"detail\":\"${canary_detail}\"}" \
                "" "" "" "" 2>/dev/null || true
        fi
        echo "CANARY FAILED: ${canary_detail}" >&2
        return 1
    fi

    return 0
}
