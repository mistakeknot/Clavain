#!/usr/bin/env bats
# Direct executable tests for scripts/sprint-gate.sh CLI.

setup() {
  load test_helper
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  SPRINT_GATE="$ROOT/scripts/sprint-gate.sh"
  SANDBOX="$(mktemp -d)"
  REPO="$SANDBOX/repo"
  FAKE_BIN="$SANDBOX/bin"
  FAKE_PLUGIN="$SANDBOX/plugin"
  mkdir -p "$REPO" "$FAKE_BIN" "$FAKE_PLUGIN/scripts/gates"

  git -C "$REPO" init -q -b main
  git -C "$REPO" config user.name "Test"
  git -C "$REPO" config user.email "test@example.invalid"
  printf 'init\n' > "$REPO/README.md"
  git -C "$REPO" add README.md
  git -C "$REPO" commit -qm "init"
  HEAD_SHA="$(git -C "$REPO" rev-parse HEAD)"
}

teardown() {
  rm -rf "$SANDBOX"
}

@test "sprint-gate --help exits 0 and invalid args/subcommands exit 2" {
  run bash "$SPRINT_GATE" --help
  [ "$status" -eq 0 ]
  [[ "$output" == *"Usage: sprint-gate.sh"* ]]

  run bash "$SPRINT_GATE"
  [ "$status" -eq 2 ]

  run bash "$SPRINT_GATE" nope
  [ "$status" -eq 2 ]

  run bash "$SPRINT_GATE" step6-vetting --unknown
  [ "$status" -eq 2 ]

  run bash "$SPRINT_GATE" step10-ship-close --bead-id
  [ "$status" -eq 2 ]
}

@test "sprint-gate step6-vetting persists vetting only on TESTS_PASSED=1 or skip and never defaults to 1" {
  local log="$SANDBOX/step6.log"
  cat > "$FAKE_BIN/bd" <<EOF
#!/usr/bin/env bash
printf 'bd %s\n' "\$*" >> "$log"
EOF
  cat > "$FAKE_BIN/clavain-cli" <<EOF
#!/usr/bin/env bash
printf 'clavain-cli %s\n' "\$*" >> "$log"
EOF
  chmod +x "$FAKE_BIN/bd" "$FAKE_BIN/clavain-cli"

  # Default (unset TESTS_PASSED) -> tests_passed=false, NO vetted_at / test-pass-sha
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_BEAD_ID="mk-6" \
    bash -c 'cd "$1" && unset TESTS_PASSED && bash "$2" step6-vetting' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q 'tests_passed=false' "$log"
  ! grep -q 'vetted_at=' "$log"
  ! grep -q 'test-pass-sha' "$log"

  # TESTS_PASSED=skip -> tests_passed=skipped + vetted_at, NO test-pass-sha
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_BEAD_ID="mk-6" TESTS_PASSED="skip" \
    bash -c 'cd "$1" && bash "$2" step6-vetting' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q 'tests_passed=skipped' "$log"
  grep -q 'vetted_at=' "$log"
  ! grep -q 'test-pass-sha' "$log"

  # TESTS_PASSED=1 -> test-pass-sha at HEAD + tests_passed=true + vetted_sha + vetted_at
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_BEAD_ID="mk-6" TESTS_PASSED="1" \
    bash -c 'cd "$1" && bash "$2" step6-vetting' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q "set-artifact mk-6 test-pass-sha $HEAD_SHA" "$log"
  grep -q "vetted_sha=$HEAD_SHA" "$log"
  grep -q 'tests_passed=true' "$log"
  grep -q 'sprint_or_work_flow=true' "$log"
}

@test "sprint-gate step10-ship-close enforces runtime-evidence, fail-closed reflect advance, and canonical bead-close.sh" {
  local log="$SANDBOX/ship.log"
  cat > "$FAKE_PLUGIN/scripts/gates/bead-close.sh" <<EOF
#!/usr/bin/env bash
printf 'bead-close %s|%s\n' "\$1" "\$2" >> "$log"
exit "\${FAKE_CLOSE_RC:-0}"
EOF
  chmod +x "$FAKE_PLUGIN/scripts/gates/bead-close.sh"

  cat > "$FAKE_BIN/clavain-cli" <<EOF
#!/usr/bin/env bash
printf 'clavain-cli %s\n' "\$*" >> "$log"
case "\$1:\${2:-}" in
  runtime-evidence:required) echo "\${FAKE_RT_REQ:-false}"; exit "\${FAKE_RT_REQ_RC:-0}" ;;
  runtime-evidence:collect)  exit "\${FAKE_RT_COL_RC:-0}" ;;
  sprint-advance:*)          exit "\${FAKE_ADV_RC:-0}" ;;
  set-artifact:*)            exit 0 ;;
esac
EOF
  cat > "$FAKE_BIN/bd" <<EOF
#!/usr/bin/env bash
printf 'bd %s\n' "\$*" >> "$log"
if [[ "\$1" == "state" ]]; then
  echo "\${FAKE_RT_CFG:-}"
fi
EOF
  chmod +x "$FAKE_BIN/clavain-cli" "$FAKE_BIN/bd"

  # 1. Missing CLAVAIN_BEAD_ID -> fail closed
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_SOURCE_DIR="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]

  # 2. Unexpected runtime-evidence result -> fail closed, never advances or closes
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_SOURCE_DIR="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="maybe" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  ! grep -q 'sprint-advance' "$log"
  ! grep -q 'bead-close' "$log"

  # 3. runtime_required=true with missing config -> fail closed
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_SOURCE_DIR="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="true" FAKE_RT_CFG="null" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"missing runtime_evidence_config"* ]]
  ! grep -q 'bead-close' "$log"

  # 4. sprint-advance reflect fails -> fail closed, NEVER calls bead-close.sh
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_SOURCE_DIR="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="false" FAKE_ADV_RC=1 \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  ! grep -q 'bead-close' "$log"

  # 5. runtime_required=true with .clavain/runtime-evidence.json fallback -> collects, advances reflect, calls bead-close.sh, records closed artifact
  mkdir -p "$REPO/.clavain"
  echo '{}' > "$REPO/.clavain/runtime-evidence.json"
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_SOURCE_DIR="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="true" FAKE_RT_CFG="" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q 'runtime-evidence collect mk-10 --config=.clavain/runtime-evidence.json' "$log"
  grep -q 'sprint-advance mk-10 reflect' "$log"
  grep -q 'bead-close mk-10|Shipped and runtime-verified' "$log"
  grep -q "set-artifact mk-10 closed $HEAD_SHA" "$log"
}
