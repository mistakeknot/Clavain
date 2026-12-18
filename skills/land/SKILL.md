---
name: land
description: Finish verified work across three modes — trunk-land (verify, evidence checklist, commit/push or finish branch/worktree), quick-ship (one-shot commit, push, close beads, sync when already verified), and pr-full-stop ("full stop" — own a change end to end to a merge-ready pull request, then stop; never merges).
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. The compact version preserves all three modes, hard limits, and invariants. -->

# Land

Unified finish and handoff workflow consolidating `landing-a-change`, `ship`, and `full-stop`.

**Announce:** "I'm using the `land` skill (<mode>: `trunk-land` | `quick-ship` | `pr-full-stop`)."

## Mode Selection

Pick the single matching mode before taking any git or tracker action:

| Mode | Trigger / When to use | Authority boundary |
|------|----------------------|--------------------|
| **`trunk-land`** *(default)* | Land verified work on trunk, or finish a feature branch or worktree, after tests and required review; `/clavain:land`. | Preserves release authority; asks user before pushing or merging locally. |
| **`quick-ship`** | Work is already verified and user asks to "ship" or run the quick session-close ceremony (commit, push, close beads, sync in one shot). | Never force-pushes; stops on clean tree with no beads; reports code-ready, deployed, and behavior-verified separately. |
| **`pr-full-stop`** | User says "full stop" or asks to own a change end to end up to a merge-ready pull request, then stop. | **Never merges**; pushes work branch only; opens PR ready (not draft); escalates via decision card and stops. |

If the user's request names "full stop" or a merge-ready PR, use `pr-full-stop`. If verification has NOT yet been confirmed at current `HEAD`, use `trunk-land` rather than `quick-ship`.

---

## Shared Verification Gate (`trunk-land` & `pr-full-stop`)

### Step 1: Verify Tests

**Artifact-cached skip:** If inside a sprint (`CLAVAIN_BEAD_ID` set), check whether tests already passed at current HEAD:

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

If HEAD moved since the last recorded test pass, or no `test-pass-sha` artifact exists, or not in a sprint: run the full test suite (`go test ./...` / `npm test` / `pytest` / `cargo test`). If tests fail, stop and fix. Do not proceed.

### Step 2: Verify Plan Compliance

- Were all plan checkboxes checked?
- Any unresolved TODO comments?
- Implementation matches agreed scope?

If a plan existed, invoke `verification-before-completion` skill. Otherwise proceed.

### Step 3: Evidence Checklist

- [ ] Tests pass
- [ ] Plan checkpoints complete (if plan exists)
- [ ] No unresolved TODOs in changed files
- [ ] No debug artifacts (`console.log`, `fmt.Println`, etc.)
- [ ] Changes in logical commits with descriptive messages
- [ ] Deploy verification plan exists (if deploy-relevant)
- [ ] Shipped-surface sweep (if the change touches anything a reader/user sees —
  pages, UI strings, error messages, emails, docs meant for outsiders). Six
  parity questions, each answered against the *fresh reader*, not the builder:
  1. **No pipeline vocabulary** — lane/wave/slice/version labels, generator
     diagnostics, internal status enums visible to readers?
  2. **Affordance parity** — does every interaction the copy names actually
     exist on that surface?
  3. **Audience parity** — does each viewer mode only show instructions and
     widgets that viewer can actually use?
  4. **One CTA per action per view** — no duplicate entry points?
  5. **Scope-distinct controls** — do controls operating on different scopes
     look/read differently?
  6. **Spatially true status** — does status copy match where it renders
     ("below" means below)?
  Origin: Kublai soft launch, 2026-08-19 — thirteen outside-reader reports,
  all preventable by this sweep. Mechanical floor (banned-vocab lint) is
  per-repo where one exists; these six are the judgment half.

If deploy-relevant, consider invoking `fd-safety`.

---

## Mode A: `trunk-land` (Default)

Run Shared Verification Gate (Steps 1–3) first, then Steps 4–6 below.

### Step 4: Present Options (AskUserQuestion)

```
question: "Implementation verified. How would you like to land this?"
options:
  - Commit and push
  - Commit locally
  - Changelog first (runs /clavain:changelog)
  - Review first (show git diff, return to this step)
```

**On a feature branch or in a linked worktree**, detect that first and confirm the base branch with the user:

```bash
GIT_DIR=$(git rev-parse --absolute-git-dir)
GIT_COMMON=$(git rev-parse --path-format=absolute --git-common-dir)
[[ "$GIT_DIR" != "$GIT_COMMON" ]] && git rev-parse --show-toplevel   # linked worktree: its path
git branch --show-current                                           # empty on detached HEAD
```

Note the printed worktree path and branch name in the conversation; shell variables do not survive between tool calls. Commit any uncommitted work first, as in Step 5. Then offer this menu instead of the four options above: **Merge locally into `<base>`**, **Push and open PR**, **Keep the branch as is**. Offer **Discard** only when the user asks for it. On a detached HEAD, offer only Keep, or create a branch first (`git switch -c <name>`).

### Step 5: Execute

**Commit and push / Commit locally:**
```bash
git add <specific files>      # NOT git add .
git commit -m "feat(scope): description

Co-Authored-By: Claude <noreply@anthropic.com>"
git push                      # only for "Commit and push"
```

`Commit locally` leaves associated beads open. A close is only eligible after the implementation commit is visible on the remote.

**Changelog first:** Run `/clavain:changelog`, then commit.

**Merge locally:** Find the checkout that has `<base>` checked out with `git worktree list --porcelain`. If none has it, or that checkout has uncommitted changes, stop and ask; never switch another checkout's branch. In that checkout run `git pull --ff-only` (when base has an upstream), `git merge <branch>`, then the full test suite on the merged result. If anything fails, stop and report; keep the branch and worktree. Beads stay open until base is pushed through "Commit and push". Branch deletion waits for Step 5.7.

**Push and open PR:** `git push -u origin <branch>`, then `gh pr create`. Keep the branch, worktree and beads open until the PR merges; Steps 5.5 and 5.6 do not apply to this push. If a PR watcher (such as Sonnerie) is installed, register the PR with it. Each update it delivers is a cue for one pass of [references/pr-follow-up.md](references/pr-follow-up.md); choosing this option authorises pushing fixes to the PR branch, never to base.

**Discard:** Show what will be lost (`git log --oneline <base>..<branch>` and the worktree path) and proceed only after the user types `discard`. Remove the worktree (Step 5.7), then `git branch -D <branch>`.

**Review first:** Show `git diff --stat && git diff`, return to Step 4.

### Step 5.5: Post-Push Canary & Landed Artifact (rsj.1.2)

After a push that puts the commit on the base branch succeeds, register the landed artifact (skip it for a PR, kept branch, local commit, or discard):

```bash
clavain-cli set-artifact "$CLAVAIN_BEAD_ID" "landed" "$(git rev-parse HEAD)" 2>/dev/null || true
```

Inside a sprint (`CLAVAIN_BEAD_ID` set), also run a lightweight canary check on the merged state:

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

If canary fails: warn user, emit `quality_failure` event to Interspect, do NOT record sprint as successful. If canary passes: normal flow continues.

### Step 5.6: Close After Push

Only after a push to the base branch and the post-push canary succeed, close each selected bead through the canonical gate. A feature-branch or PR push does not qualify; those beads close after the PR merges.

```bash
for bead_id in <issue-ids>; do
  "${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$bead_id" "Landed in pushed commit $(git rev-parse --short HEAD)"
done
bd dolt push
git push
```

The wrapper verifies any installed-runtime evidence requirement before changing tracker state. If it rejects a bead, leave that bead open and report the gate.

### Step 5.7: Worktree Cleanup

Runs after a local merge is green, after a discard, or after a PR merges. Skip it when Step 4 printed no worktree path or HEAD is detached. Remove the worktree only when it sits under the project's `.worktrees/` or `worktrees/` directory or the user asks; any other worktree belongs to the host or harness, so leave it and use the host's own exit tool if it has one. Keep it for "Push and open PR" until merge and for "Keep the branch".

Run from the checkout found in the merge step, never from inside the worktree:

```bash
git -C <worktree-path> status --porcelain --ignored   # must print nothing
git worktree remove <worktree-path>
git branch -d <branch>     # after a merge; after a typed discard, -D
```

Git refuses to delete a branch that a worktree still has checked out, so the branch goes last. If the status check prints anything, do not remove the worktree. Show the files and ask whether to commit, move or delete them. Never pass `--force`: plain `git worktree remove` already deletes ignored files (logs, `.env`, local caches) without warning, and `--force` also discards untracked and modified files.

Report outcome as three separate facts: code-ready, deployed, behavior-verified. For deployable bundles, deployed means `scripts/check-version-endpoint.sh` matched the expected commit; a capability marked off in `agents/development.md` (Capability State) is unavailable and cannot be reported deployed. Say "not deployed" or "not verified" when so.

### Step 6: Capture Learnings (Optional)

Run `/clavain:compound` or note insights in project memory files.

---

## Mode B: `quick-ship` (One-Shot Session Close)

Use when verification is already done and you need to commit, push, close beads, and sync in one shot. For careful landing with verification, use `trunk-land` instead.

### Inputs

- **Bead IDs** to close (ask if not provided)
- **Commit message** (draft from staged changes if not provided)

### Steps

1. **Check State:**
   ```bash
   git status && git diff --cached --stat
   ```
   - Unstaged changes → ask what to stage.
   - Clean tree, nothing staged, and no beads to close → say **"Nothing to ship"** and stop without committing or pushing.
2. **Commit:**
   - Stage specific files (never `git add .` or `git add -A`).
   - Draft concise commit message or use the provided one.
   - `git commit -m "..." -m "Co-Authored-By: Claude <noreply@anthropic.com>"`
3. **Push:**
   ```bash
   git push
   ```
   If push fails (diverged), stop and report — do **not** force-push.
4. **Close Beads:**
   ```bash
   for bead_id in <id1> <id2> ...; do
     "${CLAUDE_PLUGIN_ROOT}/scripts/gates/bead-close.sh" "$bead_id" "Shipped after successful push"
   done
   ```
   If no IDs provided, list `in_progress` beads for this session and ask which to close.
5. **Sync Beads:**
   ```bash
   bash .beads/push.sh
   ```
6. **Final Push:**
   ```bash
   git push
   ```
7. **Confirm:**
   Report: commit hash + message, files changed, beads closed, and push status. Also report **code-ready**, **deployed**, and **behavior-verified** as three separate facts; pushing is none of the last two. See `agents/development.md` (Release Reporting, Version Endpoint).

---

## Mode C: `pr-full-stop` (End-to-End Merge-Ready PR)

"Full stop" means: you own this change from where it stands to a merge-ready pull request, then you stop. You do not merge, and you do not wait on a person except through a decision card.

### Hard Limits

- **Never merge**, enable **auto-merge**, enqueue a merge, or ask another agent to merge. The merge belongs to whoever the project's rules name (the vizier under the standing approvals, or the owner).
- Never **force-push**, delete a branch, create or change a tag or release, or push the default branch. Push a work branch only.
- Never bypass the pre-push guard or any hook. If a gate or permission denies an action, report the denial and stop.
- Ask a human only through the project's **decision card** channel. A question left in the thread is not asked.
- A public repository's PR title, body, comments and footer carry no ruling IDs, card keys, private paths, hostnames or secrets. Determine visibility first (`gh repo view --json isPrivate`); if unknown, treat it as public. Check every payload you post, including copied review output and CI logs.

### Process

1. **Verify:**
   Run Shared Verification Gate (Steps 1–3: tests, plan compliance, evidence checklist) on a work branch. Commit in logical commits.

2. **Open the PR ready:**
   Push the work branch and open the PR **ready for review, not draft** (`gh pr create`, no `--draft`). Use `/describe-pr` for the body. Then `sonnerie register owner/repo#N`. The PR exists before review because the review receipt is keyed to the PR number and head SHA.

3. **Cross-lab review loop:**
   Run the packaged reviewer against the exact head and base:

   ```bash
   dispatch.sh --role cross-lab-review -s read-only --producer-identity <model that authored the change, from its receipt> \
     --repo OWNER/NAME --repo-id ID --pr N --head <head sha> --base <base sha> \
     --prompt-file review.prompt -o review.out -C <worktree>
   ```

   The prompt ends with "Verdict: PASS|PASS WITH NOTES|FAIL". A bare transcript is not a receipt. Receipts normalize FAIL to **BLOCK**.

   - Record every round: round number, head SHA, reviewer model, verdict. A **BLOCK** is never dropped from the record, even when a later round passes; say how each BLOCK was resolved.
   - Fix findings with new commits, then re-review at the new head under `clavain:code-review-discipline`: the brief carries the previous open findings verbatim, the reviewed head and base, and the fix diff, and the reviewer verdicts each finding ADDRESSED or NOT ADDRESSED. A fresh reviewer's PASS does not close an unaddressed earlier finding.
   - Escalation: a disproven premise escalates immediately. Two demonstrated failures request escalation (canon, `docs/canon/reasoning-routing.md`); do not start another autonomous round once a Critical or Important finding has survived a fix. The loop cap is three failed rounds, then escalate before a fourth. If this runs inside the final review of `clavain:subagent-driven-development` or `clavain:executing-plans`, their stricter limit governs: one fix round and one scoped re-review, then a human blocker. One confirming review after a pass is allowed. Do not add a commit only to obtain a fresh receipt after a BLOCK; escalate at that head.
   - Operational failures (quota, auth, timeout) are not verdicts; retry or use the packaged fallback, and report an unavailable seat rather than skipping review.

4. **CI:**
   Watch the PR's checks. Fix failures with new commits. After any commit, re-run verification and the review at the final head. Merge-ready means: checks green, a passing receipt at the current head and base, and nothing changed since.

5. **Footer:**
   Before escalating, set the PR body's review footer with `/describe-pr` rules: rounds, reviewer model, per-round verdicts, final verdict, and the final head SHA. If a review returned BLOCK at any point, the footer says so.

6. **Escalate and stop:**
   Send the PR URL, what merging it does, and the review evidence to the project's escalation channel. State whether a standing merge class covers it or it stays with the owner. If the change touches instruction files, hooks, settings, credentials or CI workflows, say so. Then stop.

---

## Red Flags (All Modes)

- Never push without verified tests (except `quick-ship` where verification was already confirmed at current HEAD)
- Never close a bead before its implementation commit is pushed (and in `trunk-land` / `pr-full-stop`, pushed to the base branch; a PR or feature-branch push does not qualify)
- Never `git add .` — stage specific files
- Never push without the user choosing a push option (`trunk-land`) or explicit ship/full-stop authorization
- Never skip the evidence checklist (`trunk-land` / `pr-full-stop`)
- Never force-push unless explicitly asked in `trunk-land`; never force-push at all in `quick-ship` or `pr-full-stop`; a rejected push means fetch/stop and investigate
- Never `git branch -D` outside an explicit, typed `discard`
- Never delete a merged branch before re-testing the merged result
- Never `git worktree remove --force`, or remove a worktree with untracked or ignored files
- Never merge, enable auto-merge, or ask another agent to merge in `pr-full-stop`
