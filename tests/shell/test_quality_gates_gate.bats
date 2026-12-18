#!/usr/bin/env bats
# Direct executable tests for scripts/quality-gates-gate.sh CLI.

setup() {
  load test_helper
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  QG_GATE="$ROOT/scripts/quality-gates-gate.sh"
  SANDBOX="$(mktemp -d)"
  REPO="$SANDBOX/repo"
  FAKE_BIN="$SANDBOX/bin"
  mkdir -p "$REPO" "$FAKE_BIN"

  git -C "$REPO" init -q -b main
  git -C "$REPO" config user.name "Test"
  git -C "$REPO" config user.email "test@example.invalid"
  printf 'init\n' > "$REPO/README.md"
  git -C "$REPO" add README.md
  git -C "$REPO" commit -qm "init"
}

teardown() {
  rm -rf "$SANDBOX"
}

@test "quality-gates-gate --help exits 0 and invalid args/subcommands exit 2" {
  run bash "$QG_GATE" --help
  [ "$status" -eq 0 ]
  [[ "$output" == *"Usage: quality-gates-gate.sh"* ]]

  run bash "$QG_GATE"
  [ "$status" -eq 2 ]

  run bash "$QG_GATE" unknown-subcmd
  [ "$status" -eq 2 ]

  run bash "$QG_GATE" phase2-guard --unknown-flag
  [ "$status" -eq 2 ]

  run bash "$QG_GATE" plan-conformance --criteria-path
  [ "$status" -eq 2 ]
}

@test "quality-gates-gate analyze fails closed to REVIEW_PATH=full outside a git repo with HEAD" {
  local nogit="$SANDBOX/nogit"
  mkdir -p "$nogit"
  run bash -c 'cd "$1" && bash "$2" analyze' _ "$nogit" "$QG_GATE"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REVIEW_PATH=full"* ]]
  [[ "$output" == *"failing closed"* ]]
}

@test "quality-gates-gate phase2-guard escapes quotes and backslashes cleanly in CLAVAIN_SKIP_SECURITY JSON" {
  local diff="$SANDBOX/ship.txt"
  cat > "$diff" <<'EOF'
diff --git a/hooks/test.sh b/hooks/test.sh
--- a/hooks/test.sh
+++ b/hooks/test.sh
@@ -1 +1 @@
-a
+b
EOF
  touch -d "2026-01-01 00:00:00 UTC" "$diff"
  mkdir -p "$REPO/docs/research/flux-drive/ship"
  echo "# s" > "$REPO/docs/research/flux-drive/ship/synthesis.md"
  echo '{}' > "$REPO/docs/research/flux-drive/ship/synthesis.json"
  touch -d "2026-01-01 00:05:00 UTC" "$REPO/docs/research/flux-drive/ship/synthesis.md" "$REPO/docs/research/flux-drive/ship/synthesis.json"

  local nasty='hotfix "quoted" \backslash'
  run env CLAVAIN_SOURCE_DIR="$ROOT" CLAVAIN_SKIP_SECURITY="$nasty" \
    bash "$QG_GATE" phase2-guard --project-root "$REPO" --diff-path "$diff" --flux-status 0
  [ "$status" -eq 0 ]
  [ -f "$REPO/.clavain/verdicts/fd-safety.json" ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/fd-safety.json")" = "SKIPPED_SHIP_CLASS" ]
  [ "$(jq -r '.reason' "$REPO/.clavain/verdicts/fd-safety.json")" = "$nasty" ]
}

@test "quality-gates-gate phase2-guard fails closed when PROJECT_ROOT or DIFF_PATH is missing" {
  run env PROJECT_ROOT="" DIFF_PATH="" FLUX_DRIVE_STATUS=0 bash "$QG_GATE" phase2-guard
  [ "$status" -eq 1 ]
}

@test "quality-gates-gate plan-conformance writes CLEAN, NEEDS_ATTENTION, and fail-closed UNKNOWN on missing identity" {
  local crit="$REPO/feat.criteria.md"
  local res="$REPO/feat.criteria-results.md"

  # Missing results file -> fail closed
  run bash -c 'cd "$1" && bash "$2" plan-conformance --criteria-path "$3"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 1 ]

  # Missing VALIDATOR_MODEL/POLICY_HASH -> UNKNOWN even on PASS
  printf '| 1 | pass | ok |\nCONFORMANCE: PASS\n' > "$res"
  run bash -c 'cd "$1" && VALIDATOR_MODEL="" VALIDATOR_POLICY_HASH="" bash "$2" plan-conformance --criteria-path "$3"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "UNKNOWN" ]

  # Identified FAIL -> NEEDS_ATTENTION with accurate finding count
  printf '| 1 | fail | bad1 |\n| 2 | fail | bad2 |\nCONFORMANCE: FAIL\n' > "$res"
  run bash -c 'cd "$1" && VALIDATOR_MODEL="opus-5.5" VALIDATOR_POLICY_HASH="abc123" bash "$2" plan-conformance --criteria-path "$3"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "NEEDS_ATTENTION" ]
  [ "$(jq -r '.findings_count' "$REPO/.clavain/verdicts/plan-conformance.json")" = "2" ]
}

@test "quality-gates-gate finalize fails closed outside git repo or when lib-verdict.sh is missing" {
  local nogit="$SANDBOX/nogit"
  mkdir -p "$nogit"
  run bash -c 'cd "$1" && bash "$2" finalize' _ "$nogit" "$QG_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"no HEAD"* ]]

  run env CLAVAIN_SOURCE_DIR=/nonexistent CLAVAIN_DIR= CLAUDE_PLUGIN_ROOT= \
    bash -c 'cd "$1" && bash "$2" finalize' _ "$REPO" "$QG_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"missing lib-verdict.sh"* ]]
}

@test "quality-gates-gate enforce passes --verdict-file list to shadow observer and reports REVIEW_EXIT_NATIVE" {
  local args_file="$SANDBOX/shadow-args.txt"
  cat > "$FAKE_BIN/clavain-cli" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
  cat > "$FAKE_BIN/python3" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$@" > "$args_file"
EOF
  chmod +x "$FAKE_BIN/clavain-cli" "$FAKE_BIN/python3"

  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash "$QG_GATE" enforce --bead-id "mk-1" --grounded "test-pass-sha@HEAD" \
      --output-dir "$SANDBOX/out" --verdict-file "$SANDBOX/v1.json" --verdict-file "$SANDBOX/v2.json"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REVIEW_EXIT_NATIVE=exit"* ]]
  for _ in $(seq 1 50); do [[ -f "$args_file" ]] && break; sleep 0.02; done
  [ -f "$args_file" ]
  grep -qx -- '--native' "$args_file"
  grep -qx -- 'exit' "$args_file"
  grep -qx -- "$SANDBOX/v1.json" "$args_file"
  grep -qx -- "$SANDBOX/v2.json" "$args_file"
}
