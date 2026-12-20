# Fresh Worktree Safety Reference

Checklist for using Beads (`bd`) and Git safely inside linked worktrees (`git worktree add`) without creating duplicate trackers, misdiagnosing push failures, or deleting unverified work.

## 1. Diagnose Tracker Binding & Schema Errors Explicitly

- A fresh `git worktree add` checkout shares `.git` object storage, not a live standalone Dolt database. Running `bd` from a worktree can fail to locate `.beads/`, resolve to an archived submodule `.beads/`, or report schema skew.
- **Diagnose binding explicitly first:**
  ```bash
  bd where
  bd context
  bd ping
  bd doctor
  ```
- **Never silently initialize a duplicate nested tracker:** Do not run `bd init` inside a fresh worktree to silence a missing-database or schema error — that creates a duplicate nested `.beads/` tracker split from the workspace tracker.
- Run `bd` from the authoritative workspace tracker root (or pass `bd -C <tracker-root>`). Report schema-skew errors explicitly (`--ignore-schema-skew` is read-only inspection only); never rebuild from `.beads/issues.jsonl` unless JSONL freshness is verified.

## 2. Distinguish `git push` Success from Local Tracking-Config Failure

- In linked worktrees, a push can **succeed on the remote** while updating local tracking metadata (`branch.<name>.remote`, `branch.<name>.merge`) fails due to a config lock, read-only config, or detached `HEAD`.
- **Before retrying or force-pushing**, verify remote and local state directly:
  ```bash
  git rev-parse HEAD
  git ls-remote origin "refs/heads/<branch>"
  git config --get "branch.<branch>.remote"
  git config --get "branch.<branch>.merge"
  ```
- If `git ls-remote` already matches `HEAD`, the push **succeeded** — repair only local upstream tracking (`git branch --set-upstream-to="origin/<branch>" "<branch>"`) without re-pushing or rewriting history. Retry only if the remote ref lacks `HEAD`.

## 3. Detach, Remove & Prune Safety

Never remove, force-remove, or prune a worktree (`git worktree remove`, `git worktree prune`, or `rm -rf`) until **all three** checks pass inside that worktree:

1. **Clean working tree:** `git status --porcelain --ignored` prints nothing. Plain `git worktree remove` deletes ignored files (`.env`, evidence logs, scratch artifacts, local databases) without warning. If any are listed, show them and ask whether to keep, move, or delete them.
2. **Zero unpushed commits:** `git log @{u}..HEAD --oneline` is empty (when upstream is set) **and** `HEAD` is verified pushed via `git fetch origin && git merge-base --is-ancestor HEAD origin/main` or matching `git ls-remote` SHA (mandatory on detached `HEAD`, which has no `@{u}`).
3. **Stashes:** every worktree of a repository shares one stash list. If `git stash list` shows an entry made on this worktree's branch, or one you cannot attribute, stop and report it.

**Fail-safe rule:** If any check is non-empty, ambiguous, or errors out, **preserve the worktree intact**, report the exact dirty/ignored files, unpushed commits, or stashes, and abort teardown.
