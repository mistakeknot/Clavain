---
name: aleph-beads
description: Beads (bd) issue tracking, structured holds, and keeping several agents out of each other's files; supersedes interphase:beads-workflow and interlock coordination skills.
---

# Aleph Beads (Compact)

## Beads Tracking
- Run `bd` from the workspace tracker root (never archived submodule `.beads/`).
- Use distinct `--actor <agent>` and atomic `bd --actor <agent> update <id> --claim`.
- Priorities: `0`–`4` or `P0`–`P4`. Wire dependencies with `bd dep add <downstream> <upstream>`.
- After creating 5+ beads, consolidate duplicates and absorb tiny subtasks into parents.
- **Session close (NEVER skip; work is not done until pushed):** Verify under `clavain:aleph-verify`, run `bd export -o .beads/issues.jsonl` (+ `bd backup sync` if configured), push tracker (`bash .beads/push.sh` or `bd dolt commit && bd dolt push`), and land via `clavain:land`. Rebuild from JSONL only if verified fresh.

## Holds
- Record holds on the bead with ID, revision, owner, reason, authority, scope, release condition, evidence, and next review.
- Revalidate against authoritative sources live; stale notes or closed parents never grant permission. Preserve overlapping holds, human approval gates, and single-use controls.

## Several Agents in One Repository
1. **One worktree per agent**, so edits can't collide.
2. **Shared checkout: only one edits at a time.** Whoever starts the agents names the editor; the others only read. The next one edits once the editor has committed and said so. Not named: ask. (One coordinator's parallel run instead splits the files beforehand.)
3. **Uncommitted changes that aren't yours: do NOT edit the conflicted file.** Ask their author, else the user. Never stash, overwrite or commit them, or skip Git hooks unapproved.

References: [references/cli-reference.md](references/cli-reference.md), [references/troubleshooting.md](references/troubleshooting.md), [references/worktree-safety.md](references/worktree-safety.md). Pairs with `clavain:executing-plans`.
