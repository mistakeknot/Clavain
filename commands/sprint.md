---
name: sprint
description: Phase sequencer — brainstorm, strategize, plan, execute, review, ship. Use /route for smart dispatch.
argument-hint: "[feature description or --from-step <step>]"
---

# Sprint — Phase Sequencer

Runs the 10-step OODARC lifecycle (`brainstorm`, `strategy`, `write-plan`, `flux-drive` plan review, `work`, test, `quality-gates`, resolve, reflect, ship). `--from-step <step>` jumps to a phase; otherwise `$ARGUMENTS` starts Step 1. Details: `docs/reference/sprint-guide.md`.

## Before Starting — Work Discovery

If invoked directly (not via `/route`) with empty `$ARGUMENTS`:
```bash
export DISCOVERY_PROJECT_DIR="."; export DISCOVERY_LANE="${DISCOVERY_LANE:-}"; source "$CLAUDE_PLUGIN_ROOT/hooks/lib-discovery.sh" && discovery_scan_beads
```
On `DISCOVERY_UNAVAILABLE`, `DISCOVERY_ERROR`, or `[]`, proceed to Step 1; else present top beads via AskUserQuestion and route without falling through.

Rules: run Steps 1–10 in order; write artifacts to disk; respect autonomy-tier gates (Tier 3: AskUserQuestion at checkpoints; Tier 2 Step 4c plan review: stop on P0/P1); halt on failure; local subagents by default; never call EnterPlanMode; emit fail-open `canongraph` decisions at ratified gates.

## Bootstrap & Steps 1–4c

Init via `clavain-cli sprint-init "$CLAVAIN_BEAD_ID"` and `recent-reflect-learnings`; track phases/artifacts via `sprint-advance` / `set-artifact` (`docs/reference/sprint-guide.md`).
- **Step 1 (Brainstorm):** `/clavain:brainstorm "$ARGUMENTS"` → `/interflux:flux-review --quality=balanced` (behind calibration check) → checkpoint (`brainstorm-reviewed`).
- **Step 2 (Strategy):** `/clavain:strategy` → `flux-drive` → checkpoint (`strategized`).
- **Step 3 (Write Plan):** `/clavain:write-plan` (`planned`).
- **Step 4a–4c (Plan Review):** `/interflux:flux-gen` → `/clavain:plan-review` (`flux-drive`) → checkpoint (`plan-reviewed`; Tier 2 stops on P0/P1, Tier 3 asks).

### 4d: Strategic intent validation (rsj.1.5)

Read `lane_intent=$(bd state "$CLAVAIN_BEAD_ID" lane_intent 2>/dev/null) || lane_intent=""`. When non-empty, check plan summary (first 500 chars) against `lane_intent`. Use a haiku agent (foreground, ~500 tokens) returning `{"contradicts": bool, "reason": "..."}`:
- S2 measurement follows the **S2 eligibility and measurement pattern** in `commands/route.md` (`decision_models.route.mode` is exactly `shadow`, `heuristic`/`jev`, `CLAVAIN_SELECTOR != off`; exact in-hand UTF8 byte counts, normalized choice, subject SHA256; never guess, no heredocs, no plan/intent/reason text):
  ```bash
  python3 "$CLAUDE_PLUGIN_ROOT/scripts/clavain_selector/route_shadow.py" --site sprint-lane-intent --native-choice "$route_native_choice" --subject-sha256 "$route_subject_sha256" --input-bytes "$route_input_bytes" --output-bytes "$route_output_bytes" --plugin-root "$CLAUDE_PLUGIN_ROOT" --config "${CLAVAIN_ROUTING_POLICY:-$CLAUDE_PLUGIN_ROOT/config/routing.yaml}" --project-root "$PWD" </dev/null >/dev/null 2>&1 &
  ```
- If `contradicts == true`: escalate via `sprint_escalate_strategic_contradiction "$CLAVAIN_BEAD_ID" "$lane_name" "$reason"` and emit pause `echo "strategic_contradiction|plan-reviewed|$reason"`.
- If no lane intent or `contradicts == false`: proceed silently to Step 5.

## Step 5: Execute (OODARC: Act)

Fetch `plan_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "plan")`, enforce `clavain-cli enforce-gate "$CLAVAIN_BEAD_ID" "executing" "$plan_path"`, then run `/clavain:work $plan_path` (`phase=executing`; parallel modules via `clavain:executing-plans` Parallel Agents mode; interserve via `clavain:delegate-work`).

## Step 6: Test & Verify (OODARC: Observe)

Run tests + linter; stop on failure. Set `test-pass-sha` (`clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "test-pass-sha" "$(git rev-parse HEAD)" 2>/dev/null || true`), then persist vetting ONLY when tests passed (`TESTS_PASSED=1` or `skip`; never default to 1):
```bash
if [[ -n "${CLAVAIN_BEAD_ID:-}" && ( "${TESTS_PASSED:-0}" == "1" || "${TESTS_PASSED:-0}" == "skip" ) ]]; then
  _tp=$([[ "${TESTS_PASSED}" == "skip" ]] && echo skipped || echo true)
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)" --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$(git rev-parse HEAD)" --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" tests_passed="$_tp" --reason "sprint step 6 tests passed" 2>/dev/null || true
  bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true" --reason "sprint step 6 tests passed" 2>/dev/null || true
else
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] && bd set-state "$CLAVAIN_BEAD_ID" tests_passed="false" --reason "sprint step 6 tests failed" 2>/dev/null || true
fi
```

## Step 7: Quality Gates (OODARC: Observe)

Set budget context (guide), begin fresh invocation (`source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"; verdict_begin_invocation >/dev/null`), run `/clavain:quality-gates`, then run fail-closed strict gate + vetting refresh in ONE shell (clear `vetted_at`/`vetted_sha` on any failure):
```bash
source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh"
clear_vetting_stamp() {
  local reason="$1" rc=0
  [[ -n "${CLAVAIN_BEAD_ID:-}" ]] || return 0
  bd set-state "$CLAVAIN_BEAD_ID" vetted_at="" --reason "$reason" || rc=1
  bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="" --reason "$reason" || rc=1
  [[ "$rc" -eq 0 ]] || echo "ERROR: failed to clear vetting stamp on ${CLAVAIN_BEAD_ID}" >&2
  return "$rc"
}
head_sha=""; head_rc=0; head_sha="$(git rev-parse HEAD)" || head_rc=$?
gate_rc=0; clavain-cli enforce-gate --strict "$CLAVAIN_BEAD_ID" "shipping" "" || gate_rc=$?
verdict_rc=3; verdict_summary="UNVERIFIABLE: missing HEAD SHA"
if [[ "$head_rc" -eq 0 && -n "$head_sha" ]]; then
  verdict_rc=0; verdict_summary="$(verdict_evaluate_gate --expected-sha="$head_sha" --consume-invocation)" || verdict_rc=$?
fi
if [[ "$head_rc" -eq 0 && -n "$head_sha" && "$gate_rc" -eq 0 && "$verdict_rc" -eq 0 ]]; then
  adv_rc=0; clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping" || adv_rc=$?
  if [[ "$adv_rc" -ne 0 ]]; then
    GATE_PASSED=0; clear_vetting_stamp "sprint step 7 sprint-advance failed (rc=${adv_rc})" || true; exit "$adv_rc"
  fi
  GATE_PASSED=1
  if [[ -n "${CLAVAIN_BEAD_ID:-}" ]]; then
    clear_vetting_stamp "sprint step 7 refreshing reviewed vetting stamp" || exit 1
    stamp_reason="sprint step 7 gates clean (${verdict_summary})"
    if ! bd set-state "$CLAVAIN_BEAD_ID" vetted_sha="$head_sha" --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" tests_passed="true" --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" sprint_or_work_flow="true" --reason "$stamp_reason" \
      || ! bd set-state "$CLAVAIN_BEAD_ID" vetted_at="$(date +%s)" --reason "$stamp_reason"; then
      clear_vetting_stamp "sprint step 7 partial vetting write failed" || true; exit 1
    fi
  fi
else
  GATE_PASSED=0
  echo "Gate/verdict blocked (head_rc=${head_rc}, gate_rc=${gate_rc}, verdict_rc=${verdict_rc}: ${verdict_summary})." >&2
  clear_rc=0; clear_vetting_stamp "sprint step 7 gate/verdict not clean (${verdict_summary})" || clear_rc=$?
  [[ "$clear_rc" -ne 0 || "$gate_rc" -eq 1 || "$verdict_rc" -eq 1 ]] && exit 1
  exit 3
fi
```

## Steps 8–9: Resolve & Reflect

- **Step 8 (Resolve — Act):** If findings/TODOs exist, run `/clavain:resolve` and re-run Step 7.
- **Step 9 (Reflect — Reflect + Compound):** Record decomposition actuals (`docs/reference/sprint-guide.md`), advance `shipping → reflect` via `clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping"`, then run `/clavain:reflect` (captures reflection artifact only; leaves run in `reflect` for Step 10's terminal advance).

## Step 10: Ship (OODARC: Terminal)

**Reflect gate (firm, fail-closed):**
```bash
reflect_artifact=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "reflection" 2>/dev/null) || reflect_artifact=""
[[ -n "$reflect_artifact" && -f "$reflect_artifact" ]] || { echo "ERROR: Step 10 requires a reflect artifact. Run /reflect first." >&2; exit 1; }
body_lines=$(awk 'BEGIN{fm=0; count=0} /^---$/{fm++; next} fm>=2 && /[^ \t]/{count++} END{print count}' "$reflect_artifact")
[[ "$body_lines" -ge 3 ]] || { echo "ERROR: Reflect artifact has $body_lines substantive lines (minimum: 3)." >&2; exit 1; }
```

Use `clavain:land` to verify, document, commit, and push (do not continue until push succeeds; stop and leave bead open if landing opened a PR, kept the branch, or committed locally). Then collect required installed-runtime evidence, advance `reflect`, and close via the canonical gate (neither step is best-effort; failure leaves bead open):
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
clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "reflect" || exit 1
"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$CLAVAIN_BEAD_ID" "Shipped and runtime-verified"
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "closed" "$(git rev-parse HEAD)" 2>/dev/null || true
```

Run child-bead close sweep and session cost summary (`docs/reference/sprint-guide.md`). On failure, consult `commands/degraded-modes.yaml`. Start with Step 1 now.
