#!/usr/bin/env bash
# mk-5qvgh P0 (governed re-review, 2026-12-11): with an ic that predates
# producer_family_conflict, the GPT-6.3 policy admits a GPT-6.2 Astra reviewer
# on GPT-6.3 Astra work. dispatch must refuse a review role unless the
# resolver classifies the producer's family. Real ic for the passing case; a
# wrapper that strips "family" from `route identity` stands in for an old ic.
set -euo pipefail
cd "$(dirname "$0")/../.."
ROOT="$PWD"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT
fail() { echo "FAIL: $*" >&2; exit 1; }
REAL_IC="$(command -v ic)"
mkdir -p "$TMP/oldic" "$TMP/work"
cat > "$TMP/oldic/ic" <<SH
#!/usr/bin/env bash
if [[ " \$* " == *" route identity "* ]]; then
  "$REAL_IC" "\$@" | jq -c 'del(.family)'
  exit "\${PIPESTATUS[0]}"
fi
exec "$REAL_IC" "\$@"
SH
chmod +x "$TMP/oldic/ic"
printf '%s\n' '{"reasons":[],"rationale":"resolver capability fixture"}' > "$TMP/context.json"
run_review() {
  CLAVAIN_ROUTING_POLICY="$ROOT/config/routing.yaml" CLAVAIN_DECISION_CONTEXT="$TMP/context.json" \
    bash "$ROOT/scripts/dispatch.sh" --role cross-lab-review --producer-identity "$1" \
    --dry-run -C "$TMP/work" -o "$TMP/out.md" "review it" >"$TMP/stdout" 2>"$TMP/stderr"
}
# Current ic: the review resolves.
rc=0; run_review gpt-6.3-astra || rc=$?
[[ "$rc" == 0 ]] || fail "current ic: review of gpt-6.3-astra work should resolve, got $rc: $(tail -3 "$TMP/stderr")"
grep -q 'producer_family_conflict' "$TMP/stderr" "$TMP/stdout" 2>/dev/null || true
# Old ic: refused before resolution, naming the missing capability.
rc=0; PATH="$TMP/oldic:$PATH" run_review gpt-6.3-astra || rc=$?
[[ "$rc" != 0 ]] || fail "an ic without family classification must not resolve a review role"
grep -q 'classifies model families' "$TMP/stderr" || fail "refusal must name the missing capability: $(cat "$TMP/stderr")"
# A producer spelling the current ic cannot classify is refused too.
rc=0; run_review gpt-6.3-astra.latest || rc=$?
[[ "$rc" != 0 ]] || fail "a producer spelling with no family must not reach review admission"
echo "PASS: review roles require a family-aware resolver"
