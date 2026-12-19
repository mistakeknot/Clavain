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

@test "next-goal-gather --help exits 0 and invalid or conflicting CLI flags exit 2 (M3)" {
  run bash "$GATHER" --help
  [ "$status" -eq 0 ]
  [[ "$output" == *"Usage: next-goal-gather.sh"* ]]

  run bash "$GATHER" --scope
  [ "$status" -eq 2 ]

  run bash "$GATHER" --unknown-flag
  [ "$status" -eq 2 ]

  run bash "$GATHER" scope1 scope2
  [ "$status" -eq 2 ]

  run bash "$GATHER" a --scope b
  [ "$status" -eq 2 ]

  run bash "$GATHER" --scope a b
  [ "$status" -eq 2 ]

  run bash "$GATHER" --scope a --scope b
  [ "$status" -eq 2 ]
}

@test "next-goal-gather merges local candidates and verified remontoire-promotion entries with unique_by(.id) (M4)" {
  local scope_log="$SANDBOX/scope.log"
  cat > "$FAKE_CAND" <<EOF
#!/usr/bin/env bash
printf '%s' "\${1:-}" > "$scope_log"
cat <<'JSON'
{
  "candidates": [
    {"id": "mk-1", "title": "Local one", "priority": 1, "dependent_count": 3},
    {"id": "mk-2", "title": "Shared id local", "priority": 2}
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
    and ((.candidates[] | select(.id == "mk-2") | .title) == "Shared id local")
    and .roadmap.status == "fresh"
    and .serving.status == "present"
  '
}

@test "next-goal-gather emits serving/metadata before candidates, trims stale roadmaps, hoists roots, and handles 200KB payloads under 10KB (I1, M1)" {
  python3 - "$FAKE_CAND" "$FAKE_REM" <<'PY'
import json, sys
big_desc = "X" * 4000
local = [
    {"id": f"mk-{i:03d}", "title": f"Task {i} doing concrete work", "priority": 2,
     "issue_type": "task", "dependent_count": i % 5, "status": "open",
     "_root": "/home/user/projects/workspace", "description": big_desc, "notes": big_desc}
    for i in range(40)
]
stale_roadmap = {
    "status": "stale",
    "age_days": 14,
    "generated_at": "2026-12-01T00:00:00Z",
    "stale_after_days": 7,
    "backlog": {"items": [{"id": f"b-{j}", "note": "Y" * 100} for j in range(25)]},
}
open(sys.argv[1], "w").write(
    "#!/usr/bin/env bash\ncat <<'JSON'\n"
    + json.dumps({
        "candidates": local,
        "tracker_reachable": True,
        "lookup_failures": [],
        "roadmap": stale_roadmap,
        "serving": {"status": "missing"},
    })
    + "\nJSON\n"
)
promos = [
    {"id": f"rem-{i:03d}", "title": f"Promo {i}", "labels": ["remontoire-promotion"],
     "description": big_desc}
    for i in range(45)
]
open(sys.argv[2], "w").write(
    "#!/usr/bin/env bash\ncat <<'JSON'\n"
    + json.dumps({
        "schema_version": "clavain.remontoire-attention/v1",
        "available": True,
        "promotions": promos,
    })
    + "\nJSON\n"
)
PY
  chmod +x "$FAKE_CAND" "$FAKE_REM"

  run env NEXT_GOAL_CANDIDATES_HELPER="$FAKE_CAND" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
    bash "$GATHER"
  [ "$status" -eq 0 ]

  # Verify compact output size stays well under 10 KB even with 85 bulky candidates + 2.5 KB stale roadmap
  local byte_len="${#output}"
  [ "$byte_len" -lt 10000 ]

  # Verify decisive metadata keys (with serving before roadmap) appear BEFORE "candidates" (within first 400 bytes)
  python3 - "$output" <<'PY'
import json, sys
raw = sys.argv[1]
cand_pos = raw.index('"candidates":')
serv_pos = raw.index('"serving":')
road_pos = raw.index('"roadmap":')
assert serv_pos < road_pos < cand_pos, f"expected serving < roadmap < candidates ({serv_pos}, {road_pos}, {cand_pos})"
for key in ('"tracker_reachable":', '"lookup_failures":', '"serving":', '"roadmap":'):
    pos = raw.index(key)
    assert pos < cand_pos and pos < 400, f"{key} at {pos}, candidates at {cand_pos}"
data = json.loads(raw)
assert len(data["candidates"]) == 85
assert data["roots"] == ["/home/user/projects/workspace"]
assert "backlog" not in data["roadmap"] and data["roadmap"]["status"] == "stale" and data["roadmap"]["age_days"] == 14
assert all("description" not in c and "notes" not in c and "_root" not in c for c in data["candidates"])
PY
}

@test "next-goal-gather degrades honestly on missing, failing, multi-doc, or malformed candidates helper (M1)" {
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

  # 3. Multi-document JSON stream -> caught as invalid JSON (rc 0, honest degradation, never jq rc 2)
  cat > "$FAKE_CAND" <<'EOF'
#!/usr/bin/env bash
printf '{"candidates":[],"tracker_reachable":true}\n{"candidates":[],"tracker_reachable":false}\n'
EOF
  run env NEXT_GOAL_CANDIDATES_HELPER="$FAKE_CAND" NEXT_GOAL_REMONTOIRE_HELPER="$FAKE_REM" \
    bash "$GATHER"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.tracker_reachable == false and (.lookup_failures | length == 1)'

  # 4. Non-array candidates field handled safely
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

@test "next-goal-gather prefers sibling helpers over stale HOME copy and works via Codex converted prompt from a .claude/plugins/cache source root (I3, M2)" {
  local fake_home="$SANDBOX/home"
  local fake_plugin="$fake_home/.claude/plugins/cache/interagency-marketplace/clavain/0.6.344"
  mkdir -p "$fake_plugin/scripts" "$fake_home/.codex/clavain/scripts"
  cp "$GATHER" "$fake_plugin/scripts/next-goal-gather.sh"
  chmod +x "$fake_plugin/scripts/next-goal-gather.sh"
  cat > "$fake_plugin/scripts/next-goal-candidates.sh" <<'EOF'
#!/usr/bin/env bash
echo '{"candidates":[{"id":"mk-sibling"}],"tracker_reachable":true,"lookup_failures":[],"roadmap":{"status":"missing"},"serving":{"status":"missing"}}'
EOF
  cat > "$fake_plugin/scripts/remontoire-attention.sh" <<'EOF'
#!/usr/bin/env bash
echo '{"schema_version":"clavain.remontoire-attention/v1","available":false,"promotions":[]}'
EOF
  cat > "$fake_home/.codex/clavain/scripts/next-goal-candidates.sh" <<'EOF'
#!/usr/bin/env bash
echo '{"candidates":[{"id":"mk-stale-home"}],"tracker_reachable":true,"lookup_failures":[]}'
EOF
  chmod +x "$fake_plugin/scripts/next-goal-candidates.sh" "$fake_plugin/scripts/remontoire-attention.sh" "$fake_home/.codex/clavain/scripts/next-goal-candidates.sh"

  # M2: CLAUDE_PLUGIN_ROOT pointing elsewhere still prefers sibling helpers over stale $HOME
  run env -i PATH="$PATH" HOME="$fake_home" CLAUDE_PLUGIN_ROOT="$SANDBOX/elsewhere" \
    bash "$fake_plugin/scripts/next-goal-gather.sh" --scope ""
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '([.candidates[].id] == ["mk-sibling"])'

  # I3: install-codex.sh convert_body_for_codex substitutes ${CLAUDE_PLUGIN_ROOT} -> SOURCE_DIR
  # AFTER .claude/ -> .codex/ normalization, so a ~/.claude/plugins/cache/... source is NEVER corrupted!
  local conv_out="$SANDBOX/codex-next-goal.md"
  local conv_stats="$SANDBOX/codex-stats.txt"
  bash -c '
    source_fn="$(awk "/^convert_body_for_codex\\(\\) \\{/{f=1} f{print} f && /^PERL$/{seen=1} seen && /^\\}$/{exit}" "$1")"
    eval "$source_fn"
    SOURCE_DIR="$2"
    convert_body_for_codex "$3" "$4" "$5" "next-goal|model-routing"
  ' _ "$ROOT/scripts/install-codex.sh" "$fake_plugin" "$ROOT/commands/next-goal.md" "$conv_out" "$conv_stats"
  run grep -q 'CLAUDE_PLUGIN_ROOT' "$conv_out"
  [ "$status" -eq 1 ]
  run grep -q '\.codex/plugins/cache' "$conv_out"
  [ "$status" -eq 1 ]
  grep -q "$fake_plugin/scripts/next-goal-gather.sh" "$conv_out"

  # Execute the converted Step 1 command with CLAUDE_PLUGIN_ROOT unset!
  local cmd_line
  cmd_line="$(grep -oE '"[^"]+/scripts/next-goal-gather\.sh" --scope "\$ARGUMENTS"' "$conv_out" | head -1)"
  [ -n "$cmd_line" ]
  run env -i PATH="$PATH" HOME="$fake_home" bash -c "ARGUMENTS=''; $cmd_line"
  [ "$status" -eq 0 ]
  echo "$output" | jq -e '.tracker_reachable == true and ([.candidates[].id] == ["mk-sibling"])'
}
