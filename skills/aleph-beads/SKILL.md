---
name: aleph-beads
description: Persistent multi-session issue tracking with Beads (bd), structured holds, and multi-agent file reservation & conflict recovery; supersedes interphase:beads-workflow, interlock:coordination-protocol, and interlock:conflict-recovery.
---

# Aleph Beads — Issue Tracking, Holds & File Coordination

Use Beads (`bd`) for work that spans sessions, has dependencies, or involves multiple agents. Use lightweight in-session task state for ephemeral single-session checklists.

## Tracker Location & Actor Hygiene

- **Workspace tracker root:** Run `bd` from the repository or workspace hub directory whose `.beads/` binds the active Dolt tracker (never from an archived/read-only submodule `.beads/` or a fenced legacy workspace). From remote hosts, use the configured operator adapter if present.
- **Distinct actor & atomic claim:** Always pass a distinct `--actor <role-or-agent>` and claim work atomically (`bd update <id> --claim`) so concurrent agents cannot double-claim the same item.
- **Dolt & JSONL backup/recovery (`bd` 1.1+):** `.beads/dolt/` holds the live Dolt database (gitignored). Use `bd export -o .beads/issues.jsonl` to refresh portable JSONL, `bd backup sync` when a Dolt backup destination is configured (`bd backup init <dest>`), and `bd dolt commit && bd dolt push` (or `bash .beads/push.sh` when present) to push tracker state. Only rebuild from JSONL (`bd init -p <prefix> --from-jsonl --skip-agents --skip-hooks`, or `bd init -p <prefix> --skip-agents --skip-hooks` then `bd import .beads/issues.jsonl`) when `.beads/issues.jsonl` is verified fresh — rebuilding from stale JSONL discards newer Dolt changes.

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

## Multi-Agent File Coordination & Conflict Recovery

When multiple agents may edit the same repository:

1. **Check & Reserve narrowly before editing:** Use `ic coordination check` / `ic coordination reserve --owner=<o> --scope=<s> --pattern=<p> --ttl=900 --reason="..."` (or `interlock` MCP `check_conflicts` → `reserve_files` after joining). Reserve only files you will edit, with short TTLs.
2. **Release immediately after commit:** Call `ic coordination release` or `release_files` / `release_all` right after committing — do not rely on session-end hooks as primary cleanup.
3. **Conflict recovery ladder (when another agent holds a file — do NOT edit the file while conflicted):**
   1. **Inspect** (`check_conflicts` / `ic coordination list --active`): check holder, bead/thread, reason, and `expires_at`.
   2. **Work elsewhere** on unreserved files if possible.
   3. **Negotiate release** (`negotiate_release` with reason; use `urgent` only for true critical blockers).
   4. **Wait for short expiry** if `< 5 min` remains (stale reservations auto-expire).
   5. **Escalate to the user** with holder, file, and reason if unresponsive. Never use `git commit --no-verify` to bypass a reservation without explicit user approval.

Read [references/file-coordination.md](references/file-coordination.md) for the complete MCP/CLI tool table and recovery details.

## Batch-Creation Consolidation & Session Close

- **After creating 5+ beads** (from an audit, review, or plan): run `bd list --status=open`, merge same-file duplicates, absorb tiny subtasks into parent acceptance criteria, add missing `bd dep add` links, and ensure every bead has concrete acceptance criteria.
- **Session close protocol (NEVER skip; work is not done until pushed):**
  1. Verify code/tests under `clavain:aleph-verify` and record receipts on the bead.
  2. Export/sync tracker state: `bd export -o .beads/issues.jsonl` (plus `bd backup sync` if a backup destination is configured), then push tracker state via `bash .beads/push.sh` (when present) or `bd dolt commit && bd dolt push`.
  3. Push git changes / prepare PR handoff via `clavain:land`.

## References (Load on Demand)

- [references/cli-reference.md](references/cli-reference.md) — full `bd` 1.1.2+ flags, Dolt export/backup/push, and maintenance commands
- [references/file-coordination.md](references/file-coordination.md) — `interlock` MCP + `ic coordination` tool reference and conflict recovery ladder
- [references/troubleshooting.md](references/troubleshooting.md) — Dolt recovery, sync conflicts, and cleanup fixes

Legacy compatibility: supersedes `interphase:beads-workflow`, `interlock:coordination-protocol`, and `interlock:conflict-recovery`. Pairs with `clavain:executing-plans`, `clavain:land`, and `clavain:aleph-verify`.
