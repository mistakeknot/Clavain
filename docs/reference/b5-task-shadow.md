# B5 task shadow

Clavain owns the decision. Alephforge (formerly Interfer) serves inference.
The task policy only forecasts a model and effort. It never loads a model,
dispatches work, changes a budget or grants a permission. B5 defaults to off.

## Offline replay

Use Python 3 with PyYAML. Pipe one JSON object per line. Send only metadata.
Exclude prompts, paths, free text, IDs, secrets and tool results.

```sh
printf '%s\n' '{"role":"routine-execution","task_class":"coding","complexity":"C2","privacy":"public","pinned":false,"available":true,"budget_ms":15000}' |
  bash scripts/routing-b5-shadow-report.sh --tasks
```

Each result says `applied: native`, with a candidate or an abstention reason.
Native means leave the original path and all its restrictions intact.
Malformed input and unknown fields abstain. A candidate requires the caller
to attest a routine-execution or scout role, public data, no pin, availability
and C1 or C2 complexity enabled for local work. Supply the agent name when
applicable. Safety and correctness agents are excluded. Preliminary review
means informal feedback only. Independent review and planning are excluded.

The mapping in `config/routing.yaml` names experimental builds. The p95
estimates came from a mixed set of 30 tasks per build on a 4090. They do
not measure the current queue or predict per-class accuracy. An optional
positive integer `budget_ms` excludes unmeasured or slower models. Omit the
budget only when exploring fit without a deadline.

## Resolver observation

Set `ALEPHFORGE_ROUTING_MODE=shadow` before sourcing the library. With
complexity routing active, pass e.g. `--complexity C2 --task-class design
--task-role routine-execution --task-public-unpinned --task-available`
to `routing_resolve_model_complex`. Supply flags only from trusted metadata.
The task branch prints a bounded forecast to stderr and leaves the native
selection on stdout. It makes no health probe. Use offline replay for budgets.
Missing Python dependencies yield an unavailable notice on this path.

The new alias takes precedence over `INTERFERE_ROUTING_MODE` and accepts
only shadow. Other nonempty values switch B5 off. Unset both to return to
the configured default. Untagged calls retain the existing complexity path,
including its shadow health probe. Do not use legacy enforce for task trials.
