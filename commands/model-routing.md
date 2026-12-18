---
name: model-routing
description: Toggle subagent model routing between economy (smart defaults) and quality (all opus) mode
argument-hint: "[economy|quality|status]"
disable-model-invocation: true
---

# Model Routing

<routing_arg> #$ARGUMENTS </routing_arg>

Single source of truth: `config/routing.yaml` (role/seat chains), `config/fleet-policy.yaml` (ratified fleet governance), and `docs/canon/reasoning-routing.md` (portable reasoning policy).

## Fleet Governance & Mechanical Policy Enforcers

- **Policy source:** `config/fleet-policy.yaml` keeps the immutable `policy-v1.3` Wave B enforcer pin intact for `clavain_verify_tier` / `clavain_review_gate` consumers; ratified `policy-v1.4` extends governance with native T3 independent cross-lab review via `delegate_task` for T3-owned work without BB Vizier round-trips.
- **Forbidden models (primary and fallback):** `config/fleet-policy.yaml` forbids `gpt-6.2-astra` and `gpt-6.2-sol` as primary or fallback models; legacy `gpt-5.*` seats are also retired by routing policy. Use current policy-eligible seats (`gpt-6.3-astra`, `gpt-6.1-sol`, `claude-opus-5-5`, `claude-sonnet-5-5`, `gemini-4-neon`).
- **Mechanical Option C verification tiers:** Run `python3 scripts/clavain_verify_tier.py --policy config/fleet-policy.yaml --repo <repo> --base <base> --head <head>` to classify git diffs into Tier 1 (mandatory independent cross-lab review + single-use admission) vs. Tier 2 (automated isolated verification only). Authors never self-classify.
- **Single-use review admission & receipts:** Run `python3 scripts/clavain_review_gate.py {admit|consume|record-receipt|check-merge}` with `--state-dir`, `--repo-id`, and `--head-sha` on every subcommand (plus `--work-key`, `--policy`, `--base-sha`, and `--repo-dir` for `admit`/`check-merge`; see `scripts/clavain_review_gate.py --help`).

## Role Dispatch Summary

Execution authority is explicit. Resolve the complete profile with `ic route dispatch --role=<role> --json`; do not re-resolve model fields in shell. `scripts/dispatch.sh --role <role>` passes backend, model, effort, service tier, and minimum Codex version verbatim and records the chosen role/profile plus producer-validator relationship in Intercore.

| Role | Primary route & fallback highlights (`config/routing.yaml`) |
|------|-------------------------------------------------------------|
| `main-integrator` | GPT-6 Astra xhigh → GPT-6.1 Sol high → Opus 5.5 high (`pilot-opus`, `backend: main`, never subprocess-dispatched) |
| `scout` | GPT-6.1 Sol medium → Sonnet 5.5 high |
| `routine-execution` | GPT-6.1 Sol high → Sonnet 5.5 high (frontier tasks redirect to `deep-execution`) |
| `deep-execution` | GPT-6.1 Sol high → Sonnet 5.5 high → GPT-6 Astra high → Sol high → Opus 5.5 high (frontier skips Sol/Sonnet) |
| `plan-review` | Opus 5.5 high (`cross_lab_first`, `producer_model_conflict`; Astra xhigh for Sonnet/Opus-authored plans) |
| `validation` | Claude Opus 5.5 high (must differ from producer) → Sonnet 5.5 → Sol → Kimi |
| `cross-lab-review` | GPT-6.1 Sol medium (Opus 5.5 moved ahead for OpenAI-produced work; forbidden `gpt-6.2-*` never eligible) |
| `release-preparation` | GPT-6.1 Sol medium → Sonnet 5.5 high |
| `release-authority` | Main integrator only; never delegated implicitly, no capacity substitute |
| `one-shot-author` | Fable 5.2 high → Opus 5.5 high → Astra high (cross-lab promotion review via Sol/Astra) |
| `planning` / `frontier-planning` / `escalation` | Unelevated: `planning-sol` → Sonnet 5.5; elevated: Astra xhigh → Opus 5.5 high (asserted by `tests/routing/reasoning-contract-test.sh`) |

- **Retries & capacity:** HTTP 429 retries are bounded on the same model; 4xx/403 policy errors are terminal (no fallback). Record capacity exhaustion under `.clavain/capacity/` via `scripts/capacity-fallback.sh --seat <model> --context <decision.json> --evidence <note.md> --role <role>` instead of editing policy.
- **Pattern F:** Default `brief` for capable executors (objective, scope, constraints, authority, acceptance criteria, verification, deliverables); use `exact` only for migrations, weaker executors, or prescribed-risk mechanics.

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

Cost-optimized defaults: research→haiku, review→sonnet, workflow→sonnet, synthesis→haiku. Doctrine phases (`brainstorm`, `strategized`, `planned`) are never rewritten by a mode toggle.

```bash
bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/routing-mode.sh" economy
```

## `quality`

All agents on opus. Sets defaults, then non-doctrine phase models and category overrides to `inherit`; `brainstorm`, `strategized`, and `planned` keep their doctrine entries.

```bash
bash "${CLAUDE_PLUGIN_ROOT:-.}/scripts/routing-mode.sh" quality
```

## Notes & Reference

- Takes effect immediately for new dispatches; does not affect running agents.
- Economy saves ~5x on research, ~3x on review vs quality; individual agents remain overrideable via `model: <tier>`.
- `fd-safety` and `fd-correctness` always resolve to `>= sonnet` regardless of mode (`agent-roles.yaml`).
- Mode toggles run via `scripts/routing-mode.sh` (tested in `tests/shell/routing_mode.bats`).
- The CI pilot mix applies only to `ci-campaign-pilot` with scope `mk-ag2s`.
- Full historical Claude-pool doctrine, Routing-table v2 rules, and Pattern F pilot evidence: see `docs/reference/model-routing-doctrine.md` and `docs/canon/reasoning-routing.md`.
