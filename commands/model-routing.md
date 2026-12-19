---
name: model-routing
description: Toggle subagent model routing between economy (smart defaults) and quality (all opus) mode
argument-hint: "[economy|quality|status]"
disable-model-invocation: true
---

# Model Routing
<routing_arg> #$ARGUMENTS </routing_arg>

Sources: `config/routing.yaml`, `config/fleet-policy.yaml` (`v1.3` pin; `v1.4` T3 `delegate_task`), `docs/reference/model-routing-doctrine.md`, `docs/canon/reasoning-routing.md`.

## Mode Toggle & Status
Run `"${CLAUDE_PLUGIN_ROOT}/scripts/routing-mode.sh" <status|economy|quality>` (default `status`):
- **`status`:** prints `subagents.defaults` & phase overrides (`sonnet`+economy=economy; all `opus`=quality; else custom).
- **`economy`:** research/synthesis→haiku, review/workflow→sonnet; preserves `brainstorm`/`strategized`/`planned` & `fd-safety`/`fd-correctness >= sonnet`.
- **`quality`:** defaults→opus, unprotected phases→inherit; preserves doctrine phases.

## Dispatch, Policy & Elench Seam
- **Forbidden:** `config/fleet-policy.yaml` forbids `gpt-6.2-astra`/`gpt-6.2-sol` (primary/fallback) & retires `gpt-5.*`.
- **Live dispatch:** `ic route dispatch --role=<role> --json`; `scripts/dispatch.sh --role <role>`.
- **Gates:** `clavain_verify_tier.py`; `clavain_review_gate.py {admit|consume|record-receipt|check-merge}` (`--state-dir`/`--repo-id`/`--head-sha`/`--work-key`/`--policy`/`--base-sha`/`--repo-dir`; `clavain_review_gate.py --help`).
- **Elench seam:** `scripts/elench-route.py` (`{route,shadow,posterior,review-eval,baseline}`).
