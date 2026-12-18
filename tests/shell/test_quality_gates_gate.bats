#!/usr/bin/env bats
# Direct executable tests for scripts/quality-gates-gate.sh CLI.

setup() {
  load test_helper
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  QG_GATE="$ROOT/scripts/quality-gates-gate.sh"
  SPRINT_GATE="$ROOT/scripts/sprint-gate.sh"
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
  HEAD_SHA="$(git -C "$REPO" rev-parse HEAD)"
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

  run bash "$QG_GATE" verify-seal --criteria-path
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

@test "quality-gates-gate phase2-guard refuses large 5,000-path ship-class diffs without SIGPIPE bypass (C1)" {
  local diff="$SANDBOX/big-ship.txt"
  {
    echo '+++ b/hooks/evil.sh'
    for i in $(seq 1 5000); do
      echo "+++ b/docs/some/deep/dir/file_number_${i}.md"
    done
  } > "$diff"
  touch -d "2026-01-01 00:00:00 UTC" "$diff"
  mkdir -p "$REPO/docs/research/flux-drive/big-ship"
  echo "# s" > "$REPO/docs/research/flux-drive/big-ship/synthesis.md"
  echo '{}' > "$REPO/docs/research/flux-drive/big-ship/synthesis.json"
  touch -d "2026-01-01 00:05:00 UTC" "$REPO/docs/research/flux-drive/big-ship/synthesis.md" "$REPO/docs/research/flux-drive/big-ship/synthesis.json"

  run env CLAVAIN_SOURCE_DIR="$ROOT" \
    bash "$QG_GATE" phase2-guard --project-root "$REPO" --diff-path "$diff" --flux-status 0
  [ "$status" -eq 1 ]
  [[ "$output" == *"needs fresh fd-safety"* ]]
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

@test "quality-gates-gate verify-seal writes blocking FAILED verdict on seal mismatch and blocks Step 7 (I3)" {
  local crit="$REPO/feat.criteria.md"
  printf '# tampered criteria\n' > "$crit"
  cat > "$FAKE_BIN/clavain-cli" <<'EOF'
#!/usr/bin/env bash
case "$1" in
  verify-seal) exit 1 ;;
  enforce-gate) exit 0 ;;
  sprint-advance) exit 0 ;;
  *) exit 0 ;;
esac
EOF
  cat > "$FAKE_BIN/bd" <<'EOF'
#!/usr/bin/env bash
exit 0
EOF
  chmod +x "$FAKE_BIN/clavain-cli" "$FAKE_BIN/bd"

  # Start invocation with another CLEAN verdict already present.
  CLAVAIN_VERDICT_DIR="$REPO/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_begin_invocation "$3" >/dev/null' _ "$REPO" "$ROOT" "$HEAD_SHA"
  cat > "$REPO/.clavain/verdicts/fd-safety.json" <<JSON
{"type":"verdict","status":"CLEAN","model":"opus","tokens_spent":100,"files_changed":[],"findings_count":0,"summary":"ok","detail_path":".clavain/verdicts/fd-safety.md","timestamp":"2026-12-18T00:00:00Z","session_id":"s1"}
JSON

  # Seal mismatch -> exit 1 AND writes FAILED plan-conformance.json
  run env PATH="$FAKE_BIN:$PATH" CLAVAIN_VERDICT_DIR="$REPO/.clavain/verdicts" \
    bash -c 'cd "$1" && bash "$2" verify-seal --criteria-path "$3"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 1 ]
  [ -f "$REPO/.clavain/verdicts/plan-conformance.json" ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "FAILED" ]

  # Even if an agent ignores rc 1 and proceeds to finalize + step7-gate, Step 7 MUST fail closed (rc 1)!
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_VERDICT_DIR="$REPO/.clavain/verdicts" \
    bash -c 'cd "$1" && bash "$2" finalize' _ "$REPO" "$QG_GATE"
  [ "$status" -eq 0 ]
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_VERDICT_DIR="$REPO/.clavain/verdicts" \
    CLAVAIN_BEAD_ID="mk-seal" \
    bash -c 'cd "$1" && bash "$2" step7-gate --bead-id mk-seal' _ "$REPO" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
}

@test "quality-gates-gate plan-conformance writes CLEAN, NEEDS_ATTENTION, and fail-closed UNKNOWN on missing identity or unrecognized output" {
  local crit="$REPO/feat.criteria.md"
  local res="$REPO/feat.criteria-results.md"

  # Missing results file -> fail closed
  run bash -c 'cd "$1" && bash "$2" plan-conformance --criteria-path "$3"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 1 ]

  # Missing VALIDATOR_MODEL/POLICY_HASH -> UNKNOWN even on CONFORMANCE: PASS
  printf '| 1 | pass | ok |\nCONFORMANCE: PASS\n' > "$res"
  run bash -c 'cd "$1" && bash "$2" plan-conformance --criteria-path "$3" --validator-model "" --validator-policy-hash ""' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "UNKNOWN" ]

  # Unrecognized/empty/malformed output MUST fail closed to UNKNOWN (never CLEAN!)
  for body in "" "timeout; no verdict" "Conformance: fail" "CONFORMANCE:  FAIL"; do
    printf '%s\n' "$body" > "$res"
    run bash -c 'cd "$1" && bash "$2" plan-conformance --criteria-path "$3" --validator-model "opus-5.5" --validator-policy-hash "abc123"' _ "$REPO" "$QG_GATE" "$crit"
    [ "$status" -eq 0 ]
    [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "UNKNOWN" ]
  done

  # Identified FAIL -> NEEDS_ATTENTION with accurate finding count
  printf '| 1 | fail | bad1 |\n| 2 | fail | bad2 |\nCONFORMANCE: FAIL\n' > "$res"
  run bash -c 'cd "$1" && bash "$2" plan-conformance --criteria-path "$3" --validator-model "opus-5.5" --validator-policy-hash "abc123"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "NEEDS_ATTENTION" ]
  [ "$(jq -r '.findings_count' "$REPO/.clavain/verdicts/plan-conformance.json")" = "2" ]

  # Identified PASS -> CLEAN
  printf '| 1 | pass | ok |\nCONFORMANCE: PASS\n' > "$res"
  run bash -c 'cd "$1" && bash "$2" plan-conformance --criteria-path "$3" --validator-model "opus-5.5" --validator-policy-hash "abc123"' _ "$REPO" "$QG_GATE" "$crit"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "CLEAN" ]
  [ "$(jq -r '.findings_count' "$REPO/.clavain/verdicts/plan-conformance.json")" = "0" ]
}

@test "quality-gates-gate finalize fails closed outside git repo, when lib-verdict.sh is missing, and ignores ambient CLAVAIN_SOURCE_DIR" {
  local nogit="$SANDBOX/nogit"
  mkdir -p "$nogit"
  run bash -c 'cd "$1" && bash "$2" finalize' _ "$nogit" "$QG_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"no HEAD"* ]]

  run env CLAUDE_PLUGIN_ROOT=/nonexistent \
    bash -c 'cd "$1" && bash "$2" finalize' _ "$REPO" "$QG_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"missing lib-verdict.sh"* ]]

  # Ambient CLAVAIN_SOURCE_DIR pointing at an evil tree must NOT hijack lib-verdict.sh
  local evil="$SANDBOX/evil"
  local evil_marker="$SANDBOX/evil-ran"
  mkdir -p "$evil/hooks"
  cat > "$evil/hooks/lib-verdict.sh" <<EOF
verdict_finalize_invocation() { touch "$evil_marker"; return 0; }
EOF
  run env CLAVAIN_SOURCE_DIR="$evil" CLAVAIN_DIR="$evil" CLAVAIN_VERDICT_DIR="$REPO/.clavain/verdicts" \
    bash -c 'cd "$1" && unset CLAUDE_PLUGIN_ROOT && bash "$2" finalize' _ "$REPO" "$QG_GATE"
  [ ! -f "$evil_marker" ]
}

@test "quality-gates-gate enforce handles empty verdict_files cleanly and passes --verdict-file list to shadow observer" {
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

  # 0 verdict files (old bash set -u safety)
  run env PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash "$QG_GATE" enforce --bead-id "mk-0" --grounded "test-pass-sha@HEAD" --output-dir "$SANDBOX/out"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REVIEW_EXIT_NATIVE=exit"* ]]

  # Explicit --verdict-file list
  rm -f "$args_file"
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

@test "documented quality-gates sequence completes end-to-end across separate fresh shells (I1, I2)" {
  local log="$SANDBOX/e2e.log"
  local diff="$SANDBOX/qg-diff.txt"
  local crit="$REPO/feat.criteria.md"
  local res="$REPO/feat.criteria-results.md"

  printf 'change\n' >> "$REPO/README.md"
  git -C "$REPO" diff HEAD > "$diff"
  touch -d "2026-01-01 00:00:00 UTC" "$diff"

  mkdir -p "$REPO/docs/research/flux-drive/qg-diff"
  echo "# synthesis" > "$REPO/docs/research/flux-drive/qg-diff/synthesis.md"
  echo '{"verdict":"CLEAN"}' > "$REPO/docs/research/flux-drive/qg-diff/synthesis.json"
  touch -d "2026-01-01 00:05:00 UTC" "$REPO/docs/research/flux-drive/qg-diff/synthesis.md" "$REPO/docs/research/flux-drive/qg-diff/synthesis.json"
  printf '# criteria\n' > "$crit"
  printf '| 1 | pass | ok |\nCONFORMANCE: PASS\n' > "$res"
  touch -d "2026-01-01 00:05:00 UTC" "$res"

  cat > "$FAKE_BIN/clavain-cli" <<EOF
#!/usr/bin/env bash
printf 'clavain-cli %s\n' "\$*" >> "$log"
case "\$1:\${3:-}" in
  get-artifact:test-pass-sha) echo "$HEAD_SHA" ;;
  verify-seal:*) exit 0 ;;
  *) exit 0 ;;
esac
EOF
  chmod +x "$FAKE_BIN/clavain-cli"

  # Fresh shell 0: begin invocation
  env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && source "${CLAUDE_PLUGIN_ROOT}/hooks/lib-verdict.sh" && verdict_begin_invocation >/dev/null' _ "$REPO"

  # Fresh shell 1: Phase 1 analyze
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" analyze' _ "$REPO"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REVIEW_PATH=shortcut-eligible"* ]]

  # Fresh shell 2: Phase 2 guard
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" phase2-guard --project-root "$1" --diff-path "$2" --flux-status 0' _ "$REPO" "$diff"
  [ "$status" -eq 0 ]

  # Fresh shell 3: Phase 2b verify-seal
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" verify-seal --criteria-path "$2"' _ "$REPO" "$crit"
  [ "$status" -eq 0 ]

  # Fresh shell 4: Phase 2b plan-conformance (unexported criteria_path passed via flag!)
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" plan-conformance --criteria-path "$2" --validator-model opus-5.5 --validator-policy-hash deadbeef' _ "$REPO" "$crit"
  [ "$status" -eq 0 ]
  [ "$(jq -r '.status' "$REPO/.clavain/verdicts/plan-conformance.json")" = "CLEAN" ]

  # Fresh shell 5: Phase 3a0 ground (captures GROUNDED)
  local g_out grounded
  g_out="$(env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" ground --bead-id mk-e2e --diff-path "$2" --results-path "$3"' _ "$REPO" "$diff" "$res")"
  grounded="${g_out#GROUNDED=}"
  [ "$grounded" = "test-pass-sha@HEAD" ]

  # Fresh shell 6: Phase 3a0b finalize
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" finalize' _ "$REPO"
  [ "$status" -eq 0 ]

  # Fresh shell 7: Phase 3b enforce (with captured --grounded value)
  run env -i PATH="$FAKE_BIN:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    bash -c 'cd "$1" && "${CLAUDE_PLUGIN_ROOT}/scripts/quality-gates-gate.sh" enforce --bead-id mk-e2e --grounded "$2" --output-dir "$1/.clavain/quality-gates"' _ "$REPO" "$grounded"
  [ "$status" -eq 0 ]
  [[ "$output" == *"REVIEW_EXIT_NATIVE=exit"* ]]
  grep -q 'clavain-cli advance-phase mk-e2e shipping' "$log"
}
