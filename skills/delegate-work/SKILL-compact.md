# Delegate Work (compact)

Harness-neutral governed delegation for single tasks (role-routed) and multi-task/campaign orchestration (`/clavain:interserve`). Never call `codex` directly — use `dispatch.sh` (or `task-delivery.py` when enrolled), except in T3. In a T3 Code thread (`T3CODE_THREAD_ID` is set) where `delegate_task` is available, resolve the role, then use `delegate_task` instead of `dispatch.sh` everywhere below, under the T3 rule in `docs/canon/reasoning-routing.md`; enrolled work is unchanged.

## Enrolled measured work

For enrolled work, this replaces cached discovery and tier examples below:

```bash
CLAVAIN_ROOT="${CLAVAIN_SOURCE_DIR:-$HOME/projects/Sylveste/os/Clavain}"
python3 "$CLAVAIN_ROOT/scripts/task-delivery.py" \
  --db "${CLAVAIN_TASK_INTERCORE_DB:?set the authoritative Intercore database}" \
  dispatch --enrollment-id "${CLAVAIN_TASK_ENROLLMENT_ID:?enroll before dispatch}" \
  --role deep-execution -- --prompt-file "$TASK_FILE" -C "$PROJECT_DIR" -o "$OUTPUT"
```

Choose `scout`, `routine-execution`, `deep-execution`, or `validation` explicitly. Validation supplies `--producer-identity`; the canonical resolver records the effective validator relationship. Do not select the first cached dispatcher or use `--tier` for enrolled work. Bind actual native session/thread/turn and usage evidence; retain unavailable identities as incomplete. Count failed attempts, validation, repairs and handoff work. Never automatically retry policy blocks or indeterminate outcomes. Execution verdicts cannot grant independent acceptance: record it separately through Intercore decisions. Count shared coordinator requests once under `cohort_shared`; human active minutes require an explicit estimate.

## Single-Task Governed Delegation

The role decides the backend (`config/routing.yaml`). Never choose a backend/model/tier manually or launch forbidden `gpt-6.2-*` seats.
- Roles: `scout` (read-only exploration/docs), `routine-execution` / `deep-execution` (workspace-write implementation/tests), `validation` (read-only review + `--producer-identity`).
- Dispatch with `CLAVAIN_DECISION_CONTEXT="$DECISION_FILE" bash "$DISPATCH" --role {scout|routine-execution|deep-execution|validation} --prompt-file "$TASK_FILE" -C "{project_dir}" -o "/tmp/codex-result-$(date +%s).md" -s {read-only|workspace-write}` (`timeout: 600000`, never `--tier`).
- Check `.verdict` sidecar (retry once max with tighter scope), run the `#delegation-shadow-protocol` / `#executor-role-observation` shadow block, and log `delegation_outcome` to Interspect if present.
- Rules: (1) never call `codex` directly — use `dispatch.sh`, or `delegate_task` in T3; (2) one task per dispatch; (3) retry once max and escalate failures to the caller; (4) always record outcomes (calibration data); (5) don't block on tracking failures; (6) report honestly if a task is too complex for delegated execution.

## Multi-Task & Campaign Orchestration (Interserve Mode)

### Prerequisites & Resolve dispatch.sh
Codex CLI installed (`command -v codex`) when routing to Codex; if unavailable, fall back to `clavain:executing-plans`.
```bash
DISPATCH=$(find ~/.claude/plugins/cache -path '*/clavain/*/scripts/dispatch.sh' 2>/dev/null | head -1)
[ -z "$DISPATCH" ] && DISPATCH=$(find ~/projects/Clavain -name dispatch.sh -path '*/scripts/*' 2>/dev/null | head -1)
```

### Model Tiers & Backends
`--tier fast|deep` reads `config/routing.yaml` capability slots; `ic` and `dispatch.sh` refuse `status: forbidden` (`gpt-6.2-*`) seats fail-closed:
- `fast`: policy-compliant fast seat (e.g., `gpt-6.1-sol`; never forbidden `gpt-6.2-*`) — read-only, verification, quick reviews.
- `deep`: policy-compliant deep seat (e.g., `gpt-6.3-astra`; never forbidden `gpt-6.2-*`) — implementation, complex reasoning.
`--tier` and `-m` are mutually exclusive. For elevated effort: `CLAVAIN_DISPATCH_PROFILE=interserve bash "$DISPATCH" ...`.

- `--to codex` (default) builds `codex exec`; `--to kimi` builds `kimi [-m alias] -p` (tiers: fast→`kimi-code/kimi-for-coding`, deep→`kimi-code/k3`; never bare interactive `kimi`, never `--auto`/`--yolo`; codex-only options `-s`, `-i`, passthrough flags are dropped with a warning).
- `--via zaka` spawns a steerable tmux session (`zaka spawn` + `zaka steer`, prints session name and returns immediately with no verdict/output file; default adapter `claude-code`, `-s`/`-i`/`-o`/`--name` dropped with a warning; requires zaka + tmux).

### Routing & Modes
Single task → Megaprompt | 2+ independent → Parallel delegation | Sequential → Ordered delegation | Complex decision → Debate (`references/debate-mode.md`).
- **Megaprompt:** write `/tmp/codex-task-$(date +%s).md` (goal, files, scoped build/test, `VERDICT: CLEAN | NEEDS_ATTENTION`), dispatch with `CLAVAIN_DISPATCH_PROFILE=interserve bash "$DISPATCH" --prompt-file "$TASK_FILE" -C "$PROJECT_DIR" -o "/tmp/codex-result-$(date +%s).md" -s workspace-write --to auto --class interserve-deep --tier deep` (`timeout: 600000`), check `.verdict`, retry once max, else Split mode (`references/split-mode.md`) or direct edit.
- **Parallel delegation:** classify tasks, check file overlap, write one prompt per task, launch all Bash calls in one message (`timeout: 600000`), verify each (read output, build, scoped tests, diff), then use `clavain:land`.
- **Scope test commands:** always use `-run TestPattern`, `-short`, `-timeout=60s`. NEVER broad `go test ./... -v`.
- **Optional zero-spend routing preview (`calibrating` posture):** run `python3 "$CLAVAIN_ROOT/scripts/elench-route.py" route --preview --request "$ELENCH_REQUEST_JSON" --calibration-state "$CLAVAIN_ROOT/config/elench-calibration-state.json" --policy-file "$CLAVAIN_ROOT/config/fleet-policy.yaml" --markdown` to inspect dynamic ranking, `bound_identity_exhausted` holds, and execution budgets before launch (zero spend, forbids `gpt-6.2-*`, `eligible_for_specialist_promotion: false`, `relaxes_tier1_review: false`; see `references/elench-routing-preview.md`).

---

*For debate mode, Oracle escalation, split mode fallback, shadow observation blocks, or CLI flag reference, read SKILL.md and the `references/` directory.*
