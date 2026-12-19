#!/usr/bin/env bats
# Direct executable tests for scripts/next-goal-gather.sh.

setup() {
  load test_helper
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  GATHER="$ROOT/scripts/next-goal-gather.sh"
  SANDBOX="$(mktemp -d)"
  FAKE_CAND="$SANDBOX/fake-candidates.sh"
  FAKE_REM="$SANDBOX/fake-remontoire.sh"
}

teardown() {
  rm -rf "$SANDBOX"
}

@test "next-goal-gather --help exits 0 and invalid CLI flags exit 2" {
  run bash "$GATHER" --help
  [ "$status" -eq 0 ]
  [[ "$output" == *"Usage: next-goal-gather.sh"* ]]

  run bash "$GATHER" --scope
  [ "$status" -eq 2 ]

  run bash "$GATHER" --unknown-flag
  [ "$status" -eq 2 ]

  run bash "$GATHER" scope1 scope2
  [ "$status" -eq 2 ]
}

@test "next-goal-gather merges local candidates and verified remontoire-promotion entries with unique_by(.id)" {
  local scope_log="$SANDBOX/scope.log"
  cat > "$FAKE_CAND" <<EOF
#!/usr/bin/env bash
printf '%s' "\${1:-}" > "$scope_log"
cat <<'JSON'
{
  "candidates": [
    {"id": "mk-1", "title": "Local one"},
    {"id": "mk-2", "title": "Shared id local"}
  ],
  "tracker_reachable": true,
  "lookup_failures": [],
  "roadmap": {"status": "fresh", "generated_at": "2026-12-19T00:00:00Z"},
  "serving": {"status": "present"}
}
JSON
EOF
  cat > "$FAKE_REM" <<'EOF'
#!/usr/bin/env bash
[[ "$1" == "--format=json" ]] || exit 1
cat <<'JSON'
{
  "schema_version": "clavain.remontoire-attention/v1",
  "available": true,
  "promotions": [
    {"id": "mk-2", "title": "Shared id promo", "labels": ["remontoire-promotion"]},
    {"id": "mk-3", "title": "Valid promo", "labels": ["remontoire-promotion", "p1"]},
    {"id": "mk-4", "title": "Unlabeled promo", "labels": ["other"]}
  ]
}
JSON
EOF
  chmod +x "$FAKE_CAND" "$FAKE_REM"

  run env NEXT_GOAL_CANDIDATES_HELPER="$FAKE_CAND" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
    bash "$GATHER" --scope "my-prefix"
  [ "$status" -eq 0 ]
  [ "$(cat "$scope_log")" = "my-prefix" ]
  echo "$output" | jq -e '
    .schema_version == "clavain.next-goal-gather/v1"
    and .tracker_reachable == true
    and .remontoire_available == true
    and .local_count == 2
    and .promotions_count == 2
    and (.candidates | length == 3)
    and ([.candidates[].id] == ["mk-1", "mk-2", "mk-3"])
    and .roadmap.status == "fresh"
    and .serving.status == "present"
  '
}

@test "next-goal-gather degrades honestly on missing, failing, or malformed candidates helper" {
  cat > "$FAKE_REM" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":"clavain.remontoire-attention/v1","available":false,"promotions":[]}'
EOF
  chmod +x "$FAKE_REM"

  # 1. Missing candidates helper
  run env NEXT_GOAL_CANDIDATES_HELPER="$SANDBOX/does-not-exist.sh" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
    bash "$GATHER"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '
    .tracker_reachable == false
    and (.candidates | length == 0)
    and (.lookup_failures | length == 1)
    and (.lookup_failures[0].reason | contains("helper not found"))
  '

  # 2. Failing candidates helper returning non-JSON
  cat > "$FAKE_CAND" <<'EOF'
#!/usr/bin/env bash
echo "boom"
exit 7
EOF
  chmod +x "$FAKE_CAND"
  run env NEXT_GOAL_CANDIDATES_HELPER="$FAKE_CAND" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
    bash "$GATHER"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '
    .tracker_reachable == false
    and (.candidates | length == 0)
    and (.lookup_failures[0].reason | contains("exited 7"))
  '

  # 3. Non-array candidates field & non-object items handled safely
  cat > "$FAKE_CAND" <<'EOF'
#!/usr/bin/env bash
echo '{"candidates":"oops","tracker_reachable":true,"lookup_failures":[]}'
EOF
  run env NEXT_GOAL_CANDIDATES_HELPER="$FAKE_CAND" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
    bash "$GATHER"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '
    (.candidates | length == 0)
    and (.lookup_failures | any(.reason | contains("not an array")))
  '
}

@test "next-goal-gather ignores malformed, unavailable, or wrong-schema Remontoire output" {
  cat > "$FAKE_CAND" <<'EOF'
#!/usr/bin/env bash
echo '{"candidates":[{"id":"mk-10"},"bad-entry"],"tracker_reachable":true,"lookup_failures":[]}'
EOF
  chmod +x "$FAKE_CAND"

  for rem_body in \
    'not-json' \
    '{"schema_version":"wrong/v0","available":true,"promotions":[{"id":"mk-9","labels":["remontoire-promotion"]}]}' \
    '{"schema_version":"clavain.remontoire-attention/v1","available":false,"promotions":[{"id":"mk-9","labels":["remontoire-promotion"]}]}' \
    '{"schema_version":"clavain.remontoire-attention/v1","available":true,"promotions":"not-array"}'; do
    cat > "$FAKE_REM" <<EOF
#!/usr/bin/env bash
printf '%s\n' '$rem_body'
EOF
    chmod +x "$FAKE_REM"
    run env NEXT_GOAL_CANDIDATES_HELPER="$FAKE_CAND" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
      bash "$GATHER"
    [ "$status" -eq 0 ]
    echo "$output" | jq -e '
      .tracker_reachable == true
      and .promotions_count == 0
      and ([.candidates[].id] == ["mk-10"])
    '
  done
}

@test "next-goal-gather runs cleanly in a fresh env -i shell via CLAUDE_PLUGIN_ROOT with empty --scope" {
  local fake_plugin="$SANDBOX/plugin"
  mkdir -p "$fake_plugin/scripts"
  cp "$GATHER" "$fake_plugin/scripts/next-goal-gather.sh"
  chmod +x "$fake_plugin/scripts/next-goal-gather.sh"
  cat > "$fake_plugin/scripts/next-goal-candidates.sh" <<'EOF'
#!/usr/bin/env bash
echo '{"candidates":[{"id":"mk-fresh"}],"tracker_reachable":true,"lookup_failures":[],"roadmap":{"status":"missing"},"serving":{"status":"missing"}}'
EOF
  cat > "$fake_plugin/scripts/remontoire-attention.sh" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":"clavain.remontoire-attention/v1","available":false,"promotions":[]}'
EOF
  chmod +x "$fake_plugin/scripts/next-goal-candidates.sh" "$fake_plugin/scripts/remontoire-attention.sh"

  run env -i PATH="$PATH" HOME="$SANDBOX/empty-home" CLAUDE_PLUGIN_ROOT="$fake_plugin" \
    bash -c '"${CLAUDE_PLUGIN_ROOT}/scripts/next-goal-gather.sh" --scope ""'
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.tracker_reachable == true and ([.candidates[].id] == ["mk-fresh"])'
}
