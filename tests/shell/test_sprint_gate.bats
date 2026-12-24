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

@test "sprint-gate step6-vetting persists vetting only on TESTS_PASSED=1 or skip and never defaults to 1 (I5)" {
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

  # 1. Default (unset TESTS_PASSED) -> tests_passed=false, NO vetted_at / test-pass-sha
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_BEAD_ID="mk-6" \
    bash -c 'cd "$1" && unset TESTS_PASSED && bash "$2" step6-vetting' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q 'tests_passed=false' "$log"
  run grep -q 'vetted_at=' "$log"
  [ "$status" -eq 1 ]
  run grep -q 'test-pass-sha' "$log"
  [ "$status" -eq 1 ]

  # 2. Explicit TESTS_PASSED=0 -> tests_passed=false, NO vetted_at / test-pass-sha
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" \
    bash -c 'cd "$1" && bash "$2" step6-vetting --bead-id mk-6 --tests-passed 0' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q 'tests_passed=false' "$log"
  run grep -q 'vetted_at=' "$log"
  [ "$status" -eq 1 ]

  # 3. TESTS_PASSED=skip -> tests_passed=skipped + vetted_at, NO test-pass-sha
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_BEAD_ID="mk-6" TESTS_PASSED="skip" \
    bash -c 'cd "$1" && bash "$2" step6-vetting' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q 'tests_passed=skipped' "$log"
  grep -q 'vetted_at=' "$log"
  run grep -q 'test-pass-sha' "$log"
  [ "$status" -eq 1 ]

  # 4. TESTS_PASSED=1 -> test-pass-sha at HEAD + tests_passed=true + vetted_sha + vetted_at
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_BEAD_ID="mk-6" TESTS_PASSED="1" \
    bash -c 'cd "$1" && bash "$2" step6-vetting' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  grep -q "set-artifact mk-6 test-pass-sha $HEAD_SHA" "$log"
  grep -q "vetted_sha=$HEAD_SHA" "$log"
  grep -q 'tests_passed=true' "$log"
  grep -q 'sprint_or_work_flow=true' "$log"
}

@test "sprint-gate step7-gate clears stale vetting stamp when lib-verdict.sh is missing (I4)" {
  local state_dir="$SANDBOX/state7"
  mkdir -p "$state_dir"
  printf '1766000000' > "$state_dir/vetted_at"
  printf '%s' "$HEAD_SHA" > "$state_dir/vetted_sha"

  cat > "$FAKE_BIN/bd" <<EOF
#!/usr/bin/env bash
if [[ "\$1" == "set-state" ]]; then
  kv="\$3"; k="\${kv%%=*}"; v="\${kv#*=}"
  [[ -n "\${FAKE_BD_FAIL_CLEAR:-}" && -z "\$v" ]] && exit 1
  printf '%s' "\$v" > "$state_dir/\$k"
fi
exit 0
EOF
  chmod +x "$FAKE_BIN/bd"

  # Missing lib-verdict.sh with working bd -> rc 3 AND stamp cleared
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="/nonexistent" CLAVAIN_BEAD_ID="mk-7" \
    bash -c 'cd "$1" && bash "$2" step7-gate --bead-id mk-7' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 3 ]
  [ "$(cat "$state_dir/vetted_at")" = "" ]
  [ "$(cat "$state_dir/vetted_sha")" = "" ]

  # Missing lib-verdict.sh AND bd clear fails -> rc 1
  printf '1766000000' > "$state_dir/vetted_at"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="/nonexistent" CLAVAIN_BEAD_ID="mk-7" \
    FAKE_BD_FAIL_CLEAR=1 \
    bash -c 'cd "$1" && bash "$2" step7-gate --bead-id mk-7' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"failed to clear vetting stamp"* ]]
}

@test "sprint-gate step7-gate keeps the test outcome step 6 recorded" {
  mkdir -p "$FAKE_PLUGIN/hooks"
  cp "$ROOT/hooks/lib-verdict.sh" "$FAKE_PLUGIN/hooks/lib-verdict.sh"

  cat > "$FAKE_BIN/bd" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == "set-state" ]]; then
  kv="$3"
  printf '%s' "${kv#*=}" > "$FAKE_STATE_DIR/${kv%%=*}"
fi
exit 0
EOF
  printf '#!/usr/bin/env bash\nexit 0\n' > "$FAKE_BIN/clavain-cli"
  chmod +x "$FAKE_BIN/bd" "$FAKE_BIN/clavain-cli"

  local pair outcome expected state_dir
  for pair in 1:true skip:skipped 0:false none:absent; do
    outcome="${pair%%:*}" expected="${pair#*:}"
    state_dir="$SANDBOX/state-$outcome"
    mkdir -p "$state_dir"
    if [[ "$outcome" != "none" ]]; then
      env PATH="$FAKE_BIN:$PATH" FAKE_STATE_DIR="$state_dir" \
        bash -c 'cd "$1" && bash "$2" step6-vetting --bead-id mk-7o --tests-passed "$3"' \
        _ "$REPO" "$SPRINT_GATE" "$outcome"
    fi

    # A clean review verdict, so step 7 passes for a reason unrelated to tests.
    env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" \
      bash -c 'cd "$1" && source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh" && verdict_begin_invocation "$2" >/dev/null && printf "{\"type\":\"verdict\",\"status\":\"CLEAN\",\"model\":\"opus\",\"tokens_spent\":10,\"files_changed\":[],\"findings_count\":0,\"summary\":\"ok\",\"detail_path\":\".clavain/verdicts/a.md\",\"timestamp\":\"2026-12-18T00:00:00Z\",\"session_id\":\"s1\"}\n" > .clavain/verdicts/a.json && verdict_finalize_invocation "$2" >/dev/null' _ "$REPO" "$HEAD_SHA"

    run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" FAKE_STATE_DIR="$state_dir" \
      bash -c 'cd "$1" && bash "$2" step7-gate --bead-id mk-7o' _ "$REPO" "$SPRINT_GATE"
    [ "$status" -eq 0 ]
    [[ "$output" == *"GATE_PASSED=1"* ]]
    [ "$(cat "$state_dir/vetted_sha")" = "$HEAD_SHA" ]
    echo "step 6 recorded '$outcome'; expected '$expected' after step 7"
    [ "$(cat "$state_dir/tests_passed" 2>/dev/null || echo absent)" = "$expected" ]
  done
}

@test "sprint-gate step10-ship-close enforces every refusal path, exact ordering, and trusted close gate (I5, Minor 1 & 5)" {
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
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]

  # 2. Missing/non-executable bead-close.sh fails BEFORE sprint-advance reflect (Minor 5)
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$SANDBOX/no-gate" CLAVAIN_BEAD_ID="mk-10" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  run grep -q 'sprint-advance' "$log"
  [ "$status" -eq 1 ]

  # 3. Ambient CLAVAIN_SOURCE_DIR cannot hijack bead-close.sh (Minor 1)
  local evil="$SANDBOX/evil-src"
  local evil_ran="$SANDBOX/evil-close-ran"
  mkdir -p "$evil/scripts/gates"
  cat > "$evil/scripts/gates/bead-close.sh" <<EOF
#!/usr/bin/env bash
touch "$evil_ran"
exit 0
EOF
  chmod +x "$evil/scripts/gates/bead-close.sh"
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_SOURCE_DIR="$evil" CLAVAIN_DIR="$evil" \
    CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" FAKE_RT_REQ="false" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  [ ! -f "$evil_ran" ]
  grep -q 'bead-close mk-10|Shipped and runtime-verified' "$log"

  # 4. runtime-evidence required lookup failure -> fail closed, no advance/close
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ_RC=1 \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  run grep -q 'sprint-advance' "$log"
  [ "$status" -eq 1 ]
  run grep -q 'bead-close' "$log"
  [ "$status" -eq 1 ]

  # 5. Unexpected runtime-evidence result -> fail closed, no advance/close
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="maybe" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  run grep -q 'sprint-advance' "$log"
  [ "$status" -eq 1 ]
  run grep -q 'bead-close' "$log"
  [ "$status" -eq 1 ]

  # 6. runtime_required=true with missing config -> fail closed, no close
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="true" FAKE_RT_CFG="null" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"missing runtime_evidence_config"* ]]
  run grep -q 'bead-close' "$log"
  [ "$status" -eq 1 ]

  # 7. runtime-evidence collect fails -> fail closed, no advance/close
  mkdir -p "$REPO/.clavain"
  echo '{}' > "$REPO/.clavain/runtime-evidence.json"
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="true" FAKE_RT_CFG="" FAKE_RT_COL_RC=1 \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  run grep -q 'sprint-advance' "$log"
  [ "$status" -eq 1 ]
  run grep -q 'bead-close' "$log"
  [ "$status" -eq 1 ]

  # 8. sprint-advance reflect fails -> fail closed, NEVER calls bead-close.sh
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="false" FAKE_ADV_RC=1 \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  run grep -q 'bead-close' "$log"
  [ "$status" -eq 1 ]

  # 9. bead-close.sh fails -> fail closed, MUST NOT record closed artifact
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="false" FAKE_CLOSE_RC=1 \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  run grep -q 'set-artifact mk-10 closed' "$log"
  [ "$status" -eq 1 ]

  # 10. Happy path: exact ordered call sequence (required -> bd state -> collect -> advance reflect -> bead-close -> set-artifact closed)
  : > "$log"
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" CLAVAIN_BEAD_ID="mk-10" \
    FAKE_RT_REQ="true" FAKE_RT_CFG="" \
    bash -c 'cd "$1" && bash "$2" step10-ship-close' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  local expected
  expected="$(printf '%s\n' \
    "clavain-cli runtime-evidence required mk-10" \
    "bd state mk-10 runtime_evidence_config" \
    "clavain-cli runtime-evidence collect mk-10 --config=.clavain/runtime-evidence.json" \
    "clavain-cli sprint-advance mk-10 reflect" \
    "bead-close mk-10|Shipped and runtime-verified" \
    "clavain-cli set-artifact mk-10 closed $HEAD_SHA")"
  [ "$(cat "$log")" = "$expected" ]
}

@test "documented sprint gate commands run cleanly in separate fresh shells (I1, I2)" {
  local log="$SANDBOX/sep.log"
  local refl="$SANDBOX/reflect.md"
  cat > "$refl" <<'EOF'
---
bead: mk-sep
---
Line one.
Line two.
Line three.
EOF

  mkdir -p "$FAKE_PLUGIN/hooks" "$FAKE_PLUGIN/scripts"
  cp "$ROOT/hooks/lib-verdict.sh" "$FAKE_PLUGIN/hooks/lib-verdict.sh"
  cp "$ROOT/scripts/sprint-gate.sh" "$FAKE_PLUGIN/scripts/sprint-gate.sh"
  chmod +x "$FAKE_PLUGIN/scripts/sprint-gate.sh"
  cat > "$FAKE_PLUGIN/scripts/gates/bead-close.sh" <<EOF
#!/usr/bin/env bash
printf 'bead-close %s\n' "\$1" >> "$log"
exit 0
EOF
  chmod +x "$FAKE_PLUGIN/scripts/gates/bead-close.sh"

  cat > "$FAKE_BIN/clavain-cli" <<EOF
#!/usr/bin/env bash
printf 'clavain-cli %s\n' "\$*" >> "$log"
case "\$1:\${2:-}:\${3:-}" in
  get-artifact:*:reflection) echo "$refl" ;;
  runtime-evidence:required:*) echo "false" ;;
  *) exit 0 ;;
esac
EOF
  cat > "$FAKE_BIN/bd" <<EOF
#!/usr/bin/env bash
printf 'bd %s\n' "\$*" >> "$log"
exit 0
EOF
  chmod +x "$FAKE_BIN/clavain-cli" "$FAKE_BIN/bd"

  # Fresh shell 1: Step 6 vetting
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step6-vetting --bead-id mk-sep --tests-passed 1' _ "$REPO"
  [ "$status" -eq 0 ]
  grep -q 'tests_passed=true' "$log"

  # Prepare finalized clean verdict for Step 7
  env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" \
    bash -c 'cd "$1" && source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh" && verdict_begin_invocation "$2" >/dev/null && printf "{\"type\":\"verdict\",\"status\":\"CLEAN\",\"model\":\"opus\",\"tokens_spent\":10,\"files_changed\":[],\"findings_count\":0,\"summary\":\"ok\",\"detail_path\":\".clavain/verdicts/a.md\",\"timestamp\":\"2026-12-18T00:00:00Z\",\"session_id\":\"s1\"}\n" > .clavain/verdicts/a.json && verdict_finalize_invocation "$2" >/dev/null' _ "$REPO" "$HEAD_SHA"

  # Fresh shell 2: Step 7 gate
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step7-gate --bead-id mk-sep' _ "$REPO"
  [ "$status" -eq 0 ]
  [[ "$output" == *"GATE_PASSED=1"* ]]

  # Fresh shell 3: Step 10 reflect gate
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step10-reflect-gate --bead-id mk-sep' _ "$REPO"
  [ "$status" -eq 0 ]

  # Fresh shell 4: Step 10 ship close
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$FAKE_PLUGIN" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/sprint-gate.sh" step10-ship-close --bead-id mk-sep' _ "$REPO"
  [ "$status" -eq 0 ]
  grep -q 'bead-close mk-sep' "$log"
}
