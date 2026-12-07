# Interserve (compact)

Dispatch tasks to Codex CLI agents. Claude orchestrates — planning, dispatching, verifying, committing.

## Enrolled measured work

For enrolled work, this replaces cached discovery and tier examples below:

```bash
CLAVAIN_ROOT="${CLAVAIN_SOURCE_DIR:-$HOME/projects/Sylveste/os/Clavain}"
python3 "$CLAVAIN_ROOT/scripts/task-delivery.py" \
  --db "${CLAVAIN_TASK_INTERCORE_DB:?set the authoritative Intercore database}" \
  dispatch --enrollment-id "${CLAVAIN_TASK_ENROLLMENT_ID:?enroll before dispatch}" \
  --role deep-execution -- --prompt-file "$TASK_FILE" -C "$PROJECT_DIR" -o "$OUTPUT"
```

Choose `scout`, `routine-execution`, `deep-execution`, or `validation` explicitly.
Validation supplies `--producer-identity`; the canonical resolver records the
effective validator relationship. Do not select the first cached
dispatcher or use `--tier` for enrolled work. Bind actual native session/thread/
turn and usage evidence; retain unavailable identities as incomplete. Count
failed attempts, validation, repairs and handoff work. Never automatically retry
policy blocks or indeterminate outcomes. Execution verdicts cannot grant
independent acceptance: record it separately through Intercore decisions. Count
shared coordinator requests once under `cohort_shared`; human active minutes
require an explicit estimate.

## Prerequisites

Codex CLI installed (`command -v codex`). If unavailable, fall back to `clavain:subagent-driven-development`.

## Step 0: Resolve dispatch.sh

```bash
DISPATCH=$(find ~/.claude/plugins/cache -path '*/clavain/*/scripts/dispatch.sh' 2>/dev/null | head -1)
[ -z "$DISPATCH" ] && DISPATCH=$(find ~/projects/Clavain -name dispatch.sh -path '*/scripts/*' 2>/dev/null | head -1)
```

**NEVER call `codex` directly.** Always use `dispatch.sh`.

## Model Tiers

| Tier | Model | Use for |
|------|-------|---------|
| fast | gpt-5.3-codex-spark | Read-only, verification, quick reviews |
| deep | gpt-5.3-codex | Implementation, complex reasoning |

`--tier` and `-m` are mutually exclusive. For x-high: `CLAVAIN_DISPATCH_PROFILE=interserve bash "$DISPATCH" ...`

## Backend Selection (`--to`)

`--to` takes `codex|kimi|claude|flere|acp|auto`; codex and kimi are the delegation backends described next. `claude` is a one-shot review seat, `flere` an explicit admitted read-only worker, `acp` the confined cross-lab review seat (`gemini-4-neon`; only as the resolved `--role cross-lab-review` child, see `docs/guides/acp-review-seat.md`), `auto` ordered executor failover. Do not select `acp` or `flere` by hand for delegation.

`--to codex` (default) builds `codex exec`; `--to kimi` builds `kimi [-m alias] -p` — use kimi for second opinions from a different model family. Kimi tiers: fast→`kimi-code/kimi-for-coding`, deep→`kimi-code/k3` (falls back to kimi `default_model` if the alias is undefined). Never dispatch via bare interactive `kimi` — always `kimi -p` (dispatch.sh handles this); do NOT add `--auto`/`--yolo`, kimi v0.29 rejects them in prompt mode. Codex-only options (`-s`, `-i`, passthrough flags) are dropped with a warning on the kimi path.

`--via zaka` spawns a steerable tmux session instead of a one-shot exec (`zaka spawn` + `zaka steer`, prints session name, returns immediately — no verdict/output file). Use for long-running work you want to steer or kill (`zaka steer`/`zaka kill`); use the default exec for fire-and-forget with a verdict. Adapter defaults to `claude-code`; `--to codex|kimi|claude-code` map to same-named adapters. Requires zaka + tmux.

## Routing

| Situation | Mode |
|-----------|------|
| Single task | Megaprompt |
| 2+ independent tasks | Parallel delegation |
| Sequential dependent tasks | Ordered delegation |
| Complex decision first | Debate (see references/debate-mode.md) |

## Megaprompt Mode

1. Write prompt file: goal, files, build/test commands, verdict suffix (`VERDICT: CLEAN | NEEDS_ATTENTION`)
2. Save to `/tmp/codex-task-$(date +%s).md`
3. Dispatch:
   ```bash
   CLAVAIN_DISPATCH_PROFILE=interserve bash "$DISPATCH" \
     --prompt-file "$TASK_FILE" -C "$PROJECT_DIR" \
     -o "/tmp/codex-result-$(date +%s).md" -s workspace-write --tier deep
   ```
   Use `timeout: 600000`.
4. Read `.verdict` sidecar first. `pass` → trust. `warn`/`fail` → read full output, retry once.
5. If retry fails: offer Split mode, direct edit, or skip.

## Parallel Delegation

1. Classify tasks: independent → Codex, exploratory → Claude subagent, sequential → ordered dispatch
2. Check file overlap — combine or serialize conflicting tasks
3. Write one prompt file per task
4. Launch all Bash calls in a single message. `timeout: 600000` each.
5. Verify each: read output, build, test, review diff. Use `clavain:landing-a-change` to commit.

## Scope test commands

Always use `-run TestPattern`, `-short`, `-timeout=60s`. NEVER broad `go test ./... -v`.

---

*For debate mode, Oracle escalation, split mode fallback, or CLI flag reference, read the references/ directory.*
