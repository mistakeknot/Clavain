# Reasoning routing

Required selected-source read for substantive work. Read [operations](reasoning-routing-operations.md) only when relevant. This canon governs `config/routing.yaml` roles; resolution is not execution.

## Classify and resolve

Read `clavain:using-clavain` and selected skills before even small behavior edits or plan execution. Record JSON `reasons` and nonempty `rationale`. Permitted reasons and Typical evidence:

| Reason | Typical evidence |
|---|---|
| `unresolved-success-criteria` | Outcomes need playtests or user evidence. |
| `foundational-invariants` | Authority or identity/consistency semantics change. |
| `broad-consequences` | A shared protocol affects many consumers. |
| `difficult-verification` | Experiments or production canaries decide correctness. |
| `capability-failure` | Execution or review demonstrates an unsolved capability gap. |

Settled routine work records `reasons: []` with rationale. An empty reasons array does not waive recording or existing gates. Domain names alone do not elevate. Substantial new game, agent, AI/ML, graph, or product-strategy capabilities require frontier planning. Keep frontier involvement through changing investigation.

Resolve roles with `ic --json route dispatch --policy=<selected-policy> --role=planning --context-file=<decision.json>`. Execute through packaged `scripts/dispatch.sh --role <role>` with the same `CLAVAIN_ROUTING_POLICY` and `CLAVAIN_DECISION_CONTEXT`. Unsupported `--role` stays open; `--type` or `--tier` cannot satisfy it. Receipts retain policy source/hash, reasons, exclusions, profile and actual model/effort. Source order: `--policy`, `CLAVAIN_ROUTING_POLICY`, `CLAVAIN_ROOT`, selected Claude plugin root, managed Clavain skill link, legacy discovery; bad explicit choices fail closed. The dispatch wrapper selects its packaged policy unless explicitly overridden. Never select the newest cache directory by accident. Configuration does not change a running parent model.

In a T3 Code thread (`T3CODE_THREAD_ID` is set) where `delegate_task` is available, run governed work and required reviews through `delegate_task`, not `scripts/dispatch.sh`, which starts Codex on a separate login there. This replaces the launch step in every packaged instruction or example that names `dispatch.sh`, except for enrolled measured work, and changes nothing else in them. Resolve the role first with the list of available models in the decision context, then set the resolved provider, model and effort explicitly in `target`, using the names `orchestrator_capabilities` lists, and leave `runtimeMode` unset. Stricter standing model rules win; if the target is unavailable, stop and say so. Launch every review role with `role="review"` and the first line `Review: bead=<id> round=<n> class=prototype|live|protected`, plus any optional `stage=`, `approved=`, or `replaces=` fields that apply. The task ID is attribution, not a receipt: decision-context, admission, verdict and exact-head evidence requirements still apply. The launch guard does not count failed T3 reviews, so record each verdict on the work item and count failed rounds there. If T3 evidence cannot satisfy a gate, leave the gate open; do not fall back to `dispatch.sh`.

Routine example outside T3 threads (settled scope). `CLAVAIN_SELECTED_ROOT` is the verified root of the native Clavain skill location; the `ic` line previews resolution, and the dispatch receipt is authoritative:

```json
{"reasons": [], "rationale": "Settled routine change; tests define acceptance", "investigation_active": false}
```

```bash
export CLAVAIN_ROUTING_POLICY="${CLAVAIN_ROUTING_POLICY:-${CLAVAIN_SELECTED_ROOT:?set from native Clavain skill location}/config/routing.yaml}"
ic --json route dispatch --policy="${CLAVAIN_ROUTING_POLICY:?}" --role=routine-execution --context-file=/tmp/decision.json
CLAVAIN_DECISION_CONTEXT=/tmp/decision.json bash "${CLAVAIN_SELECTED_ROOT:?}/scripts/dispatch.sh" --policy "${CLAVAIN_ROUTING_POLICY:?}" --role routine-execution --prompt-file /tmp/brief.md
```

Elevated work lists its `reasons` (plus `domain` when relevant); `investigation_active: true` requires reasons. `plan-review`, `validation` and `cross-lab-review` add `--producer-identity=<author receipt identity>`.

Use one frontier author. Foundational or especially consequential plans require independent other-frontier plan review. Bind `--producer-identity` from the actual author receipt. No fallback may review its producer, route frontier-required work to a non-frontier seat, or evade blocked review by changing destination. Aliases and dated/provider-decorated identities cannot evade reviewer separation. `ci-campaign-pilot` requires `scope: mk-ag2s`; keep the general policy unchanged.

Opt-in `experiment-*` profiles require their registered task scope, a fresh cross-lab producer check, local launch admission before expiry, and strict receipts, without changing default seats or floors (mk-47vtm.10).

## Capacity failure and fallback

Quota, authentication, permission, timeout, and infrastructure failures are operational, not capability strikes. Keep failed receipts; re-resolve using observed availability. Quota-error usage is unknown. Opus 5.6 (`claude-opus-5-6`) at high is the active Anthropic frontier seat for planning, Claude reviews, security, hard decisions, and one-shot authoring (with Astra at high as the default Codex review seat and one-shot fallback; Fable 5.2 runs only when a caller names `--tier one-shot-fable`). Opus 5.5 and Sonnet 5.5 remain selectable by name for comparison and rollback. Routine coding on Claude runs Opus 5.6 at low (`routine-exec-opus`, `routine-opus`); small jobs, long documents, and ordinary research on Claude run Sonnet 5.6 (`claude-sonnet-5-6`) at medium at most (never raised above medium, including by fallbacks or effort floors — floored tasks exclude Sonnet 5.6 and fail closed if no other seat remains). Author and review chains stay distinct. With Astra out, an Opus 5.6-authored plan has no distinct routed reviewer and fails closed (an Opus 5.5-authored plan still prefers Astra cross-lab first, with Opus 5.6 as a distinct requested-model provisional substitute only where answering-model and effort evidence establish separation). `release-authority` has no capacity substitute: substituting it changes authority, not capacity. `main-integrator` now falls back to `pilot-opus` (owner ruling 2026-09-25: Codex exhaustion must never block development); that fallback is informational only — it tells the running session which model to claim, never a delegated subprocess. `fast`/`fast-clavain`/`deep`/`deep-clavain` and `validation-sol` carry terminal Claude fallbacks; see [capacity procedures](reasoning-routing-operations.md#capacity-failure-and-fallback) for the full chain and the `--tier`-vs-`--role` resolution split. Keep model/effort and reviewer independence; fallback cannot change a parent or erase failed work. Headroom forecasts are execution-only: planning, plan-review, validation, escalation and cross-lab-review receive no headroom input. For the probe recipe and why a fallback is never the default, see [capacity procedures](reasoning-routing-operations.md#capacity-failure-and-fallback). Review roles `validation` and `cross-lab-review` prefer a frontier lab other than the producer's (as does `plan-review`; `cross_lab_first`, needs `ic` >= 2caa435): `cross-lab-review` resolves Astra at high first, and for Claude-produced work, when the Codex lane is out, `validation` substitutes Opus without waiting for reset, or Sonnet when Opus produced it (Opus 5.6 at high, or Sonnet 5.6 at medium when unelevated); see [cross-lab review order](reasoning-routing-operations.md#code-review-goes-to-another-lab-first). A 429 outlasting provider retries is capacity, not a capability strike. A same-lab substitute review reached after a capacity walk is provisional but non-blocking, filing re-check items for the other lab when the reviewer lists them or leaves the section missing or empty; see [capacity procedures](reasoning-routing-operations.md#capacity-failure-and-fallback).

## Handoff and escalation

Packaged dispatch enforces a cumulative three-failure review budget per bead
(source: bead `mk-i16ab.6`). Before starting `cross-lab-review`, `plan-review`,
or `validation`, it counts failed review receipts for the resolved `--bead`
across all PR heads and these roles. The shared verdict classifier maps FAIL
and its BLOCK alias to FAIL; PR receipts store BLOCK, while run receipts now
store `verdict_class`. PASS, PASS WITH NOTES, UNKNOWN and absent verdicts do
not count. PASS does **not** reset earlier failures; superseded failed receipts
still count as rounds that happened. Provider errors alone are not failures.
Matching dispatch/attempt IDs deduplicate a run receipt and its PR receipt.
Receipts marked `experimental: true`, `gate_review_eligible: false`, with a
non-null `experiment_arm`, or with an `experiment-*` policy profile (top-level
or in `resolved_route`) are excluded from the ordinary budget.

At three failures, another dispatch exits **25** before resolving or starting
a seat, with a message pointing to one private summary at
`<review-receipt-dir>/round-limits/<bead>.md`. Exclusive creation preserves that
first summary on repeated or concurrent refusals. It offers exactly three
options: park, redesign on a frontier seat, or accept a stated limit. Record
the choice and consequences on the bead; the summary grants no merge approval
and no automatic reset. There is no override environment flag.

### One-use stated-limit decision

Proposed authority: **vizier only**. The authority records the consequences on
the bead and writes `~/.local/state/clavain-authority/decisions/<bead>.json`
with `python3 scripts/review-round-decision.py --reviews-dir <review-receipt-dir>
--bead <bead> --head <lowercase-40-hex-commit> --accepted-failures <current-count>
--ruling <recorded-decision>`. Existing callers keep passing their receipt
directory with `--reviews-dir`. The writer always uses the account's authority
folder. All four decision arguments are explicit. Add
`--role cross-lab-review`, `--role plan-review`, or `--role validation` to
restrict the decision to that role; omitting it preserves the shared claim. The
writer creates the decisions directory with mode 0700, creates a fresh unique
ID and UTC timestamp, and publishes complete JSON by an atomic rename from a
0600 temporary file. A writer lock prevents concurrent writers from replacing
an existing decision. It refuses to overwrite an existing decision. Retain
consumed decisions and markers for audit; a later
recorded decision requires archiving the old JSON while retaining its marker.

The authority creates and holds a random key at
`~/.local/state/clavain-authority/review-round-decision.key`. Both the writer
and the gate resolve `~` from the current uid's password database entry.
The authority folder must belong to that uid. Its path must be free of
symlinks and only the owner may have write access. The key must be a regular
file owned by that uid with mode **0600**. The operator supplies the key.
The writer and gate ignore `HOME`, `XDG_STATE_HOME` and
`CLAVAIN_REVIEW_ROUND_TEST_KEY_FILE` when locating authority material.
The decisions, consumption markers, writer lock and archive share the
`decisions/` directory inside the authority folder. Round-limit summaries
stay under `<review-receipt-dir>/round-limits/`.
Only the operator's move tool reads decisions from the old location.

Keep the authority folder outside sandbox write roots. A dispatch that claims
an extra round needs permission to create its marker there. A process confined
to receipt storage cannot spend that decision. An unrestricted process running
as the same uid can still replace the key or remove markers. Receipt-directory
and history settings still select the budget evidence. A process that can edit
failed receipts can change the count used by the gate.

Schema version 1 contains `decision_id`, `bead`, `head`, `accepted_failures`,
`authority` (`vizier`), `ruling`, `decided_at` (ISO 8601 with timezone), and
`mac`, plus an optional `role` (one of the three review roles). HMAC-SHA256
covers every field except `mac`, including `role` when present, encoded as UTF-8 JSON with
sorted keys, no whitespace (`separators=(",", ":")`), and `ensure_ascii=True`.
Both writer and gate require a lowercase 40-hex head. The decision must be a
regular, non-symlink file owned by the current uid,
with no group/other write bits. It applies only to the exact head supplied by
dispatch's head-only `--round-head` (all three review roles), receipt `--head`
(cross-lab-review), or compatible head-only `--review-head` (plan-review and
validation), and the exact current failed-round count. `--round-head` requires
a lowercase 40-hex commit and supplies only the round-limit head; it does not
enable PR receipts. When combined with `--head` or `--review-head`, their values
must match before any decision claim. `--review-head` retains its restriction
to plan-review and validation and cannot be combined with PR receipt identifiers.
PR `--head` semantics remain unchanged. These flags do not
change the producer identity or reviewer independence checks. No head
means no decision can apply. A successful check atomically creates a
`<SHA256(decision_id)>.consumed` marker with exclusive creation in the same
directory; retain the marker even if dispatch later fails. It permits one
additional review round at that head for any of the three review roles.
When `role` is present, only that review role can claim the decision; a mismatch
refuses without consuming it. Without `role`, existing decisions keep the shared
single claim across all three roles: a plan-review claim also consumes the
cross-lab-review opportunity. Dispatch supplies its role for both checks and claims.
The next failure changes the count and requires a new
recorded decision. Concurrent claimants cannot both succeed.

Dispatch's outer preflight uses `--check-only` to validate without consuming;
the resolved child repeats the gate and claims before starting a seat.
A capacity failure on the primary seat still consumes the decision. Capacity
fallback children each check again, so a consumed decision cannot start a
second candidate; another attempt requires a new recorded decision. Missing,
inapplicable, tampered, unsafe or consumed
decisions retain exit **25** and a short reason. Malformed JSON and unreadable
input retain exit **26**. Failure counting, review roles and experiment
exclusions are unchanged.

History comes from `CLAVAIN_DISPATCH_RECEIPT_FILE` (default
`$XDG_STATE_HOME/clavain/dispatch-receipts.jsonl`) and
`CLAVAIN_REVIEW_RECEIPT_DIR` (default `$XDG_STATE_HOME/clavain/reviews`);
`XDG_STATE_HOME` defaults to `$HOME/.local/state`. Keep these shared across
dispatches to preserve the budget. Legacy receipts without a bead or verdict
cannot be attributed retroactively and do not count; dispatch without a bead
cannot enforce a per-bead budget. Resolved children validate nonempty bead IDs
with the same character restriction as `--bead`; empty attribution stays empty.
Missing history means no recorded failures. The ledger reader holds a shared
lock on the writer's `<ledger>.lock` for the whole read, preventing torn reads
of live appends. Malformed records (including an old torn final line) are
skipped individually; stderr reports their count without echoing their contents.
Only well-formed receipts count. Unreadable history or lock, or failure to write
the summary (including a summary symlink), exits **26** without launching a
seat. The check uses completed receipts available at
admission: already-running concurrent reviews are not cancelled or reserved.

Two demonstrated capability, verdict, or criteria failures request escalation; a disproven premise escalates immediately. Exit codes do not classify failure. Handoff carries decisions, constraints, verification, and escalation conditions; do not end `investigation_active` while investigation remains. Retain relevant playtests, experiments, user evidence, and production canaries. Structural tests lack empirical acceptance.

## Host delivery and evidence

User authority, sandboxing, independent review, fresh verification, release and publication approval remain binding. A push does not authorize publication. Missing companions do not authorize installation. Cached green results cannot replace fresh evidence. Report unsupported host gates. Source/hash prove instruction; dispatch receipts enforce; fresh host sessions show behavior. Use [host procedures](reasoning-routing-operations.md#host-delivery-and-evidence) when needed. Update selected blocks by narrow synchronization only: no broad installer or automatic refresh.

## Calibration and rollout

Keep decisions, exclusions, profile, failure class, actual model/effort, retries, usage, outcomes and defects in existing attribution evidence. Missing or blank identity/hash makes conformance unknown and acceptance false; unknown usage and unrun empirical acceptance stay unknown. Calibration cannot relax frontier requirements, reviewer independence, quality floors, or authority gates. Source bytes screen only; they prove no quota saving. Preserve fresh receipts and acceptance evidence; see [calibration procedures](reasoning-routing-operations.md#calibration-and-rollout) when applicable.
