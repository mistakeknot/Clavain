#!/usr/bin/env bats
# Regression tests for tri-state fail-closed verdict gate evaluation,
# verdict_write commit provenance, populated-dir set -e safety,
# Step 7 gate/vetting execution semantics, and gate_populate_vetting.

bats_require_minimum_version 1.5.0

setup() {
  T="$(mktemp -d)"
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  export CLAVAIN_VERDICT_DIR="$T/verdicts"
}

teardown() {
  rm -rf "$T"
}

write_verdict() {
  local name="$1" content="$2"
  mkdir -p "$CLAVAIN_VERDICT_DIR"
  printf '%s\n' "$content" > "$CLAVAIN_VERDICT_DIR/${name}.json"
}

@test "missing verdict dir returns exit 3 UNVERIFIABLE (never 0)" {
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 3 ]
  [[ "$output" == *"UNVERIFIABLE"* ]]
}

@test "empty verdict dir returns exit 3 UNVERIFIABLE (never 0)" {
  mkdir -p "$CLAVAIN_VERDICT_DIR"
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 3 ]
  [[ "$output" == *"UNVERIFIABLE"* ]]
}

@test "populated verdict dir does not abort set -e callers and COMPLETE passes" {
  write_verdict "fd-safety" '{"status":"CLEAN","model":"opus","summary":"ok","findings_count":0}'
  write_verdict "fd-impl"   '{"status":"COMPLETE","model":"astra","summary":"done","findings_count":0}'
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_parse_all
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 0 ]
  [[ "$output" == *"CLEAN"* ]]
  [[ "$output" == *"COMPLETE"* ]]
  [[ "$output" == *"PASS: 2/2"* ]]
}

@test "blocking statuses and UNKNOWN/PARSE_ERROR counts are surfaced" {
  for st in NEEDS_ATTENTION ERROR BLOCKED FAILED PARTIAL WEIRD_STATUS; do
    rm -rf "$CLAVAIN_VERDICT_DIR"
    write_verdict "fd-good" '{"status":"CLEAN","model":"opus","summary":"ok","findings_count":0}'
    write_verdict "fd-bad"  "{\"status\":\"${st}\",\"model\":\"astra\",\"summary\":\"issue\",\"findings_count\":0}"
    run bash -euo pipefail -c '
      source "$1/hooks/lib-verdict.sh"
      verdict_parse_all >/dev/null
      verdict_evaluate_gate
    ' _ "$ROOT"
    [ "$status" -eq 1 ]
    [[ "$output" == *"BLOCKED:"* ]]
  done

  rm -rf "$CLAVAIN_VERDICT_DIR"
  write_verdict "fd-unk" '{"status":"WEIRD_STATUS","summary":"odd"}'
  write_verdict "fd-err" '{not-json'
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_count_by_status
  ' _ "$ROOT"
  [ "$status" -eq 0 ]
  [[ "$output" == *"1 UNKNOWN"* ]]
  [[ "$output" == *"1 PARSE_ERROR"* ]]
}

@test "malformed JSON, bad findings_count types, valid/broken symlinks, and symlinked dir fail closed" {
  for bad in \
    '{not-json' \
    '[]' \
    '{"summary":"no status"}' \
    '{"status":"","summary":"blank"}' \
    '{"status":"CLEAN","findings_count":1}' \
    '{"status":"CLEAN","findings_count":"bad"}' \
    '{"status":"CLEAN","findings_count":false}' \
    '{"status":"CLEAN","findings_count":null}' \
    '{"status":"CLEAN","findings_count":0.5}' \
    '{"status":"CLEAN","findings_count":-1}' \
    '{"status":"CLEAN","findings_count":0,"git_sha":123}' \
    '{"status":"CLEAN","findings_count":0,"git_sha":"aaaaaaa1","head_sha":"bbbbbbb2"}'
  do
    rm -rf "$CLAVAIN_VERDICT_DIR"
    write_verdict "fd-bad" "$bad"
    run bash -euo pipefail -c '
      source "$1/hooks/lib-verdict.sh"
      verdict_evaluate_gate
    ' _ "$ROOT"
    [ "$status" -eq 1 ]
    [[ "$output" == *"BLOCKED:"* ]]
  done

  # Regular symlink verdict file rejected
  rm -rf "$CLAVAIN_VERDICT_DIR"
  mkdir -p "$CLAVAIN_VERDICT_DIR"
  printf '{"status":"CLEAN","findings_count":0}\n' > "$T/outside.json"
  ln -s "$T/outside.json" "$CLAVAIN_VERDICT_DIR/fd-link.json"
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 1 ]
  [[ "$output" == *"BLOCKED:"* ]]

  # Dangling/broken symlink alone and alongside a valid CLEAN file MUST block (exit 1)
  rm -rf "$CLAVAIN_VERDICT_DIR"
  mkdir -p "$CLAVAIN_VERDICT_DIR"
  ln -s "$T/does-not-exist.json" "$CLAVAIN_VERDICT_DIR/fd-dangling.json"
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 1 ]
  [[ "$output" == *"BLOCKED:"* ]]

  write_verdict "fd-clean" '{"status":"CLEAN","findings_count":0}'
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 1 ]
  [[ "$output" == *"BLOCKED:"* ]]

  # Symlinked verdict directory rejected with exit 3 UNVERIFIABLE
  rm -rf "$CLAVAIN_VERDICT_DIR"
  mkdir -p "$T/real_verdicts"
  printf '{"status":"CLEAN","findings_count":0}\n' > "$T/real_verdicts/fd-safety.json"
  ln -s "$T/real_verdicts" "$CLAVAIN_VERDICT_DIR"
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate
  ' _ "$ROOT"
  [ "$status" -eq 3 ]
  [[ "$output" == *"UNVERIFIABLE"* ]]
}

@test "verdict_write records git_sha and --expected-sha requires matching commit provenance" {
  mkdir -p "$T/repo"
  git -C "$T/repo" init -q -b main
  git -C "$T/repo" config user.name "Test"
  git -C "$T/repo" config user.email "test@example.invalid"
  printf 'a\n' > "$T/repo/file.txt"
  git -C "$T/repo" add file.txt
  git -C "$T/repo" commit -q -m "c1"
  sha1="$(git -C "$T/repo" rev-parse HEAD)"

  # verdict_write records current HEAD into git_sha
  run bash -euo pipefail -c '
    cd "$2"
    source "$1/hooks/lib-verdict.sh"
    verdict_write "fd-safety" "verdict" "CLEAN" "opus" "clean pass"
    verdict_evaluate_gate --expected-sha="$3"
  ' _ "$ROOT" "$T/repo" "$sha1"
  [ "$status" -eq 0 ]
  [[ "$output" == *"PASS:"* ]]

  # Advancing commit makes the earlier verdict STALE (exit 1)
  printf 'b\n' > "$T/repo/file.txt"
  git -C "$T/repo" add file.txt
  git -C "$T/repo" commit -q -m "c2"
  sha2="$(git -C "$T/repo" rev-parse HEAD)"

  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate --expected-sha="$2"
  ' _ "$ROOT" "$sha2"
  [ "$status" -eq 1 ]
  [[ "$output" == *"1 stale"* ]]

  # SHA-less verdict under --expected-sha returns exit 3 UNVERIFIABLE
  rm -rf "$CLAVAIN_VERDICT_DIR"
  write_verdict "fd-nosha" '{"status":"CLEAN","findings_count":0}'
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate --expected-sha="$2"
  ' _ "$ROOT" "$sha2"
  [ "$status" -eq 3 ]
  [[ "$output" == *"missing_sha"* ]]

  # Bare --expected-sha without value fails closed with exit 3
  run bash -euo pipefail -c '
    source "$1/hooks/lib-verdict.sh"
    verdict_evaluate_gate --expected-sha
  ' _ "$ROOT"
  [ "$status" -eq 3 ]
  [[ "$output" == *"UNVERIFIABLE"* ]]
}

@test "gate_populate_vetting rejects empty, zero, octal-leading, non-numeric, or SHA-less stamps" {
  mkdir -p "$T/bin"
  cat > "$T/bin/bd" <<'EOF'
#!/usr/bin/env bash
if [[ "$1" == "state" ]]; then
  case "$3" in
    vetted_at)  printf '%s\n' "${FAKE_VETTED_AT:-}" ;;
    vetted_sha) printf '%s\n' "${FAKE_VETTED_SHA:-}" ;;
    tests_passed) printf '%s\n' "${FAKE_TESTS_PASSED:-}" ;;
    sprint_or_work_flow) printf '%s\n' "${FAKE_SPRINT:-}" ;;
  esac
  exit 0
fi
EOF
  chmod +x "$T/bin/bd"

  for case_spec in \
    "|1234567890abcdef" \
    "1766000000|" \
    "1766000000|not-hex" \
    "0|1234567890abcdef" \
    "08|1234567890abcdef" \
    "not-a-timestamp|1234567890abcdef"
  do
    IFS='|' read -r vat vsha <<< "$case_spec"
    run env PATH="$T/bin:$PATH" FAKE_VETTED_AT="$vat" FAKE_VETTED_SHA="$vsha" bash -euo pipefail -c '
      unset CLAVAIN_VETTED_AT CLAVAIN_VETTED_SHA CLAVAIN_TESTS_PASSED CLAVAIN_SPRINT_OR_WORK
      source "$1/scripts/gates/_common.sh"
      gate_populate_vetting bead-1
      printf "AT=%s SHA=%s\n" "${CLAVAIN_VETTED_AT:-}" "${CLAVAIN_VETTED_SHA:-}"
    ' _ "$ROOT"
    [ "$status" -eq 0 ]
    [ "$output" = "AT= SHA=" ]
  done

  run env PATH="$T/bin:$PATH" FAKE_VETTED_AT="1766000000" FAKE_VETTED_SHA="1234567890abcdef" FAKE_TESTS_PASSED="true" FAKE_SPRINT="true" bash -euo pipefail -c '
    unset CLAVAIN_VETTED_AT CLAVAIN_VETTED_SHA CLAVAIN_TESTS_PASSED CLAVAIN_SPRINT_OR_WORK
    source "$1/scripts/gates/_common.sh"
    gate_populate_vetting bead-1
    printf "AT=%s SHA=%s TP=%s SW=%s\n" "${CLAVAIN_VETTED_AT:-}" "${CLAVAIN_VETTED_SHA:-}" "${CLAVAIN_TESTS_PASSED:-}" "${CLAVAIN_SPRINT_OR_WORK:-}"
  ' _ "$ROOT"
  [ "$status" -eq 0 ]
  [ "$output" = "AT=1766000000 SHA=1234567890abcdef TP=1 SW=1" ]
}

@test "sprint.md Step 7 forbids || echo 0 fallback and executes fail-closed with stateful fakes" {
  # Strictly assert absence of prohibited fallback in both sprint.md and sprint-gate.sh
  run grep -qE 'NEEDS_ATTENTION.*\|\|[[:space:]]*echo[[:space:]]+0' "$ROOT/commands/sprint.md" "$ROOT/scripts/sprint-gate.sh"
  [ "$status" -eq 1 ]

  # Verify commands delegate to the executable gate scripts in exact Phase 3 order: 3a0 < 3a0b < 3a < 3b.
  python3 - "$ROOT/commands/sprint.md" "$ROOT/commands/quality-gates.md" <<'PY'
import sys
sprint_text = open(sys.argv[1], encoding="utf-8").read()
qg_text = open(sys.argv[2], encoding="utf-8").read()
assert "scripts/sprint-gate.sh" in sprint_text and "step7-gate" in sprint_text
assert "scripts/quality-gates-gate.sh" in qg_text
assert "plan-conformance" in qg_text and "ground" in qg_text and "finalize" in qg_text
h_3a0 = qg_text.index("### 3a0:")
h_3a0b = qg_text.index("### 3a0b:")
h_3a = qg_text.index("### 3a:")
h_3b = qg_text.index("### 3b:")
g_pos = qg_text.index("ground", h_3a0)
f_pos = qg_text.index("finalize", h_3a0b)
assert h_3a0 < g_pos < h_3a0b < f_pos < h_3a < h_3b, (
    f"unexpected section order: 3a0={h_3a0} g={g_pos} 3a0b={h_3a0b} f={f_pos} 3a={h_3a} 3b={h_3b}"
)
PY

  local SPRINT_GATE="$ROOT/scripts/sprint-gate.sh"
  local QG_GATE="$ROOT/scripts/quality-gates-gate.sh"
  [ -x "$SPRINT_GATE" ]
  [ -x "$QG_GATE" ]

  # Set up a real disposable git repo + stateful fake bd and clavain-cli
  mkdir -p "$T/repo" "$T/bin"
  git -C "$T/repo" init -q -b main
  git -C "$T/repo" config user.name "Test"
  git -C "$T/repo" config user.email "test@example.invalid"
  printf 'hello\n' > "$T/repo/a.txt"
  git -C "$T/repo" add a.txt
  git -C "$T/repo" commit -q -m "init"
  sha="$(git -C "$T/repo" rev-parse HEAD)"

  cat > "$T/bin/clavain-cli" <<'EOF'
#!/usr/bin/env bash
printf 'clavain-cli %s\n' "$*" >> "$FAKE_LOG"
case "${1:-}" in
  enforce-gate)   exit "${FAKE_GATE_RC:-0}" ;;
  sprint-advance) exit "${FAKE_ADV_RC:-0}" ;;
  get-artifact)
    if [[ "${3:-}" == "test-pass-sha" && -n "${FAKE_TEST_PASS_SHA:-}" ]]; then
      printf '%s\n' "$FAKE_TEST_PASS_SHA"
      exit 0
    fi
    exit 1
    ;;
esac
exit 0
EOF
  cat > "$T/bin/bd" <<'EOF'
#!/usr/bin/env bash
printf 'bd %s\n' "$*" >> "$FAKE_LOG"
if [[ "${1:-}" == "set-state" ]]; then
  kv="${3:-}"
  k="${kv%%=*}"
  v="${kv#*=}"
  if [[ -n "${FAKE_BD_FAIL_CLEAR:-}" && -z "$v" ]]; then
    exit 1
  fi
  if [[ -n "${FAKE_BD_FAIL_KEY:-}" && "$k" == "$FAKE_BD_FAIL_KEY" && -n "$v" ]]; then
    exit 1
  fi
  printf '%s' "$v" > "$FAKE_STATE_DIR/$k"
fi
exit 0
EOF
  chmod +x "$T/bin/clavain-cli" "$T/bin/bd"

  # Helper: simulate a realistic quality-gates invocation producing BOTH an
  # intersynth-shaped SHA-less verdict AND the real plan-conformance.json block,
  # finalized via the REAL extracted Phase 3a0 block from commands/quality-gates.md.
  run_real_quality_gates() {
    local repo_dir="$1"
    local cur_sha
    cur_sha="$(git -C "$repo_dir" rev-parse HEAD)"
    export CLAVAIN_VERDICT_DIR="$repo_dir/.clavain/verdicts"
    PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" FAKE_LOG="$T/qg.log" \
      FAKE_TEST_PASS_SHA="$cur_sha" CLAVAIN_BEAD_ID="bead-step7" \
      bash -euo pipefail -c '
      cd "$2"
      source "$1/hooks/lib-verdict.sh"
      verdict_begin_invocation "$3" >/dev/null
      # 1. Intersynth-shaped verdict (no git_sha written by external plugin)
      cat > "$CLAVAIN_VERDICT_DIR/fd-safety.json" <<JSON
{"type":"verdict","status":"CLEAN","model":"opus","tokens_spent":100,"files_changed":[],"findings_count":0,"summary":"ok","detail_path":".clavain/verdicts/fd-safety.md","timestamp":"2026-12-18T00:00:00Z","session_id":"s1"}
JSON
      # 2. Real plan-conformance producer via scripts/quality-gates-gate.sh
      printf "| 1 | pass | verified |\nCONFORMANCE: PASS\n" > "$2/test.criteria-results.md"
      criteria_path="$2/test.criteria.md" \
        VALIDATOR_MODEL="opus-5.5" VALIDATOR_POLICY_HASH="deadbeef" CLAVAIN_BEAD_ID="bead-step7" \
        bash "$4" plan-conformance
      # 3. Real Phase 3a0 grounding + Phase 3a0b finalizer via scripts/quality-gates-gate.sh
      DIFF_PATH="$2/a.txt" results_path="$2/test.criteria-results.md" bash "$4" ground
      bash "$4" finalize
    ' _ "$ROOT" "$repo_dir" "$cur_sha" "$QG_GATE"
  }

  # Case A: gate blocked -> MUST NOT advance, MUST clear Step-6 stamp, MUST exit 1
  run_real_quality_gates "$T/repo"
  mkdir -p "$T/stateA"
  printf '1766000000' > "$T/stateA/vetted_at"
  printf '%s' "$sha" > "$T/stateA/vetted_sha"
  : > "$T/logA"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logA" FAKE_STATE_DIR="$T/stateA" FAKE_GATE_RC=1 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  [ "$(cat "$T/stateA/vetted_at")" = "" ]
  [ "$(cat "$T/stateA/vetted_sha")" = "" ]
  run grep -q "sprint-advance" "$T/logA"
  [ "$status" -eq 1 ]

  # Case B: gate blocked AND bd clear fails -> MUST exit non-zero (never mask clear failure)
  mkdir -p "$T/stateB"
  printf '1766000000' > "$T/stateB/vetted_at"
  printf '%s' "$sha" > "$T/stateB/vetted_sha"
  : > "$T/logB"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logB" FAKE_STATE_DIR="$T/stateB" FAKE_GATE_RC=1 FAKE_BD_FAIL_CLEAR=1 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"failed to clear vetting stamp"* ]]

  # Case C: gate pass + sprint-advance fails -> MUST clear stamp and exit non-zero
  run_real_quality_gates "$T/repo"
  mkdir -p "$T/stateC"
  printf '1766000000' > "$T/stateC/vetted_at"
  printf '%s' "$sha" > "$T/stateC/vetted_sha"
  : > "$T/logC"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logC" FAKE_STATE_DIR="$T/stateC" FAKE_GATE_RC=0 FAKE_ADV_RC=2 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 2 ]
  [ "$(cat "$T/stateC/vetted_at")" = "" ]
  [ "$(cat "$T/stateC/vetted_sha")" = "" ]

  # Case D: REAL intersynth + plan-conformance producers finalized -> Step 7 passes (exit 0), advances & stamps!
  run_real_quality_gates "$T/repo"
  mkdir -p "$T/stateD"
  : > "$T/logD"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logD" FAKE_STATE_DIR="$T/stateD" FAKE_GATE_RC=0 FAKE_ADV_RC=0 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 0 ]
  [ "$(cat "$T/stateD/vetted_sha")" = "$sha" ]
  [[ "$(cat "$T/stateD/vetted_at")" =~ ^[1-9][0-9]+$ ]]

  # Case E (C3a): Second Step 7 invocation at the SAME HEAD with NO new review MUST exit 3 (consumed), NO advance, stamp cleared!
  mkdir -p "$T/stateE"
  printf '1766000000' > "$T/stateE/vetted_at"
  printf '%s' "$sha" > "$T/stateE/vetted_sha"
  : > "$T/logE"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logE" FAKE_STATE_DIR="$T/stateE" FAKE_GATE_RC=0 FAKE_ADV_RC=0 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 3 ]
  [[ "$output" == *"already consumed"* ]]
  [ "$(cat "$T/stateE/vetted_at")" = "" ]
  [ "$(cat "$T/stateE/vetted_sha")" = "" ]
  run grep -q "sprint-advance" "$T/logE"
  [ "$status" -eq 1 ]

  # Case E2 (C3a): Re-running standalone Phase 3a0 + 3a0b after a consumed invocation
  # MUST succeed at 3a0 grounding and fail closed specifically at 3a0b without reissuing
  # consumed evidence, and Step 7 still rejects!
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" FAKE_LOG="$T/logE2" \
    FAKE_TEST_PASS_SHA="$sha" DIFF_PATH="$T/repo/a.txt" results_path="$T/repo/test.criteria-results.md" \
    bash -c 'cd "$1" && bash "$2" ground' _ "$T/repo" "$QG_GATE"
  [ "$status" -eq 0 ]
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" FAKE_LOG="$T/logE2" \
    bash -c 'cd "$1" && bash "$2" finalize' _ "$T/repo" "$QG_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"Gate FAILS CLOSED"* ]]
  mkdir -p "$T/stateE2"
  : > "$T/logE2s7"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logE2s7" FAKE_STATE_DIR="$T/stateE2" FAKE_GATE_RC=0 FAKE_ADV_RC=0 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 3 ]
  run grep -q "sprint-advance" "$T/logE2s7"
  [ "$status" -eq 1 ]

  # Case E3 (C3-B3-1 / C3a): verdict_finalize_invocation with NO marker, malformed marker,
  # OR duplicated multi-object JSON stream in .invocation MUST fail closed (exit 3) without rebinding!
  rm -f "$T/repo/.clavain/verdicts/.invocation"
  run env CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_finalize_invocation "$3"' _ "$T/repo" "$ROOT" "$sha"
  [ "$status" -eq 3 ]
  printf 'not-json\n' > "$T/repo/.clavain/verdicts/.invocation"
  run env CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_finalize_invocation "$3"' _ "$T/repo" "$ROOT" "$sha"
  [ "$status" -eq 3 ]
  # Duplicated begin object in .invocation MUST fail closed and leave verdict unbound
  CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_begin_invocation "$3" >/dev/null' _ "$T/repo" "$ROOT" "$sha"
  cat > "$T/repo/.clavain/verdicts/fd-safety.json" <<JSON
{"type":"verdict","status":"CLEAN","model":"opus","tokens_spent":100,"files_changed":[],"findings_count":0,"summary":"ok","detail_path":".clavain/verdicts/fd-safety.md","timestamp":"2026-12-18T00:00:00Z","session_id":"s1"}
JSON
  cat "$T/repo/.clavain/verdicts/.invocation" "$T/repo/.clavain/verdicts/.invocation" > "$T/repo/.clavain/verdicts/.invocation.dup"
  mv "$T/repo/.clavain/verdicts/.invocation.dup" "$T/repo/.clavain/verdicts/.invocation"
  run env CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_finalize_invocation "$3"' _ "$T/repo" "$ROOT" "$sha"
  [ "$status" -eq 3 ]
  run grep -q '"invocation_id"' "$T/repo/.clavain/verdicts/fd-safety.json"
  [ "$status" -eq 1 ]
  run env CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_evaluate_gate --expected-sha="$3" --consume-invocation' _ "$T/repo" "$ROOT" "$sha"
  [ "$status" -eq 3 ]

  # Case E4 (C3a): Dropping a verdict file after finalization makes the set incomplete -> Step 7 exits 3, NO advance!
  run_real_quality_gates "$T/repo"
  rm -f "$T/repo/.clavain/verdicts/plan-conformance.json"
  mkdir -p "$T/stateE4"
  printf '1766000000' > "$T/stateE4/vetted_at"
  printf '%s' "$sha" > "$T/stateE4/vetted_sha"
  : > "$T/logE4"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logE4" FAKE_STATE_DIR="$T/stateE4" FAKE_GATE_RC=0 FAKE_ADV_RC=0 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 3 ]
  [[ "$output" == *"differs from finalized invocation manifest"* ]]
  [ "$(cat "$T/stateE4/vetted_at")" = "" ]
  [ "$(cat "$T/stateE4/vetted_sha")" = "" ]
  run grep -q "sprint-advance" "$T/logE4"
  [ "$status" -eq 1 ]

  # Case F: New commit after a finalized clean invocation -> Step 7 returns exit 1 (stale), NO advance, stamp cleared!
  run_real_quality_gates "$T/repo"
  printf 'world\n' > "$T/repo/a.txt"
  git -C "$T/repo" add a.txt
  git -C "$T/repo" commit -q -m "post-review fixup"
  mkdir -p "$T/stateF"
  printf '1766000000' > "$T/stateF/vetted_at"
  printf '%s' "$sha" > "$T/stateF/vetted_sha"
  : > "$T/logF"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logF" FAKE_STATE_DIR="$T/stateF" FAKE_GATE_RC=0 FAKE_ADV_RC=0 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 1 ]
  [ "$(cat "$T/stateF/vetted_at")" = "" ]
  [ "$(cat "$T/stateF/vetted_sha")" = "" ]
  run grep -q "sprint-advance" "$T/logF"
  [ "$status" -eq 1 ]

  # Case G (C3-B4-1): HEAD drift mid-review (begin at SHA1, commit SHA2, finalize at SHA2) -> finalize exits 1, Step 7 exits 3!
  local sha_before sha_after
  sha_before="$(git -C "$T/repo" rev-parse HEAD)"
  CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_begin_invocation "$3" >/dev/null' _ "$T/repo" "$ROOT" "$sha_before"
  cat > "$T/repo/.clavain/verdicts/fd-safety.json" <<JSON
{"type":"verdict","status":"CLEAN","model":"opus","tokens_spent":100,"files_changed":[],"findings_count":0,"summary":"ok","detail_path":".clavain/verdicts/fd-safety.md","timestamp":"2026-12-18T00:00:00Z","session_id":"s1"}
JSON
  printf 'drift\n' > "$T/repo/a.txt"
  git -C "$T/repo" add a.txt
  git -C "$T/repo" commit -q -m "mid-review drift"
  sha_after="$(git -C "$T/repo" rev-parse HEAD)"
  # Separate-shell Phase 3a0b with a stale inherited HEAD_SHA=$sha_before MUST ignore
  # the inherited env var, resolve live HEAD ($sha_after), fail closed (exit 1), and
  # leave .invocation unfinalized and fd-safety.json unbound.
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" HEAD_SHA="$sha_before" \
    bash -c 'cd "$1" && bash "$2" finalize' _ "$T/repo" "$QG_GATE"
  [ "$status" -eq 1 ]
  [[ "$output" == *"Gate FAILS CLOSED"* ]]
  [ "$(jq -r '.finalized' "$T/repo/.clavain/verdicts/.invocation")" = "false" ]
  [ "$(jq -r '.git_sha // ""' "$T/repo/.clavain/verdicts/fd-safety.json")" = "" ]
  [ "$(jq -r '.invocation_id // ""' "$T/repo/.clavain/verdicts/fd-safety.json")" = "" ]
  run env CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    bash -c 'cd "$1" && source "$2/hooks/lib-verdict.sh" && verdict_finalize_invocation "$3"' _ "$T/repo" "$ROOT" "$sha_after"
  [ "$status" -eq 1 ]
  mkdir -p "$T/stateG"
  : > "$T/logG"
  run env PATH="$T/bin:$PATH" CLAUDE_PLUGIN_ROOT="$ROOT" CLAVAIN_BEAD_ID="bead-step7" \
    CLAVAIN_VERDICT_DIR="$T/repo/.clavain/verdicts" \
    FAKE_LOG="$T/logG" FAKE_STATE_DIR="$T/stateG" FAKE_GATE_RC=0 FAKE_ADV_RC=0 \
    bash -c 'cd "$1" && bash "$2" step7-gate' _ "$T/repo" "$SPRINT_GATE"
  [ "$status" -eq 3 ]
  run grep -q "sprint-advance" "$T/logG"
  [ "$status" -eq 1 ]
}
