# Quota router

This optional Linux adapter runs under Python 3.12 or later. It proposes an exact native child target or advises the owner of an idle thread. It has no launch, configure, provider inventory, reservation or settlement API. Intercore owns the choice. The host owns admission and final enforcement.

## Deployment boundary

Leave the adapter disabled until the host qualifies the exporter, status reader, privilege separation, picker and policy together. No hook or plugin registration is included. Run a reviewed installation outside project write roots with an isolated interpreter, using `python3 -I -m clavain_selector.quota_router` for a single JSON object or `python3 -I -m clavain_selector.quota_router_mcp` for bounded newline-delimited JSON-RPC. The latter exposes only `route_pick` and `route_switch_check`. Both write private local state. The adapter opens no listener.

A trusted launcher must supply a connected Unix sequenced-packet descriptor 3 with a root peer. Each invocation consumes one assertion packet for that exact operation. The operator-managed file `~/.config/sylveste/route-authority.json` must be private to a dedicated routing user. Its canonical JSON digest must match the packet's `configDigest`. The two objects must have disjoint fields. An agent with unrestricted write access as the routing user defeats this separation. Do not deploy in that setting. The host launcher and proof issuers are external prerequisites.

Retain the installation tree with `scripts/clavain_selector/` and both companion exports under a common root. The decoder checks each export's digest before using its roles and model tuples.

| File | SHA-256 | If it is missing or changed |
| --- | --- | --- |
| `config/quota/pick-v1.json` | `e4df8e8f456878562bf4233253a86b1a24c810b2f1715c905dbadb20097081b1` | Routing is disabled. Revocation still works. |
| `config/quota/pick-v1-previous.json` | `481aa405a7962e0129cdc60b71ead5f2c78314a29ab554b325199d2a228d0685` | Current receipts still work. Receipts that name a model only the previous `ic` offers, such as Sonnet 5.5, hold with `provider_unavailable`. |

Upgrade in this order:

1. Stop new review launches, replays of earlier review decisions and merges that rely on an earlier passing receipt, and disable the adapter. Disabling the adapter alone stops none of these.
2. Install the new `ic`, then the new Clavain. The routing policy names the capabilities it needs, and dispatch refuses an `ic` that lacks one.
3. Drain or discard every review decision made before the upgrade, and resolve it again. An older Clavain replays such a decision without checking the author's lab, even with the new `ic` installed.
4. Confirm that a fresh review of one lab's work goes to another lab, and that a replayed same-lab decision is refused.
5. Check the conditions in "Before reviews reopen", then allow only the reviews that meet them.
6. Confirm from the installed copy that the decoder accepts one receipt from the current `ic` and one that names Sonnet 5.5 from the previous `ic`.
7. Keep the adapter disabled until the change that moves the remaining Opus 5.5 seats is installed and confirmed as well. Besides the reviews, the picker still offers Opus 5.5 for `complex_judgment`, `security_contracts` and `security_and_high_blast_radius`, and the adapter cannot leave out single roles. Then enable it.

### Before reviews reopen

Installing these two programs does not by itself reopen reviews. This section covers reviews that Clavain starts. Someone other than the installer confirms the first two of these on the host, against the fleet policy in force there. The third applies to each review:

* **Model.** The policy names the model that the review role resolves to.
* **Launch path.** The launch names the author's model as the work's own record gives it, a reviewer from the author's lab is refused, and the model and effort that start are those of the resolved seat. A Claude review seat resolves to exactly `high`, and a launch at any other effort is refused with no provider started. Check this on the host for each path before reopening it.
* **Session record.** This version does not prove which model answered a review or that its effort stayed the same. Before a Claude review counts, someone confirms both from the session's own record: the model that answered every turn, and the effort for the whole session, including any change to it. If the record does not show either one, the review does not count.

Only one path is meant to reopen with this version: `scripts/dispatch.sh --role <plan-review|cross-lab-review|validation> --producer-identity <author's model>`, started directly. The caller must copy the author's model from the work's record, because dispatch cannot tell whether the given name is true. Keep these stopped until each one is confirmed to meet the same conditions:

* reviews that `scripts/orchestrate.py` starts, because they pass no review role or author and their exit code is ignored
* `--via zaka`, which does not check the answering model
* `scripts/clavain_run_review.py`, whose Codex launch sets no effort
* seats started through `scripts/route-spawn.sh` or `scripts/bb-seat.py`
* any other launch that names no review role or no author

This version leaves the required Claude review seats on Opus 5.5, and a separate change moves them to the model that the current policy names. Until that change is installed and confirmed the same way, reopen reviews of Claude-authored work only, on the path above. That path removes every Claude seat from those reviews, so they go to another lab. Keep reviews of all other work stopped, because they can resolve to a Claude seat.

A valid admission that has not been used stays valid for its exact inputs, and every other hold stays in force.

The decoder reads the current export and the one before it, so it accepts receipts from the previous `ic`. An older decoder cannot read receipts that name a newer model.

To return general Claude work to the previous models, disable the adapter, change the four general slots in `config/routing.yaml` (`anthropic_frontier`, `opus`, `anthropic_fast` and `sonnet`), and keep both programs installed. The edit changes the policy hash, so resolve review decisions again. The conditions in "Before reviews reopen" apply after a rollback too: reviews that were stopped before it stay stopped. If Clavain itself must go back to a version without the launch checks, stop reviews, replays and merges that rely on a passing receipt first. Keep them stopped until it is upgraded again and those conditions are confirmed again, because the older version checks no effort. Do not restore an `ic` without `producer_lab_exclusion` together with a policy that does not require it, because that pair can choose a reviewer from the author's own lab.

A minimal disabled profile contains `{"enabled":false}`. For an enabled profile provision the following through trusted administration.

* Set `environment`, `project`, `bindingEpoch`, `bindings`, `state`, `policy` and `ic`. Use protected absolute versioned paths with no symlink components or writable aliases. Use one state directory per environment. Pin the qualified executables through the immutable host installation. Policy-v1.8 requires `quota_picker.PIN` (`99dec50712e078379689825d82f0d86f70884c4fe285e09dac57d0f38be506a8`). The policy bytes, picker receipt and consent binding use that code-reviewed digest. Profile `pin` fields have no effect. A change requires code review and renewed picker qualification.
* Bind one distinct opaque instance for each lab. Each binding repeats the environment, project and epoch and supplies `enabled`, `consented`, `provider`, `driverKind`, `instanceId` and a `models` map of approved option objects. Supply authoritative catalog rows including effective options and explicit eligibility for the operation. Omitted or ambiguous capabilities hold.
* Set `source` to `limits` or `bb` before collecting a pool. Supply the corresponding normalized export in the authority packet. The private inventory and identities are generation-local opaque correlation keys. They are deduplicated and removed before staging. Require independent completeness, principal, quota, governor, restriction and no-overage attestations. A partial deployment needs a sorted `partial` list of exactly the covered labs. A missing configured source cannot be replaced with another profile.
* For Google provision absolute `collector` and `agy` paths, a reviewed exact group description map, `neonLabel`, independent `evidence` and `extraUsage` in `neon`. The collector and corroborating command run with a read-only filesystem and disposable history storage. Both weekly and five-hour Neon balances must be strictly above 10 points for eligibility. Intercore applies the remaining policy checks. A dropped sample returns `neon_usage_dropped`. Neither a reset nor a direct usage observation overrides that veto.
* Scope assertions to the authenticated owner, parent, operation, authorized purpose, payload, restrictions, request key, evidence generation, current holds and expiry. `inputDigest` is SHA-256 of compact, sorted ASCII JSON for `[operation, arguments]`. Verify the actual producer and exclusions for review. Recheck restrictions for the exact model on every BB-backed decision, including a stay. All required evidence is independent of agent input. The synthetic builders in `tests/structural/quota_helpers.py` show the combined field shapes. They are test data only.
* Provision `prior.json` with schema 1, environment, revision and all three lab histories from a verified baseline. Each row needs generation, sourceEpoch, sourceSequence, observedAt, prior_hard_floor and five_supported. Supply trusted external minimum revision and journal count in `watermark` and `auditWatermark`. Maintain these independently across restores. A missing baseline holds. Keep the directory at 0700 and regular files at 0600. Before an append would exceed 4 MiB, the writer renames `receipts.jsonl` to `receipts.<count>.jsonl` under the state lock. The 19-digit count ends the segment and excludes the next event. The writer syncs the directory and atomically publishes the first new event with the previous event ID and next global index. Keep every archive. Recovery verifies all segments in order before checking `auditWatermark` against their combined event count. An interrupted rotation can leave a complete archive without a new tail. The registry is a projection. Preserve revocations independently. On torn records, oversized events, uncertain persistence or rollback, stop new decisions until operator reconciliation. Recover abandoned staging directories only after proving their owner is gone.

## Requests

The CLI reads until EOF. These examples hold without authenticated host context.

```json
{"tool":"route_pick","arguments":{"role":"review","excludeLab":"openai","claudeOnly":false}}
```

```json
{"tool":"route_switch_check","arguments":{"threadId":"example-thread"}}
```

Only the authenticated owner control path may use `route_opt_in`. Use `status` for the revision and history, `enable` with current revision and fresh consent, `pin` for sticky manual choice, and `disable` for unconditional revocation. Explicitly set `releasePin` for a fresh enable after a manual pin. Verified external `outcome` events track pending and terminal operations by opaque reference. Acknowledged uncertainty remains blocking until independent proof of delivery and admission use resolves it. A storage error during Disable means revocation is unconfirmed. The host must stop routing until durable recovery.

```json
{"tool":"route_opt_in","arguments":{"threadId":"example-thread","action":"disable"}}
```

Recommendations never change the switch watermark. The host must supply complete ordered ordinary run history and authoritative quiescence, including descendants, inputs, transfers, approvals and tool activity. A roster or quiet recent history cannot establish those facts. A manual pin or changed identity invalidates consent. Automatic application returns `atomic_boundary_unavailable`. No conditional idle write exists on the supported upstream surface.

## Verification and rollback

From `tests/`, run `uv run pytest -q structural/test_quota_*.py`. For real synthetic replay set `QUOTA_TEST_IC` to an absolute path to a qualified Intercore build and `QUOTA_TEST_POLICY` to the matching v1.8 policy. The runtime catalog is the exact [Intercore #84 export](https://github.com/mistakeknot/intercore/blob/37351101d5557df63184f0085b75e69f148f6912/internal/routing/testdata/pick-v1.json). The [export before it](https://github.com/mistakeknot/intercore/blob/438d06acc71bcb388282704fe9dd12a68a3bf9f9/internal/routing/testdata/pick-v1.json) is shipped as `pick-v1-previous.json`. The digests are in the table above. Each includes role preferences, model tuples and both v1.8 receipts. The synthetic Neon input stays in the test tree. These checks do not qualify production telemetry or a live switch.

To roll back, disable new decisions at the authority. Retain the journal, revocation fence, prior state, unresolved uses and holds. Leave native threads untouched. See the [coordinator procedure](quota-routing/SKILL.md).
