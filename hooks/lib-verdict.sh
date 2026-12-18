#!/usr/bin/env bash
# lib-verdict.sh — Verdict file utilities for structured agent handoffs.
# Source this from sprint/quality-gates skills or hooks.

set -euo pipefail

VERDICT_DIR="${CLAVAIN_VERDICT_DIR:-.clavain/verdicts}"

# Initialize verdict directory, ensure git-ignored.
verdict_init() {
    mkdir -p "$VERDICT_DIR" 2>/dev/null || true
    local gitignore
    gitignore="$(git rev-parse --show-toplevel 2>/dev/null)/.gitignore" || gitignore=".gitignore"
    if [[ -f "$gitignore" ]]; then
        grep -qxF '.clavain/verdicts/' "$gitignore" 2>/dev/null || echo '.clavain/verdicts/' >> "$gitignore"
    fi
}

# Write a verdict JSON file.
# Usage: verdict_write <agent-name> <type> <status> <model> <summary> [detail-path] [files-changed] [findings-count] [tokens-spent] [phase]
verdict_write() {
    local agent="${1:?agent name required}"
    local type="${2:?type required}"    # verdict | implementation
    local status="${3:?status required}" # CLEAN | NEEDS_ATTENTION | etc.
    local model="${4:?model required}"
    local summary="${5:?summary required}"
    local detail_path="${6:-${VERDICT_DIR}/${agent}.md}"
    local files_changed="${7:-[]}"
    local findings_count="${8:-0}"
    local tokens_spent="${9:-0}"
    local phase="${10:-${CLAVAIN_PHASE:-${CLAVAIN_CURRENT_PHASE:-}}}"

    verdict_init

    # Capture originating session_id for correct attribution during sweep.
    # Without this, swept verdicts get attributed to the sweeping session
    # which may have different source classification (bootstrap vs normal).
    local origin_session_id git_sha
    origin_session_id=$(cat /tmp/interstat-session-id 2>/dev/null || echo "")
    git_sha=$(git rev-parse HEAD 2>/dev/null || echo "")

    local tmp="${VERDICT_DIR}/.${agent}.json.tmp"
    jq -n \
        --arg type "$type" \
        --arg status "$status" \
        --arg model "$model" \
        --arg summary "$summary" \
        --arg detail_path "$detail_path" \
        --argjson files_changed "$files_changed" \
        --argjson findings_count "$findings_count" \
        --argjson tokens_spent "$tokens_spent" \
        --arg timestamp "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        --arg session_id "$origin_session_id" \
        --arg phase "$phase" \
        --arg git_sha "$git_sha" \
        '{type: $type, status: $status, model: $model, tokens_spent: $tokens_spent,
          files_changed: $files_changed, findings_count: $findings_count,
          summary: $summary, detail_path: $detail_path, timestamp: $timestamp,
          session_id: $session_id}
          + (if $phase != "" then {phase: $phase} else {} end)
          + (if $git_sha != "" then {git_sha: $git_sha} else {} end)' \
        > "$tmp" && mv "$tmp" "${VERDICT_DIR}/${agent}.json"
}

# Read a single verdict's structured header (one-line summary).
# Usage: verdict_read <agent-name>
# Output: STATUS AGENT SUMMARY (tab-separated)
verdict_read() {
    local agent="${1:?agent name required}"
    local f="${VERDICT_DIR}/${agent}.json"
    [[ -f "$f" ]] || return 1
    jq -r '"\(.status)\t\(.model)\t\(.summary)"' "$f" 2>/dev/null
}

# Parse all verdicts and output a summary table.
# Output: one line per agent — STATUS  AGENT  SUMMARY
verdict_parse_all() {
    [[ -d "$VERDICT_DIR" ]] || return 0
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        local agent
        agent="$(basename "$f" .json)"
        if ! jq -er --arg a "$agent" '
            if (type == "object" and (.status | type == "string") and (.status | length > 0)) then
                "\(.status)\t\($a)\t\(.summary // "")"
            else
                error("malformed verdict")
            end
        ' "$f" 2>/dev/null; then
            printf 'PARSE_ERROR\t%s\tmalformed verdict JSON\n' "$agent"
        fi
    done
    return 0
}

# Count verdicts by status (including UNKNOWN and PARSE_ERROR so malformed or
# unexpected verdicts never silently disappear).
# Output: "3 CLEAN, 1 NEEDS_ATTENTION"
verdict_count_by_status() {
    [[ -d "$VERDICT_DIR" ]] || { echo "0 verdicts"; return 0; }
    local counts=""
    local known_re='^(CLEAN|NEEDS_ATTENTION|BLOCKED|ERROR|COMPLETE|PARTIAL|FAILED)$'
    local status
    for status in CLEAN NEEDS_ATTENTION BLOCKED ERROR COMPLETE PARTIAL FAILED; do
        local count=0
        for f in "$VERDICT_DIR"/*.json; do
            [[ -f "$f" ]] || continue
            local s
            if s=$(jq -er 'if (type == "object" and (.status | type == "string")) then .status else error("bad") end' "$f" 2>/dev/null); then
                [[ "$s" == "$status" ]] && count=$((count + 1))
            fi
        done
        [[ $count -gt 0 ]] && counts="${counts}${count} ${status}, "
    done
    local unknown_count=0 parse_err_count=0
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        local s
        if s=$(jq -er 'if (type == "object" and (.status | type == "string") and (.status | length > 0)) then .status else error("bad") end' "$f" 2>/dev/null); then
            if ! [[ "$s" =~ $known_re ]]; then
                unknown_count=$((unknown_count + 1))
            fi
        else
            parse_err_count=$((parse_err_count + 1))
        fi
    done
    [[ $unknown_count -gt 0 ]] && counts="${counts}${unknown_count} UNKNOWN, "
    [[ $parse_err_count -gt 0 ]] && counts="${counts}${parse_err_count} PARSE_ERROR, "
    counts="${counts%, }"
    echo "${counts:-0 verdicts}"
}

# Start a fresh review invocation: clears stale verdicts and writes an unconsumed
# invocation marker (.invocation, ignored by *.json globs) bound to current HEAD.
verdict_begin_invocation() {
    local head_sha="${1:-}"
    if [[ -z "$head_sha" ]]; then
        head_sha="$(git rev-parse HEAD 2>/dev/null || echo "")"
    fi
    if [[ -z "$head_sha" ]]; then
        echo "UNVERIFIABLE: cannot determine HEAD SHA for verdict invocation" >&2
        return 3
    fi
    if [[ -L "$VERDICT_DIR" ]]; then
        echo "UNVERIFIABLE: verdict directory is a symlink ($VERDICT_DIR)" >&2
        return 3
    fi
    local ts inv_id
    ts="$(date -u +%Y%m%dT%H%M%SZ)"
    inv_id="inv-${ts}-$$-${RANDOM}"
    verdict_init
    verdict_clean
    local marker="${VERDICT_DIR}/.invocation"
    if [[ -L "$marker" ]]; then
        echo "UNVERIFIABLE: invocation marker is a symlink ($marker)" >&2
        return 3
    fi
    local tmp="${VERDICT_DIR}/..invocation.tmp.$$"
    jq -n \
        --arg id "$inv_id" \
        --arg sha "$head_sha" \
        --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        '{invocation_id: $id, git_sha: $sha, started_at: $ts, finalized: false, consumed: false}' \
        > "$tmp" && mv "$tmp" "$marker"
    echo "$inv_id"
}

# Finalize a review invocation: requires an active, unfinalized, unconsumed
# .invocation marker created by verdict_begin_invocation (never minting a fresh
# ID or reissuing consumed evidence), binds every regular verdict JSON produced
# in VERDICT_DIR (including verdicts emitted by external plugins that omit
# git_sha) to that invocation_id and HEAD SHA without overwriting conflicting
# SHAs, and records the exact sorted bound_files manifest in .invocation.
verdict_finalize_invocation() {
    local head_sha="${1:-}"
    if [[ -z "$head_sha" ]]; then
        head_sha="$(git rev-parse HEAD 2>/dev/null || echo "")"
    fi
    if [[ -z "$head_sha" ]]; then
        echo "UNVERIFIABLE: cannot determine HEAD SHA for verdict finalization" >&2
        return 3
    fi
    if ! command -v jq >/dev/null 2>&1; then
        echo "UNVERIFIABLE: jq unavailable for verdict finalization" >&2
        return 3
    fi
    if [[ ! -d "$VERDICT_DIR" || -L "$VERDICT_DIR" ]]; then
        echo "UNVERIFIABLE: verdict directory missing or symlinked ($VERDICT_DIR)" >&2
        return 3
    fi
    local marker="${VERDICT_DIR}/.invocation"
    if [[ ! -f "$marker" || -L "$marker" ]]; then
        echo "UNVERIFIABLE: active review invocation marker missing or symlinked ($marker); run verdict_begin_invocation first" >&2
        return 3
    fi
    local marker_check=""
    marker_check="$(jq -ser --arg sha "$head_sha" '
        if (length != 1) then error("multi_or_empty")
        else
            .[0] |
            if (type != "object") then error("bad")
            elif ((.invocation_id | type) != "string" or (.invocation_id | length) == 0) then error("bad")
            elif (.consumed != false) then "CONSUMED"
            elif (.finalized != false) then "ALREADY_FINALIZED"
            elif ((.git_sha // "") == "" or (.git_sha != $sha)) then "SHA_DRIFT"
            else "OK:" + .invocation_id
            end
        end
    ' "$marker" 2>/dev/null)" || marker_check="BAD"
    local inv_id=""
    case "$marker_check" in
        SHA_DRIFT)
            echo "BLOCKED: HEAD SHA changed during review invocation" >&2
            return 1
            ;;
        CONSUMED)
            echo "UNVERIFIABLE: review invocation already consumed; cannot reissue finalized evidence without a fresh verdict_begin_invocation" >&2
            return 3
            ;;
        ALREADY_FINALIZED)
            echo "UNVERIFIABLE: review invocation already finalized; start a fresh verdict_begin_invocation before re-finalizing" >&2
            return 3
            ;;
        OK:*)
            inv_id="${marker_check#OK:}"
            ;;
        *)
            echo "UNVERIFIABLE: malformed review invocation marker ($marker)" >&2
            return 3
            ;;
    esac

    local bound=0 f base tmp
    local -a bound_names=()
    for f in "$VERDICT_DIR"/*.json; do
        [[ -e "$f" || -L "$f" ]] || continue
        [[ -f "$f" && ! -L "$f" ]] || continue
        base="$(basename "$f")"
        tmp="${VERDICT_DIR}/.${base}.bind.tmp.$$"
        if jq -se --arg sha "$head_sha" --arg inv "$inv_id" '
            if (length != 1) then error("multi_or_empty")
            else
                .[0] |
                if (type != "object") then error("not_object")
                else
                    . + {invocation_id: $inv}
                    + (if (((.git_sha // "") | tostring | length) == 0 and ((.head_sha // "") | tostring | length) == 0)
                       then {git_sha: $sha}
                       else {} end)
                end
            end
        ' "$f" > "$tmp" 2>/dev/null; then
            mv "$tmp" "$f"
            bound_names+=("$base")
            bound=$((bound + 1))
        else
            rm -f "$tmp"
        fi
    done

    if [[ "$bound" -eq 0 ]]; then
        echo "UNVERIFIABLE: 0 regular verdict files bound during finalization ($VERDICT_DIR)" >&2
        return 3
    fi

    local bound_json
    bound_json="$(printf '%s\n' "${bound_names[@]}" | jq -Rsc 'split("\n") | map(select(length > 0)) | sort')"

    local mtmp="${VERDICT_DIR}/..invocation.tmp.$$"
    jq -n \
        --arg id "$inv_id" \
        --arg sha "$head_sha" \
        --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
        --argjson count "$bound" \
        --argjson files "$bound_json" \
        '{invocation_id: $id, git_sha: $sha, finalized_at: $ts, bound_count: $count, bound_files: $files, finalized: true, consumed: false}' \
        > "$mtmp" && mv "$mtmp" "$marker"
    echo "$inv_id"
}

# Tri-state fail-closed verdict gate evaluator.
# Usage: verdict_evaluate_gate [--expected-sha=<sha>] [--consume-invocation]
# Exit codes:
#   0  PASS         (>=1 verdict file present, every verdict is CLEAN or COMPLETE,
#                    findings_count == 0 when present, 0 parse errors; when
#                    --expected-sha is given every verdict carries matching git_sha/head_sha;
#                    when --consume-invocation is given, requires an unconsumed finalized
#                    invocation matching every verdict and marks it consumed)
#   1  BLOCKED      (any NEEDS_ATTENTION/BLOCKED/ERROR/FAILED/PARTIAL/UNKNOWN status,
#                    any findings_count > 0, malformed JSON, symlink, conflicting
#                    git_sha/head_sha, or stale verdict SHA)
#   3  UNVERIFIABLE (invalid option, jq missing, verdict dir missing/symlinked/unreadable,
#                    0 verdict files, missing commit SHA provenance under --expected-sha,
#                    or missing/unfinalized/already-consumed invocation)
verdict_evaluate_gate() {
    local expected_sha=""
    local consume_invocation=0
    while [[ $# -gt 0 ]]; do
        case "$1" in
            --expected-sha=*)
                expected_sha="${1#*=}"
                if [[ -z "$expected_sha" ]]; then
                    echo "UNVERIFIABLE: --expected-sha requires a non-empty value" >&2
                    return 3
                fi
                ;;
            --expected-sha)
                if [[ $# -lt 2 || -z "${2:-}" || "${2:-}" == -* ]]; then
                    echo "UNVERIFIABLE: --expected-sha requires a non-empty value" >&2
                    return 3
                fi
                shift
                expected_sha="$1"
                ;;
            --consume-invocation)
                consume_invocation=1
                ;;
            *) echo "UNVERIFIABLE: unknown option $1" >&2; return 3 ;;
        esac
        shift
    done

    if ! command -v jq >/dev/null 2>&1; then
        echo "UNVERIFIABLE: jq unavailable"
        return 3
    fi
    if [[ ! -d "$VERDICT_DIR" || -L "$VERDICT_DIR" || ! -r "$VERDICT_DIR" ]]; then
        echo "UNVERIFIABLE: verdict directory missing, symlinked, or unreadable ($VERDICT_DIR)"
        return 3
    fi

    local expected_inv=""
    local expected_files_json=""
    local marker="${VERDICT_DIR}/.invocation"
    if [[ "$consume_invocation" -eq 1 ]]; then
        if [[ ! -f "$marker" || -L "$marker" ]]; then
            echo "UNVERIFIABLE: no active review invocation marker ($marker)"
            return 3
        fi
        local inv_state
        if ! inv_state="$(jq -ser --arg exp_sha "$expected_sha" '
            if (length != 1) then error("multi_or_empty")
            else
                .[0] |
                if (type != "object") then error("bad_marker")
                elif (.consumed != false) then "CONSUMED"
                elif (.finalized != true) then "UNFINALIZED"
                elif ((.invocation_id | type) != "string" or (.invocation_id | length) == 0) then error("bad_id")
                elif ((.bound_files | type) != "array" or (.bound_files | length) == 0 or ((.bound_files | all(type == "string" and length > 0)) | not)) then error("bad_bound_files")
                elif ((.bound_count | type) != "number" or .bound_count != (.bound_files | length)) then error("bad_bound_count")
                elif ($exp_sha != "" and ((.git_sha // "") != $exp_sha)) then "STALE_INV"
                else "OK:" + .invocation_id
                end
            end
        ' "$marker" 2>/dev/null)"; then
            echo "UNVERIFIABLE: malformed review invocation marker ($marker)"
            return 3
        fi
        case "$inv_state" in
            CONSUMED)    echo "UNVERIFIABLE: review invocation already consumed (no new verdict produced)"; return 3 ;;
            UNFINALIZED) echo "UNVERIFIABLE: review invocation not finalized (quality-gates incomplete)"; return 3 ;;
            STALE_INV)   echo "BLOCKED: review invocation bound to different commit SHA"; return 1 ;;
            OK:*)        expected_inv="${inv_state#OK:}" ;;
            *)           echo "UNVERIFIABLE: unexpected invocation state"; return 3 ;;
        esac
        expected_files_json="$(jq -cser 'if length != 1 then error("multi") else .[0].bound_files | sort end' "$marker" 2>/dev/null)" || {
            echo "UNVERIFIABLE: cannot read finalized verdict manifest ($marker)"
            return 3
        }
    fi

    local total=0 passing=0 blocking=0 parse_errors=0 stale=0 missing_sha=0 wrong_inv=0
    local -a seen_names=()
    local f
    for f in "$VERDICT_DIR"/*.json; do
        [[ -e "$f" || -L "$f" ]] || continue
        local base_f
        base_f="$(basename "$f")"
        seen_names+=("$base_f")
        if [[ ! -f "$f" || -L "$f" ]]; then
            parse_errors=$((parse_errors + 1))
            total=$((total + 1))
            continue
        fi
        total=$((total + 1))
        local parsed
        if ! parsed="$(jq -ser --arg exp_sha "$expected_sha" --arg exp_inv "$expected_inv" '
            if (length != 1) then error("multi_or_empty")
            else
                .[0] |
                if (type != "object") then error("not_object")
                elif ((.status | type) != "string" or (.status | length) == 0) then error("missing_status")
                elif (has("git_sha") and (.git_sha | type) != "string") then error("bad_git_sha")
                elif (has("head_sha") and (.head_sha | type) != "string") then error("bad_head_sha")
                elif (has("invocation_id") and (.invocation_id | type) != "string") then error("bad_invocation_id")
                else
                    (if has("findings_count") then
                        if ((.findings_count | type) != "number" or .findings_count < 0 or (.findings_count != (.findings_count | floor))) then
                            error("bad_findings_count")
                        else
                            .findings_count
                        end
                    else
                        0
                    end) as $fc |
                    (if has("git_sha") then .git_sha else "" end) as $gsha |
                    (if has("head_sha") then .head_sha else "" end) as $hsha |
                    (if has("invocation_id") then .invocation_id else "" end) as $vinv |
                    if ($gsha != "" and $hsha != "" and $gsha != $hsha) then "CONFLICT"
                    else
                        (if $gsha != "" then $gsha else $hsha end) as $vsha |
                        if ($exp_sha != "" and $vsha == "") then "MISSING_SHA"
                        elif ($exp_sha != "" and $vsha != $exp_sha) then "STALE"
                        elif ($exp_inv != "" and $vinv != $exp_inv) then "WRONG_INV"
                        elif ((.status == "CLEAN" or .status == "COMPLETE") and $fc == 0) then "PASS"
                        else "BLOCK"
                        end
                    end
                end
            end
        ' "$f" 2>/dev/null)"; then
            parse_errors=$((parse_errors + 1))
            continue
        fi
        case "$parsed" in
            PASS)        passing=$((passing + 1)) ;;
            STALE)       stale=$((stale + 1)); blocking=$((blocking + 1)) ;;
            CONFLICT)    stale=$((stale + 1)); blocking=$((blocking + 1)) ;;
            BLOCK)       blocking=$((blocking + 1)) ;;
            MISSING_SHA) missing_sha=$((missing_sha + 1)) ;;
            WRONG_INV)   wrong_inv=$((wrong_inv + 1)) ;;
            *)           parse_errors=$((parse_errors + 1)) ;;
        esac
    done

    if [[ $total -eq 0 ]]; then
        echo "UNVERIFIABLE: 0 verdict files in $VERDICT_DIR"
        return 3
    fi
    if [[ $parse_errors -gt 0 || $blocking -gt 0 ]]; then
        echo "BLOCKED: ${blocking} blocking, ${parse_errors} parse_error, ${stale} stale, ${missing_sha} missing_sha, ${passing}/${total} passing"
        return 1
    fi
    if [[ $missing_sha -gt 0 || $wrong_inv -gt 0 || $passing -ne $total ]]; then
        echo "UNVERIFIABLE: ${missing_sha} missing_sha, ${wrong_inv} wrong_invocation, ${passing}/${total} passing (fresh commit provenance required)"
        return 3
    fi

    if [[ "$consume_invocation" -eq 1 ]]; then
        local actual_files_json
        actual_files_json="$(printf '%s\n' "${seen_names[@]}" | jq -Rsc 'split("\n") | map(select(length > 0)) | sort')"
        if [[ "$actual_files_json" != "$expected_files_json" ]]; then
            echo "UNVERIFIABLE: verdict file set differs from finalized invocation manifest (expected ${expected_files_json}, got ${actual_files_json})"
            return 3
        fi
        local ctmp="${VERDICT_DIR}/..invocation.consume.$$"
        if ! jq -se --arg ts "$(date -u +%Y-%m-%dT%H:%M:%SZ)" 'if length != 1 then error("multi") else .[0] + {consumed: true, consumed_at: $ts} end' "$marker" > "$ctmp" 2>/dev/null \
           || ! mv "$ctmp" "$marker"; then
            rm -f "$ctmp"
            echo "UNVERIFIABLE: failed to mark review invocation consumed"
            return 3
        fi
    fi

    echo "PASS: ${passing}/${total} verdicts CLEAN/COMPLETE"
    return 0
}

# Get only NEEDS_ATTENTION verdicts with detail paths.
# Output: AGENT  FINDINGS_COUNT  DETAIL_PATH (tab-separated)
verdict_get_attention() {
    [[ -d "$VERDICT_DIR" ]] || return 0
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        local s
        s=$(jq -r '.status // ""' "$f" 2>/dev/null) || s=""
        if [[ "$s" == "NEEDS_ATTENTION" || "$s" == "FAILED" ]]; then
            local agent
            agent="$(basename "$f" .json)"
            jq -r --arg a "$agent" '"\($a)\t\(.findings_count)\t\(.detail_path)"' "$f" 2>/dev/null || true
        fi
    done
}

# Remove all verdict files (called at sprint start).
verdict_clean() {
    [[ -d "$VERDICT_DIR" && ! -L "$VERDICT_DIR" ]] || return 0
    rm -f "$VERDICT_DIR"/*.json "$VERDICT_DIR"/.*.json.tmp "$VERDICT_DIR"/.invocation 2>/dev/null || true
}

# Total tokens spent across all verdicts.
verdict_total_tokens() {
    [[ -d "$VERDICT_DIR" ]] || { echo "0"; return 0; }
    local total=0
    for f in "$VERDICT_DIR"/*.json; do
        [[ -f "$f" ]] || continue
        local t
        t=$(jq -r '.tokens_spent // 0' "$f" 2>/dev/null) || t=0
        total=$((total + t))
    done
    echo "$total"
}
