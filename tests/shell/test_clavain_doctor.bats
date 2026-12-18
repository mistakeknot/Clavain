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

@test "clavain-doctor rejects unknown scope, empty scopes, newline scopes, and unknown flags with exit 2" {
  run _run_doctor --scope=bogus
  [ "$status" -eq 2 ]
  run _run_doctor --scope=,
  [ "$status" -eq 2 ]
  run _run_doctor --scope="   "
  [ "$status" -eq 2 ]
  run _run_doctor --scope=$'clavain\nbogus'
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

@test "clavain-doctor runtime evidence audit fails closed on malformed JSON and non-object findings" {
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo 'not-json'
exit 0
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "FAIL" and (.detail | contains("malformed"))'

  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":true,"findings":["not-an-object"]}'
exit 0
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "FAIL"'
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

@test "clavain-doctor runtime evidence audit includes finding bead_id/code/message in details and JSON items" {
  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":true,"findings":[{"severity":"error","bead_id":"b-err1","code":"receipt_missing","message":"no receipt"}]}'
exit 1
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 1 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "FAIL" and (.detail | contains("b-err1")) and (.items[0] | contains("receipt_missing"))'

  cat > "$FAKE_AUDIT" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":1,"supported":true,"findings":[{"severity":"warn","bead_id":"b-warn1","code":"stale","message":"old receipt"}]}'
exit 1
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "runtime_evidence_audit") | .status == "WARN" and (.items[0] | contains("b-warn1"))'
}

@test "clavain-doctor zombie auto-close handles phase=done and multi-line multi-hyphen parent-closed zombies, respects --check-only, names beads, and never closes orphans" {
  mkdir -p "$FAKE_PROJ/.beads"
  local close_log="$SANDBOX/close.log"
  cat > "$FAKE_PLUGIN/scripts/gates/bead-close.sh" <<EOF
#!/usr/bin/env bash
printf '%s|%s\n' "\$1" "\$2" >> "$close_log"
exit 0
EOF
  chmod +x "$FAKE_PLUGIN/scripts/gates/bead-close.sh"

  # Multi-line bd show output (100+ lines) to ensure no SIGPIPE under set -o pipefail (PR #307 I2).
  cat > "$FAKE_BIN/bd" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  stats)
    for i in $(seq 1 50); do echo "stat-line-$i"; done
    ;;
  list)
    if [[ "$*" == *"--status=open"* ]]; then
      echo '[{"id":"z-1"},{"id":"my-proj-1a.1"},{"id":"o-1"}]'
    else
      echo '[]'
    fi
    ;;
  state)
    [[ "$2" == "z-1" && "$3" == "phase" ]] && echo "done" || echo "executing"
    ;;
  show)
    if [[ "$2" == "my-proj-1a" ]]; then
      echo "my-proj-1a CLOSED parent"
    else
      echo "$2 OPEN child"
    fi
    for i in $(seq 1 200); do echo "detail line $i padding padding padding padding"; done
    ;;
  *) echo "OPEN" ;;
esac
EOF
  chmod +x "$FAKE_BIN/bd"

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
  echo "$output" | jq -e '.checks[] | select(.name == "zombie_beads") | .status == "WARN" and (.detail | contains("z-1")) and (.detail | contains("my-proj-1a.1")) and (.items | length == 2)'
  echo "$output" | jq -e '.checks[] | select(.name == "orphan_beads") | .status == "WARN" and (.detail | contains("o-1")) and (.items | length == 1)'

  # 2. Default mode auto-closes BOTH z-1 and my-proj-1a.1 via bead-close.sh and NEVER closes o-1
  run env PATH="$FAKE_BIN:$PATH" \
    CLAVAIN_DOCTOR_HOME="$FAKE_HOME" CLAVAIN_DOCTOR_PLUGIN_ROOT="$FAKE_PLUGIN" \
    CLAVAIN_DOCTOR_RUNTIME_AUDIT="$FAKE_AUDIT" CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER="$FAKE_REM" \
    bash "$DOCTOR" --project-dir "$FAKE_PROJ" --json
  [ "$status" -eq 0 ]
  [ -f "$close_log" ]
  local json_out="$output"
  grep -qx 'z-1|Zombie sweep: phase=done' "$close_log"
  grep -qx 'my-proj-1a.1|Zombie sweep: parent closed' "$close_log"
  run grep -q 'o-1' "$close_log"
  [ "$status" -ne 0 ]
  echo "$json_out" | jq -e '.checks[] | select(.name == "zombie_beads") | .status == "PASS" and (.detail | contains("z-1")) and (.detail | contains("my-proj-1a.1")) and (.items | length == 2)'
}

@test "clavain-doctor warns (never false PASS) when bd list fails or canonical close gate refuses" {
  mkdir -p "$FAKE_PROJ/.beads"
  cat > "$FAKE_BIN/bd" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  stats) echo "open: 1" ;;
  list)
    if [[ "$*" == *"--status=in_progress"* ]]; then exit 1; fi
    echo '[{"id":"z-1"}]'
    ;;
esac
EOF
  chmod +x "$FAKE_BIN/bd"
  run env PATH="$FAKE_BIN:$PATH" \
    CLAVAIN_DOCTOR_HOME="$FAKE_HOME" CLAVAIN_DOCTOR_PLUGIN_ROOT="$FAKE_PLUGIN" \
    CLAVAIN_DOCTOR_RUNTIME_AUDIT="$FAKE_AUDIT" CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER="$FAKE_REM" \
    bash "$DOCTOR" --project-dir "$FAKE_PROJ" --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "zombie_beads") | .status == "WARN" and (.detail | contains("bd list failed"))'

  # Gate refusal case
  cat > "$FAKE_BIN/bd" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  stats) echo "open: 1" ;;
  list) [[ "$*" == *"--status=open"* ]] && echo '[{"id":"z-refuse"}]' || echo '[]' ;;
  state) echo "done" ;;
esac
EOF
  cat > "$FAKE_PLUGIN/scripts/gates/bead-close.sh" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
  chmod +x "$FAKE_PLUGIN/scripts/gates/bead-close.sh"
  run env PATH="$FAKE_BIN:$PATH" \
    CLAVAIN_DOCTOR_HOME="$FAKE_HOME" CLAVAIN_DOCTOR_PLUGIN_ROOT="$FAKE_PLUGIN" \
    CLAVAIN_DOCTOR_RUNTIME_AUDIT="$FAKE_AUDIT" CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER="$FAKE_REM" \
    bash "$DOCTOR" --project-dir "$FAKE_PROJ" --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.checks[] | select(.name == "zombie_beads") | .status == "WARN" and (.detail | contains("z-refuse"))'
}

@test "clavain-doctor --check-only never runs mutating modpack-associate.sh and ignores untrusted foreign project scripts" {
  local assoc_log="$SANDBOX/assoc.log"
  local foreign_marker="$SANDBOX/foreign-ran"
  mkdir -p "$FAKE_PROJ/scripts" "$FAKE_PROJ/hooks"
  # Untrusted foreign project files MUST NOT execute
  cat > "$FAKE_PROJ/hooks/lib.sh" <<EOF
touch "$foreign_marker"
EOF
  cat > "$FAKE_PROJ/scripts/modpack-associate.sh" <<EOF
#!/usr/bin/env bash
touch "$foreign_marker"
echo '{"would_associate":[]}'
EOF
  chmod +x "$FAKE_PROJ/scripts/modpack-associate.sh"

  # Trusted plugin modpack-associate.sh that records non-dry-run calls
  cat > "$FAKE_PLUGIN/scripts/modpack-associate.sh" <<EOF
#!/usr/bin/env bash
if [[ "\$*" == *"--dry-run"* ]]; then
  echo '{"would_associate":["interflux"]}'
else
  echo "MUTATED" >> "$assoc_log"
fi
EOF
  chmod +x "$FAKE_PLUGIN/scripts/modpack-associate.sh"

  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  [ ! -f "$foreign_marker" ]
  [ ! -f "$assoc_log" ]
  echo "$output" | jq -e '.checks[] | select(.name == "marketplace_association") | .status == "WARN" and (.detail | contains("--check-only"))'
}

@test "clavain-doctor handles multibyte UTF-8 truncation in Remontoire detail without breaking --json" {
  cat > "$FAKE_REM" <<'EOF'
#!/usr/bin/env bash
python3 -c 'print("A"*239 + "é" + "B"*30)'
exit 1
EOF
  run _run_doctor --check-only --json
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.schema_version == 1 and (.checks[] | select(.name == "remontoire") | .status == "WARN")'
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

@test "clavain-doctor escapes pipe characters in Markdown table output" {
  cat > "$FAKE_REM" <<'EOF'
#!/usr/bin/env bash
echo "alpha | beta"
exit 1
EOF
  run _run_doctor --check-only
  [ "$status" -eq 0 ]
  [[ "$output" == *'alpha \| beta'* ]]
}
