---
name: code-review-discipline
description: Request code review, and assess received feedback from people, PR comments, or agent and cross-lab reviewers; verify findings before implementing and preserve required review gates.
---

<!-- compact: SKILL-compact.md — if it exists in this directory, load it instead of following the full instructions below. The compact version contains the same request/receive review protocol. -->

# Code Review Discipline

Two sides: requesting reviews and receiving feedback.
**Core principle:** Review early, often. Verify before implementing. Technical correctness over social comfort.

---

## Requesting Review

Dispatch an independent reviewer (`pollard` review agents, or a cross-lab review seat resolved via `config/fleet-policy.yaml` + `scripts/clavain_review_gate.py`) to catch issues before they cascade. Give it precisely crafted context, never your session history.

**Governance & mechanical tiering:** Check diff tier via `scripts/clavain_verify_tier.py` against `config/fleet-policy.yaml` (`policy-v1.3` Wave B enforcer pin preserved; ratified `policy-v1.4` authorizes native T3 `delegate_task` cross-lab review for T3-owned work without BB Vizier round-trips). Tier 1 changes require single-use independent cross-lab admission (`scripts/clavain_review_gate.py`) and never allow forbidden `gpt-6.2-*` models.

**When mandatory:** After major feature; before merge to main. (Subagent-driven development runs its own per-task review loop; see Integration.)
**When optional:** When stuck; before refactoring; after fixing complex bug.
**If another program reads or writes it:** when the change touches a path, file name, hook input or message that another program uses, name that program and test the change once against it, or against a message captured from its current version, before you ask for review. A made-up example doesn't count. Prefer a local instance or a sanitized capture. Use live services only when authorized, read-only, without sending real user data. Put only the relevant redacted result in the brief. If you cannot check safely, say so in the brief.
**Before review of risky surfaces:** when the change touches instruction files, hooks, settings, CI workflows or release scripts, run `/clavain:blast-radius` on it first and give the reviewer its writeup and the one fact it proved by running code.
**When it adds context or wakes:** when the change adds or alters text, hook output, tool definitions, a skill body or an agent message, or anything that starts a turn, state in the brief the tokens it adds to every conversation, the tokens that load only on use, the tokens each hook event adds and their cap, and what starts a turn and how often. Label estimates, and write `UNKNOWN` for what you can't measure. For a small change, one sentence with the token difference is enough. Have the reviewer check it against the diff. Saving tokens never justifies a skipped check or a delayed urgent message.

### How to Request

```bash
BASE_SHA=$(git merge-base origin/main HEAD)  # or the commit before the work started; never assume HEAD~1
HEAD_SHA=$(git rev-parse HEAD)
```

Dispatch an independent cross-lab reviewer (via native T3 `delegate_task` under ratified `policy-v1.4` for T3-owned work, `scripts/clavain_review_gate.py` + `dispatch.sh --role cross-lab-review`, or `pollard` review agents). Fill template at `code-review-discipline/code-reviewer.md` with: `{WHAT_WAS_IMPLEMENTED}`, `{PLAN_OR_REQUIREMENTS}`, `{BASE_SHA}`, `{HEAD_SHA}`, `{DESCRIPTION}`.

**Act on feedback:** Fix Critical immediately; fix Important before proceeding; note Minor for later; push back with reasoning if reviewer is wrong.

### Re-review After Fixes

A review round after fixes is scoped, not a fresh review, for every reviewer, cross-lab (`--role cross-lab-review`) included. Record the head and base each round saw as `REVIEWED_SHA` and `REVIEWED_BASE`. The next round's brief carries:

- the previous round's open findings, verbatim;
- the fix range only: `git diff REVIEWED_SHA HEAD`, not the whole branch diff (this also shows anything merged in from main);
- the plan or requirements the findings cite.

Ask the reviewer to verdict each finding (ADDRESSED / NOT ADDRESSED, with file:line) and flag breakage the fix range introduced. The reviewer may read callers and dependencies of the changed code. A Critical or Important defect found anywhere still blocks or needs an accountable ruling, wherever it sits; only lesser issues outside the range are non-blocking observations. Use the Inputs, Scope and Output sections of `executing-plans/re-review-prompt.md` as the brief. The scoped round's verdict is the review of record for the new head; earlier rounds cover the rest of the branch.

Scoping narrows what is re-read, not what is required. A `validation` dispatch still runs every acceptance check and evidence gate its contract mandates against the resulting checkout (for example Pattern F's frozen acceptance replay), even where the re-review template says not to re-run the suite.

After a rebase moves `REVIEWED_SHA` off the branch, give the reviewer `git range-diff REVIEWED_BASE..REVIEWED_SHA NEW_BASE..HEAD` plus `git diff REVIEWED_BASE NEW_BASE` for the paths the change touches and the code it depends on: callers, interfaces it uses, configuration and manifests. If the base moved under any of those, or the rebase resolved conflicts or merges, that counts as a rebase that changed the reviewed code: review in full. A rebase that touched none of them is not a reason for a full pass.

Run a full review again only when the fix range rewrites most of the change, a rebase changed the reviewed code, or the previous verdict rejected the design rather than listing fixable findings. Name the reason in the brief.

### Converging the Loop

A review loop gets at most three fix rounds. Number the reviews per change, starting at 1, and put the number in each brief.

- **Reviews 1–3:** fix every Critical and Important finding, as above. Each fix names the test that covers it, with the command and its output, and the next brief carries that evidence. Late findings are mostly defects that the previous fix introduced.
- **Review 4 only confirms** the third round of fixes, scoped to that fix range. If it finds nothing, the loop is done. Any finding stops the change: do not fix it in the loop. Escalate it to a human as a blocker, with the findings verbatim.
- **Every escalated finding** names its trigger and its consequence, so the human can see which findings are overstated. A finding that needs two independent faults, or sits on a path nothing reaches, is often less severe than it is rated.
- **A further round needs that human's ruling,** and the ruling names its scope. Never land with an open Critical or Important finding.

### Review by risk (trial)

During the configured two-week window, classify the bound change with
`git diff --no-relative --no-ext-diff --no-textconv --no-renames --ignore-submodules=none --raw -z BASE HEAD | python3 scripts/review_policy.py decide --raw`.

- **skip** applies to named documentation under the review-by-risk approval.
- **one-round** applies outside the protected deny-list. A second round requires
  high-severity findings, including unknown or missing severity.
- **full** applies to protected paths, protected file modes, tests, harnesses
  and unclassifiable changes. The three fix rounds and confirming review apply.

For PRs, retain a complete path list in the packaged receipt and freeze a
passing exact head. File non-blocking findings as follow-up beads and send the
passing head to the registrar when the applicable checks pass. The registrar
routes instruction PRs to the repository owner for merge. This applies after the trial too.
Frontier floors and reviewer independence apply whenever review runs.

If the trial refuses another round, escalate to the review authority and record the decision. After approval, CLAVAIN_REVIEW_POLICY=off restores the baseline for one dispatch; the cumulative failure cap and signed decision requirements still apply. The refusal writes the private round-limit summary.

Subagent-driven development's per-task loop keeps its own fix and ruling procedure. Its final review and executing-plans' final review keep their single fix round and scoped re-review, but a Critical or Important finding that survives them escalates to a human as a blocker, as in review 4 above; the controller never rules on it. This section governs every other review loop, cross-lab included. The re-review template asks reviewers to name the trigger and consequence behind each severity in every round. That makes ratings checkable; it does not lower any finding.

**Integration:**
- Subagent-Driven Development: per task, its own `task-reviewer-prompt.md` over BASE..HEAD via `review-package`; this template for the final review only
- Executing Plans: one whole-branch review after the last task
- Ad-Hoc: review before merge or when stuck

---

## Receiving Feedback

### Response Pattern

```
1. READ: Complete feedback without reacting
2. UNDERSTAND: Restate requirement in own words (or ask)
3. VERIFY: Check against codebase reality
4. EVALUATE: Technically sound for THIS codebase?
5. RESPOND: Technical acknowledgment or reasoned pushback
6. IMPLEMENT: One item at a time, test each
```

### Forbidden Responses

Never: "You're absolutely right!" / "Great point!" / "Let me implement that now" (before verification).
Instead: restate the technical requirement, ask clarifying questions, push back with technical reasoning, or just start working.

### Unclear Feedback

STOP — do not implement anything. Ask for clarification first. Items may be related; partial understanding → wrong implementation.

### Source-Specific Handling

**Human partner:** Trusted — implement after understanding. No performative agreement. Skip to action.

**External reviewers:** Before implementing:
1. Technically correct for THIS codebase?
2. Breaks existing functionality?
3. Reason for current implementation?
4. Works on all platforms/versions?
5. Does reviewer understand full context?

Push back with technical reasoning if wrong. If conflicts with human partner's decisions, stop and discuss with them first.

**Agent and cross-lab reviewers** (subagents, Codex, Oracle, flux-drive) count as external: verify each finding against the code before acting on it.

**Can't easily verify?** Say so instead of proceeding: "I can't verify this without [X]. Should I investigate, ask, or proceed?"

### YAGNI Check

```bash
# If reviewer suggests "implementing properly":
grep -r "endpoint_name" .   # Check actual usage
# If unused: "This endpoint isn't called. Remove it (YAGNI)?"
```

### Implementation Order (multi-item feedback)

1. Clarify anything unclear FIRST
2. Blocking issues (breaks, security)
3. Simple fixes (typos, imports)
4. Complex fixes (refactoring, logic)
5. Test each fix individually, verify no regressions

### When to Push Back

- Suggestion breaks existing functionality
- Reviewer lacks full context
- Violates YAGNI
- Technically incorrect for this stack
- Legacy/compatibility reasons exist
- Conflicts with human partner's architectural decisions

Push back with technical reasoning, not defensiveness. Reference working tests/code.
**If uncomfortable pushing back out loud:** name that tension, then tell your partner about the issue you've seen.

### Acknowledging Correct Feedback

```
✅ "Fixed. [Brief description of what changed]"
✅ "Good catch - [specific issue]. Fixed in [location]."
✅ Just fix it and show in code

❌ "You're absolutely right!" / "Great point!" / any gratitude expression
```

### Correcting Your Own Pushback

```
✅ "You were right - I checked [X] and it does [Y]. Implementing now."
❌ Long apology or defending why you pushed back
```

### GitHub Thread Replies

Reply inline in the comment thread: `gh api repos/{owner}/{repo}/pulls/{pr}/comments/{id}/replies` — not as a top-level PR comment.

---

## Common Rationalizations

| Excuse | Reality |
|--------|---------|
| "I'll just review the diff myself instead of dispatching a reviewer" | You're the coordinator; reading the diff inline burns the context you need to drive the work. Dispatch a reviewer so only findings come back. |
| "The reviewer needs my whole session history" | Hand it precisely crafted context. History pulls it onto your reasoning instead of the work product. |
| "The reviewer is probably right, I'll just apply it" | Check whether it breaks things before implementing. |
| "I'll apply all the fixes, then test" | One item at a time, test each. |
| "I understood most items; I'll start on those" | Clarify every unclear item first; items may be related. |
| "I can't check this, but it sounds right" | State the limitation and ask for direction. |
| "Pushing back will look defensive" | Technical correctness over comfort; cite the code or test. |

## Red Flags

Never: skip review ("it's simple"), ignore Critical issues, proceed with unfixed Important issues, say "looks good" without checking, implement before verifying.

**External feedback = suggestions to evaluate, not orders to follow.**

See review template: `code-review-discipline/code-reviewer.md`

**Defect & boundary checklist (load on demand):** When auditing logic/spec drift, security boundaries, concurrency races, contracts, spend/quota limits, or failure paths, consult the companion `aleph-tdd` reference at [../aleph-tdd/references/defect-and-boundary-patterns.md](../aleph-tdd/references/defect-and-boundary-patterns.md).
