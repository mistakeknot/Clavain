---
name: quality-gates
description: Gate orchestrator — prepares diff, delegates review to flux-drive, enforces pass/fail gate
argument-hint: "[optional: specific files or 'all' for full diff]"
---

# Quality Gates

Composes `flux-drive`; owns pass/fail (`docs/reference/quality-gates-guide.md`).
- **Policy (`config/fleet-policy.yaml`):** `policy-v1.3` Wave B pin; `policy-v1.4` native T3 `delegate_task`; `gpt-6.2-astra`/`gpt-6.2-sol` forbidden.
- **Tiering:** `scripts/clavain_verify_tier.py --repo <repo> --base <base> --head <head> --policy config/fleet-policy.yaml` (no self-classification).
- **Admission/merge gate:** `scripts/clavain_review_gate.py {admit|consume|record-receipt|check-merge}` needs `--state-dir`, `--repo-id`, `--head-sha` on all subcommands; `--work-key`, `--policy`, `--base-sha`, `--repo-dir` on `admit`/`check-merge` (`scripts/clavain_review_gate.py --help` for `--admission-id`, `--producer-family`, `--verdict`, etc.).

Phases 1–4; findings → `{OUTPUT_DIR}/`; FAIL blocks shipping. Target: `<review_target> #$ARGUMENTS </review_target>` (empty → working diff).

## Phase 1: Analyze Changes

Run-local `REVIEW_EXIT_VERDICT_FILES=()` (never glob `.clavain/verdicts`).
```bash
DIFF_LINES=$(( $(git diff HEAD | wc -l) + $(git diff --cached | wc -l) ))
CHANGED_FILES=$(( $(git diff --name-only HEAD | wc -l) + $(git diff --cached --name-only | wc -l) ))
REVIEW_TOKENS=$(( DIFF_LINES * 4 )); REVIEW_DEPTH=2
export CLAVAIN_REVIEW_TOKENS="$REVIEW_TOKENS" CLAVAIN_REVIEW_FILE_COUNT="$CHANGED_FILES" CLAVAIN_REVIEW_DEPTH="$REVIEW_DEPTH"
SHIP_CLASS_LIB="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/lib-ship-class.sh"
if [[ -r "$SHIP_CLASS_LIB" ]]; then
  source "$SHIP_CLASS_LIB"
  { git diff --name-only HEAD; git diff --cached --name-only; } | review_path_decision
else
  echo "REVIEW_PATH=full"
  echo "REVIEW_PATH_REASON=cannot resolve lib-ship-class.sh at ${SHIP_CLASS_LIB} — failing closed"
fi
```

**Risk policy:** also run `{ git diff --no-renames --name-only HEAD; git diff --no-renames --cached --name-only; git ls-files --others --exclude-standard; } | python3 "${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/review_policy.py" decide` (error → `full`; never overrides `REVIEW_PATH=full`; `CLAVAIN_REVIEW_POLICY=off` needs approval).

**Shortcut:** `DIFF_LINES < 20`, `CHANGED_FILES == 1`, `REVIEW_PATH=shortcut-eligible` → run `interflux:review:fd-quality` (`model: "${FD_QUALITY_MODEL}"`) → Phase 4. **`REVIEW_PATH=full` overrides the size test.**
```bash
ROUTING_LIB="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/lib-routing.sh"
if [[ -f "$ROUTING_LIB" ]]; then
  source "$ROUTING_LIB"; declare -F _routing_load_cache >/dev/null && _routing_load_cache
  _ROUTING_CX_MODE="${CLAVAIN_QG_COMPLEXITY_MODE:-shadow}"
  FD_QUALITY_ROUTE=$(routing_resolve_agents --phase "quality-gates" --agents "fd-quality" --prompt-tokens "$REVIEW_TOKENS" --file-count "$CHANGED_FILES" --reasoning-depth "$REVIEW_DEPTH") || FD_QUALITY_ROUTE="{}"
  FD_QUALITY_MODEL=$(printf '%s' "$FD_QUALITY_ROUTE" | jq -r '."fd-quality" // "sonnet"' 2>/dev/null || echo sonnet)
else FD_QUALITY_MODEL="sonnet"; fi
```

Otherwise write `DIFF_PATH="/tmp/qg-diff-$(date +%s).txt"` (`git diff HEAD` + `--cached`).

## Phase 2: Dispatch Review

`/interflux:flux-drive $DIFF_PATH --phase=quality-gates`

Set `FLUX_DRIVE_STATUS` (`0` only on success):
```bash
export FLUX_DRIVE_STATUS="${FLUX_DRIVE_STATUS:-1}"
```

Delegation shadow (`docs/reference/delegation-shadow.md`):
```bash
SHADOW_CHOICE=delegate_flux_drive; SHADOW_OUTCOME=""
case "${FLUX_DRIVE_STATUS:-}" in 0) SHADOW_OUTCOME=success;; [1-9]*) SHADOW_OUTCOME=failure;; esac
SHADOW_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}"
[ -n "$SHADOW_ROOT" ] && python3 "$SHADOW_ROOT/scripts/clavain_selector/delegation_shadow.py" --site quality-gates --native "$SHADOW_CHOICE" --candidate "delegate_flux_drive=Delegate agent triage, dispatch and synthesis to flux-drive" --candidate "main_thread_review=Main thread selects and runs review agents itself" --state "diff_lines=${DIFF_LINES:-}" --state "changed_files=${CHANGED_FILES:-}" --main-thread-tokens "${SHADOW_DECISION_TOKENS:-}" --native-outcome "$SHADOW_OUTCOME" >/dev/null 2>&1 || true
```

Copy synthesis + fail-closed synthesis & ship-class `fd-safety` guard (guide §Phase 2):
```bash
DIFF_STEM=$(basename "$DIFF_PATH" .txt); OUTPUT_DIR="${PROJECT_ROOT}/.clavain/quality-gates"; mkdir -p "$OUTPUT_DIR"
for _f in synthesis.md synthesis.json; do cp -p "${PROJECT_ROOT}/docs/research/flux-drive/${DIFF_STEM}/$_f" "$OUTPUT_DIR/$_f" 2>/dev/null || true; done
SYNTH_MD="$OUTPUT_DIR/synthesis.md"; SYNTH_JSON="$OUTPUT_DIR/synthesis.json"
[[ "${FLUX_DRIVE_STATUS:-1}" -eq 0 && -f "$SYNTH_MD" && -f "$SYNTH_JSON" && ! "$SYNTH_MD" -ot "$DIFF_PATH" && ! "$SYNTH_JSON" -ot "$DIFF_PATH" ]] || { echo "quality-gates: flux-drive failed or synthesis missing/stale." >&2; exit 1; }
SHIP_CLASS_LIB="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/lib-ship-class.sh"
[[ -r "$SHIP_CLASS_LIB" ]] || { echo "quality-gates: missing lib-ship-class.sh." >&2; exit 1; }
source "$SHIP_CLASS_LIB"
if grep -E '^\+\+\+ b/' "$DIFF_PATH" 2>/dev/null | sed 's|^+++ b/||' | grep -Eq "$CLAVAIN_SHIP_CLASS_RE"; then
  if [[ -n "${CLAVAIN_SKIP_SECURITY:-}" ]]; then
    echo "quality-gates: [WARNING] fd-safety bypassed via CLAVAIN_SKIP_SECURITY." >&2
    mkdir -p .clavain/verdicts 2>/dev/null || true
    printf '{"agent":"fd-safety","status":"SKIPPED_SHIP_CLASS","findings_count":0,"model":"none","reason":"%s","ts":"%s"}\n' "${CLAVAIN_SKIP_SECURITY//\"/\'}" "$(date -u +%FT%TZ)" > .clavain/verdicts/fd-safety.json 2>/dev/null || true
  else
    FD_SAFETY_MD="$OUTPUT_DIR/fd-safety.md"
    [[ -f "$FD_SAFETY_MD" && ! "$FD_SAFETY_MD" -ot "$DIFF_PATH" ]] || { echo "quality-gates: ship-class diff needs fresh fd-safety." >&2; exit 1; }
  fi
fi
```

## Phase 2b: Plan Conformance

If `acceptance-criteria` exists: `clavain-cli verify-seal`, run ONE `validation` role (`dispatch.sh --role validation --producer-identity "$EXECUTOR_MODEL"` → `CONFORMANCE: PASS|FAIL`), write verdict, log `plan_execution_outcome` (guide §2b):
```bash
results_path="${criteria_path%.criteria.md}.criteria-results.md"
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "criteria-results" "$results_path" 2>/dev/null || true
conf_status="CLEAN"; conf_findings=0
grep -q 'CONFORMANCE: FAIL' "$results_path" && { conf_status="NEEDS_ATTENTION"; conf_findings=$(grep -c '| *fail' "$results_path" || echo 1); }
mkdir -p .clavain/verdicts; conf_head_sha=$(git rev-parse HEAD 2>/dev/null || echo "")
jq -n --arg s "$conf_status" --argjson f "$conf_findings" --arg d "$results_path" --arg vm "${VALIDATOR_MODEL:-}" --arg ph "${VALIDATOR_POLICY_HASH:-}" --arg h "$conf_head_sha" \
  '(($vm|test("\\S")) and ($ph|test("\\S"))) as $identified | (if $identified then $s else "UNKNOWN" end) as $status | {type:"plan-conformance", status:$status, model:$vm, policy_hash:$ph, tokens_spent:null, files_changed:0, findings_count:$f, summary:("plan conformance: " + $status), detail_path:$d, timestamp:(now|todate), session_id:(env.CLAUDE_SESSION_ID // "unknown")} + (if ($h | length) > 0 then {git_sha:$h} else {} end)' \
  > .clavain/verdicts/plan-conformance.json
```

## Phase 3: Gate Decision

### 3a0: Compute Grounding
```bash
BEAD_ID="${CLAVAIN_BEAD_ID:-}"; GROUNDED=""; HEAD_SHA=$(git rev-parse HEAD 2>/dev/null) || HEAD_SHA=""
if [[ -n "$BEAD_ID" ]]; then
  TEST_SHA=$(clavain-cli get-artifact "$BEAD_ID" "test-pass-sha" 2>/dev/null) || TEST_SHA=""
  [[ -n "$TEST_SHA" && "$TEST_SHA" == "$HEAD_SHA" ]] && GROUNDED="test-pass-sha@HEAD"
fi
if [[ -z "$GROUNDED" && -n "${results_path:-}" && -f "${results_path:-/nonexistent}" ]] && grep -q 'CONFORMANCE: PASS' "$results_path" 2>/dev/null && [[ ! "$results_path" -ot "$DIFF_PATH" ]]; then
  GROUNDED="criteria-results"
fi
if [[ -z "$GROUNDED" ]]; then
  mkdir -p .clavain/verdicts
  jq -n --arg h "${HEAD_SHA:-unknown}" '{type:"grounding", status:"NEEDS_VERIFICATION", verification_state:"UNVERIFIABLE", model:"none", findings_count:0, summary:"review verdict has no corroborating signal: no test-pass-sha at HEAD, no fresh criteria-results", head_sha:$h, timestamp:(now|todate)}' > .clavain/verdicts/grounding.json
else rm -f .clavain/verdicts/grounding.json; fi
```

### 3a0b: Finalize & Bind Verdicts (fail-closed)
```bash
HEAD_SHA=$(git rev-parse --verify HEAD 2>/dev/null) || { echo "quality-gates: no HEAD. Gate FAILS CLOSED." >&2; exit 1; }
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"
verdict_finalize_invocation "$HEAD_SHA" >/dev/null || { echo "quality-gates: finalize failed. Gate FAILS CLOSED." >&2; exit 1; }
```

### 3a: Interspect Verdicts
Record `.clavain/verdicts/*.json` fail-open (guide §3a).

### 3b: Ground, Enforce Gate & Advance
Present `{OUTPUT_DIR}/synthesis.md`. CLEAN requires `$GROUNDED`; else `NEEDS_VERIFICATION`.
```bash
REVIEW_EXIT_NATIVE=continue
[[ -n "$GROUNDED" ]] || echo "quality-gates: NEEDS_VERIFICATION — no signal at HEAD." >&2
if [[ -n "$BEAD_ID" ]]; then
  clavain-cli set-artifact "$BEAD_ID" "quality-verdict" "${OUTPUT_DIR}/synthesis.md" 2>/dev/null || true
  if [[ -z "$GROUNDED" ]]; then :
  elif ! clavain-cli enforce-gate "$BEAD_ID" "shipping" ""; then
    echo "Gate blocked: re-run /clavain:quality-gates or set CLAVAIN_SKIP_GATE='reason'." >&2
  else
    clavain-cli advance-phase "$BEAD_ID" "shipping" "Quality gates passed (grounded: ${GROUNDED})" "" && REVIEW_EXIT_NATIVE=exit
  fi
fi
```

Early-exit shadow:
```bash
if [[ -n "${REVIEW_EXIT_LOOP_ID:-${CLAVAIN_BEAD_ID:-}}" && -n "${REVIEW_EXIT_NATIVE:-}" ]]; then
  REVIEW_EXIT_VERDICT_ARGS=(); for vf in "${REVIEW_EXIT_VERDICT_FILES[@]}"; do REVIEW_EXIT_VERDICT_ARGS+=(--verdict-file "$vf"); done
  ( python3 "${CLAUDE_PLUGIN_ROOT}/scripts/review_exit_shadow.py" --project "$PWD" --loop "${REVIEW_EXIT_LOOP_ID:-$CLAVAIN_BEAD_ID}" --native "$REVIEW_EXIT_NATIVE" "${REVIEW_EXIT_VERDICT_ARGS[@]}" </dev/null >/dev/null 2>&1 & ) || true
fi
```

## Phase 4: File Findings
If `.beads/` exists, offer `bd create --title="[quality-gates] <finding>" --type=bug --priority=3`. P1 blocks shipping.
