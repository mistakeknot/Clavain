# Beads (`bd`) CLI Reference (v1.1.2+, Dolt Backend)

Verified against `bd 1.1.2`. For recovery procedures see [troubleshooting.md](troubleshooting.md); for multi-agent file reservations see [file-coordination.md](file-coordination.md).

## Global Flags

| Flag | Purpose |
|---|---|
| `--actor <name>` | Actor identity for audit trail (always pass a distinct role/agent name in multi-agent sessions) |
| `-C, --directory <path>` | Run from the specified tracker root directory (like `git -C`) |
| `--json` | Machine-readable JSON output for scripts and agents |
| `--readonly` | Block write operations (safe for read-only reviewers) |
| `--sandbox` | Disable Dolt auto-push |
| `--dolt-auto-commit <off\|on\|batch>` | Control Dolt commit timing |
| `-q, --quiet` / `-v, --verbose` | Control diagnostic verbosity |

## Finding & Inspecting Work

```bash
bd ready                                      # Open issues with no active blockers
bd ready --json                               # Machine-readable ready queue
bd list --status=open                         # All open issues
bd list --status=in_progress                  # Active claimed work
bd blocked                                    # Issues waiting on dependencies
bd stale                                      # Issues without recent updates
bd show <id>                                  # Full issue details, deps, and comments
bd children <epic-id>                         # List child beads of a parent
bd search "<query>"                           # Full-text search across issues
bd count --status=open                        # Count matching issues
bd status                                     # Database summary statistics
```

## Creating & Updating Issues

Priorities use `0`–`4` or `P0`–`P4` (`0` = critical, `2` = medium, `4` = backlog). Never pass `"high"`/`"medium"`/`"low"`.

```bash
# Create
bd --actor <agent> create --title="..." --type=task|bug|feature|epic|decision --priority=2
bd --actor <agent> create --title="Subtask" --parent=<epic-id> --priority=2
bd q "Quick issue title"                      # Create and print only the new ID

# Claim & update (prefer atomic --claim over bare --status=in_progress)
bd --actor <agent> update <id> --claim
bd --actor <agent> update <id> --priority=1 --description="..."
bd --actor <agent> assign <id> <assignee>
bd --actor <agent> comments add <id> "Verified receipt / progress note"
bd --actor <agent> label add <id> <label>

# Close & reopen
bd --actor <agent> close <id> --reason="Merged PR #123; tests passed"
bd --actor <agent> close <id1> <id2> --reason="..."
bd --actor <agent> reopen <id>
```

## Dependencies & Graphs

```bash
bd dep add <downstream-id> <upstream-id>      # downstream depends on upstream
bd dep remove <downstream-id> <upstream-id>   # remove dependency
bd graph <id>                                 # display dependency graph
bd recompute-blocked                          # recompute is_blocked flags after pull
```

## Dolt Server, Export, Backup & Push

`bd 1.1+` uses Dolt (embedded mode or Dolt SQL server mode; legacy SQLite and daemon subcommands from v0.x were removed). Note that `bd doctor` requires server mode.

```bash
# Context & health
bd where                                      # Show active .beads location
bd context                                    # Show effective backend identity & repo context
bd ping                                       # Check Dolt server connectivity
bd dolt status                                # Dolt server status
bd dolt show                                  # Dolt config + connection test

# Portable JSONL export (does NOT capture Dolt branches/history)
bd export -o .beads/issues.jsonl
bd export --all -o .beads/full.jsonl          # Include infra, templates, gates, memories

# Dolt-native backup (requires configured destination)
bd backup init <dest-path-or-dolthub-url>
bd backup status
bd backup sync
bd backup restore <path>                      # Add --force when overwriting an existing database

# Dolt commit & push (or repository wrapper if present)
bd dolt commit
bd dolt push
bd dolt pull
# Or when a workspace defines .beads/push.sh:
bash .beads/push.sh
```

## Maintenance & Diagnostics

```bash
bd doctor                                     # Check database & installation health (server mode)
bd doctor --fix                               # Auto-repair common issues (server mode)
bd gc --dry-run                               # Preview decay/deletion of old closed issues & Dolt GC (requires --force to delete)
bd prune --older-than 30d --dry-run           # Preview permanent deletion of old closed beads (requires --older-than or --pattern)
bd compact                                    # Squash old Dolt commits
bd orphans                                    # Find beads referenced in commits but still open
bd preflight                                  # PR readiness checklist
```

Note: Only rebuild a fresh tracker from JSONL (`bd init -p <prefix> --from-jsonl --skip-agents --skip-hooks`, or `bd init -p <prefix> --skip-agents --skip-hooks` then `bd import .beads/issues.jsonl`) after verifying `.beads/issues.jsonl` was freshly exported with `bd export`; rebuilding from stale JSONL discards newer Dolt writes. Pass `-p <prefix>` so new issues keep the workspace prefix instead of inheriting the directory name, and `--skip-agents --skip-hooks` to avoid generating extra agent/hook files.
