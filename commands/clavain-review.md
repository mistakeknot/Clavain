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

**Check first.** List the agent files that hold a valid result (a Findings Index and a `safe`, `needs-changes` or `risky` verdict):

```bash
find "{OUTPUT_DIR}" -maxdepth 1 -name '*.md' ! -name summary.md \
  -exec grep -qE '^#+ *Findings Index' {} \; \
  -exec grep -qiE '^[-*_ ]*Verdict:[*_` ]*(safe|needs-changes|risky)([^|[:alnum:]-]|$)' {} \; \
  ! -exec grep -qiE '^[-*_ ]*Verdict:[*_` ]*(error|failed)' {} \; -print
```

If it lists no files, the review failed. Do not run synthesis and do not give a verdict. Tell the user `Review failed: no reviewer returned a valid result`, name each agent with what happened to it and the path of any file it left, and stop. A failed review blocks merge. An empty index with a `safe` verdict is a valid result with zero findings.

Otherwise do NOT read agent output files yourself, except in the fallback below. Delegate to subagent:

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

**After synthesis**, use the report only if all of these hold:
- `{OUTPUT_DIR}/summary.md` and `{OUTPUT_DIR}/findings.json` both exist.
- The reply starts with `Protocol: 1.` (any 1.x is compatible).
- The reply has a `Validation: N/M` line and N is at least 1.

Then read `{OUTPUT_DIR}/summary.md` and present to user (~30-50 lines). Next to the verdict, say how many reviewers returned a valid result and name any that did not.

**Fallback:** if the agent is missing, errors or times out, or any of those checks fails, synthesize it yourself:
1. Read only the Findings Index of each file the first check listed (≤30 lines each). Deduplicate by section + title, and keep the count of agents that reported each finding (N/M agents).
2. Verdict: any P0 → `risky`; any P1 → `needs-changes`; otherwise `safe`.
3. Write `{OUTPUT_DIR}/summary.md` and `{OUTPUT_DIR}/findings.json` with those counts, and put `"synthesis_protocol_version": "1.0"` in `findings.json`. Start both `summary.md` and your message to the user with `degraded synthesis — intersynth unavailable`, and say how many reviewers returned a valid result.

P0 and P1 findings block merge. If `.beads/` exists and findings > 3, ask user about filing beads issues.
