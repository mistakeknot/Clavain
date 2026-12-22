#!/usr/bin/env bats
# No launch path may give a review to the lab that produced the work. Fresh
# resolution, replayed decisions and direct --tier launches all meet the current
# policy before a provider process starts.

setup() {
    load test_helper
    DISPATCH="$BATS_TEST_DIRNAME/../../scripts/dispatch.sh"
    POLICY="$BATS_TEST_DIRNAME/../../config/routing.yaml"
    T="$(mktemp -d)"
    mkdir -p "$T/bin" "$T/repo"
    git -C "$T/repo" init -q
    git -C "$T/repo" -c user.name=t -c user.email=t@t commit -q --allow-empty -m base
    for cli in claude codex kimi; do
        printf '#!/bin/sh\necho %s >> "%s/calls"\nexit 1\n' "$cli" "$T" > "$T/bin/$cli"
        chmod +x "$T/bin/$cli"
    done
    # A launch is refused when its routing decision cannot be recorded, so the
    # result must not depend on which `ic` this machine has.
    cat > "$T/bin/ic" <<'EOF'
#!/bin/sh
case "$*" in
  *"route capabilities"*) echo '{"capabilities":["dispatch_models","producer_lab_exclusion"]}' ;;
  *"route record"*) exit 0 ;;
  *) exit 3 ;;
esac
EOF
    chmod +x "$T/bin/ic"
    export PATH="$T/bin:$PATH" CLAVAIN_CONTEXT_GATEWAY_MODE=off CLAVAIN_BB_DIRECT_POOL=0
    unset CLAVAIN_ROUTING_POLICY CLAVAIN_ROUTING_CONFIG
    REVIEWER="$(sed -n 's/^    anthropic_required_review: //p' "$POLICY")"
}

teardown() {
    rm -rf "$T"
}

# What an `ic` without producer_lab_exclusion could have decided.
decision() { # role model producer [policy hash]
    jq -cn --arg r "$1" --arg m "$2" --arg p "$3" --arg h "${4:-$(sha256sum "$POLICY" | cut -d' ' -f1)}" '
      {requested_role:$r,producer_identity:$p,producer_model:$p,policy_hash:$h,
       profile:{role:$r,model:$m,backend:"claude"}}'
}

replay() { # role model decision [args...]
    run bash "$DISPATCH" --role-resolved ${1:+--role "$1"} --to claude --model "$2" --reasoning-effort high \
        --resolved-route-json "$3" -C "$T/repo" -o "$T/out.md" "${@:4}" "prompt"
}

refused() {
    [ "$status" -ne 0 ]
    [[ "$output" == *"$1"* ]]
    [ ! -e "$T/calls" ]
}

@test "replay: a decision that gives the review to the producer's lab is refused" {
    for role in validation cross-lab-review plan-review; do
        replay "$role" "$REVIEWER" "$(decision "$role" "$REVIEWER" claude-sonnet-5-6)" --producer-identity claude-sonnet-5-6
        refused "come from the same lab"
    done
}

# The round limit and the review prompt both read --role, so a review that only
# the decision names would skip them.
@test "replay: a review needs its own --role, whichever field names the review" {
    ok="$(decision validation "$REVIEWER" gpt-6.3-astra)"
    for role in "" routine-execution; do
        replay "$role" "$REVIEWER" "$ok" --producer-identity gpt-6.3-astra
        refused "--role validation is required"
        for field in '{requested_role}' '{role:.requested_role}' '{profile}' '{profile_ref:"validation-opus"}' '{resolved_profile_ref:"validation-opus"}'; do
            replay "$role" "$REVIEWER" "$(jq -c "$field" <<< "$ok")" --producer-identity gpt-6.3-astra
            refused "--role validation is required"
        done
        replay "$role" "$REVIEWER" '{}' --producer-identity gpt-6.3-astra --resolved-profile-json '{"role":"validation"}'
        refused "--role validation is required"
        replay "$role" "$REVIEWER" '{}' --producer-identity gpt-6.3-astra --resolved-profile-ref validation-opus
        refused "--role validation is required"
    done
}

@test "replay: every role in the decision must fit --role" {
    ok="$(decision validation "$REVIEWER" gpt-6.3-astra)"
    for change in '.requested_role="plan-review"' '.profile.role="plan-review"' '.role="routine-execution"' \
        '.profile_ref="review-opus"' '.profile.role="routine-execution"'; do
        replay validation "$REVIEWER" "$(jq -c "$change" <<< "$ok")" --producer-identity gpt-6.3-astra
        refused "does not match the decision's role"
    done
    replay validation "$REVIEWER" "$ok" --producer-identity gpt-6.3-astra --resolved-profile-json '{"role":"plan-review"}'
    refused "does not match the decision's role"
}

@test "replay: every producer field must name the same model as --producer-identity" {
    ok="$(decision validation "$REVIEWER" gpt-6.3-astra)"
    for change in '.producer_model="claude-sonnet-5-6"' '.producer_identity="claude-sonnet-5-6"' \
        '.producer_model="gpt-6.3-sol"' '.producer_model=["gpt-6.3-astra"]' '.producer_model="mystery-model"'; do
        replay validation "$REVIEWER" "$(jq -c "$change" <<< "$ok")" --producer-identity gpt-6.3-astra
        refused "names another producer"
    done
    replay validation "$REVIEWER" "$(jq -c '.producer_lab="anthropic"' <<< "$ok")" --producer-identity gpt-6.3-astra
    refused "names another producer lab"
    replay validation "$REVIEWER" "$(jq -c 'del(.producer_identity,.producer_model)' <<< "$ok")" --producer-identity gpt-6.3-astra
    refused "does not name a producer"
    replay validation "$REVIEWER" "$(jq -c 'del(.policy_hash)' <<< "$ok")" --producer-identity gpt-6.3-astra
    refused "the routing policy changed after this decision"
}

@test "replay: another spelling of the same producer still launches" {
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" gpt-6.3-astra | jq -c '.producer_identity="openai/gpt-6.3-astra"')" \
        --producer-identity openai/gpt-6.3-astra
    grep -qx claude "$T/calls"
}

@test "replay: a missing, different or unknown producer is refused" {
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" gpt-6.3-astra)"
    refused "--producer-identity is required"
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" claude-sonnet-5-6)" --producer-identity gpt-6.3-astra
    refused "names another producer"
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" mystery-model)" --producer-identity mystery-model
    refused "unknown model identity"
}

@test "replay: an old policy, or a model without a review seat today, is refused" {
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" gpt-6.3-astra 0000)" --producer-identity gpt-6.3-astra
    refused "the routing policy changed after this decision"
    replay validation claude-opus-5-6 "$(decision validation claude-opus-5-6 gpt-6.3-astra)" --producer-identity gpt-6.3-astra
    refused "has no validation seat"
}

@test "replay: an eligible reviewer from another lab still launches" {
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" gpt-6.3-astra)" --producer-identity gpt-6.3-astra
    grep -qx claude "$T/calls"
    [[ "$output" != *"review launch refused"* ]]
}

@test "tier: a review tier is refused for every engine, with or without a producer" {
    for tier in review-opus review-astra validation-opus validation-sol validation-kimi crosslab-sol crosslab-astra crosslab-opus; do
        run bash "$DISPATCH" --tier "$tier" --producer-identity claude-sonnet-5-6 -C "$T/repo" "prompt"
        refused "use --role"
    done
    for engine in claude codex kimi; do
        run bash "$DISPATCH" --to "$engine" --tier review-opus -C "$T/repo" "prompt"
        refused "use --role"
    done
}

@test "tier: refused without pyyaml too, and execution tiers still launch" {
    mkdir "$T/noyaml"
    echo 'raise ImportError("no pyyaml")' > "$T/noyaml/yaml.py"
    PYTHONPATH="$T/noyaml" run bash "$DISPATCH" --tier review-opus -C "$T/repo" "prompt"
    refused "use --role"
    run bash "$DISPATCH" --dry-run --tier fast -C "$T/repo" "prompt"
    [ "$status" -eq 0 ]
}

# The tier walk may read a policy that the packaged one does not match: an older
# one, or one with other tier names. Each check must read the policy that the
# walk uses.
tier_refused() { # policy tier
    for pythonpath in "" "$T/noyaml"; do
        PYTHONPATH="$pythonpath" CLAVAIN_ROUTING_CONFIG="$1" run bash "$DISPATCH" --tier "$2" -C "$T/repo" -o "$T/out.md" "prompt"
        refused "use --role"
        PYTHONPATH="$pythonpath" run bash "$DISPATCH" --policy "$1" --tier "$2" -C "$T/repo" -o "$T/out.md" "prompt"
        refused "use --role"
    done
}

@test "tier: a review tier that only the selected policy defines is refused" {
    mkdir "$T/noyaml"
    echo 'raise ImportError("no pyyaml")' > "$T/noyaml/yaml.py"
    # The removed Sonnet validation seat, as an older policy still states it.
    awk '{print} /^    validation-opus:$/ && !done {hold=1}
         hold && /^      description:/ {
            print "    validation-sonnet:"
            print "      role: validation"
            print "      backend: claude"
            print "      model: anthropic_fast"
            print "      reasoning_effort: medium"
            print "      service_tier: standard"
            print "      fallbacks: [validation-sol]"
            print "      description: Older validation fallback"
            hold=0; done=1 }' "$POLICY" > "$T/older.yaml"
    grep -q '^    validation-sonnet:$' "$T/older.yaml"
    ! grep -q '^    validation-sonnet:$' "$POLICY"
    tier_refused "$T/older.yaml" validation-sonnet

    sed 's/review-opus/reading-opus/g' "$POLICY" > "$T/renamed.yaml"
    tier_refused "$T/renamed.yaml" reading-opus
}

@test "tier: an execution tier cannot fall back to a review tier" {
    # The first seat is out of quota, so the walk moves on to the next one.
    cat > "$T/bin/codex" <<EOF
#!/bin/sh
[ "\$1" != --version ] || { echo "codex-cli 0.177.1"; exit 0; }
echo codex >> "$T/calls"
echo '{"type":"task_complete","error":{"codex_error_info":"usage_limit_exceeded"}}'
EOF
    awk '/^    fast:$/ {inside=1} inside && /^      fallbacks:/ {print "      fallbacks: [reading-opus]"; inside=0; next} {print}' \
        <(sed 's/review-opus/reading-opus/g' "$POLICY") > "$T/chain.yaml"
    grep -A12 '^    fast:$' "$T/chain.yaml" | grep -q 'fallbacks: \[reading-opus\]'
    # Without pyyaml dispatch has no fallback chain, so it stops at the first seat.
    mkdir "$T/noyaml"
    echo 'raise ImportError("no pyyaml")' > "$T/noyaml/yaml.py"
    PYTHONPATH="$T/noyaml" CLAVAIN_ROUTING_CONFIG="$T/chain.yaml" run bash "$DISPATCH" --tier fast -C "$T/repo" -o "$T/out.md" "prompt"
    [ "$status" -ne 0 ]
    [[ "$output" == *"tier fallback chain disabled for 'fast'"* ]]
    [ "$(cat "$T/calls")" = codex ]
    # With it, the walk reaches the review seat and refuses to start it.
    # Where pyyaml is missing, the catalog's own parser stands in for it. That
    # parser skips tier fields the catalog has no use for, so they are added here.
    mkdir "$T/yaml"
    python3 -c 'import yaml' 2>/dev/null || cat > "$T/yaml/yaml.py" <<EOF
import re, sys
def safe_load(source):
    sys.path.insert(0, "$(dirname "$DISPATCH")")
    from model_catalog import _parse_dispatch_stdlib, _strip_comment
    text = source if isinstance(source, str) else source.read()
    policy = _parse_dispatch_stdlib(text)
    tier = {}
    for line in text.split("\n  tiers:\n", 1)[1].splitlines():
        if re.match(r" {0,2}[^ #]", line):
            break
        if found := re.match(r" {4}([^ :#]+):", line):
            tier = policy["dispatch"]["tiers"].setdefault(found[1], {})
        elif found := re.match(r" {6}(\w+): *(.+)", line):
            tier.setdefault(found[1], _strip_comment(found[2]))
    return policy
EOF
    rm "$T/calls"
    PYTHONPATH="$T/yaml" CLAVAIN_ROUTING_CONFIG="$T/chain.yaml" run bash "$DISPATCH" --tier fast -C "$T/repo" -o "$T/out.md" "prompt"
    [ "$status" -ne 0 ]
    [[ "$output" == *"use --role"* ]]
    [ "$(cat "$T/calls")" = codex ]
}

@test "replay: a capacity substitute never launches as a review" {
    marker='{"failure_class":"quota_exhausted","preferred":"review-astra"}'
    for role in validation cross-lab-review plan-review routine-execution; do
        for producer in gpt-6.3-astra "$REVIEWER"; do
            replay "$role" "$REVIEWER" "$(decision "$role" "$REVIEWER" "$producer")" \
                --producer-identity "$producer" --capacity-substitute "$marker"
            refused "a capacity substitute is not an independent review"
            [ -z "$(find "$T" -maxdepth 1 -name 'out.md*')" ]
        done
    done
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" gpt-6.3-astra)" \
        --producer-identity gpt-6.3-astra --capacity-substitute null
    grep -qx claude "$T/calls"
}
