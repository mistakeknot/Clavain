---
name: plan-review
description: Have multiple specialized agents review a plan in parallel
argument-hint: "[plan file path or plan content]"
disable-model-invocation: true
---

## Progress Tracking

This command is the **Validate** leg of the OODARC loop — a decision gate that checks the plan before commitment. Display and update:

```
plan-review (OODARC: Validate — decision gate):
- [ ] Gauge lint (BLOCKING): plan-gauge-lint.py <plan> --repo-root <repo>
- [ ] Route: /flux-drive (DEFAULT) vs /flux-melange (high-stakes only); first draft of a multi-round decision: one /flux-review before cross-lab rounds (mk-eef5l)
- [ ] Dispatch the selected review pool (or the fallback trio when interflux is unavailable)
- [ ] Collect every selected verdict
- [ ] Synthesize into a unified, prioritized review
```

## Step 0 — gauge lint (blocking)

If the argument is inline plan content rather than a path on disk, first write it verbatim to `/tmp/plan-review-<slug>.md` and use that file as `<plan.md>` / `<plan file>` for every step below.

Run this **before** dispatching any reviewer, and do not proceed while it reports findings:

```bash
"${CLAUDE_PLUGIN_ROOT}/scripts/plan-gauge-lint.py" <plan.md> --repo-root <repo> \
  [--extra-artifact <file present at verify time but not written by the plan>]...
```

It applies the plan's own edits to a virtual copy of the tree, then runs the plan's
verify commands against the result and compares against the plan's stated
expectations. Exit 1 means at least one verify block cannot pass however faithfully
the plan is executed. Fix the plan and re-run — these findings are not advisory, and
they are not a reviewer's opinion about style.

**Why blocking.** In pilot 1 (shadow-work, 2026-07-27) three defects were run through
two independently authored plans, twice. Across four executions every one of ~60 edits
applied byte-exact with zero drift, and *every single stop was a defect in the plan's
own verify block* — six in total. Five share one shape: the plan's emitted text is
simultaneously the artifact and an input to a checker the same author wrote, and
nobody ever executed one against the other. Two frontier-tier authors, a frontier-tier
reviewer, and the harness each shipped an instance of it. Reading a gauge does not
catch this; running it does. Replayed against the two real plans, the linter flags all
four strikes before any execution — and clears exactly the class that a repair fixes,
leaving the unrepaired one standing.

Codes: `GAUGE001` self-match (a verify forbids text the plan writes) · `GAUGE002`
unescaped metacharacter in a literal search · `GAUGE003` emitted text breaks the
target file's shell quoting · `GAUGE004` a `cargo test` verify that cannot compile the
tests it asserts on · `GAUGE005` a verify that runs a build artifact rebuilt only when
absent.

`--self-test` replays all six pilot-1 defects plus a clean control; run it to confirm
the linter still works after any change to it. `--json` for machine consumption.

**Routing (first checkbox — standing rule 2026-09-23):** use
`/interflux:flux-drive <plan file>` for plan reviews by default. Use
`/interflux:flux-melange <plan file> --goal="find what makes this plan fail and
what it's missing" --weights=risk-hunt` only for high-stakes work: architecture
pivots, security or data-loss hunts, pre-mortems, and foundational plans. Run
the balanced three-round profile; use to-dry only when the user explicitly
asks. For bounded research, use one careful pass or `/interflux:flux-review`.
When interflux is unavailable, use the fixed trio below as the fallback.

If interflux is unavailable, launch three review agents in parallel using the
Task tool to review the provided plan:

Resolve the plan-review role using the plan's decision context and actual author
identity before dispatch. Use the selected installation's policy explicitly:

```bash
ic --json route dispatch --policy="$CLAVAIN_ROUTING_POLICY" --role=plan-review \
  --producer-identity="$PLAN_AUTHOR_MODEL" --context-file="$CLAVAIN_DECISION_CONTEXT"
```

The verdict reviewer must satisfy the returned review requirement. Foundational
or especially consequential plans need the other frontier model. Use packaged
`dispatch.sh --role plan-review --producer-identity "$PLAN_AUTHOR_MODEL"`; pass
the context through `CLAVAIN_DECISION_CONTEXT`. Task is suitable only when the
host can apply the resolved model AND effort. Never use `inherit` or silently
fall back below the required frontier tier. The selected interflux review and
gauge gates still apply. The routine trio supplies lens findings; it does not
replace the required independent verdict:

1. **fd-correctness** (or `code-review-discipline` reviewer) — review implementation standards, edge cases, and completeness.
2. **fd-architecture** — evaluate boundaries and design decisions.
3. **fd-quality** — check unnecessary complexity and over-engineering.

Resolve lens models through the existing review category and safety floors;
record actual model receipts rather than pinning a command-level model.

All three agents should receive the plan content and run concurrently (use a single message with multiple Task tool calls). After all agents complete, synthesize their findings into a unified review with prioritized issues.
