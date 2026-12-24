---
name: clavain-review
description: Perform exhaustive code reviews using multi-agent analysis and deep inspection
argument-hint: "[PR number, GitHub URL, branch name, or latest]"
disable-model-invocation: true
---

# Review Command

<review_target> #$ARGUMENTS </review_target>

## Phase 1: Setup

- Determine target type: PR number, GitHub URL, file path (.md), or empty (current branch)
- Checkout if needed: `gh pr checkout` or `git checkout`
- Fetch metadata: `gh pr view --json title,body,files,linkedIssues`
- Protected (never flag for deletion): `docs/plans/*.md`, `docs/solutions/*.md`

## Phase 1b: Output Directory

```bash
REVIEW_TARGET="current"  # or PR number / branch name
OUTPUT_DIR="${PROJECT_ROOT}/.clavain/reviews/${REVIEW_TARGET}"
mkdir -p "$OUTPUT_DIR"
rm -f "$OUTPUT_DIR"/*.md "$OUTPUT_DIR"/*.md.partial "$OUTPUT_DIR"/findings.json 2>/dev/null
DIFF_FILE="/tmp/review-diff-$(date +%s).txt"
git diff HEAD > "$DIFF_FILE"
```

## Phase 2: Multi-Agent Review

Launch in parallel (`run_in_background: true`). Each agent reads `$DIFF_FILE` as first action.

**Output contract (include verbatim in each agent prompt):**
```
Write ALL findings to `{OUTPUT_DIR}/{agent-name}.md`. Do NOT return findings in response text.
Response text: single line "Findings written to {OUTPUT_DIR}/{agent-name}.md"

File structure:
### Findings Index
- SEVERITY | ID | "Section" | Title
Verdict: safe|needs-changes|risky

### Summary
[3-5 lines]

### Issues Found
[ID. SEVERITY: Title — 1-2 sentences with evidence. file:line ref.]

### Improvements
[ID. Title — 1 sentence rationale]

Zero findings: empty index + verdict: safe.
```

**Core agents:**
1. `pollard:fd-architecture` — structural review
2. `pollard:fd-safety` — security scan
3. `pollard:fd-quality` — naming, conventions, idioms
4. `pollard:git-history-analyzer` — historical context
5. `pollard:agent-native-reviewer` — agent-native parity

**Conditional:**
- Async/concurrent/data changes → `pollard:fd-correctness`
- DB migrations → `data-migration-expert`

Poll `$OUTPUT_DIR/` every 30s; report `[N/5 agents complete]`; after 5min flag pending agents.

## Phase 3: Oracle (Optional)

If Oracle available:
```bash
DISPLAY=:99 CHROME_PATH=/usr/local/bin/google-chrome-wrapper \
  oracle --wait \
  -p "Review this PR for issues a Claude-based reviewer might miss. Focus on: security blind spots, architectural concerns, edge cases. Number each finding with severity (P1/P2/P3)." \
  -f "<changed-files>" \
  --write-output "${OUTPUT_DIR}/oracle-council.md"
```

## Phase 4: Synthesis

Do NOT read agent output files yourself, except in the fallback below. Delegate to subagent:

Every spawn names a model — execution `model: sonnet`, validation `model: opus`, frontier-in-the-loop `model: inherit` (routing doctrine, commands/model-routing.md). Unpinned spawns inherit the session model.

```
Task(pollard:synthesize-review, model="haiku"):
  SYNTHESIS_PROTOCOL_VERSION=1.0
  OUTPUT_DIR={OUTPUT_DIR}
  VERDICT_LIB={CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh
  MODE=review
  CONTEXT="PR #{pr_number} — {title}"
  PROTECTED_PATHS=docs/plans/*.md, docs/solutions/*.md
```

**After synthesis**, take the first case that applies:
1. **No report.** The agent is missing, errors or times out; `{OUTPUT_DIR}/summary.md` or `{OUTPUT_DIR}/findings.json` does not exist; the reply does not start with `Protocol: 1.` (any 1.x is compatible); or it has no `Validation: N/M` line. Go to the fallback.
2. **Review failed.** N is 0, or the verdict is not `safe`, `needs-changes` or `risky`. Give no verdict, whatever the report says, and do not use the fallback. Delete `{OUTPUT_DIR}/summary.md` and `{OUTPUT_DIR}/findings.json`. Tell the user `Review failed: no usable result`, name each agent with what happened to it, and stop.
3. **Report.** Read `{OUTPUT_DIR}/summary.md` and present to user (~30-50 lines). Next to the verdict, say how many reviewers returned a valid result and name any that did not.

**Fallback:** you can report problems but never clear the change, because nothing has checked which agent files are valid.
1. Read only the Findings Index of each agent file (≤30 lines each). Deduplicate by section + title, and keep the count of agents that reported each finding (N/M agents). Name each agent with no index or an `error` verdict.
2. Verdict: any P0 → `risky`; any P1 → `needs-changes`; otherwise `error`, shown to the user as `Review incomplete: no verdict`.
3. Write `{OUTPUT_DIR}/summary.md` and `{OUTPUT_DIR}/findings.json` with that verdict and those counts, and put `"synthesis_protocol_version": "1.0"` in `findings.json`. Start both `summary.md` and your message to the user with `degraded synthesis — intersynth unavailable`.

P0 and P1 findings, a failed review and an incomplete review all block merge. If `.beads/` exists and findings > 3, ask user about filing beads issues.
