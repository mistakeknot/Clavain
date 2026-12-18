#!/usr/bin/env bats
# Direct executable tests for scripts/clavain-doctor.sh (Wave 3-Infra-A).

setup() {
  load test_helper
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  DOCTOR="$ROOT/scripts/clavain-doctor.sh"
  SANDBOX="$(mktemp -d)"
  FAKE_HOME="$SANDBOX/home"
  FAKE_PROJ="$SANDBOX/proj"
  FAKE_PLUGIN="$SANDBOX/plugin"
  FAKE_BIN="$SANDBOX/bin"
  mkdir -p "$FAKE_HOME/.claude" "$FAKE_PROJ/config" "$FAKE_PROJ/hooks" "$FAKE_PLUGIN/scripts/gates" "$FAKE_BIN"
  cat > "$FAKE_PROJ/config/routing.yaml" <<'EOF'
complexity:
  mode: enforce
calibration:
  mode: enforce
delegation:
  mode: enforce
EOF
  cat > "$FAKE_PROJ/hooks/ok.sh" <<'EOF'
#!/usr/bin/env bash
echo ok
EOF
  cat > "$FAKE_HOME/.claude/settings.json" <<'EOF'
{"enabledPlugins": {}}
EOF
  # Clean fake runtime-evidence-audit.sh returning PASS by default
  FAKE_AUDIT="$SANDBOX/fake-audit.sh"
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":true,"findings":[]}'
exit 0
EOF
  chmod +x "$FAKE_AUDIT"
  FAKE_REM="$SANDBOX/fake-remontoire.sh"
  cat > "$FAKE_REM" <<'EOF'
#!/usr/bin/env bash
echo "remontoire doctor ok"
exit 0
EOF
  chmod +x "$FAKE_REM"
}

teardown() {
  rm -rf "$SANDBOX"
}

_run_doctor() {
  CLAVAIN_DOCTOR_HOME="$FAKE_HOME" \
  CLAVAIN_DOCTOR_PLUGIN_ROOT="$FAKE_PLUGIN" \
  CLAVAIN_DOCTOR_RUNTIME_AUDIT="$FAKE_AUDIT" \
  CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER="$FAKE_REM" \
  bash "$DOCTOR" --project-dir "$FAKE_PROJ" "$@"
}

@test "clavain-doctor --help exits 0 and prints usage" {
  run bash "$DOCTOR" --help
  [ "$status" -eq 0 ]
  [[ "$output" == *"Usage: clavain-doctor.sh"* ]]
}

@test "clavain-doctor rejects unknown scope and unknown flags with exit 2" {
  run _run_doctor --scope=bogus
  [ "$status" -eq 2 ]
  run _run_doctor --not-a-real-flag
  [ "$status" -eq 2 ]
}

@test "clavain-doctor --scope=interwatch,interpath,notion --check-only --json emits schema v1" {
  run _run_doctor --scope=interwatch,interpath,notion --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.schema_version == 1 and .check_only == true and .scopes == ["interwatch","interpath","notion"] and (.checks | length == 3)'
}

@test "clavain-doctor fails closed (exit 1) on malformed config/routing.yaml" {
  printf 'bad: [unterminated\n' > "$FAKE_PROJ/config/routing.yaml"
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.overall == "FAIL" and (.checks[] | select(.name == "config_yaml") | .status == "FAIL")'
}

@test "clavain-doctor fails closed (exit 1) on hook bash syntax error" {
  printf '#!/usr/bin/env bash\nif [ true; then\n' > "$FAKE_PROJ/hooks/broken.sh"
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.overall == "FAIL" and (.checks[] | select(.name == "hook_syntax") | .status == "FAIL")'
}

@test "clavain-doctor runtime evidence audit fails closed on malformed JSON" {
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo 'not-json'
exit 0
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "FAIL" and (.detail | contains("malformed"))'
}

@test "clavain-doctor runtime evidence audit checks rc > 1 BEFORE supported != true" {
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":false,"reason":"incomplete","findings":[]}'
exit 2
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "FAIL" and (.detail | contains("rc=2"))'
}

@test "clavain-doctor runtime evidence audit reports WARN on supported=false with rc=0" {
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":false,"reason":"no-beads","findings":[]}'
exit 0
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "WARN" and (.detail | contains("no-beads"))'
}

@test "clavain-doctor runtime evidence audit reports FAIL on severity=error finding and WARN on warn-only" {
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":true,"findings":[{"severity":"error","bead_id":"b-1","code":"missing","message":"no receipt"}]}'
exit 1
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "FAIL"'

  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":true,"findings":[{"severity":"warn","bead_id":"b-1","code":"stale","message":"old receipt"}]}'
exit 1
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "WARN"'
}

@test "clavain-doctor zombie auto-close respects --check-only and routes through scripts/gates/bead-close.sh" {
  mkdir -p "$FAKE_PROJ/.beads"
  local close_log="$SANDBOX/close.log"
  cat > "$FAKE_PLUGIN/scripts/gates/bead-close.sh" <<EOF
#!/usr/bin/env bash
printf '%s|%s\n' "\$1" "\$2" >> "$close_log"
exit 0
EOF
  chmod +x "$FAKE_PLUGIN/scripts/gates/bead-close.sh"

  # Fake bd: z-1 has phase=done (zombie), o-1 is open (not zombie, referenced in git commit -> orphan)
  cat > "$FAKE_BIN/bd" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  stats) echo "open: 2" ;;
  list)
    if [[ "$*" == *"--status=open"* ]]; then
      echo '[{"id":"z-1"},{"id":"o-1"}]'
    else
      echo '[]'
    fi
    ;;
  state)
    [[ "$2" == "z-1" && "$3" == "phase" ]] && echo "done" || echo "executing"
    ;;
  *) echo "OPEN" ;;
esac
EOF
  chmod +x "$FAKE_BIN/bd"

  # Initialize git repo with commit referencing orphan bead o-1
  git -C "$FAKE_PROJ" init -q
  git -C "$FAKE_PROJ" config user.name "Test"
  git -C "$FAKE_PROJ" config user.email "test@example.com"
  git -C "$FAKE_PROJ" add config/routing.yaml
  git -C "$FAKE_PROJ" commit -qm "ship o-1"

  # 1. --check-only MUST NOT call bead-close.sh
  run env PATH="$FAKE_BIN:$PATH" \
    CLAVAIN_DOCTOR_HOME="$FAKE_HOME" CLAVAIN_DOCTOR_PLUGIN_ROOT="$FAKE_PLUGIN" \
    CLAVAIN_DOCTOR_RUNTIME_AUDIT="$FAKE_AUDIT" CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER="$FAKE_REM" \
    bash "$DOCTOR" --project-dir "$FAKE_PROJ" --check-only --json
  [ "$status" -eq 0 ]
  [ ! -f "$close_log" ]
  echo "$output" | jq -e '.checks[] | select(.name == "zombie_beads") | .status == "WARN" and (.detail | contains("--check-only"))'
  echo "$output" | jq -e '.checks[] | select(.name == "orphan_beads") | .status == "WARN"'

  # 2. Default mode auto-closes z-1 via canonical bead-close.sh and NEVER closes orphan o-1
  run env PATH="$FAKE_BIN:$PATH" \
    CLAVAIN_DOCTOR_HOME="$FAKE_HOME" CLAVAIN_DOCTOR_PLUGIN_ROOT="$FAKE_PLUGIN" \
    CLAVAIN_DOCTOR_RUNTIME_AUDIT="$FAKE_AUDIT" CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER="$FAKE_REM" \
    bash "$DOCTOR" --project-dir "$FAKE_PROJ" --json
  [ "$status" -eq 0 ]
  [ -f "$close_log" ]
  grep -qx 'z-1|Zombie sweep: phase=done' "$close_log"
  ! grep -q 'o-1' "$close_log"
  echo "$output" | jq -e '.checks[] | select(.name == "zombie_beads") | .status == "PASS" and (.detail | contains("auto-closed 1"))'
}

@test "clavain-doctor flags conflicting plugins as WARN and peer rigs as INFO" {
  cat > "$FAKE_HOME/.claude/settings.json" <<'EOF'
{
  "enabledPlugins": {
    "code-review@claude-plugins-official": true,
    "superpowers@superpowers-marketplace": true
  }
}
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "conflicting_plugins") | .status == "WARN" and (.detail | contains("code-review@claude-plugins-official"))'
  echo "$output" | jq -e '.checks[] | select(.name == "peer_rigs") | .status == "INFO" and (.detail | contains("superpowers@superpowers-marketplace"))'
}

@test "clavain-doctor reports remontoire PASS on rc=0 and WARN (not FAIL) on rc=1" {
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "remontoire") | .status == "PASS"'

  cat > "$FAKE_REM" <<'EOF'
#!/usr/bin/env bash
echo "cycle paused"
exit 1
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "remontoire") | .status == "WARN" and (.detail | contains("cycle paused"))'
}
