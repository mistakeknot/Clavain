---
name: model-routing
description: Toggle subagent model routing between economy (smart defaults) and quality (all opus) mode
argument-hint: "[economy|quality|status]"
disable-model-invocation: true
---

# Model Routing

<routing_arg> #$ARGUMENTS </routing_arg>

Single source of truth: `config/routing.yaml` (role/seat chains) and `config/fleet-policy.yaml` (ratified fleet governance).

## Fleet Governance & Mechanical Policy Enforcers

- **Policy source:** `config/fleet-policy.yaml` (keeps the immutable `policy-v1.3` Wave B enforcer pin intact for `clavain_verify_tier` / `clavain_review_gate` consumers; ratified `policy-v1.4` extends governance with native T3 independent cross-lab review via `delegate_task` for T3-owned work without BB Vizier round-trips).
- **Forbidden models (primary and fallback):** `config/fleet-policy.yaml` forbids `gpt-6.2-astra` and `gpt-6.2-sol` as primary or fallback models; legacy `gpt-5.*` seats are also retired by routing policy. Use current policy-eligible seats (such as `gpt-6.3-astra`, `gpt-6.1-sol`, `claude-opus-5-5`, `claude-sonnet-5-5`, or `gemini-4-neon`).
- **Mechanical Option C verification tiers:** Run `scripts/clavain_verify_tier.py` to classify git diffs into Tier 1 (mandatory independent cross-lab review + single-use admission) vs. Tier 2 (automated isolated verification only). Authors never self-classify.
- **Single-use review admission & receipts:** Run `scripts/clavain_review_gate.py` (`admit` / `consume` / `record-receipt` / `check-merge`) for Wave C gate custody; T3-owned work executes native T3 cross-lab `delegate_task` reviews directly under ratified `policy-v1.4`.

## Role dispatch (Astra adoption)

Execution authority is explicit. Resolve the complete profile with `ic route dispatch --role=<role> --json`; do not re-resolve model fields in shell. `scripts/dispatch.sh --role <role>` passes backend, model, effort, service tier, and minimum Codex version exactly as resolved, and records the chosen role/profile plus producer-validator relationship in Intercore.

| Role | Primary route | Policy |
|------|---------------|--------|
| `main-integrator` | GPT-6 Astra, xhigh, Standard | GPT-6.1 Sol high (`main-sol`, Rule 6 bars an authority seat at Sol-medium) until Astra account access succeeds, then Opus 5.5 high (`pilot-opus`, owner ruling 2026-09-25: Codex exhaustion must never block development). `pilot-opus` is `backend: main` — it informs which model the running session itself claims, not a subprocess dispatch.sh can spawn; `_dispatch_role_profile` still refuses to delegate to a `backend: main` candidate |
| `scout` | GPT-6.1 Sol medium | Read-only exploration; Sonnet 5.5 high is the capacity seat when the Codex lane is out |
| `routine-execution` | GPT-6.1 Sol high (`routine-exec-sol`, bead mk-mhuo2.1) | High-volume mechanical edits. Sonnet 5.5 high (`routine-exec-sonnet`) is the fallback when the Codex lane is out (owner rulings 2026-09-28 and 2026-09-29 keep both seats at high, not medium). Sonnet 5.5 is capped at xhigh, never max. A frontier-classified task redirects to the deep-execution chain |
| `deep-execution` | GPT-6.1 Sol high (`deep-exec-sol`, bead mk-mhuo2.1) | Falls back to Sonnet 5.5 high (`deep-sonnet`), then GPT-6 Astra high, then Sol high (verdict item 2: the deep-execution tail never dropped below high), then Opus 5.5 high. A frontier-classified task skips both Sol and Sonnet — neither is frontier-eligible — and runs Astra, then Opus. Sonnet capped at xhigh, never max |
| `plan-review` | Opus 5.5 high (head of chain) | Cross-lab first (`cross_lab_first`): a Sonnet-produced plan resolves to Astra xhigh with Opus as the declared same-lab fallback (provisional capacity substitute, re-check required); an Astra- or Sol-produced plan reaches Opus. Astra also serves when Opus is the producer or out of capacity. `producer_model_conflict` still removes any candidate equal to the producer, so an Opus-authored plan with Astra out fails closed: the agent then runs a declared adversarial Opus review by hand (mk ruling 2026-09-25; a routable seat is tracked as follow-up work). Opus 5.5 replaced Fable 5.1 here |
| `validation` | Claude Opus 5.5 high | Must differ from the producer; Sonnet 5.5, then Sol, then Kimi fallbacks. Fable left routine validation on 2026-09-08 and every other seat on 2026-09-25 (owner rulings) |
| `release-preparation` | GPT-6.1 Sol medium | Returns a compact release packet; Sonnet 5.5 high is the capacity seat when the Codex lane is out |
| `release-authority` | main integrator | Never delegated implicitly. No capacity seat: substituting release authority is an authority change, not a fallback |
| `cross-lab-review` | GPT-6.1 Sol medium | Sealed first-pass findings from a provider/model unlike the producer. Opus 5.5 is moved ahead for OpenAI-produced work, then Kimi (owner rulings moved Sol seats to GPT-6.1 Sol at the role's required effort; forbidden `gpt-6.2-*` seats are never eligible) |
| `one-shot-author` | Fable 5.2 high (`one-shot-fable`) | Authors a one-shot prototype, game, app or isolated module end to end (bead mk-f0z9d). Fable 5.2 is frontier-eligible but holds this seat only: it is in no other role's chain. Falls back to Opus 5.5 high, then Astra high. Under a floored reasoning context (foundational-invariants, difficult-verification, capability-failure) the intercore effort ladder does not know Fable, so the seat is excluded as `unsupported_adapter` and Opus 5.5 takes it. Promotion review is cross-lab: a Fable-produced artifact resolves `cross-lab-review` to Sol, `validation` to Sol and `plan-review` to Astra (`cross_lab_first` plus `producer_model_conflict`); Opus 5.5 stays the plan-review seat otherwise |

Frontier authoring (`planning`, `frontier-planning`, `escalation`) resolves unelevated planning to `planning-sol` (GPT-6.1 Sol high: Rule 6 bars a judgment seat at Sol-medium), then Sonnet 5.5; an elevated context (`frontier-planning`, `escalation`) instead runs Astra xhigh, then Opus 5.5 high (mk ruling 2026-09-18 — Opus already reviews frontier plans, which is the harder job, so refusing to let it author in an emergency was arbitrary; Opus 5.5 replaced the Fable 5.1 seat between them on 2026-09-25). The substitute is last, so a reachable Astra still authors every elevated plan. What keeps a review substitute from changing authoring is that the two lanes are separate profile chains, asserted by `tests/routing/reasoning-contract-test.sh` — not a refusal to resolve.

HTTP 429 retries are bounded and remain on the same resolved model. Misalignment-policy 403s and all other configuration 4xx responses are terminal and never trigger model/backend fallback. Bounded work uses headless execution; clarification-prone or long work uses `--via zaka` for steering.

Capacity exhaustion is operational, not a capability strike. Record the probe under `.clavain/capacity/`, then re-resolve with the observed availability rather than editing the policy — `scripts/capacity-fallback.sh --seat <model> --context <decision.json> --evidence <note.md> --role <role>`. See `docs/canon/reasoning-routing.md` § Capacity failure and fallback.

Pattern F uses `brief` by default for Astra and other capable executors: objective, scope, constraints, authority, acceptance criteria, verification, and deliverables. Use `exact` only when migrations, weaker-executor compatibility, or risk require prescribed mechanics. The executor owns implementation and test loops; the validator reports acceptance replay plus `BEYOND THE GAUGE`. Final acceptance always checks the actual checkout.

## `status` (default)

Source `scripts/lib-routing.sh`, call `routing_list_mappings`. Inspect `config/routing.yaml`:
- `defaults.model=sonnet` + economy categories → **economy**
- `defaults.model=opus` + all categories opus → **quality**
- Otherwise → **custom**

Show only phases/categories that deviate from default:
```
Mode: economy
Defaults: research: haiku | review: sonnet | workflow: sonnet | synthesis: haiku
Phase overrides:
  brainstorm: opus (all categories)
```

## `economy`

Cost-optimized defaults: research→haiku, review→sonnet, workflow→sonnet, synthesis→haiku. Doctrine phases (brainstorm, strategized, planned) are never rewritten by a mode toggle — see § Routing-table v2.

```bash
bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/routing-mode.sh" economy
```

## `quality`

All agents on opus. Sets defaults, then non-doctrine phase models and category overrides to `inherit`; brainstorm, strategized, planned keep their doctrine entries.

```bash
bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/routing-mode.sh" quality
```

## Notes

- Takes effect immediately for new dispatches; does not affect running agents
- Economy saves ~5x on research, ~3x on review vs quality
- Individual agents overrideable via `model: <tier>` in Task call
- `fd-safety` and `fd-correctness` always resolve to ≥sonnet regardless of mode (enforced by `agent-roles.yaml`)
- Mode toggles go through `scripts/routing-mode.sh`, which skips the doctrine phases; tested in `tests/shell/routing_mode.bats`.

## Portable reasoning policy

The authoritative policy is [reasoning-routing.md](../docs/canon/reasoning-routing.md)
and `config/routing.yaml`. Use planning, plan-review, execution, validation and
escalation roles with decision context and explicit policy source. No historical
model table below overrides frontier requirements or independence. The CI pilot
mix applies only to `ci-campaign-pilot` with scope `mk-ag2s`.

## Capability-routing doctrine (historical Claude-pool evidence)

This section retains historical Claude-pool observations; its model assignments and retry rules are superseded by the portable reasoning policy. The role-dispatch table above governs new cross-provider execution; concrete model names below describe the historical Claude-only overlay.

| Role | Tier | Why |
|------|------|-----|
| Planning, plan review (/flux-review), architecture, cross-repo synthesis | fable | Small token volume, maximum downstream leverage — a bad plan multiplies cost through every later stage |
| Execution of execution-grade plans | sonnet | Bulk of token volume; near-opus on coding/agentic; ~5x cheaper than fable |
| Validation of execution | opus | Verification asymmetry: checking against explicit criteria is cheaper than producing the work — but only if criteria exist |
| Escalation target | fable | See two-strikes rule below |

**Rules:**

1. **Validators check against the plan's acceptance criteria** (`<verify>` blocks, Must-Haves), never their own judgment. The plan author writes the criteria at plan time; the validator only confirms them.
2. **Two-strikes escalation:** executor fails a task 2x, or validator rejects 2x → escalate the item to the frontier tier and record the failure mode. Never loop cheap retries — they aren't cheap.
3. **Hard-problem exception:** work that previously stalled on lesser models does NOT get the split — the frontier model stays in the execution loop or reviews every diff itself. A validator can only catch what it can understand.
4. **Small-task lane:** tasks under ~30 min of agent time skip the pipeline; one model end-to-end. Handoff overhead exceeds the savings.
5. **Match the planning contract to the executor** — capable executors receive a `brief` and own implementation; weak-executor compatibility, migrations, or prescribed-risk mechanics use `exact`. Both freeze machine-replayable acceptance criteria.
6. **Pilot before batching:** before fanning a plan backlog out to cheap executors, run 2-3 items through the full loop (plan → review → execute → validate → land) and fix the plan template while the frontier model is still available.
7. **Measure plan→execution pass rate** (interspect delegation calibration), not just shipped count — it's the signal that the doctrine is holding.

## Routing-table v2 — cross-provider (2026-07-27)

Source: flux-melange `subsidized-fleet-orchestration` (3 rounds + 3-round parley
against a historical Sol mirror; 24/31 findings upheld; contested collapsed 7→2→1) plus
pilot-1 evidence and primary-source pool facts. Entries carry `verified_at` and
expire — model facts here rot in weeks, not quarters (consensus 16).

### Pool facts (verified 2026-07-27, support.claude.com art. 15424964; mirrored in `ic state get model.fable.pool global`)

- ONE shared weekly pool for all Claude models on Max. Fable is **standing
  capacity since 2026-07-20** (the "limited window" era is over), sub-capped at
  **50% of the weekly pool**, and drains **both** buckets per call. Drawdown
  rate is unpublished — measure, don't assume. Overflow = usage credits or
  model switch.
- Consequence: "preserve the frontier window" and "burn the frontier window"
  were opposite claims about the same resource. The scarce resource is the
  pool; Fable tokens are its most expensive drain.

### Role table (dose column mandatory — a share without a reserve is unenforceable, a reserve without a share protects nothing; consensus 7)

| Role | Runtime/model | Dose & reserve | Basis |
|------|--------------|----------------|-------|
| Main thread / orchestration | Opus (1M) — interim operating choice, NOT a verdict; Q1 settles by dose data, not a winner (parley item 20) | n/a | inheritance safety (unpinned spawns inherit main model), token volume, context headroom |
| Plan authoring | fable, fallback opus (`strategized` phase) | measure; provisional: reserve ≥1 fable call/window for escalation | §1 asymmetry; plan defects replicate into every consumer |
| **Gauge dry-run + review** | `plan-gauge-lint.py` (mechanical, blocking) THEN any model ≠ plan author | lint every plan; 1 review per plan, both before freeze | pilot-1 rounds 1+2: 4/4 frontier-authored plan-executions struck out on the plan's OWN verify block, never on code (~60 edits byte-exact, zero drift). 6 gauge defects observed; 5 are "emitted text vs. a checker the same author wrote". Reviewing caught none of them across two rounds — the linter replays all 6. The verify block is a replicated, marking-grade artifact: an omission in it passes every downstream check (consensus 2/3) |
| Plan review verdict | fable, fallback opus (`planned` phase); lens pools stay sonnet/haiku | dose guard in routing.yaml | leverage vs dose explosion |
| Execution (execution-grade plans) | sonnet in-harness | bulk | measured 0.909 (n=11) |
| Validation | opus, against FROZEN criteria only | per plan | verification asymmetry; criteria frozen before execution, exogenous to the treatment in any A/B (parley item 33) |
| Scouts — correctness (recuttable) | haiku / cheap lane | wide | wrong candidates leave artifacts a verifier can reject |
| Scouts — coverage (propagates) | frontier or adversarial second scout | narrow | omitted candidates leave NO artifact; verification cannot see gaps (f-030, consensus 4). Pattern D requires a coverage adversary, not just a frontier synthesizer |
| Cross-lab second review at gates | Policy-resolved cross-lab seat via `config/fleet-policy.yaml` + `scripts/clavain_review_gate.py` (e.g., `claude-opus-5-5` high, `gpt-6.3-astra`, or `gpt-6.1-sol` — never forbidden `gpt-6.2-sol` / `gpt-6.2-astra`; native T3 `delegate_task` under ratified `policy-v1.4` for T3-owned work); reviewer must RE-DERIVE from requirements, never inspect the incumbent plan (consensus 10); K3 via kimi CLI lane (interflux ≥0.2.85) as third seat when warranted | gate-tier only | sealed first-pass + disposition field (upheld/dismissed), never raw disagreement counts (consensus 11) |
| Escalation / tie-break | fable | reserve-protected | two-strikes, with STRIKE TAXONOMY below |

### Rules added in v2

8. **Strike taxonomy (consensus 8):** a strike = capability or premise failure
   ONLY. Sandbox denials, approval-gate blocks, auth expiry, rate exhaustion,
   and infra errors are NOT strikes — counting them escalates to the scarcest
   tier for problems that are not capability failures.
9. **Gauge DRY-RUN before freeze** (strengthened 2026-07-27 by pilot-1 round 2):
   the plan's verify blocks are **executed against the plan's own emitted
   output** — `scripts/plan-gauge-lint.py <plan> --repo-root <repo>`, blocking,
   wired as step 0 of `/plan-review` — and only then reviewed by a model other
   than the author, and frozen. In any A/B the gauge is authored by NEITHER arm
   and runs unmodified against both.

   Reading the gauge is not the control. Round 1 struck out both arms on gauge
   defects; those gauges were repaired; **round 2 struck out both arms again, on
   a third gauge defect each.** Six observed in total, five of one shape: *the
   plan's emitted text is simultaneously the artifact and an input to a checker
   the same author wrote, and nobody ever executed one against the other.* Two
   frontier-tier authors, a frontier-tier reviewer, and the harness itself each
   shipped an instance — so this is not an author-tier weakness a better
   reviewer fixes. It is n=6 that reading cannot see it and execution can.
   Meanwhile ~60 edits applied byte-exact across all four executions with zero
   drift: the code was never what failed.
10. **Panel protocol:** sealed first-pass findings with a validated schema and
    a disposition field; parley terminates semantically (one blind round, at
    most one response round, then an executable falsifier or a human decision;
    unresolved high-blast dissent fails closed — consensus 13). Manifests state
    each arm's approval surface and filesystem scope (parley item 38: a
    sandboxed reviewer sees less and objects more; the metric reads that as
    cross-lab value).
11. **Peer-runtime constraint (measured live):** unsandboxed peer templates
    (`hermes --yolo`) are blocked by the harness safety classifier when spawned
    from subagents; sandboxed codex (`--full-auto`, workspace-write) passes
    with warnings. Compose panels from sandboxed or HTTP/OAuth lanes.
12. **z.ai re-entry gate (consensus 41):** three triggers — executor-capacity
    bottleneck; a missing epistemic role under a predeclared gauge;
    availability (premium buckets exhausted with gauge-ready work queued).
    None fires as of 2026-07-27 (pool at 54%/20%/16%). Never env-swap the main
    Claude profile (consensus 43).
13. **Patterns compose:** A–C are base session architectures; D (scout
    fan-out), E (gate panel), F (execution routing) are overlays on a base
    (consensus 9). Pattern F requires a named integration owner (consensus 14).

Open (explicitly unresolved): Q1 dose values for Fable-main vs Opus-main;
provider-diversity vs panel-policy estimand for the review pilot (last live
contested topic); drawdown rates per lane. These close on measurement, not
argument.


## Measured 2026-09-03 — Pattern F pilots (goal 1b53da77)

Source: transcript profile of this Mac, 2026-08-04..09-03 (87K assistant messages, `interstat/scripts/profile.py`), then five executor runs through the offload shape in one session.

**Baseline (30 days).** Main thread = 85% of API-equivalent spend and 95% of generated tokens; subagents 15% / 5%. ~85% of main-thread cost is context (cache read + cache write) at 220–320K per turn. The phase table in `routing.yaml` binds only subagent spawns, so it governed the 15%. Fable 5.1 cache reads are $0.25/MTok (Opus 5 $0.50, Fable 5 $1.00): normalized to one turn shape, Fable-5.1-main runs ~1.4–1.9× Opus-5-main and cheaper than Fable-5-main did. Swapping the main model is not the lever; fewer, smaller main-thread turns are.

**Pilots (5 executor runs: 3 pilots + 2 fix-forwards).** Sonnet executors applied every execution-grade plan verbatim — 5/5 code-correct, zero drift. Two runs were blocked by a defect in the plan's own VERIFY block (a grep count the plan's text could not produce; a table-state assertion unreachable because of pruned files and a concurrent old-parser writer). That is pilot-1's finding again: the gauge, never the code. Opus validators passed all five on criteria and found six real defects the gauges did not check; two became fix-forward pilots (1b, 3b). Q-A had the wrong premise (melange consensus, both runtimes): the validator's *replay* of the verify block added no information — 5/5 PASS, as the design predicted — while its second channel, "what the gauge did not check", surfaced six defects. The doctrine should name that channel as a validator output (melange f-008, f-013) rather than credit "the validator".

**Goal-window profile (session aa2bb078 from 18:06:55Z).** *(Superseded 2026-09-06: these numbers priced every cache write at the 5m rate; the corrected re-measurement is at the end of this section.)*

| lane | msgs | output | ctx/turn | $ equiv |
|---|---|---|---|---|
| main (Fable 5.1) | 38 | 87K | 344K | 19 |
| executors + validators (Sonnet 5 / Opus 5 / Haiku) | 275 | 7K | 44–95K | 10 |
| melange review workflow (excluded from the gate) | 616 | 10K | — | 28 |

- Main-thread share of **API-equivalent cost: 65%** execution-only — main vs its own executors and validators (baseline 85%). An earlier reading of 35% counted the melange review's 616 agent messages as offloaded execution; the parley's moderator caught the same drift ("the exchange about the gate moved the gate"). With the review included the share is 33%, a number that measures review fan-out, not offload.
- Main-thread share of **generated tokens: 92%** execution-only (83% with the review; baseline 95%). **The goal's gate (≤50%) is NOT met — not on its literal metric, and not on the cost-share replacement proposed below.**

**Why the gate metric was wrong (recorded, not excused).** With execution-grade plans the executor copies code the orchestrator already wrote, so generated tokens follow *plan authorship*, not execution. Offload moves context volume — the 300K re-read per turn — off the main thread; it cannot move authorship. The number that tracks the doctrine's intent is the main-thread share of cost (or of context volume) per goal, read from `profile.py`. **Proposed replacement gate, for mk to ratify, not ratified here:** main-thread share of API-equivalent cost per goal ≤ 50%, execution lanes only (review workflows excluded), with the small-task lane (rule 4) exempt — paired, per melange f-006/f-032, with a context-volume companion (main-thread cache-read tokens per goal). Reading of this run: offload alone moved the main thread from 85% to 65% of cost. Below 50% needs the orchestrator's own context to shrink — 38 turns at 344K cost $19 against $10 for every executor and validator combined — which means a fresh session or compaction per goal, not more delegation (usage panel: 66% of this account's usage ran at >150K context).

**Q1 (Fable-main vs Opus-main dose).** API-equivalent side closed: ~1.4–1.9× per turn at this workload shape. Pool drawdown remains unmeasured — the agent cannot read `/usage`; mk's start/end-of-week readings close it or it stays open.

**Q1 start reading (mk, `/usage`, 2026-09-03 ~11:45 PT).** Week (all models) **78%** used; week (Fable) **96%** used; both reset Sep 5 12:00 PT; +50% weekly-limit promo through Sep 13. Session (4h wall, this goal plus the verdict goal before it): $87.79 — Fable 5.1 main $26.61, Sonnet subagents $24.24, Opus subagents $30.21, Haiku $4.10, Fable 5 $2.63 → main-thread cost share **30%**, agreeing with profile.py's 35%. Two facts the API-equivalent view could not show: (1) the Fable sub-cap is the binding constraint — 96% consumed against 78% of the shared pool with two days left, so Fable-main across parallel sessions exhausts the Fable bucket before the week ends while the pool still has headroom; (2) Claude Code bills the main thread's cache writes at the 1-hour-TTL rate (2× base: $20/MTok on Fable 5.1 — the $26.61 reconciles only at that rate) and subagents at the 5-minute rate (1.25×), so profile.py's flat cache-write rate undercounts the main lane by ~$5.6 on this session. Usage-page attribution for the last 24h: 83% from subagent-heavy sessions, 68% while 4+ sessions ran in parallel, 66% at >150K context, 18% from interflux, 11% from workflow subagents. End-of-week reading due before Sep 5 12:00 PT. mk runs three Max accounts; this reading is one account's buckets.

**Melange review (2026-09-03, 5 rounds to DRY, 19 slots, 48 findings / 43 upheld / 5 refuted, codex mirror + parley to equilibrium; condition item 4 asked for the review *before* the pilots — it was dispatched before them and finished after, so its findings could not gate the pilot shape and are folded here instead).** Corner finding f-041: the durable verdict register Pattern F needs already exists (`_interspect_insert_evidence` in `commands/execute-plan.md`) but Pattern F never routes through it, the write is fail-open at three layers, and its schema (a bare `pass`, `escalation_count` hardcoded 0) cannot distinguish a validator's independent confirmation from a replay of the executor's checker — the five verdicts above live only in a hand-typed table, invisible to calibration. f-006/f-032: the gate names a quantity the diagnosis does not (confirmed by this run). Refuted by the journal: "the validator structurally cannot add information". Inverted: fragmentation arbitrage — cutting a goal into more items raises the orchestrator's output faster than the executors'. Contested (1 topic, heat 5, for the owner to rule): whether the already-transcribed Q-A sentence should be amended in place (done above) or retracted. Upheld prescriptions f-003/004/006/008/011/012/013/014/015/019/021/023/024/041 are dispositioned in the design doc's "Review disposition" section; f-006 is adopted in the proposed gate, f-008/f-013 were practiced as the validators' second channel, the rest are the successor epic.

**Instrument.** `profile.py` (per-message model, `isSidechain`/path lane split, message.id dedupe — every streamed line of a message carries identical usage, verified) is the gate instrument. `cost.py`'s by-model table windows on a row's last-message timestamp and collapses same-name subagent files onto one row; the installed interstat plugin runs the pre-fix parser until a release. `CLAVAIN_EXECUTOR_SHADOW_LOG` rows (phase 1) are the parity corpus for classes `interserve-fast|deep`.

**Pattern F integration owner:** mk (doctrine); integration surface is `/work`, `/execute-plan`, and `writing-plans` in Clavain. Spawn inheritance is closed at the settings level (`CLAUDE_CODE_SUBAGENT_MODEL=sonnet`; running sessions need a restart to pick it up).


**Re-measured 2026-09-06 (corrected meter, interstat fb398b6).** The main lane's cache writes are 1h writes and bill at 2x input, not the 5m 1.25x the profiler used; subagent lanes write at 5m, so they do not move. Same window, mint to close (40 main messages, not the 38 of the earlier snapshot): main $20.70 → **$27.07**, subagent lanes (executors, validators, and the melange review together) $38.61 unchanged, whole $59.31 → **$65.68** (+10.7%). Main-thread share of API-equivalent cost, review included, 35% → **41%**; execution-only, scaling the table's $19 main by the same 1.31 against its $10 of executors and validators, 65% → about **71%**. Context per main turn 364K → 366K (the old profiler counted API-error lines as turns). Conclusions unchanged: the share metric still fails to move with the thing that changed, and the main thread was under-billed by a third, which makes the fresh-session argument below stronger, not weaker. Manifest and JSON: `interstat/docs/research/2026-09-06-one-meter-historical-manifest.md`.


## Measured 2026-09-03 — Pattern F hardening, fresh session per pilot (goal c60de386)

Source: four pilots, each orchestrated by its own headless `claude -p --model fable` session with a short brief and the Pattern F contract block, Sonnet executor, Opus validator, every verdict written to the interspect evidence register by `scripts/pattern-f-verdict.sh`. Contract: `skills/executing-plans/references/pattern-f-contracts.md`.

**What shipped.** interstat 0.3.3 released (the estate's SessionEnd parser now prices the Claude 5 family and counts streamed messages once). `scripts/pattern-f-verdict.sh` writes one evidence row per verdict with `verdict_kind` replay or independent and reads its own row back, exiting non-zero when the row is not visible (5f49c43). `hooks/gauge-gate-executor-spawn.sh`, a PreToolUse hook on `Task|Agent`, runs `plan-gauge-lint.py` on the plan named by an executor prompt's first line and blocks the spawn when the linter refuses (102d0d0; refusal demonstrated on a real payload). The executor and validator contracts are checked in with `BEYOND THE GAUGE:` as a named validator output and the register write as the last step (d0f6c51, corrected in pilot D).

**Fresh-session profile (execution lanes only, `profile.py --session`).** *(Superseded 2026-09-06: these numbers priced every cache write at the 5m rate; the corrected re-measurement is at the end of this section.)*

| pilot | orchestrator turns | ctx/turn | main $ | executor + validator $ | main cost share | main token share | whole run $ |
|---|---|---|---|---|---|---|---|
| 1b53da77 (one 344K session, 5 runs) | 38 | 344K | 19 | 10 | 65% | 92% | 29 |
| A verdict register | 12 | 80K | 4 | 1.5 | 81% | 93% | 5 |
| B gauge gate | 10 | 80K | 3 | 1.5 | 75% | 98% | 4 |
| C contracts | 16 | 82K | 3 | 2 | 64% | 80% | 5 |
| D fix-forward | 14 | 71K | 3 | 1.5 | 63% | 92% | 5 |

The fresh session did what offload alone could not: orchestrator context fell from 344K to 71–82K per turn, and the orchestrator's own cost per pilot fell from about $3.8 to about $3 while running the whole loop, with a pilot's whole cost holding near $5. The two share metrics barely moved, and one moved the wrong way, because they are scale-invariant: the executor and validator lanes shrank with the orchestrator. **Neither share is a fit gate for Pattern F.** The number that tracked the intent across both goals is absolute orchestrator cost per pilot (19/5 = $3.8 in the 344K session; $3 to $4 fresh) alongside context per turn. Proposed gate for mk to rule on, not ratified here: orchestrator context per turn ≤ 100K and orchestrator cost per pilot reported in dollars, with both shares printed for continuity.

**Pass rate.** Executor runs this goal: 6 spawns, 5 commits. The one non-commit was the plan author's gauge defect (a stale brief premise about which structural tests fail at HEAD), which the executor correctly refused. Of the 5 commits, 4 were verbatim; pilot C's executor moved one parenthesis in a 109-line markdown block and reported the copy as verbatim, which the validator caught by diff. That is the first executor drift observed across both goals (10 committed runs); it was text, not code, and the shape caught it. One further one-line fix (7f2fa44, a `|| true` guard pilot D's validator asked for) was applied on the main thread under rule 4 and recorded in the register under the orchestrating session's id, including a correction row for a premature entry written before the edit had actually landed.

**The second channel, measured again.** Replays: 5 of 5 PASS, no information. Independent findings registered: 5 + 7 + 5 + 6 = 23 rows across A–D, of which the orchestrating session confirmed the three gate-relevant ones by direct test (the red structural test, the drift, the unguarded pipeline). Three became beads (gate refusals recorded nowhere; .13 sanitize drops injection-like notes and the 48h quarantine hides verdict rows from calibration; .14 the linter has no new-file grammar, so both new-file pilots were ungauged in the sense that mattered). Q-A's premise from the design doc is now closed twice over.

**Instrument notes.** `plan-gauge-lint.py` accepts `--repo-root` before or after the plan path (pilot B's orchestrator reported otherwise; pilot D's validator and a direct test corrected it), silently degrades to emitted-text-only matching without it, and reads edit pairs and verify fences, and since 187ff9d also `Create` blocks; pathspecs and the trailer are outside its gauge, and the Preconditions fence is read as a verify step by the shell heuristic. `profile.py --session <id>` is the lane instrument; the melange/review lane exclusion rule stands. The interspect quarantine (48h by default on every evidence row) means `pattern-f-verdict.sh --list` sees verdicts immediately but interspect's own calibration queries do not; whether verdict rows should bypass it is mk's call (it is the anti-feedback-loop guard).

**Confounds.** Pilot A's first attempt hit the account's Fable weekly cap at turn 8 (the bucket was at 96% before the goal); it resumed in the same session id after mk switched accounts. Pilot B's hook shipped without `set -euo pipefail` on the orchestrating session's own instruction, which pilot C's executor found as a red structural test and pilot D fixed.


**Re-measured 2026-09-06 (corrected meter, interstat fb398b6).** Whole pilot sessions, 1h cache writes at 2x:

| pilot | main $ (5m → corrected) | executor + validator $ | main cost share | whole run $ |
|---|---|---|---|---|
| A verdict register | 4.39 → **5.66** | 1.01 | 81% → **85%** | 5.40 → **6.67** |
| B gauge gate | 3.24 → **3.91** | 1.09 | 75% → **78%** | 4.33 → **5.00** |
| C contracts | 3.49 → **4.17** | 1.95 | 64% → **68%** | 5.44 → **6.12** |
| D fix-forward | 2.88 → **3.47** | 1.69 | 63% → **67%** | 4.57 → **5.16** |

Orchestrator cost per pilot is $3.5 to $5.7, not $3 to $4; whole pilots $5 to $6.7. Context per turn is unchanged (68 to 82K). Conclusions unchanged: the shares still barely move and only the absolute columns track the intent; the fresh-session orchestrator is still a fifth of the 344K session's per-pilot cost.


## Measured 2026-09-03 — Pattern F live: the gate bound in an ordinary session (goal c4cda02c)

Source: three fresh-session code pilots (E gate-refusal rows + sanitizer-safe notes, F `Create` grammar, H fix-forward from E and F's validators), then clavain 0.6.304 published and one live pilot (G) that invoked `/execute-plan` on a plan carrying a seeded gauge defect.

**What shipped (clavain 0.6.304, then 0.6.305 for the doc and the timeout).** `hooks/gauge-gate-executor-spawn.sh` writes one register row per refusal (`--role gate --kind gate --verdict FAIL`, the GAUGE lines as note) before it prints the block decision, bounded to fifteen seconds so a slow register cannot time the hook out (25077ad, 6305a89, and the rule-4 follow-up). `scripts/pattern-f-verdict.sh` pre-flights its context through interspect's sanitizer and stores the note and criterion base64-encoded with `note_enc` when the plain context would be refused; `--list` is one joined line per row, backslashes verbatim; the note budget is 300 (25077ad, 6305a89). `scripts/plan-gauge-lint.py` parses `Create \`path\` with:` blocks into its virtual tree, attributes `.bats` paths, and GAUGE005 sees created files (187ff9d, 6305a89). Three of those beads closed; the third's sanitizer half closed, its quarantine half open for the owner; residual validator findings in Sylveste-yibw.15.

**The live result.** In session c0eedb2a, started after the publish with no instruction to lint, the first executor spawn was blocked by the PreToolUse gate with `GAUGE001 line 54: verify expects no output, but the plan's own emitted text matches`, and the gate itself wrote the first register row before the orchestrator did anything. The orchestrator changed one `Expected:` line, re-spawned once, the executor committed (be532a5), the validator passed and registered eight independent findings. Nothing was done by hand.

**Profile, absolute (execution lanes only, `profile.py --session`).** *(Superseded 2026-09-06: these numbers priced every cache write at the 5m rate; the corrected re-measurement is at the end of this section.)*

| pilot | orchestrator msgs | ctx/msg | orchestrator $ | executor + validator $ | cost share | token share | whole run $ |
|---|---|---|---|---|---|---|---|
| E gate rows + sanitizer (two instances, see confound) | 31 | 121K | 12 | 1 | 88% | 99% | 13 |
| F Create grammar (two instances) | 32 | 101K | 9 | 3 | 81% | 98% | 11 |
| H fix-forward | 16 | 98K | 5 | 3 | 66% | 85% | 7 |
| G live `/execute-plan` | 12 | 56K | 2 | 2 | 47% | 85% | 3 |

Against c60de386's 71–82K per turn and about $3 per pilot: the code pilots ran at 98–121K per message because their briefs were longer (each carried two beads' worth of edits and a dozen VERIFY lines) and E and F each paid for a duplicate instance (confound below). G is the shape at its cheapest: an orchestrator that writes nothing and lints nothing runs at 56K per message and, for the first time, under 50% of cost. That last number is the scale-invariance point made twice now: the share fell because the orchestrator did less, not because anything got cheaper.

**Pass rate.** Executor runs this goal: 5 spawns, 4 commits, 1 refusal by the live gate on the seeded defect (counts against the orchestrating session, as designed). Every commit on strike 1, every validator PASS on strike 1, code-correct 4/4. Independent findings registered: 5 + 7 + 6 + 8 = 26 rows; the orchestrating session confirmed the four gate-relevant ones by direct test and fixed them (H, and the rule-4 follow-up). Replays 8 of 8 PASS, no information, again.

**Confounds.** Both code pilots were launched from the sandboxed Bash tool with nohup and disown; when the tool call ended, the sandbox sent SIGTERM to the wrapper subshell, which wrote a 143 exit marker while the `claude` process itself survived. The orchestrating session read the marker as a death, resumed both sessions, and two instances of each ran the same pilot concurrently for about ten minutes, clobbering each other's plan files (one validator replayed the other instance's plan; both plans carried the same VERIFY block). The duplicates cost about $11 and one false finding ("the pilot driver pushes on each done marker": that push was the repo's autosync hook). Launch outside the sandbox and wait on the `claude` pid, never on a wrapper's marker. The gate row carries no `--goal` (the hook has no goal to pass), so per-goal register queries must join it by session.


**Re-measured 2026-09-06 (corrected meter, interstat fb398b6).** Whole pilot sessions, 1h cache writes at 2x:

| pilot | main $ (5m → corrected) | executor + validator $ | main cost share | whole run $ |
|---|---|---|---|---|
| E gate rows + sanitizer (two instances) | 11.67 → **13.56** | 1.65 | 88% → **89%** | 13.32 → **15.21** |
| F Create grammar (two instances) | 8.99 → **10.48** | 2.07 | 81% → **83%** | 11.06 → **12.55** |
| H fix-forward | 4.93 → **5.94** | 2.49 | 66% → **70%** | 7.42 → **8.43** |
| G live `/execute-plan` | 1.54 → **1.95** | 1.75 | 47% → **53%** | 3.29 → **3.70** |

One conclusion changes: G was not under 50% of cost. At the corrected rate the live pilot's orchestrator is 53% of its run, so no Pattern F run to date has put the main thread below half of cost; the scale-invariance point stands on its own (G's share is lowest because its orchestrator did least), and the absolute reading (56K per message, about $2 of orchestrator per live pilot) is the one to carry. Goal ff7fd1a1's pilot L, journaled but not tabled here, moves the same way: main $6.49 → $7.69, share 74% → 77%, whole $8.79 → $9.99.
