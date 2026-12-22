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
    run bash "$DISPATCH" --role-resolved ${1:+--role "$1"} --to claude --model "$2" \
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

@test "replay: the review role is read from the decision when --role is left out" {
    replay "" "$REVIEWER" "$(decision validation "$REVIEWER" claude-sonnet-5-6)" --producer-identity claude-sonnet-5-6
    refused "come from the same lab"
    replay routine-execution "$REVIEWER" "$(decision validation "$REVIEWER" claude-sonnet-5-6)" --producer-identity claude-sonnet-5-6
    refused "does not match the decision's role"
    run bash "$DISPATCH" --role-resolved --resolved-profile-ref validation-opus --to claude --model "$REVIEWER" \
        --producer-identity claude-sonnet-5-6 -C "$T/repo" "prompt"
    refused "come from the same lab"
}

@test "replay: a missing, different or unknown producer is refused" {
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" gpt-6.3-astra)"
    refused "--producer-identity is required"
    replay validation "$REVIEWER" "$(decision validation "$REVIEWER" claude-sonnet-5-6)" --producer-identity gpt-6.3-astra
    refused "names another producer"
    replay validation "$REVIEWER" '{"requested_role":"validation"}' --producer-identity mystery-model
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
    for tier in review-opus review-astra validation-opus validation-sonnet validation-sol validation-kimi crosslab-sol crosslab-astra crosslab-opus; do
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
