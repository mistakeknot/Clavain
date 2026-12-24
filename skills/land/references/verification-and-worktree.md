# Land Verification, Worktree & Canary Details

On-demand checklists and shell procedures for `skills/land/SKILL.md` (Shared Verification Gate and `trunk-land` Mode A).

## Artifact-Cached Test Skip (Step 1)

If inside a sprint (`CLAVAIN_BEAD_ID` set), check whether tests already passed at current `HEAD`:

```bash
BEAD_ID="${CLAVAIN_BEAD_ID:-}"
if [[ -n "$BEAD_ID" ]]; then
    test_sha=$(clavain-cli get-artifact "$BEAD_ID" "test-pass-sha" 2>/dev/null) || test_sha=""
    current_sha=$(git rev-parse HEAD)
    if [[ "$test_sha" == "$current_sha" ]]; then
        echo "Tests verified at $test_sha (current HEAD). Skipping re-run."
        # Skip to Step 2
    fi
fi
```

If `HEAD` moved since the last recorded test pass, no `test-pass-sha` artifact exists, or you are not in a sprint: run the full test suite (`go test ./...` / `npm test` / `pytest` / `cargo test`). If tests fail, stop and fix before proceeding.

## Shipped-Surface Sweep (Step 3)

Run whenever the change touches anything a reader or user sees — pages, UI strings, error messages, emails, or external docs. Answer all six parity questions against the *fresh reader*, not the builder:

1. **No pipeline vocabulary** — lane/wave/slice/version labels, generator diagnostics, or internal status enums visible to readers?
2. **Affordance parity** — does every interaction the copy names actually exist on that surface?
3. **Audience parity** — does each viewer mode only show instructions and widgets that viewer can actually use?
4. **One CTA per action per view** — no duplicate entry points?
5. **Scope-distinct controls** — do controls operating on different scopes look and read differently?
6. **Spatially true status** — does status copy match where it renders ("below" means below)?

Origin: Kublai soft launch, 2026-08-19 — thirteen outside-reader reports, all preventable by this sweep. Mechanical floor (banned-vocab lint) is per-repo where one exists; these six are the judgment half.

## Branch & Worktree Detection (Step 4)

Detect whether you are on a feature branch or inside a linked worktree and confirm the base branch with the user:

```bash
GIT_DIR=$(git rev-parse --absolute-git-dir)
GIT_COMMON=$(git rev-parse --path-format=absolute --git-common-dir)
[[ "$GIT_DIR" != "$GIT_COMMON" ]] && git rev-parse --show-toplevel   # linked worktree: its path
git branch --show-current                                           # empty on detached HEAD
```

Note the printed worktree path and branch name in the conversation; shell variables do not survive between tool calls. Commit any uncommitted work first (as in Step 5), then offer: **Merge locally into `<base>`**, **Push and open PR**, **Keep the branch as is**. Offer **Discard** only when the user asks for it. On a detached `HEAD`, offer only Keep, or create a branch first (`git switch -c <name>`).

## Execution Branches (Step 5)

- **Commit and push / Commit locally:**
  ```bash
  git add <specific files>      # NOT git add .
  git commit -m "feat(scope): description

  Co-Authored-By: Claude <noreply@anthropic.com>"
  git push                      # only for "Commit and push"
  ```
  `Commit locally` leaves associated beads open; a close is only eligible after the implementation commit is visible on the remote.
- **Changelog first:** Run `/clavain:changelog`, then commit.
- **Merge locally:** Find the checkout that has `<base>` checked out with `git worktree list --porcelain`. If none has it, or that checkout has uncommitted changes, stop and ask; never switch another checkout's branch. In that checkout run `git pull --ff-only` (when base has an upstream), `git merge <branch>`, then the full test suite on the merged result. If anything fails, stop and report; keep the branch and worktree. Beads stay open until base is pushed through "Commit and push". Branch deletion waits for Step 5.7.
- **Push and open PR:** `git push -u origin <branch>`, then `gh pr create`. Keep the branch, worktree, and beads open until the PR merges; Steps 5.5 and 5.6 do not apply to this push. If a PR watcher (such as Sonnerie) is installed, register the PR with it. Each update it delivers is a cue for one pass of [pr-follow-up.md](pr-follow-up.md); choosing this option authorises pushing fixes to the PR branch, never to base.
- **Discard:** Show what will be lost (`git log --oneline <base>..<branch>` and the worktree path) and proceed only after the user types `discard`. Remove the worktree (Step 5.7), then `git branch -D <branch>`.
- **Review first:** Show `git diff --stat && git diff`, then return to Step 4.

## Post-Push Canary Check (Step 5.5)

Inside a sprint (`CLAVAIN_BEAD_ID` set), after registering the `landed` artifact, run the lightweight canary check on the merged state:

```bash
if [[ -n "${CLAVAIN_BEAD_ID:-}" ]] && [[ "${CLAVAIN_SKIP_CANARY:-}" != "true" ]]; then
    source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-sprint.sh" 2>/dev/null || true
    if ! sprint_canary_check "$CLAVAIN_BEAD_ID"; then
        echo "⚠ Post-merge canary FAILED. Sprint NOT recorded as successful."
        echo "  Fix the issue and re-run, or set CLAVAIN_SKIP_CANARY=true to override."
        # Do NOT close the bead or record success
    fi
fi
```

If the canary fails: warn the user, emit a `quality_failure` event to Interspect, and do NOT record the sprint as successful or close the bead. If the canary passes, proceed to Step 5.6.

## Worktree Cleanup Commands (Step 5.7)

Runs after a local merge is green, after a discard, or after a PR merges. Skip when Step 4 printed no worktree path or `HEAD` is detached. Remove the worktree only when it sits under the project's `.worktrees/` or `worktrees/` directory or the user asks; any other worktree belongs to the host or harness, so leave it and use the host's own exit tool if it has one. Keep it for "Push and open PR" until merge and for "Keep the branch".

Defer cleanup until background jobs and waits using this worktree finish. Removing their working directory can make `getcwd` fail even when the job passed. Run these commands from the base checkout, never inside the worktree.

```bash
git -C <worktree-path> status --porcelain --ignored   # must print nothing
git worktree remove <worktree-path>
git branch -d <branch>     # after a merge; after a typed discard, -D
```

Git refuses to delete a branch that a worktree still has checked out, so the branch goes last. If the status check prints anything, do not remove the worktree — show the files and ask whether to commit, move, or delete them. Never pass `--force`: plain `git worktree remove` already deletes ignored files (logs, `.env`, local caches) without warning, and `--force` also discards untracked and modified files.
