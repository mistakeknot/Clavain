# Elench Dynamic Routing Preview & Shadow Calibration (`calibrating` posture)

Optional, zero-spend pre-dispatch routing preview backed by `scripts/elench-route.py`, `config/elench-routing-contract.schema.json`, and `config/elench-calibration-state.json`.

## Posture & Hard Invariants

- **Current calibration posture:** `calibrating` (`pilot_records_verified: 3`, verified via sealed public PR pilot).
- **Specialist promotion remains fail-closed:** `eligible_for_specialist_promotion: false` until `>= 5` sealed comparisons clear `agreement_lcb90 >= 0.75`, zero recent critical misses, and `>= 3` held-out transfer passes (`>= 80%`).
- **Independent review is never relaxed:** `relaxes_tier1_review: false` unconditionally; uncounted pre-review and shadow calibration never count as, substitute for, or close a Tier 1 cross-lab review gate.
- **Policy & deny-list enforcement:** `config/fleet-policy.yaml` stays immutable and untouched. Forbidden `gpt-6.2-*` models are never eligible as primary, fallback, shadow, or pre-review seats.
- **Zero spend on preview:** `--preview` makes zero network calls, zero provider invocations, zero quota reservations, and zero workspace mutations.

## Pre-Dispatch Preview Command (Zero Spend)

```bash
CLAVAIN_ROOT="${CLAVAIN_SOURCE_DIR:-${CLAVAIN_DIR:-${CLAUDE_PLUGIN_ROOT:-$HOME/projects/Clavain}}}"
python3 "$CLAVAIN_ROOT/scripts/elench-route.py" route --preview \
  --request "$ELENCH_REQUEST_JSON" \
  --calibration-state "$CLAVAIN_ROOT/config/elench-calibration-state.json" \
  --policy-file "$CLAVAIN_ROOT/config/fleet-policy.yaml" \
  --markdown
```

Optional overlays (read-only, fail-closed, credentials rejected):
- `--balveda <bundle.json>` — overlays live subscription headroom points, freshness check, and fixed-identity `bound_identity_exhausted` holds (zero paid overage when `extra_usage_policy == "rejected"`).
- `--alephrank <packet.json>` — overlays `agmodb.decision-packet.v1` cold-start priors without hardcoding static model-to-role walls.
- `--json` — emits schema-validated `elench.routing_decision.v1` with `decision_digest_sha256`, `execution_budget`, `ranked_candidates`, `excluded_candidates`, `shadow_decision`, and `pre_review`.

## Shadow Sealing & Posterior Inspection

`shadow_mode` is required in every routing request (there is no schema default); pass `"off"` unless explicitly opting into shadow calibration (`"auto"` or `"force_if_eligible"`, subject to the conservative 25% net shadow reserve floor):

```bash
# Seal a pre-reveal shadow prediction before specialist output is revealed
python3 "$CLAVAIN_ROOT/scripts/elench-route.py" shadow seal --prediction "$PREDICTION_JSON"

# Fail-closed verification of sealed_utc < specialist_revealed_utc and canonical SHA-256
python3 "$CLAVAIN_ROOT/scripts/elench-route.py" shadow verify --record "$SHADOW_RECORD_JSON"

# Inspect current calibrating posterior and graduation gates
python3 "$CLAVAIN_ROOT/scripts/elench-route.py" posterior status \
  --state "$CLAVAIN_ROOT/config/elench-calibration-state.json"
```
