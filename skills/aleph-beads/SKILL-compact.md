---
name: aleph-beads
description: Beads (bd) issue tracking, structured holds, and multi-agent file reservation/conflict recovery; supersedes interphase:beads-workflow and interlock coordination skills.
---

# Aleph Beads (Compact)

## Beads Tracking
- Run `bd` from the workspace tracker root (never a submodule's `.beads/`).
- Use distinct `--actor <agent>` and atomic `bd --actor <agent> update <id> --claim`.
- Priorities: `0`–`4` or `P0`–`P4`. Wire dependencies with `bd dep add <downstream> <upstream>`.
- After creating 5+ beads, consolidate duplicates absorb tiny subtasks into parents.
- **Session close (NEVER skip; work is not done until pushed):** Verify under `clavain:aleph-verify`, run `bd export -o .beads/issues.jsonl` (+ `bd backup sync` if configured), push tracker (`bash .beads/push.sh` or `bd dolt commit && bd dolt push`), and land via `clavain:land`. Rebuild from JSONL only if verified fresh.

## Holds
- Record holds on the bead with ID, revision, owner, reason, authority, scope, release condition, evidence, and next review.
- Revalidate against authoritative sources live; stale notes or closed parents never grant permission. Preserve overlapping holds, human approval gates, and single-use controls.

## Multi-Agent File Coordination
1. **Reserve narrowly** before edits (`ic coordination check`, then `reserve --exclusive --ttl=900 --scope=<checkout path> --pattern=src/main.py`; pattern relative to the root, no `./`).
2. **Release early** right after commit (`release <id>`).
3. **On conflict (do NOT edit the conflicted file):** Inspect holder & `expires_at` → work on unreserved files → ask the holder → wait if expiry `<5m` → escalate to user. Never bypass with `--no-verify` unapproved.

References: [references/cli-reference.md](references/cli-reference.md), [references/file-coordination.md](references/file-coordination.md), [references/troubleshooting.md](references/troubleshooting.md), [references/worktree-safety.md](references/worktree-safety.md). Pairs with `clavain:executing-plans`.
