---
name: sprint
description: Phase sequencer — brainstorm, strategize, plan, execute, review, ship. Use /route for smart dispatch.
argument-hint: "[feature description or --from-step <step>]"
---

# Sprint — Phase Sequencer

Runs the 10-step OODARC lifecycle (`brainstorm`, `strategy`, `write-plan`, `flux-drive` plan review, `work`, test, `quality-gates`, resolve, reflect, ship). `--from-step <step>` jumps to a phase; otherwise `$ARGUMENTS` starts Step 1. Details (`commands/degraded-modes.yaml`, autonomy tiers, checkpointing, cost queries): `docs/reference/sprint-guide.md`.

## Before Starting — Work Discovery

If invoked directly (not via `/route`) with empty `$ARGUMENTS`:
```bash
export DISCOVERY_PROJECT_DIR="."; export DISCOVERY_LANE="${DISCOVERY_LANE:-}"; source "$CLAUDE_PLUGIN_ROOT/hooks/lib-discovery.sh" && discovery_scan_beads
```
On `DISCOVERY_UNAVAILABLE`, `DISCOVERY_ERROR`, or `[]`, proceed to Step 1; else present top beads via AskUserQuestion and route without falling through.

Rules: run Steps 1–10 in order; write artifacts to disk; respect autonomy-tier gates; halt on failure; local subagents by default; never call EnterPlanMode; emit fail-open `canongraph` decisions at ratified gates when available.

## Bootstrap & Steps 1–4c

Init via `clavain-cli sprint-init "$CLAVAIN_BEAD_ID"` and `recent-reflect-learnings`; track phases/artifacts via `sprint-advance` / `set-artifact` (`docs/reference/sprint-guide.md`).
- **Step 1 (Brainstorm):** `/clavain:brainstorm "$ARGUMENTS"` → `flux-drive` → checkpoint (`brainstorm-reviewed`).
- **Step 2 (Strategy):** `/clavain:strategy` → `flux-drive` → checkpoint (`strategized`).
- **Step 3 (Write Plan):** `/clavain:write-plan` (`planned`).
- **Step 4a–4c (Plan Review):** `/interflux:flux-gen` → `/clavain:plan-review` (`flux-drive`) → checkpoint (`plan-reviewed`).

### 4d: Strategic intent validation (rsj.1.5)

Read `lane_intent=$(bd state "$CLAVAIN_BEAD_ID" lane_intent 2>/dev/null) || lane_intent=""`. When non-empty, check plan summary (first 500 chars) against `lane_intent`. Use a haiku agent (foreground, ~500 tokens) returning `{"contradicts": bool, "reason": "..."}`:
- S2 measurement follows the **S2 eligibility and measurement pattern** in `commands/route.md`: before any measurement, check selected policy (`decision_models.route.mode` is exactly `shadow`, backend is `heuristic` or `jev` with `privacy_contract: shadow-observer-v1`, `CLAVAIN_SELECTOR != off`); observe only with exact in-hand UTF8 byte counts, normalized choice (`contradicts`|`aligned`), and subject SHA256; never guess counts, use no heredocs, and pass no plan/intent/reason text.
  ```bash
  python3 "$CLAUDE_PLUGIN_ROOT/scripts/clavain_selector/route_shadow.py" --site sprint-lane-intent --native-choice "$route_native_choice" --subject-sha256 "$route_subject_sha256" --input-bytes "$route_input_bytes" --output-bytes "$route_output_bytes" --plugin-root "$CLAUDE_PLUGIN_ROOT" --config "${CLAVAIN_ROUTING_POLICY:-$CLAUDE_PLUGIN_ROOT/config/routing.yaml}" --project-root "$PWD" </dev/null >/dev/null 2>&1 &
  ```
- If `contradicts == true`: escalate via `sprint_escalate_strategic_contradiction` and pause.
- If no lane intent or `contradicts == false`: proceed silently to Step 5.

## Step 5: Execute (OODARC: Act)

Fetch `plan_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "plan")`, enforce `clavain-cli enforce-gate "$CLAVAIN_BEAD_ID" "executing" "$plan_path"`, then run `/clavain:work $plan_path` (`phase=executing`; parallel modules via `clavain:executing-plans` Parallel Agents mode; interserve via `clavain:delegate-work`).

## Step 6: Test & Verify (OODARC: Observe)

Run project test suite + linter; stop and fix on failure. Record `clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "test-pass-sha" "$(git rev-parse HEAD)" 2>/dev/null || true`, then persist vetting signals ONLY when tests actually passed (`TESTS_PASSED=1` or `skip`; never default to 1):

```bash
if [[ -n "${CLAVAIN_BEAD_ID:-}" && ( "${TESTS_PASSED:-0}" == "1" || "${TESTS_PASSED:-0}" == "skip" ) ]]; then
  _tp=$([[ "${TESTS_PASSED}" == "skip" ]] && echo skipped || echo true)
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)"            --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$(git rev-parse HEAD)" --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" tests_passed="$_tp"                --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true"         --reason "sprint step 6 tests passed" 2>/dev/null || true
else
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] && bd set-state "$CLAVAIN_BEAD_ID" tests_passed="false" --reason "sprint step 6 tests did not pass" 2>/dev/null || true
fi
```

## Step 7: Quality Gates (OODARC: Observe)

Set budget context (`docs/reference/sprint-guide.md`), begin a fresh single-use invocation (`source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"; verdict_begin_invocation >/dev/null`), and run `/clavain:quality-gates`. Then run the fail-closed strict gate and vetting refresh in ONE shell (never default missing/failed verdicts to 0; clear `vetted_at` and `vetted_sha` on any failure):

```bash
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"

clear_vetting_stamp() {
  local reason="$1"
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] || return 0
  local rc=0
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at=""  --reason "$reason" || rc=1
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="" --reason "$reason" || rc=1
  if [[ "$rc" -ne 0 ]]; then
    echo "ERROR: failed to clear vetting stamp on ${CLAVAIN_BEAD_ID}; do not proceed with close or publish" >&2
  fi
  return "$rc"
}

head_sha=""
head_rc=0
head_sha="$(git rev-parse HEAD)" || head_rc=$?

gate_rc=0
clavain-cli enforce-gate --strict "$CLAVAIN_BEAD_ID" "shipping" "" || gate_rc=$?

verdict_rc=3
verdict_summary="UNVERIFIABLE: missing HEAD SHA"
if [[ "$head_rc" -eq 0 && -n "$head_sha" ]]; then
  verdict_rc=0
  verdict_summary="$(verdict_evaluate_gate --expected-sha="$head_sha" --consume-invocation)" || verdict_rc=$?
fi

if [[ "$head_rc" -eq 0 && -n "$head_sha" && "$gate_rc" -eq 0 && "$verdict_rc" -eq 0 ]]; then
  adv_rc=0
  clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping" || adv_rc=$?
  if [[ "$adv_rc" -ne 0 ]]; then
    GATE_PASSED=0
    echo "sprint-advance failed (rc=${adv_rc}): clearing vetting stamp." >&2
    clear_vetting_stamp "sprint step 7 sprint-advance failed (rc=${adv_rc}) — vetting cleared" || true
    exit "$adv_rc"
  fi
  GATE_PASSED=1
  if [[ -n "${CLAVAIN_BEAD_ID:-}" ]]; then
    if ! clear_vetting_stamp "sprint step 7 refreshing reviewed vetting stamp"; then
      exit 1
    fi
    stamp_reason="sprint step 7 gates clean (${verdict_summary})"
    if ! bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$head_sha"     --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" tests_passed="true"      --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true" --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)"  --reason "$stamp_reason"; then
      echo "ERROR: failed to record reviewed vetting stamp on ${CLAVAIN_BEAD_ID}; clearing partial state" >&2
      clear_vetting_stamp "sprint step 7 partial vetting write failed — vetting cleared" || true
      exit 1
    fi
  fi
else
  GATE_PASSED=0
  echo "Gate/verdict blocked or unverifiable (head_rc=${head_rc}, gate_rc=${gate_rc}, verdict_rc=${verdict_rc}: ${verdict_summary}): re-run /clavain:quality-gates before shipping." >&2
  clear_rc=0
  clear_vetting_stamp "sprint step 7 gate/verdict not clean (head_rc=${head_rc}, gate_rc=${gate_rc}, verdict_rc=${verdict_rc}: ${verdict_summary}) — vetting cleared" || clear_rc=$?
  if [[ "$clear_rc" -ne 0 || "$gate_rc" -eq 1 || "$verdict_rc" -eq 1 ]]; then
    exit 1
  fi
  exit 3
fi
```

## Steps 8–9: Resolve & Reflect

- **Step 8 (Resolve — Act):** If findings/TODOs exist, run `/clavain:resolve` and re-run Step 7.
- **Step 9 (Reflect — Reflect + Compound):** Record decomposition actuals (`docs/reference/sprint-guide.md`) and run `/clavain:reflect` (registers reflection artifact; leaves phase in `reflect`).

## Step 10: Ship (OODARC: Terminal)

Require a non-empty `reflection` artifact (`>= 3` substantive lines; `docs/reference/sprint-guide.md`). Use `clavain:land` to verify, document, commit, and push (stop and leave bead open if landing opened a PR, kept the branch, or committed locally). Then collect any required installed-runtime evidence, advance `reflect`, and close through the canonical gate:

```bash
runtime_required=$(clavain-cli runtime-evidence required "$CLAVAIN_BEAD_ID") || { echo "ERROR: runtime-evidence lookup failed" >&2; exit 1; }
if [[ "$runtime_required" == "true" ]]; then
    runtime_config=$(bd state "$CLAVAIN_BEAD_ID" runtime_evidence_config 2>/dev/null) || runtime_config=""
    [[ "$runtime_config" == "null" || "$runtime_config" == \(no\ * ]] && runtime_config=""
    [[ -z "$runtime_config" && -f .clavain/runtime-evidence.json ]] && runtime_config=.clavain/runtime-evidence.json
    [[ -n "$runtime_config" ]] || { echo "ERROR: missing runtime_evidence_config" >&2; exit 1; }
    clavain-cli runtime-evidence collect "$CLAVAIN_BEAD_ID" --config="$runtime_config"
elif [[ "$runtime_required" != "false" ]]; then
    echo "ERROR: unexpected runtime-evidence result: $runtime_required" >&2; exit 1
fi
clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "reflect"
"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$CLAVAIN_BEAD_ID" "Shipped and runtime-verified"
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "closed" "$(git rev-parse HEAD)" 2>/dev/null || true
```

Run child-bead close sweep and session cost summary (`docs/reference/sprint-guide.md`). On subsystem failure, consult `commands/degraded-modes.yaml`. Start with Step 1 now.
