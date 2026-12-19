#!/usr/bin/env bash
# Opt-in Skaffen local-SLM / 1-strike cascade adapter acceptance suite.
# All execution checks use a fake stub binary; no live models or cloud calls.
set -euo pipefail

unset CLAVAIN_ROUTING_POLICY CLAVAIN_DECISION_CONTEXT CLAVAIN_POLICY_PROFILE CLAVAIN_SELECTED_ROOT
unset SKAFFEN_BIN SKAFFEN_PROVIDER SKAFFEN_LOCAL_BASE_URL SKAFFEN_LOCAL_MODEL SKAFFEN_LOCAL_API_KEY
unset SKAFFEN_FRONTIER_PROVIDER SKAFFEN_FRONTIER_BASE_URL SKAFFEN_FRONTIER_API_KEY SKAFFEN_FRONTIER_MODEL
unset SKAFFEN_MAX_TURNS SKAFFEN_TEMPERATURE SKAFFEN_EXPORT_AUTOFA SKAFFEN_SESSION

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
cd "$ROOT"

WORK_ROOT="$(cd "$(mktemp -d)" && pwd -P)"
trap 'rm -rf "$WORK_ROOT"' EXIT
git init -q "$WORK_ROOT"

fail() {
  echo "FAIL: $1" >&2
  exit 1
}

contains() {
  local haystack="$1" needle="$2"
  [[ "$haystack" == *"$needle"* ]] || fail "expected output to contain '$needle', got: $haystack"
}

not_contains() {
  local haystack="$1" needle="$2"
  [[ "$haystack" != *"$needle"* ]] || fail "expected output NOT to contain '$needle', got: $haystack"
}

# 1. Host adapter registration, shadow config, and contract rendering
python3 - <<'PY'
import json, yaml
hosts = json.loads(open("config/host-adapters.json").read())
assert "skaffen" in hosts, "skaffen missing from config/host-adapters.json"
assert hosts["skaffen"]["dispatch"] == "scripts/dispatch.sh"
sk = json.loads(open("config/skaffen-adapter.json").read())
assert sk["mode"] == "shadow"
assert sk["provider"] == "local-openai"
assert sk["frontier_provider"] in ("anthropic", "openai")
# Existing routing policy: local_models defaults to off (opt-in shadow via
# INTERFERE_ROUTING_MODE=shadow); executor_routing stays unchanged.
cfg = yaml.safe_load(open("config/routing.yaml"))
assert cfg["local_models"]["mode"] == "off"
assert cfg["executor_routing"]["classes"]["tagging"] == ["kimi", "codex"]
assert cfg["executor_routing"]["classes"]["reasoning"] == ["codex"]
assert cfg["executor_routing"]["default"] == ["codex"]
PY

rendered="$(python3 scripts/sync-agent-instructions.py --source "$ROOT" --host skaffen --render)"
contains "$rendered" "Host: skaffen;"
contains "$rendered" "local-cascade"

# 2. --to auto must NEVER select skaffen unasked (even if TMPDIR contains "skaffen" or routing config lists skaffen)
SKAFFEN_NAMED_WORK="$WORK_ROOT/skaffen-path-check"
mkdir -p "$SKAFFEN_NAMED_WORK"
git init -q "$SKAFFEN_NAMED_WORK"
SHADOW_LOG="$WORK_ROOT/auto-shadow.log"
auto_tag="$(CLAVAIN_EXECUTOR_SHADOW_LOG="$SHADOW_LOG" bash scripts/dispatch.sh --dry-run --to auto --class tagging -C "$SKAFFEN_NAMED_WORK" "hi" 2>&1)"
auto_reason="$(CLAVAIN_EXECUTOR_SHADOW_LOG="$SHADOW_LOG" bash scripts/dispatch.sh --dry-run --to auto --class reasoning -C "$SKAFFEN_NAMED_WORK" "hi" 2>&1)"
contains "$auto_tag" "kimi"
contains "$auto_reason" "codex exec"
python3 - "$SHADOW_LOG" <<'PY'
import json, sys
rows = [json.loads(line) for line in open(sys.argv[1], encoding="utf-8") if line.strip()]
assert len(rows) == 2, f"expected 2 shadow log rows, got {len(rows)}: {rows}"
assert rows[0]["class"] == "tagging" and rows[0]["chosen"] == "kimi", rows[0]
assert rows[1]["class"] == "reasoning" and rows[1]["chosen"] == "codex", rows[1]
assert all(r.get("chosen") != "skaffen" for r in rows), rows
PY

AUTO_SKAFFEN_CFG="$WORK_ROOT/auto-skaffen-routing.yaml"
cat > "$AUTO_SKAFFEN_CFG" <<'YAML'
executor_routing:
  mode: enforce
  classes:
    tagging: [skaffen]
  default: [skaffen]
YAML
AUTO_MARKER="$WORK_ROOT/auto-skaffen-launched"
AUTO_STUB="$WORK_ROOT/auto-skaffen-stub"
cat > "$AUTO_STUB" <<SH
#!/usr/bin/env bash
touch "$AUTO_MARKER"
SH
chmod +x "$AUTO_STUB"
for cls in tagging unmapped; do
  if CLAVAIN_ROUTING_CONFIG="$AUTO_SKAFFEN_CFG" SKAFFEN_BIN="$AUTO_STUB" SKAFFEN_LOCAL_MODEL=slm \
      bash scripts/dispatch.sh --to auto --class "$cls" -C "$WORK_ROOT" "hi" >/dev/null 2>&1; then
    fail "expected --to auto --class $cls with skaffen-only order to fail closed"
  fi
done
[[ ! -e "$AUTO_MARKER" ]] || fail "--to auto launched skaffen stub"

# 3. Dry-run defaults (sourced from config/skaffen-adapter.json) and overrides
dry="$(bash scripts/dispatch.sh --dry-run --to skaffen -m Qwen4-35B -C "$WORK_ROOT" "hello" 2>&1)"
contains "$dry" "--mode print"
contains "$dry" "--provider local-openai"
contains "$dry" "--local-base-url http://127.0.0.1:8421"
contains "$dry" "--local-model Qwen4-35B"
contains "$dry" "--temperature 0"
contains "$dry" "--max-turns 8"
not_contains "$dry" "--plan-mode"

dry_ro="$(SKAFFEN_TEMPERATURE=0.2 SKAFFEN_MAX_TURNS=6 bash scripts/dispatch.sh --dry-run --to skaffen -s read-only -m Qwen4-35B -C "$WORK_ROOT" "hello" 2>&1)"
contains "$dry_ro" "--plan-mode"
contains "$dry_ro" "--temperature 0.2"
contains "$dry_ro" "--max-turns 6"

# 3b. Config parsing: sparse JSON preserves empty fields; malformed/wrong-type/off/enforce fail closed
SPARSE_CFG="$WORK_ROOT/sparse.json"
printf '{"max_turns":5}\n' > "$SPARSE_CFG"
dry_sparse="$(CLAVAIN_SKAFFEN_CONFIG="$SPARSE_CFG" bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" 2>&1)"
contains "$dry_sparse" "--max-turns 5"
not_contains "$dry_sparse" "--temperature"

for bad_json in '{"mode":"off"}' '{"mode":"enforce"}' '{"mode":false}' '{"mode":null}' '{"max_turns":null}' '{"temperature":null}' '{} trailing' '[]' '{"max_turns":true}'; do
  BAD_CFG="$WORK_ROOT/bad.json"
  printf '%s\n' "$bad_json" > "$BAD_CFG"
  if CLAVAIN_SKAFFEN_CONFIG="$BAD_CFG" bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
    fail "expected bad config $bad_json to fail closed"
  fi
done

# 3c. Reject credential-bearing, malformed-authority, control-char, empty-port,
# and query/fragment URLs without echoing markers on stdout or stderr or launching the stub.
URL_MARKER="URL-CRED-MARKER-987"
URL_LAUNCH_MARKER="$WORK_ROOT/url-stub-launched"
URL_STUB="$WORK_ROOT/url-stub"
cat > "$URL_STUB" <<SH
#!/usr/bin/env bash
touch "$URL_LAUNCH_MARKER"
SH
chmod +x "$URL_STUB"

MALFORMED_URL="$(python3 -c 'import sys; print(f"http://u:{sys.argv[1]}@127.0.0.1\uff0f:8421")' "$URL_MARKER")"
CTRL_SOH_URL="$(python3 -c 'import sys; print(f"http://127.0.0.1/a\x01{sys.argv[1]}")' "$URL_MARKER")"
CTRL_BEL_URL="$(python3 -c 'import sys; print(f"http://127.0.0.1/a\x07{sys.argv[1]}")' "$URL_MARKER")"
CTRL_ESC_URL="$(python3 -c 'import sys; print(f"http://127.0.0.1/a\x1b{sys.argv[1]}")' "$URL_MARKER")"
CTRL_DEL_URL="$(python3 -c 'import sys; print(f"http://127.0.0.1/a\x7f{sys.argv[1]}")' "$URL_MARKER")"
CTRL_C1_URL="$(python3 -c 'import sys; print(f"http://127.0.0.1/a\u0080{sys.argv[1]}")' "$URL_MARKER")"

for bad_local_url in \
  "http://u:${URL_MARKER}@127.0.0.1:8421" \
  "$MALFORMED_URL" \
  "$CTRL_SOH_URL" \
  "$CTRL_BEL_URL" \
  "$CTRL_ESC_URL" \
  "$CTRL_DEL_URL" \
  "$CTRL_C1_URL" \
  "http://127.0.0.1:/${URL_MARKER}" \
  "http://[::1]:/${URL_MARKER}" \
  "http://127.0.0.1:8421?" \
  "http://127.0.0.1:8421#"; do
  out_f="$WORK_ROOT/url-local.out"
  err_f="$WORK_ROOT/url-local.err"
  if SKAFFEN_BIN="$URL_STUB" SKAFFEN_LOCAL_BASE_URL="$bad_local_url" bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >"$out_f" 2>"$err_f"; then
    fail "expected invalid SKAFFEN_LOCAL_BASE_URL to fail in dry-run"
  fi
  not_contains "$(cat "$out_f")" "$URL_MARKER"
  not_contains "$(cat "$err_f")" "$URL_MARKER"
  if SKAFFEN_BIN="$URL_STUB" SKAFFEN_LOCAL_BASE_URL="$bad_local_url" bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" "hello" >"$out_f" 2>"$err_f"; then
    fail "expected invalid SKAFFEN_LOCAL_BASE_URL to fail on exec"
  fi
  not_contains "$(cat "$out_f")" "$URL_MARKER"
  not_contains "$(cat "$err_f")" "$URL_MARKER"
done

for bad_frontier_url in \
  "http://127.0.0.1:9000?api_key=${URL_MARKER}" \
  "$MALFORMED_URL" \
  "$CTRL_SOH_URL" \
  "$CTRL_DEL_URL" \
  "$CTRL_C1_URL" \
  "http://127.0.0.1:/${URL_MARKER}" \
  "http://127.0.0.1:9000?" \
  "http://127.0.0.1:9000#"; do
  out_f="$WORK_ROOT/url-frontier.out"
  err_f="$WORK_ROOT/url-frontier.err"
  if SKAFFEN_BIN="$URL_STUB" SKAFFEN_PROVIDER=local-cascade SKAFFEN_FRONTIER_PROVIDER=openai SKAFFEN_FRONTIER_MODEL=big SKAFFEN_FRONTIER_BASE_URL="$bad_frontier_url" \
      bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >"$out_f" 2>"$err_f"; then
    fail "expected invalid SKAFFEN_FRONTIER_BASE_URL to fail in dry-run"
  fi
  not_contains "$(cat "$out_f")" "$URL_MARKER"
  not_contains "$(cat "$err_f")" "$URL_MARKER"
  if SKAFFEN_BIN="$URL_STUB" SKAFFEN_PROVIDER=local-cascade SKAFFEN_FRONTIER_PROVIDER=openai SKAFFEN_FRONTIER_MODEL=big SKAFFEN_FRONTIER_BASE_URL="$bad_frontier_url" \
      bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" "hello" >"$out_f" 2>"$err_f"; then
    fail "expected invalid SKAFFEN_FRONTIER_BASE_URL to fail on exec"
  fi
  not_contains "$(cat "$out_f")" "$URL_MARKER"
  not_contains "$(cat "$err_f")" "$URL_MARKER"
done

# JSON config with escaped NUL in local_base_url or unsupported frontier_base_url
# must fail closed in BOTH dry-run and exec without launching the stub or echoing markers.
NUL_CFG="$WORK_ROOT/nul-url.json"
printf '{"local_base_url":"http://127.0.0.1/\\u0000%s"}\n' "$URL_MARKER" > "$NUL_CFG"
UNSUP_CFG="$WORK_ROOT/unsupported-frontier-url.json"
printf '{"provider":"local-cascade","frontier_provider":"openai","frontier_base_url":"http://127.0.0.1/\\u0000%s"}\n' "$URL_MARKER" > "$UNSUP_CFG"
for cfg_file in "$NUL_CFG" "$UNSUP_CFG"; do
  out_f="$WORK_ROOT/url-cfg.out"
  err_f="$WORK_ROOT/url-cfg.err"
  if SKAFFEN_BIN="$URL_STUB" SKAFFEN_FRONTIER_MODEL=big CLAVAIN_SKAFFEN_CONFIG="$cfg_file" \
      bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >"$out_f" 2>"$err_f"; then
    fail "expected bad JSON config $cfg_file to fail in dry-run"
  fi
  not_contains "$(cat "$out_f")" "$URL_MARKER"
  not_contains "$(cat "$err_f")" "$URL_MARKER"
  if SKAFFEN_BIN="$URL_STUB" SKAFFEN_FRONTIER_MODEL=big CLAVAIN_SKAFFEN_CONFIG="$cfg_file" \
      bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" "hello" >"$out_f" 2>"$err_f"; then
    fail "expected bad JSON config $cfg_file to fail on exec"
  fi
  not_contains "$(cat "$out_f")" "$URL_MARKER"
  not_contains "$(cat "$err_f")" "$URL_MARKER"
done
[[ ! -e "$URL_LAUNCH_MARKER" ]] || fail "malformed URL or unsupported config key launched stub"

# 4. Fail-closed validations
if bash scripts/dispatch.sh --dry-run --to skaffen -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected missing model to fail"
fi
if bash scripts/dispatch.sh --dry-run --to skaffen -s danger-full-access -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected danger-full-access sandbox to fail"
fi
if SKAFFEN_PROVIDER=claude-code bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected SKAFFEN_PROVIDER=claude-code to fail"
fi
if SKAFFEN_PROVIDER=local-cascade SKAFFEN_FRONTIER_PROVIDER=claude-code bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected SKAFFEN_FRONTIER_PROVIDER=claude-code to fail"
fi
if SKAFFEN_FRONTIER_PROVIDER=claude-code bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected explicit SKAFFEN_FRONTIER_PROVIDER=claude-code to fail even in local-openai mode"
fi
if SKAFFEN_FRONTIER_PROVIDER="" bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected explicit empty SKAFFEN_FRONTIER_PROVIDER to fail in local-openai mode"
fi
if SKAFFEN_PROVIDER=local-cascade SKAFFEN_FRONTIER_PROVIDER="" bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected explicit empty SKAFFEN_FRONTIER_PROVIDER to fail in local-cascade mode"
fi
if bash scripts/dispatch.sh --dry-run --to skaffen --role cross-lab-review -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected governed --role with --to skaffen to fail"
fi
if bash scripts/dispatch.sh --dry-run --to skaffen --no-tools -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected --no-tools with --to skaffen to fail"
fi
if SKAFFEN_TEMPERATURE=-1 bash scripts/dispatch.sh --dry-run --to skaffen -m slm -C "$WORK_ROOT" "hello" >/dev/null 2>&1; then
  fail "expected negative SKAFFEN_TEMPERATURE to fail"
fi

# 5. Stub execution: args, cwd, AutoFA forwarding, and secret isolation
STUB="$WORK_ROOT/fake-skaffen"
cat > "$STUB" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
printf 'PWD=%s\n' "$PWD"
printf 'ARGS=%s\n' "$*"
printf 'STDIN=%s\n' "$(cat)"
env | sort | grep -E '^(ANTHROPIC_|OPENAI_|SKAFFEN_.*KEY|AWS_|GITHUB_|EXA_|BB_ACCOUNT_POOL|CLAUDE_CODE_MESSAGING)' || true
while (( $# > 0 )); do
  if [[ "$1" == "--export-autofa" ]]; then
    printf '{"task_id":"stub"}\n' > "$2"
    shift 2
    continue
  fi
  shift
done
SH
chmod +x "$STUB"

# Runtime-assembled synthetic sentinels (avoid literal key shapes).
SYN_LOCAL="local-""sentinel-val"
SYN_FRONT="frontier-""sentinel-val"
SYN_ANTH="anth-""sentinel-val"
SYN_OAI="oai-""sentinel-val"
SYN_POOL="pool-""sentinel-val-99999"
SYN_AWS="aws-""sentinel-val"
SYN_GH="gh-""sentinel-val"
SYN_EXA="exa-""sentinel-val"

# 5a. local-openai mode strips ALL cloud & ambient secrets, keeps only SKAFFEN_LOCAL_API_KEY
OUT1="$WORK_ROOT/out1.txt"
AUT1="$WORK_ROOT/aut1.jsonl"
SKAFFEN_BIN="$STUB" \
SKAFFEN_LOCAL_API_KEY="$SYN_LOCAL" \
SKAFFEN_FRONTIER_API_KEY="$SYN_FRONT" \
ANTHROPIC_API_KEY="$SYN_ANTH" \
ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
OPENAI_API_KEY="$SYN_OAI" \
AWS_SECRET_ACCESS_KEY="$SYN_AWS" \
GITHUB_TOKEN="$SYN_GH" \
EXA_API_KEY="$SYN_EXA" \
SKAFFEN_EXPORT_AUTOFA="$AUT1" \
SKAFFEN_TEMPERATURE=0 \
  bash scripts/dispatch.sh --to skaffen -s read-only -m slm -C "$WORK_ROOT" -o "$OUT1" "audit me"

out1_body="$(cat "$OUT1")"
contains "$out1_body" "PWD=$WORK_ROOT"
contains "$out1_body" "--plan-mode"
contains "$out1_body" "--temperature 0"
contains "$out1_body" "STDIN=audit me"
contains "$out1_body" "SKAFFEN_LOCAL_API_KEY=$SYN_LOCAL"
not_contains "$out1_body" "$SYN_FRONT"
not_contains "$out1_body" "$SYN_ANTH"
not_contains "$out1_body" "$SYN_OAI"
not_contains "$out1_body" "$SYN_POOL"
not_contains "$out1_body" "$SYN_AWS"
not_contains "$out1_body" "$SYN_GH"
not_contains "$out1_body" "$SYN_EXA"
[[ -s "$AUT1" ]] || fail "AutoFA export file not written"

# 5b. local-cascade + custom openai frontier base URL isolates OPENAI_API_KEY and keeps SKAFFEN_FRONTIER_API_KEY
OUT2="$WORK_ROOT/out2.txt"
SKAFFEN_BIN="$STUB" \
SKAFFEN_PROVIDER=local-cascade \
SKAFFEN_FRONTIER_PROVIDER=openai \
SKAFFEN_FRONTIER_BASE_URL="http://127.0.0.1:9000" \
SKAFFEN_FRONTIER_MODEL="big-custom" \
SKAFFEN_LOCAL_API_KEY="$SYN_LOCAL" \
SKAFFEN_FRONTIER_API_KEY="$SYN_FRONT" \
ANTHROPIC_API_KEY="$SYN_ANTH" \
OPENAI_API_KEY="$SYN_OAI" \
  bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$OUT2" "cascade custom"

out2_body="$(cat "$OUT2")"
contains "$out2_body" "--provider local-cascade"
contains "$out2_body" "--frontier-provider openai"
contains "$out2_body" "--frontier-base-url http://127.0.0.1:9000"
contains "$out2_body" "--frontier-model big-custom"
contains "$out2_body" "SKAFFEN_LOCAL_API_KEY=$SYN_LOCAL"
contains "$out2_body" "SKAFFEN_FRONTIER_API_KEY=$SYN_FRONT"
not_contains "$out2_body" "$SYN_OAI"
not_contains "$out2_body" "$SYN_ANTH"

# 5c. local-cascade + anthropic frontier keeps ANTHROPIC_API_KEY (still strips ANTHROPIC_AUTH_TOKEN & OPENAI_API_KEY)
OUT3="$WORK_ROOT/out3.txt"
SKAFFEN_BIN="$STUB" \
SKAFFEN_PROVIDER=local-cascade \
SKAFFEN_FRONTIER_PROVIDER=anthropic \
SKAFFEN_LOCAL_API_KEY="$SYN_LOCAL" \
ANTHROPIC_API_KEY="$SYN_ANTH" \
ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
OPENAI_API_KEY="$SYN_OAI" \
  bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$OUT3" "cascade anth"

out3_body="$(cat "$OUT3")"
contains "$out3_body" "SKAFFEN_LOCAL_API_KEY=$SYN_LOCAL"
contains "$out3_body" "ANTHROPIC_API_KEY=$SYN_ANTH"
not_contains "$out3_body" "$SYN_POOL"
not_contains "$out3_body" "$SYN_OAI"

# 6. Post-run token leak scan catches a leaked pooled token in output
LEAK_STUB="$WORK_ROOT/leak-skaffen"
cat > "$LEAK_STUB" <<SH
#!/usr/bin/env bash
printf 'leaked=%s\n' "$SYN_POOL"
SH
chmod +x "$LEAK_STUB"
OUT_LEAK="$WORK_ROOT/out-leak.txt"
if SKAFFEN_BIN="$LEAK_STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
    bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$OUT_LEAK" "test leak" >/dev/null 2>&1; then
  fail "expected post-run token leak scan to fail when output contains ANTHROPIC_AUTH_TOKEN"
fi

# 6b. Symlinked output parent directory (simulates macOS /tmp -> /private/tmp):
# clean run with absent sidecars (.summary/.verdict) must pass; leaked output
# must fail & redact; dangling sidecar symlink must still fail closed.
REAL_SYM_OUT="$WORK_ROOT/real-sym-out"
SYM_OUT_DIR="$WORK_ROOT/sym-out-dir"
mkdir -p "$REAL_SYM_OUT"
ln -s "$REAL_SYM_OUT" "$SYM_OUT_DIR"

SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
  bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/clean.txt" "clean symlinked parent" >/dev/null
[[ -s "$REAL_SYM_OUT/clean.txt" ]] || fail "symlinked parent clean output missing"

if SKAFFEN_BIN="$LEAK_STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
    bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/leaked.txt" "leak symlinked parent" >/dev/null 2>&1; then
  fail "expected leak through symlinked output parent to fail"
fi
not_contains "$(cat "$REAL_SYM_OUT/leaked.txt")" "$SYN_POOL"
contains "$(cat "$REAL_SYM_OUT/leaked.txt")" "[REDACTED:"

ln -s "$WORK_ROOT/does-not-exist" "$SYM_OUT_DIR/dangling.txt.summary"
if SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
    bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/dangling.txt" "dangling sidecar" >/dev/null 2>&1; then
  fail "expected dangling sidecar symlink under symlinked parent to fail closed"
fi

# 6c. CLAVAIN_DISPATCH_FAILURE_FILE in a separate symlinked directory is scanned
# under its own isolated root without widening --root for output sidecars.
REAL_FAIL_DIR="$WORK_ROOT/real-fail-dir"
SYM_FAIL_DIR="$WORK_ROOT/sym-fail-dir"
mkdir -p "$REAL_FAIL_DIR"
ln -s "$REAL_FAIL_DIR" "$SYM_FAIL_DIR"

SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
CLAVAIN_DISPATCH_FAILURE_FILE="$SYM_FAIL_DIR/absent-failure.json" \
  bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/with-fail-dir.txt" "clean with absent failure file" >/dev/null
[[ -s "$REAL_SYM_OUT/with-fail-dir.txt" ]] || fail "output missing with separate symlinked failure dir"

printf 'leaked %s\n' "$SYN_POOL" > "$REAL_FAIL_DIR/leaked-failure.json"
if SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
    CLAVAIN_DISPATCH_FAILURE_FILE="$SYM_FAIL_DIR/leaked-failure.json" \
    bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/with-leaked-fail.txt" "leaked failure file" >/dev/null 2>&1; then
  fail "expected leaked CLAVAIN_DISPATCH_FAILURE_FILE to fail dispatch"
fi
not_contains "$(cat "$REAL_FAIL_DIR/leaked-failure.json")" "$SYN_POOL"
contains "$(cat "$REAL_FAIL_DIR/leaked-failure.json")" "[REDACTED:"

printf 'victim %s\n' "$SYN_POOL" > "$REAL_FAIL_DIR/victim.txt"
ln -s "$REAL_FAIL_DIR/victim.txt" "$SYM_OUT_DIR/escape-into-fail.txt.summary"
if SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
    CLAVAIN_DISPATCH_FAILURE_FILE="$SYM_FAIL_DIR/absent-failure.json" \
    bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/escape-into-fail.txt" "escape into failure dir" >/dev/null 2>&1; then
  fail "expected output sidecar symlink into failure_file dir to fail closed"
fi
contains "$(cat "$REAL_FAIL_DIR/victim.txt")" "$SYN_POOL"

# Token-bearing CLAVAIN_DISPATCH_FAILURE_FILE parent must not appear on the actual
# supervisor -> token-leak-scan.py subprocess argv, and the isolated failure scan must run.
TOK_FAIL_DIR="$WORK_ROOT/fail-$SYN_POOL"
SPY_TREE="$WORK_ROOT/spy-dispatch"
mkdir -p "$TOK_FAIL_DIR" "$SPY_TREE"
cp -r "$ROOT/scripts" "$SPY_TREE/scripts"
ln -s "$ROOT/config" "$SPY_TREE/config"
cat > "$SPY_TREE/scripts/token-leak-scan.py" <<PY
import os, runpy, sys
argv_log = "$WORK_ROOT/skaffen-scanner-argv.log"
calls_log = "$WORK_ROOT/skaffen-scanner-calls.log"
with open(argv_log, "ab") as fh:
    for arg in sys.argv:
        fh.write(os.fsencode(arg) + b"\\x00")
    fh.write(b"\\n")
with open(calls_log, "a", encoding="utf-8") as fh:
    fh.write("scan\\n" if len(sys.argv) > 1 and sys.argv[1] == "scan" else "other\\n")
runpy.run_path("$ROOT/scripts/token-leak-scan.py", run_name="__main__")
PY
: > "$WORK_ROOT/skaffen-scanner-argv.log"
: > "$WORK_ROOT/skaffen-scanner-calls.log"
SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
CLAVAIN_DISPATCH_FAILURE_FILE="$TOK_FAIL_DIR/absent.json" \
  bash "$SPY_TREE/scripts/dispatch.sh" --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/with-tok-fail.txt" "token failure parent" >/dev/null
scan_count="$(grep -cx 'scan' "$WORK_ROOT/skaffen-scanner-calls.log" || true)"
[[ "$scan_count" -eq 2 ]] || fail "expected 2 scanner calls (main + isolated failure_file), got $scan_count"
grep -aq 'token-leak-scan.py' "$WORK_ROOT/skaffen-scanner-argv.log" || fail "scanner spy did not record argv"
grep_rc=0
grep -aqF "$SYN_POOL" "$WORK_ROOT/skaffen-scanner-argv.log" || grep_rc=$?
[[ "$grep_rc" -eq 1 ]] || fail "skaffen supervisor exposed token-bearing failure_file path on scanner argv (grep rc=$grep_rc)"

# Also verify leaking failure_file inside token-bearing dir fails, redacts, and never puts token on argv
printf 'leaked %s\n' "$SYN_POOL" > "$TOK_FAIL_DIR/hit.json"
: > "$WORK_ROOT/skaffen-scanner-argv.log"
: > "$WORK_ROOT/skaffen-scanner-calls.log"
if SKAFFEN_BIN="$STUB" ANTHROPIC_AUTH_TOKEN="$SYN_POOL" \
    CLAVAIN_DISPATCH_FAILURE_FILE="$TOK_FAIL_DIR/hit.json" \
    bash "$SPY_TREE/scripts/dispatch.sh" --to skaffen -m slm -C "$WORK_ROOT" -o "$SYM_OUT_DIR/with-tok-fail-hit.txt" "token failure parent hit" >/dev/null 2>&1; then
  fail "expected leaking failure_file inside token-bearing dir to fail dispatch"
fi
scan_count="$(grep -cx 'scan' "$WORK_ROOT/skaffen-scanner-calls.log" || true)"
[[ "$scan_count" -eq 2 ]] || fail "expected 2 scanner calls on hit run, got $scan_count"
grep_rc=0
grep -aqF "$SYN_POOL" "$WORK_ROOT/skaffen-scanner-argv.log" || grep_rc=$?
[[ "$grep_rc" -eq 1 ]] || fail "skaffen supervisor exposed token on scanner argv during hit run (grep rc=$grep_rc)"
not_contains "$(cat "$TOK_FAIL_DIR/hit.json")" "$SYN_POOL"
contains "$(cat "$TOK_FAIL_DIR/hit.json")" "[REDACTED:"

# 7. INT and TERM cancel running skaffen shell stub and its child process promptly
# (including when dispatch.sh is launched in background with inherited SIG_IGN for INT),
# closing capture pipes immediately and preventing completion.
SLOW_STUB="$WORK_ROOT/slow-skaffen"
cat > "$SLOW_STUB" <<'SH'
#!/usr/bin/env bash
sleep 4 &
child=$!
printf '%s\n' "$child" > "$SLOW_CHILD_PID_FILE"
touch "$SLOW_START"
wait "$child"
touch "$SLOW_DONE"
SH
chmod +x "$SLOW_STUB"

python3 - "$ROOT" "$WORK_ROOT" "$SLOW_STUB" <<'PY'
import os, signal, subprocess, sys, time

root, work_root, slow_stub = sys.argv[1:4]
cases = [
    ("INT-default", signal.SIGINT, 130, False),
    ("INT-ignored-entry", signal.SIGINT, 130, True),
    ("TERM-default", signal.SIGTERM, 143, False),
]
for label, sig_num, want_rc, ignore_int_on_entry in cases:
    start_flag = os.path.join(work_root, f"slow-start-{label}")
    done_flag = os.path.join(work_root, f"slow-done-{label}")
    child_pid_file = os.path.join(work_root, f"slow-child-{label}.pid")
    env = os.environ.copy()
    env.update({
        "SKAFFEN_BIN": slow_stub,
        "SLOW_START": start_flag,
        "SLOW_DONE": done_flag,
        "SLOW_CHILD_PID_FILE": child_pid_file,
    })
    def _preexec(ign=ignore_int_on_entry):
        if ign:
            signal.signal(signal.SIGINT, signal.SIG_IGN)
    proc = subprocess.Popen(
        ["bash", "scripts/dispatch.sh", "--to", "skaffen", "-m", "slm", "-C", work_root, "wait"],
        cwd=root,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        preexec_fn=_preexec,
    )
    deadline = time.monotonic() + 3.0
    while not os.path.exists(start_flag) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert os.path.exists(start_flag), f"{label}: slow stub never started"
    child_pid = int(open(child_pid_file, encoding="utf-8").read().strip())
    t0 = time.monotonic()
    os.kill(proc.pid, sig_num)
    try:
        proc.communicate(timeout=1.5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise AssertionError(f"{label}: dispatch or descendant kept pipe open >1.5s")
    elapsed = time.monotonic() - t0
    assert proc.returncode == want_rc, f"{label}: rc={proc.returncode}, want {want_rc}"
    assert elapsed < 1.5, f"{label}: cancellation took {elapsed:.2f}s"
    assert not os.path.exists(done_flag), f"{label}: slow stub ran completion after signal"
    alive = True
    for _ in range(25):
        try:
            os.kill(child_pid, 0)
        except ProcessLookupError:
            alive = False
            break
        time.sleep(0.02)
    assert not alive, f"{label}: descendant sleep pid {child_pid} still alive after dispatch exited"
PY

# Also verify real non-interactive Bash background launcher (`bash scripts/dispatch.sh ... &`) with SIGINT.
BG_START="$WORK_ROOT/bg-start"
BG_DONE="$WORK_ROOT/bg-done"
BG_CHILD_PID="$WORK_ROOT/bg-child.pid"
t0=$(date +%s)
SKAFFEN_BIN="$SLOW_STUB" SLOW_START="$BG_START" SLOW_DONE="$BG_DONE" SLOW_CHILD_PID_FILE="$BG_CHILD_PID" \
  bash scripts/dispatch.sh --to skaffen -m slm -C "$WORK_ROOT" "wait" >/dev/null 2>&1 &
bg_pid=$!
for _ in $(seq 1 60); do
  [[ -e "$BG_START" ]] && break
  sleep 0.05
done
[[ -e "$BG_START" ]] || fail "background slow stub never started"
kill -INT "$bg_pid"
bg_rc=0
wait "$bg_pid" || bg_rc=$?
elapsed=$(( $(date +%s) - t0 ))
[[ "$bg_rc" -eq 130 ]] || fail "expected background INT exit 130, got $bg_rc"
[[ "$elapsed" -le 2 ]] || fail "expected prompt background INT cancellation (<=2s), took ${elapsed}s"
[[ ! -e "$BG_DONE" ]] || fail "background slow stub ran completion after INT"

# 7b. Cooperative stub (`trap 'exit 0' INT TERM`) must still return 130/143 on
# signal cancellation (never 0) and still redact leaked pooled tokens in output & AutoFA.
COOP_STUB="$WORK_ROOT/coop-skaffen"
cat > "$COOP_STUB" <<'SH'
#!/usr/bin/env bash
trap 'exit 0' INT TERM
if [[ -n "${COOP_LEAK_OUT:-}" ]]; then
  printf 'out-leak=%s\n' "$COOP_LEAK_OUT"
fi
if [[ -n "${COOP_LEAK_AUTOFA:-}" ]]; then
  while (( $# > 0 )); do
    if [[ "$1" == "--export-autofa" ]]; then
      printf '{"leak":"%s"}\n' "$COOP_LEAK_AUTOFA" > "$2"
      shift 2
      continue
    fi
    shift
  done
fi
sleep 4 &
child=$!
touch "$COOP_START"
wait "$child"
touch "$COOP_DONE"
SH
chmod +x "$COOP_STUB"

python3 - "$ROOT" "$WORK_ROOT" "$COOP_STUB" <<'PY'
import os, signal, subprocess, sys, time

root, work_root, coop_stub = sys.argv[1:4]
tok_out = "coop-out-" + "sentinel-11111"
tok_auto = "coop-auto-" + "sentinel-22222"

for sig_name, sig_num, want_rc in (("INT", signal.SIGINT, 130), ("TERM", signal.SIGTERM, 143)):
    for ignore_int in (False, True):
        for with_leak in (False, True):
            tag = f"{sig_name}-ign{int(ignore_int)}-leak{int(with_leak)}"
            start_f = os.path.join(work_root, f"coop-start-{tag}")
            done_f = os.path.join(work_root, f"coop-done-{tag}")
            out_f = os.path.join(work_root, f"coop-out-{tag}.txt")
            auto_f = os.path.join(work_root, f"coop-auto-{tag}.jsonl")
            env = os.environ.copy()
            env.update({
                "SKAFFEN_BIN": coop_stub,
                "COOP_START": start_f,
                "COOP_DONE": done_f,
            })
            if with_leak:
                env.update({
                    "ANTHROPIC_AUTH_TOKEN": tok_out,
                    "CODEX_POOL_AUTH_TOKEN": tok_auto,
                    "COOP_LEAK_OUT": tok_out,
                    "COOP_LEAK_AUTOFA": tok_auto,
                    "SKAFFEN_EXPORT_AUTOFA": auto_f,
                })
            def _pre(ign=ignore_int):
                if ign:
                    signal.signal(signal.SIGINT, signal.SIG_IGN)
            proc = subprocess.Popen(
                ["bash", "scripts/dispatch.sh", "--to", "skaffen", "-m", "slm", "-C", work_root, "-o", out_f, "wait"],
                cwd=root,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                preexec_fn=_pre,
            )
            deadline = time.monotonic() + 3.0
            while not os.path.exists(start_f) and time.monotonic() < deadline:
                time.sleep(0.02)
            assert os.path.exists(start_f), f"{tag}: coop stub never started"
            os.kill(proc.pid, sig_num)
            try:
                proc.communicate(timeout=1.5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
                raise AssertionError(f"{tag}: pipe stayed open >1.5s")
            assert proc.returncode == want_rc, f"{tag}: rc={proc.returncode}, want {want_rc}"
            assert not os.path.exists(done_f), f"{tag}: coop stub finished"
            if with_leak:
                out_txt = open(out_f, encoding="utf-8").read()
                auto_txt = open(auto_f, encoding="utf-8").read()
                assert tok_out not in out_txt and "[REDACTED:" in out_txt, f"{tag}: out not redacted: {out_txt!r}"
                assert tok_auto not in auto_txt and "[REDACTED:" in auto_txt, f"{tag}: autofa not redacted: {auto_txt!r}"
PY

echo "PASS: skaffen adapter dispatch suite"
