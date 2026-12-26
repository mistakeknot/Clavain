# Land (compact)

Unified finish and handoff workflow across three modes:
- **`trunk-land`** *(default)*: Verify → Review evidence → Document → Commit/Push or finish branch/worktree.
- **`quick-ship`**: Already verified; one-shot commit, push, close beads, sync.
- **`pr-full-stop`**: "Full stop" — own the change end to end to a merge-ready PR, then stop. Never merges.

## Shared Verification Gate (`trunk-land` & `pr-full-stop`)

1. **Verify Tests:** Check sprint `test-pass-sha` artifact against `HEAD`; otherwise run project test suite. **If tests fail: STOP.** Fix first.
2. **Verify Plan Compliance:** If a plan document exists: check all checkboxes, resolve TODOs, load `verification-before-completion` skill. If no plan: skip.
3. **Evidence Checklist:**
   - [ ] Tests pass; plan checkpoints complete; no unresolved TODOs in changed files; no debug artifacts (`console.log`, `fmt.Println`); logical commit units; deploy verification plan (if deploy-relevant).
   - [ ] Shipped-surface sweep (if readers/users see the change): no pipeline vocabulary on reader surfaces; every interaction the copy names exists (affordance parity); each viewer mode matches that viewer's capabilities (audience parity); one CTA per action per view; controls on different scopes look different; status copy spatially true. Judge as the fresh reader, not the builder.

## Mode A: `trunk-land` (Default)

Run Steps 1–3 above, then:

### Step 4: Present Options via AskUserQuestion
1. **Commit and push** — commit to main, push to remote
2. **Commit locally** — commit, don't push
3. **Changelog first** — run `/clavain:changelog`, then commit
4. **Review first** — show `git diff`, return to options

On a feature branch or linked worktree (`git rev-parse --absolute-git-dir` differs from `git rev-parse --path-format=absolute --git-common-dir`), note the worktree path and branch in the conversation and confirm the base branch. Commit pending work, then offer this menu instead: merge locally into base, push and open PR, keep as is. Offer discard only when asked. On a detached HEAD, offer only keep, or create a branch first.

### Step 5: Execute
Stage specific files (not `git add .`), commit with a conventional message + Co-Authored-By, then push when that option was chosen. A local-only commit leaves its beads open.

```bash
git push  # only for the commit-and-push option
```

- **Merge locally:** find the checkout on base with `git worktree list --porcelain`; if none, or it is dirty, stop and ask. There: `git pull --ff-only`, merge, re-run tests on the merged result; on failure keep branch and worktree. Beads stay open until base is pushed. Branch deletion waits for Step 5.7.
- **Push and open PR:** `git push -u origin <branch>`, `gh pr create`; in a T3 Code thread call `watch_pull_request`, then run one pass of `references/pr-follow-up.md` per update. Keep branch, worktree and beads open until merge; Steps 5.5–5.6 do not apply.
- **Discard:** show the commits and worktree that will be lost; proceed only after the user types `discard`.

### Step 5.5: Post-Push Canary & Landed Artifact
After a push to the base branch succeeds, register `clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "landed" "$(git rev-parse HEAD)" 2>/dev/null || true` (skip for a PR, kept branch, local commit, or discard). If in a sprint, also run `sprint_canary_check "$CLAVAIN_BEAD_ID"`. On failure: warn, emit `quality_failure` to Interspect, do NOT close bead. Skip with `CLAVAIN_SKIP_CANARY=true`.

### Step 5.6: Close After Push
After a push to the base branch and the canary succeed (a PR push does not count), close each selected bead through
`"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$bead_id" "Landed in pushed commit"`,
run `bd dolt push`, then `git push` again. If the gate rejects a bead, leave it open and report the failure.

### Step 5.7: Worktree Cleanup
After a green local merge, a discard, or a PR merge. Skip when there is no worktree path or HEAD is detached. Remove only worktrees under `.worktrees/` or `worktrees/`, or when the user asks; leave host-managed ones. Defer cleanup until background jobs and waits using this worktree finish. From the base checkout, never inside the worktree, require `git -C <worktree-path> status --porcelain --ignored` to print nothing, run `git worktree remove <worktree-path>` without `--force`, then delete the branch (`-d`, or `-D` after a typed discard); git refuses to delete a branch a worktree still has checked out. Plain removal silently deletes ignored files; if anything is listed, ask whether to commit, move or delete it.

### Step 6: Capture Learnings (optional)
If notable learnings: run `/clavain:compound` or update memory files.

## Mode B: `quick-ship` (Already Verified)

1. Check `git status && git diff --cached --stat`. Unstaged → ask what to stage. Clean tree, nothing staged, and no beads → say "Nothing to ship" and stop.
2. Stage specific files, commit with Co-Authored-By.
3. `git push` (if diverged, stop and report — never force-push).
4. Close beads via `"${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$bead_id" "Shipped after successful push"` (list `in_progress` beads and ask if no IDs given).
5. `bash .beads/push.sh`, then `git push`.
6. Report commit hash + message, files changed, beads closed, push status, plus code-ready, deployed and behavior-verified as separate facts (pushing is neither deployed nor verified).

## Mode C: `pr-full-stop` ("Full Stop")

Own the change to a merge-ready PR, then stop. Never merge, enable auto-merge, force-push, delete a branch, touch tags/releases, push the default branch or bypass a hook. Ask humans only via a decision card. Public repo: check `gh repo view --json isPrivate` (unknown counts as public); no ruling IDs, card keys, private paths, hostnames or secrets in any posted text.

1. Verify: Shared Verification Gate Steps 1–3 on a work branch; commit logically.
2. Open the PR ready (not draft), body from `/describe-pr`, then in a T3 Code thread call `watch_pull_request`.
3. Cross-lab review via packaged `dispatch.sh --role cross-lab-review -s read-only` with `--producer-identity <authoring model, from its receipt>` and `--repo --repo-id --pr --head --base`; re-reviews follow `clavain:code-review-discipline` (previous findings verbatim, fix diff, ADDRESSED/NOT ADDRESSED per finding); prompt ends "Verdict: PASS|PASS WITH NOTES|FAIL". Record every round (head, model, verdict); never drop a BLOCK. A disproven premise escalates at once; two failures request escalation and no new autonomous round once a Critical or Important finding survived a fix; three failed rounds cap, escalate before a fourth; inside `clavain:executing-plans` (Native or Subagent-Driven) final review its stricter limit (one fix round, one scoped re-review, then a human blocker) governs; one confirming review allowed; no commit just to refresh a receipt after a BLOCK. Operational failures are not verdicts.
4. CI: fix with new commits, then re-verify and re-review at the final head. Merge-ready = green checks + passing receipt at current head and base.
5. Footer: rounds, reviewer model, per-round verdicts, final verdict, final head SHA; a BLOCK is stated.
6. Escalate the PR URL, effect of merging, review evidence, and whether a standing merge class covers it (and flag instruction/hook/settings/credentials/CI touches). Stop.

## Red Flags

Never push without passing tests (`trunk-land`/`pr-full-stop`). Never close a bead before push (base-branch push in `trunk-land`/`pr-full-stop`). Never `git add .`. Never push without the user choosing a push option (`trunk-land`) or explicit ship/full-stop authorization. Never force-push unless explicitly asked in `trunk-land` (never in `quick-ship`/`pr-full-stop`). Never `git branch -D` without a typed `discard`. Never `git worktree remove --force`. Never merge in `pr-full-stop`.

---

*For detailed checklists, worktree/canary scripts, full-stop review commands, and PR triage, read SKILL.md and `references/` (`verification-and-worktree.md`, `pr-follow-up.md`, `pr-full-stop-protocol.md`).*

Report code-ready, deployed and behavior-verified as separate facts; deployed needs `scripts/check-version-endpoint.sh` to match the commit, and a capability marked off (`agents/development.md`) is unavailable.
