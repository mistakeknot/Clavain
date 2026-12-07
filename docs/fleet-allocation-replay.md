# Fleet allocation replay

Clavain ships a host-independent replay command for comparing recorded machine,
model and effort decisions with proposals derived from the observations available
at the time. It uses Python 3 and the standard library.

```sh
python3 scripts/fleet-allocation-replay.py tests/fixtures/allocation/replay-v1.json
```

Pass a path or `-` for stdin. The command writes a versioned JSON report to
stdout. A wait is a valid result. Invalid input exits with status 2 and a
diagnostic on stderr. The command reads the supplied capture and has no live
service, account, inventory or configuration dependencies.

## Capture format (version 1)

A capture has `schema_version: 1`, a `routes` object keyed by capture-local
route ID, and a `snapshots` array. Use RFC 3339 timestamps with an explicit
offset and at most six fractional digits. Each snapshot is an independent
decision batch. An exporter should take observations available at that batch's
`at` timestamp, with expiry reflecting the originating source's freshness
policy.

| Field | Contents |
| --- | --- |
| `routes[route_id]` | The captured `ic --json route dispatch` result before forecast reordering, using the applicable Clavain policy and decision context, including actual observed exclusions and producer identity where applicable. Replay reads `requested_role`, `policy_hash`, `profile_ref`, `profile`, `fallback_chain`, `excluded`, and `producer_model`. A profile supplies `role`, `backend`, `model`, `model_identity` and `reasoning_effort`. Preserve the resolver's canonical model identities. |
| `snapshots[]` | Unique `id`, `at`, and arrays of `jobs`, `hosts` (bb observations), and `quotas` (Pooler observations with Quilan forecasts where applicable). Missing host or quota arrays represent absent inventory. |
| `hosts[]` | Unique `id`, `observed_at`, `valid_until`, `capabilities` array, nonnegative integer `free_slots`, and `profiles` mapping profile reference to all applicable quota-window IDs for that placement. Capture slots already reduced by host caps, availability, active work and reservations. A compute placement requires the explicit `compute` capability. A storage-only host has the `storage` capability. Pooler owns the account behind each binding. |
| `quotas[]` | Unique opaque window `id`, `backend`, `observed_at`, `valid_until`, `resets_at`, and integer `used_bps` and `limit_bps`. Basis points are fractions of a window's capacity, with 10,000 representing the full window. Set the limit to the applicable policy ceiling and include all required provider and family windows for the placement. `forecast_burn_bps` is the incremental background burn expected from the snapshot through that window's reset, expressed in the same units. Its freshness must cover the joined observation. Omit it or use null for unknown. |
| `jobs[]` | Unique `id` in the snapshot, `role`, Beads-style integer `priority` (0 is highest, 4 lowest), `enqueued_at`, and the applicable `route` ID. Review jobs supply the canonical `producer_model` independently of the resolved route. `cost_bps` maps window IDs to positive integer estimates for this job. `recorded` is an object with `status: "assigned"` plus `machine`, `model` and `effort`, or `status: "wait"`. A missing or null recording means unknown. |

A capture is trusted test or historical input. The policy hash identifies the
captured policy for audit. Replay relies on the capture process to retain the
actual resolver output and join it to the correct job, policy and observations.
Use opaque identifiers for quota windows and keep account credentials out of
captures.

## Replay rules

1. Order snapshots by timestamp and ID. Within each snapshot, process jobs by
   priority, queue-entry time and ID.
2. Use the captured resolver's eligible profiles. For routine execution, deep
   execution and coordination, consider same-role fallbacks in policy order
   within each backend. For the other roles, use the captured primary. That
   preserves observed exclusion and fallback decisions in the input for
   planning and review. A review requires the captured producer to match the
   job's producer and excludes that model. Integrator and release authority
   roles wait.
3. Require a fresh, capable host with a free slot, all bound windows with fresh
   observations, and a positive estimate for every window. The measured usage
   plus the job estimate must fit each window's ceiling. Future observations,
   expired observations and windows that have reached reset supply no capacity.
4. For forecast-ranked roles, compare placements by the smallest remaining
   budget across their windows after the job estimate and forecast burn. The
   next tie-breaker is measured quota headroom after the job, followed by
   policy order and machine ID. Missing forecast evidence removes that
   placement from forecast ranking. Forecast slack may be negative and is a
   ranking signal. Measured usage and ceiling enforce admission. Other roles
   use machine ID to break placement ties for the resolved primary and receive
   no forecast input.
5. Charge one slot and estimated usage in every bound window for the remainder
   of this batch. Recorded decisions provide the comparison baseline. Each new
   snapshot starts from its own observed slots and quota usage.

The report includes `recorded`, `proposed`, reason codes and a comparison
count. `match` compares placement status and, for assignments, machine,
model and effort. `changed` identifies any difference in those fields.
`unrecorded` identifies an unknown baseline.

The bundled fixture pairs sanitized policy resolutions with synthetic host,
usage, forecast and baseline observations. It exercises a scarce reviewer,
competing jobs, stale quota, missing inventory and a storage-only machine. A
historical fleet evaluation requires capture-time joins across bb, Pooler,
Quilan and the dispatch receipts. Dispatch receipts alone lack the per-host
capacity and per-window observations needed to replay those decisions. Live
placement would require its own admission and verification, including an
atomic Intercore reservation and revalidation at dispatch.
