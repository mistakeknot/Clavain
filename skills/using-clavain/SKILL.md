---
name: using-clavain
description: Route substantive coding, research, planning, documentation, and review through Sylveste OODARCS. Skip trivial requests.
---

# Sylveste OODARCS

Load this router once at the first substantive task and reuse it on resume unless the task or installation changes. Apply Observe → Orient → Decide → Act → Reflect → Compound → Synthesize: inspect evidence, align with intent, choose proportional action and verification, finish authorized work, then reconcile results. Compound in authorized artifacts only; memory writes require permission. State material changes when synthesizing. Do not force seven headings or start unrelated follow-up work. Existing OODARC telemetry names remain unchanged. See `PHILOSOPHY.md` for the full lens.

Read the selected `docs/canon/reasoning-routing.md` before substantive planning or execution and record its accountable decision context. It contains the binding classification, role, frontier, reviewer, failure, evidence and authority rules. Code behavior changes and execution of plans count even when small. Select installed skills by actual task, read each selected body before applying it, and retain all unique specialist and companion capabilities. Trivial requests stay lightweight. Load reference detail only as needed.

## Quick Router — 23 skills, 4 agents, and 54 commands

In Codex, read the selected skill's full `SKILL.md` from its path in the current catalog. Claude slash commands are not shell commands or Codex APIs. In Claude Code, invoke the corresponding Skill tool or installed command. Names below are capability hints; resolve the installed path before use.

Routes compose across phases. Fixing a bug requires `clavain:aleph-debug` for reproduction and diagnosis, then `clavain:aleph-tdd` for implementation and `clavain:aleph-verify` before any completion claim. Executing an existing plan requires `clavain:executing-plans`; keep its acceptance criteria. Load each required body before work.

| Task | Primary skill | Add when relevant |
|------|---------------|-------------------|
| Diagnose bug or failure | `clavain:aleph-debug` | `/clavain:repro-first-debugging` |
| Plan implementation | `clavain:writing-plans` | `/clavain:plan-review` (`pollard`) |
| Execute existing plan | `clavain:executing-plans` | Domain skill, focused verification |
| Implement feature or fix | `clavain:aleph-tdd` | `clavain:refactor-safely` for significant refactors |
| Research | Matching research skill | `pollard:pollard-brief` for scoped research briefs; prior sessions and domain references |
| Document a solution | Matching documentation skill | `clavain:engineering-docs` when useful |
| Audit or consolidate docs | `interwatch:aleph-docs` | Doc drift, freshness, and consolidation |
| Review code or plan | `clavain:code-review-discipline` | Pollard deeper-review engine (`pollard:aleph-flux`) |
| Prepare an authorized release | `clavain:aleph-verify` | `clavain:land` (`trunk-land` / `quick-ship` / `pr-full-stop`) and release procedure |
| Repository upkeep (lint-first cleanup, baselines, docs-pins drift, opt-in fleet CVE remediation) | `clavain:gardener` | Manual `upstreams.json` cherry-pick or opt-in CVE sweep with owner sign-off |
| Profile or run controlled experiments | `interlab:aleph-lab` | `profile` mode + metric-tracked experiment loop |
| Choose next work | `clavain:aleph-beads` | `internext:next-work` where installed |
| The user asks what is waiting on them, across threads and work items | `clavain:open-asks` (read-only list in this thread) | `clavain:aleph-beads` for the tracker |
| Operate portfolio agency | `clavain:remontoire` | Only for portfolio operations |
| Requirements are vague or a plan has open branches | `/clavain:grill-me` (invoke only when the user asks; asks the whole open frontier per round) | `clavain:brainstorm` for design capture |
| Judge what a change could break elsewhere (any PR touching instruction files, hooks, settings, CI or release scripts gets this before review) | `/clavain:blast-radius` | `clavain:code-review-discipline` |
| Long-running or unattended work a human reviews later | `/clavain:show-me-your-work` (one TSV row per decision) | `clavain:executing-plans` |
| The operator corrects the same agent mistake again | `/clavain:correct` (invoke only when the user asks; it edits the repo and commits one class per commit) | `interknow:compound` |
| Call a dependency API | Read the installed source at the pinned version ([source-first.md](references/source-first.md)) | Documentation lookup second; compiler and test output outrank memory |
| High-stakes or external communication (invoke ONLY on explicit user/operator request; never self-invoke; never internal handoffs, checkpoints, review briefs, or operator reports) | `clavain:comms-polish` | Bounded max 2 blind-read rounds; confinement-gated |
| Make, change or find game art, animation or visual effects, or build a playable test | The installed personal art-studio skill whose description covers it; skip if none is installed | `ui-craft` for interface work |

Every installed unique capability remains eligible beyond this table. Prefer an existing valid plan. Read [routing-tables.md](references/routing-tables.md) for specialty and host detail when needed.

## Boundaries and missing companions

User authority and host restrictions govern. Preserve independent review, fresh verification, empirical acceptance and publication gates from the short canon. A missing companion does not authorize installation or a provider switch; preserve a blocked review. Delegate only when authorized and supported. Use the project tracker; do not create a second task system. Outside a project use lightweight in-session state. Verify fresh results before completion. Apply its inline explanatory-writing guidance: name the trigger, affected behavior, evidence and verification; distinguish proposed from verified changes without forcing a repository-documentation audit.
