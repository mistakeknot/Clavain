# Beads (`bd`) Troubleshooting Guide (v1.1.2+, Dolt Backend)

Verified against `bd 1.1.2`. For command syntax see [cli-reference.md](cli-reference.md); for multi-agent file reservations see [file-coordination.md](file-coordination.md).

## 1. "No beads database found" or Wrong Tracker Root

**Symptom:** Running `bd` inside a submodule or secondary checkout fails or shows archived issues.

**Fix:**
1. Check where `bd` resolves:
   ```bash
   bd where
   bd context
   ```
2. Run `bd` from the workspace tracker root (or pass `-C <tracker-root>`). Never rely on read-only archived `.beads/` directories inside submodules or fenced legacy paths.

## 2. Dolt Server Connectivity or Lock Issues

**Symptom:** `bd` hangs, reports connection refused, or fails to open the Dolt database.

**Fix:**
```bash
bd ping
bd dolt status
bd dolt show
bd dolt start          # Start the Dolt server if stopped
bd doctor              # Inspect installation & Dolt health (requires server mode)
```

If port conflicts occur across projects, inspect `bd dolt show` and configure the project's Dolt host/port via `bd dolt set port <N>`.

## 3. Stale `blocked` / `ready` Flags After Pull

**Symptom:** An issue still shows as blocked after its upstream dependency was closed and pulled.

**Fix:**
```bash
bd dolt pull
bd recompute-blocked
bd ready
```

## 4. Corrupted Dolt State or Schema Skew

**Symptom:** `bd doctor` reports database corruption or forward schema skew.

**Fix:**
1. **Check JSONL freshness FIRST** (timestamp and latest issue IDs in `.beads/issues.jsonl`) before rebuilding from JSONL. Rebuilding from stale JSONL will lose newer Dolt commits.
2. If a Dolt backup destination is configured (`bd backup status`), prefer `bd backup restore <path> --force` (when replacing an existing database) over stale JSONL.
3. Only if `.beads/issues.jsonl` is verified current, rebuild in a clean tracker directory (passing `-p <prefix>` so new issues keep the workspace prefix rather than the directory name, and `--skip-agents --skip-hooks` to avoid scaffolding `AGENTS.md`/`CLAUDE.md`/hooks):
   ```bash
   bd init -p <prefix> --from-jsonl --skip-agents --skip-hooks
   # Or: bd init -p <prefix> --skip-agents --skip-hooks && bd import .beads/issues.jsonl
   ```
4. For read-only inspection during a temporary schema mismatch, `--ignore-schema-skew` allows read queries while checking version status (`bd upgrade` reports version status; install the new binary via your package manager).

## 5. Atomic Claim Collisions

**Symptom:** `bd --actor <agent> update <id> --claim` fails because another actor already holds the bead.

**Fix:**
- Inspect `bd show <id>` to see the current owner and recent comments.
- Do **not** overwrite ownership with bare `--status=in_progress` unless the previous owner is confirmed dead/handed off. Pick another ready item from `bd ready` or coordinate with the owner.

## 6. Database Bloat / Cloud-Synced Directories

- Avoid storing live `.beads/dolt/` inside cloud-synced folders (for example `/path/to/cloud-synced-dir/...`) where concurrent file sync can corrupt Dolt storage.
- Trim historical growth carefully — both `bd gc` (with `--force`) and `bd prune` permanently delete closed issues. Always preview with `--dry-run` first:
  ```bash
  bd gc --dry-run
  bd prune --older-than 30d --dry-run
  ```

## 7. Session Close Verification Checklist

Work is not done until tracker state and git changes are synced and pushed:
1. `bd export -o .beads/issues.jsonl` (refresh portable JSONL).
2. `bd backup sync` (if a backup destination is configured via `bd backup status`).
3. `bash .beads/push.sh` (when present) or `bd dolt commit && bd dolt push`.
4. Verify `git status` and push code changes via `clavain:land`.
