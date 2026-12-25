# Model routing

`config/routing.yaml` is the routing policy. It has these top-level sections:
`executor_routing`, `subagents`, `reasoning`, `dispatch`, `complexity`,
`calibration`, `delegation`, `local_models`, `decision_models` and `local_skill_router` (**10** sections).

The reasoning section names the frontier models (`gpt-6.3-astra`,
`claude-opus-5-5`, `claude-fable-5-2` and its usage-limit stand-in
`claude-opus-5-6`), five frontier reasons for elevating a task, and a
**2**-strike rule: two demonstrated capability failures request escalation.
