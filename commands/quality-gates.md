---
name: quality-gates
description: Gate orchestrator — prepares diff, delegates review to flux-drive, enforces pass/fail gate
argument-hint: "[files|'all']"
---

# Quality Gates
Guide: `docs/reference/quality-gates-guide.md`. Policy (`config/fleet-policy.yaml`): `v1.3` pin, `v1.4` T3 `delegate_task`, forbid `gpt-6.2-astra`/`gpt-6.2-sol`.
CLI: `clavain_verify_tier.py`; `clavain_review_gate.py` (`--state-dir`/`--repo-id`/`--head-sha`/`--work-key`/`--policy`/`--base-sha`/`--repo-dir`; `clavain_review_gate.py --help`).
Target: `<review_target> #$ARGUMENTS </review_target>`. Keep `REVIEW_EXIT_VERDICT_FILES=()`.

## Phase 1: Analyze Changes
Run `"${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" analyze` (prints `DIFF_LINES`, `CHANGED_FILES`, `REVIEW_TOKENS`, `REVIEW_DEPTH`, `REVIEW_PATH`, `FD_QUALITY_MODEL`; fails closed to `full`).
**Risk:** also run `{ git diff --no-renames --name-only HEAD; git diff --no-renames --cached --name-only; git ls-files --others --exclude-standard; } | python3 "${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}/scripts/review_policy.py" decide` (error→`full`).
**Shortcut:** `DIFF_LINES<20`, `CHANGED_FILES==1`, `REVIEW_PATH=shortcut-eligible` → `interflux:review:fd-quality` (`model: "${FD_QUALITY_MODEL}"`) → Phase 4. **`REVIEW_PATH=full` overrides the size test.** Else `DIFF_PATH="/tmp/qg-diff-$(date +%s).txt"; { git diff HEAD; git diff --cached; } > "$DIFF_PATH"`.

## Phase 2: Dispatch Review
Run `/interflux:flux-drive $DIFF_PATH --phase=quality-gates`; set `FLUX_DRIVE_STATUS` (`0` only on success).
```bash
SHADOW_CHOICE=delegate_flux_drive; SHADOW_OUTCOME=""
case "${FLUX_DRIVE_STATUS:-}" in 0) SHADOW_OUTCOME=success;; [1-9]*) SHADOW_OUTCOME=failure;; esac
SHADOW_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-}}}"
[ -n "$SHADOW_ROOT" ] && python3 "$SHADOW_ROOT/scripts/clavain_selector/delegation_shadow.py" --site quality-gates --native "$SHADOW_CHOICE" --candidate "delegate_flux_drive=flux-drive" --candidate "main_thread_review=main-thread" --state "diff_lines=${DIFF_LINES:-}" --state "changed_files=${CHANGED_FILES:-}" --main-thread-tokens "${SHADOW_DECISION_TOKENS:-}" --native-outcome "$SHADOW_OUTCOME" >/dev/null 2>&1 || true
```
Guard: `"${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" phase2-guard --project-root "$PROJECT_ROOT" --diff-path "$DIFF_PATH" --flux-status "${FLUX_DRIVE_STATUS:-1}"`.

## Phase 2b: Plan Conformance
`criteria_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "acceptance-criteria")`. Missing ⇒ skip 2b. Else run `"${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" verify-seal --criteria-path "$criteria_path"` (`clavain-cli verify-seal "$criteria_path"`; mismatch ⇒ **GATE FAIL**, writes FAILED verdict, skip validator); intact ⇒ run ONE `validation` role, then `"${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" plan-conformance --criteria-path "$criteria_path" --validator-model "$VALIDATOR_MODEL" --validator-policy-hash "$VALIDATOR_POLICY_HASH"`.

## Phase 3: Gate Decision
### 3a0: Ground
`ground_out=$("${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" ground --bead-id "$CLAVAIN_BEAD_ID" --diff-path "$DIFF_PATH" --results-path "${results_path:-}") && printf '%s\n' "$ground_out" && GROUNDED="${ground_out#GROUNDED=}"` (`test-pass-sha` or fresh `CONFORMANCE: PASS`, else `NEEDS_VERIFICATION`).
### 3a0b: Finalize
`"${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" finalize` (fail-closed at `HEAD`).
### 3a: Interspect
Record `.clavain/verdicts/*.json` (guide §3a).
### 3b: Enforce & Advance
Show `{OUTPUT_DIR}/synthesis.md`; `"${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" enforce --bead-id "$CLAVAIN_BEAD_ID" --grounded "$GROUNDED" --output-dir "$OUTPUT_DIR"` (pass `--verdict-file` per `REVIEW_EXIT_VERDICT_FILES`; fires `review_exit_shadow.py`).

## Phase 4: File Findings
If `.beads/`, offer `bd create --title="[quality-gates] <finding>" --type=bug --priority=3`. P1 blocks shipping.
