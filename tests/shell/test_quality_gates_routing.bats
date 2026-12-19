#!/usr/bin/env bats
# Structural tests for /clavain:quality-gates routing integration.

setup() {
    load test_helper
    QUALITY_GATES="$BATS_TEST_DIRNAME/../../commands/quality-gates.md"
    QG_GATE="$BATS_TEST_DIRNAME/../../scripts/quality-gates-gate.sh"
}

@test "quality-gates small shortcut routes fd-quality through B2 complexity resolver" {
  run grep -q 'scripts/quality-gates-gate.sh' "$QUALITY_GATES"
  [ "$status" -eq 0 ]
  run grep -q 'routing_resolve_agents --phase "quality-gates" --agents "fd-quality"' "$QG_GATE"
  [ "$status" -eq 0 ]
  run grep -q -- '--prompt-tokens "$REVIEW_TOKENS" --file-count "$CHANGED_FILES" --reasoning-depth "$REVIEW_DEPTH"' "$QG_GATE"
  [ "$status" -eq 0 ]
  run grep -q 'model: "${FD_QUALITY_MODEL}"' "$QUALITY_GATES"
  [ "$status" -eq 0 ]
}

@test "quality-gates full flux-drive handoff carries quality-gates phase" {
  run grep -q '/interflux:flux-drive $DIFF_PATH --phase=quality-gates' "$QUALITY_GATES"
  [ "$status" -eq 0 ]
}
