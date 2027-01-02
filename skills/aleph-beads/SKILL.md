---
name: aleph-beads
description: Persistent multi-session issue tracking with Beads (bd), structured holds, and keeping several agents out of each other's files; supersedes interphase:beads-workflow, interlock:coordination-protocol, and interlock:conflict-recovery.
---

# Aleph Beads — Issue Tracking, Holds & Shared Repositories

Use Beads (`bd`) for work that spans sessions, has dependencies, or involves multiple agents. Use lightweight in-session task state for ephemeral single-session checklists.

## Tracker Location & Actor Hygiene

- **Workspace tracker root:** Run `bd` from the repository or workspace hub directory whose `.beads/` binds the active Dolt tracker (never from an archived/read-only submodule `.beads/` or a fenced legacy workspace). From remote hosts, use the configured operator adapter if present.
- **Distinct actor & atomic claim:** Always pass a distinct `--actor <role-or-agent>` and claim work atomically (`bd update <id> --claim`) so concurrent agents cannot double-claim the same item.
- **Dolt & JSONL backup/recovery (`bd` 1.1+):** `.beads/dolt/` holds the live Dolt DB (gitignored). Run `bd export -o .beads/issues.jsonl`, `bd backup sync` (if configured), and `bd dolt commit && bd dolt push` (or `bash .beads/push.sh`). Rebuild via `bd init -p <prefix> --from-jsonl --skip-agents --skip-hooks` only when JSONL is verified fresh — stale JSONL discards newer Dolt commits.

## Essential Beads Commands

```bash
# Discover & inspect
bd ready                                           # Unblocked open issues
bd list --status=open                              # All open issues
bd list --status=in_progress                       # Active work
bd blocked                                         # Blocked issues
bd show <id>                                       # Full details, deps, comments

# Create (priority 0-4 or P0-P4; never "high"/"medium"/"low")
bd create --title="..." --type=task|bug|feature|epic|decision --priority=2
bd create --title="Subtask" --parent=<epic-id> --priority=2

# Claim, annotate, wire deps, close
bd --actor <agent> update <id> --claim             # Atomic claim (fails if already claimed)
bd --actor <agent> comments add <id> "..."         # Record verified progress/receipts
bd dep add <downstream-id> <upstream-id>           # Explicit dependency
bd --actor <agent> close <id> --reason="..."       # Close with concrete evidence
```

## Holds & Blocker Hygiene

When work is genuinely blocked or paused, record a structured hold on the bead rather than leaving an informal comment:
- Capture: **hold ID, revision, owner, reason, authority, affected actions/resources, release condition, evidence, and next review**.
- **Revalidate live** against the authoritative source on handoff, resume, dependency change, and before declaring or clearing a blocker — stale inbox notes, elapsed time, or closed parents never grant permission.
- Preserve overlapping holds, human approval gates, and single-use controls while continuing eligible work outside the hold's scope.

## Several Agents in One Repository

1. **Give each agent its own worktree.** Then their edits can't collide.
2. **If agents must share a checkout, only one edits at a time.** Whoever starts them names the editor before the first edit; the others only read. The editor commits, says so, and only then does the next one edit. If nobody named you, ask before you edit. Only a parallel run under one coordinator differs (`clavain:executing-plans`, `clavain:delegate-work`): it splits the files beforehand, and each agent edits only its own.
3. **If a file has uncommitted changes that you didn't make, do NOT edit the file.** Work elsewhere, or ask the agent whose changes they are, else the user. Never stash, overwrite or commit them, and never skip a Git hook without explicit user approval.

## Batch-Creation Consolidation & Session Close

- **After creating 5+ beads** (from an audit, review, or plan): run `bd list --status=open`, merge same-file duplicates, absorb tiny subtasks into parent acceptance criteria, add missing `bd dep add` links, and ensure every bead has concrete acceptance criteria.
- **Session close protocol (NEVER skip; work is not done until pushed):**
  1. Verify code/tests under `clavain:aleph-verify` and record receipts on the bead.
  2. Export/sync tracker state: `bd export -o .beads/issues.jsonl` (plus `bd backup sync` if a backup destination is configured), then push tracker state via `bash .beads/push.sh` (when present) or `bd dolt commit && bd dolt push`.
  3. Push git changes / prepare PR handoff via `clavain:land`.

## References (Load on Demand)

- [references/cli-reference.md](references/cli-reference.md) — full `bd` 1.1.2+ flags, Dolt export/backup/push, and maintenance commands
- [references/troubleshooting.md](references/troubleshooting.md) — Dolt recovery, sync conflicts, and cleanup fixes
- [references/worktree-safety.md](references/worktree-safety.md) — fresh worktree tracker binding, push vs tracking-config diagnosis, and safe teardown

Legacy compatibility: supersedes `interphase:beads-workflow`, `interlock:coordination-protocol`, and `interlock:conflict-recovery`. Pairs with `clavain:executing-plans`, `clavain:land`, and `clavain:aleph-verify`.
