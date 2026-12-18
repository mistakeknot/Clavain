#!/usr/bin/env bats
# Regression tests for fail-closed gates kept active in commands/quality-gates.md
# (Phase 2 synthesis + ship-class fd-safety guard) and commands/sprint.md
# (Step 9 shipping->reflect advance and Step 10 reflect gate).

setup() {
  load test_helper
  ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
  QG_DOC="$ROOT/commands/quality-gates.md"
  SPRINT_DOC="$ROOT/commands/sprint.md"
  SANDBOX="$(mktemp -d)"
  mkdir -p "$SANDBOX/proj/docs/research/flux-drive/ship-diff"
  mkdir -p "$SANDBOX/proj/docs/research/flux-drive/docs-diff"

  DOCS_DIFF="$SANDBOX/docs-diff.txt"
  cat > "$DOCS_DIFF" <<'EOF'
diff --git a/docs/readme.md b/docs/readme.md
--- a/docs/readme.md
+++ b/docs/readme.md
@@ -1 +1 @@
-old
+new
EOF
  touch -d "2026-01-01 00:00:00 UTC" "$DOCS_DIFF"

  SHIP_DIFF="$SANDBOX/ship-diff.txt"
  cat > "$SHIP_DIFF" <<'EOF'
diff --git a/hooks/example.sh b/hooks/example.sh
--- a/hooks/example.sh
+++ b/hooks/example.sh
@@ -1 +1 @@
-echo old
+echo new
EOF
  touch -d "2026-01-01 00:00:00 UTC" "$SHIP_DIFF"

  PHASE2_GUARD="$SANDBOX/phase2-guard.sh"
  python3 - "$QG_DOC" "$PHASE2_GUARD" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"## Phase 2:.*?(?=## Phase 2b:)", text, re.S)
assert m, "Phase 2 section not found"
fences = re.findall(r"```bash\n(.*?)```", m.group(0), re.S)
guard = [f for f in fences if "CLAVAIN_SHIP_CLASS_RE" in f and "FLUX_DRIVE_STATUS" in f]
assert len(guard) == 1, f"Expected 1 Phase 2 fail-closed guard fence, found {len(guard)}"
open(sys.argv[2], "w", encoding="utf-8").write("set -u\n" + guard[0])
PY

  REFLECT_GATE="$SANDBOX/reflect-gate.sh"
  python3 - "$SPRINT_DOC" "$REFLECT_GATE" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"## Step 10:.*", text, re.S)
assert m, "Step 10 section not found"
fences = re.findall(r"```bash\n(.*?)```", m.group(0), re.S)
gate = [f for f in fences if "reflect_artifact" in f and "body_lines" in f]
assert len(gate) == 1, f"Expected 1 Step 10 reflect-gate fence, found {len(gate)}"
open(sys.argv[2], "w", encoding="utf-8").write("set -u\n" + gate[0])
PY
}

teardown() {
  rm -rf "$SANDBOX"
}

_seed_fresh_synthesis() {
  local stem="$1"
  local dir="$SANDBOX/proj/docs/research/flux-drive/$stem"
  echo "# synthesis" > "$dir/synthesis.md"
  echo '{"verdict":"CLEAN"}' > "$dir/synthesis.json"
  touch -d "2026-01-01 00:05:00 UTC" "$dir/synthesis.md" "$dir/synthesis.json"
}

@test "quality-gates Phase 2 guard passes on non-ship-class diff with fresh synthesis" {
  _seed_fresh_synthesis docs-diff
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$DOCS_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 0 ]
}

@test "quality-gates Phase 2 guard fails closed when FLUX_DRIVE_STATUS=1" {
  _seed_fresh_synthesis docs-diff
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$DOCS_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=1 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2 guard fails closed on non-numeric FLUX_DRIVE_STATUS even without set -u" {
  _seed_fresh_synthesis docs-diff
  local no_u="$SANDBOX/phase2-no-u.sh"
  sed '1s/^set -u$/# no set -u/' "$PHASE2_GUARD" > "$no_u"
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$DOCS_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=failed \
    bash "$no_u"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2 guard fails closed when lib-ship-class.sh is missing" {
  _seed_fresh_synthesis docs-diff
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$DOCS_DIFF" \
    CLAVAIN_SOURCE_DIR=/nonexistent CLAVAIN_DIR= CLAUDE_PLUGIN_ROOT= FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2b binds criteria_path and fails closed on seal mismatch" {
  run python3 - "$QG_DOC" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"## Phase 2b:.*?(?=## Phase 3:)", text, re.S)
assert m, "Phase 2b section not found"
sec = m.group(0)
assert 'criteria_path=$(clavain-cli get-artifact "$CLAVAIN_BEAD_ID" "acceptance-criteria")' in sec
assert "skip 2b" in sec
assert 'clavain-cli verify-seal "$criteria_path"' in sec
assert "GATE FAIL" in sec and "skip validator" in sec
assert "intact ⇒ run ONE" in sec
assert "); else run ONE" not in sec
PY
  [ "$status" -eq 0 ]
}

@test "sprint.md Step 10 terminal reflect advance fails closed with || exit 1" {
  run python3 - "$SPRINT_DOC" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"## Step 10:.*", text, re.S)
assert m, "Step 10 section not found"
assert 'clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "reflect" || exit 1' in m.group(0)
PY
  [ "$status" -eq 0 ]
}

@test "quality-gates Phase 2 guard fails closed when synthesis is missing" {
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$DOCS_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2 guard fails closed when synthesis is stale" {
  _seed_fresh_synthesis docs-diff
  touch -d "2025-12-31 23:00:00 UTC" "$SANDBOX/proj/docs/research/flux-drive/docs-diff/synthesis.md"
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$DOCS_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2 guard fails closed on ship-class diff missing fd-safety.md" {
  _seed_fresh_synthesis ship-diff
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$SHIP_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2 guard fails closed on ship-class diff with stale fd-safety.md" {
  _seed_fresh_synthesis ship-diff
  mkdir -p "$SANDBOX/proj/.clavain/quality-gates"
  echo "old safety" > "$SANDBOX/proj/.clavain/quality-gates/fd-safety.md"
  touch -d "2025-12-31 23:00:00 UTC" "$SANDBOX/proj/.clavain/quality-gates/fd-safety.md"
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$SHIP_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 1 ]
}

@test "quality-gates Phase 2 guard records evidence when CLAVAIN_SKIP_SECURITY bypasses fd-safety" {
  _seed_fresh_synthesis ship-diff
  run bash -c 'cd "$1" && PROJECT_ROOT="$1" DIFF_PATH="$2" CLAVAIN_SOURCE_DIR="$3" FLUX_DRIVE_STATUS=0 CLAVAIN_SKIP_SECURITY="emergency hotfix" bash "$4"' \
    _ "$SANDBOX/proj" "$SHIP_DIFF" "$ROOT" "$PHASE2_GUARD"
  [ "$status" -eq 0 ]
  [ -f "$SANDBOX/proj/.clavain/verdicts/fd-safety.json" ]
  grep -q '"SKIPPED_SHIP_CLASS"' "$SANDBOX/proj/.clavain/verdicts/fd-safety.json"
}

@test "quality-gates Phase 2 guard passes on ship-class diff with fresh synthesis and fd-safety.md" {
  _seed_fresh_synthesis ship-diff
  mkdir -p "$SANDBOX/proj/.clavain/quality-gates"
  echo "fresh safety" > "$SANDBOX/proj/.clavain/quality-gates/fd-safety.md"
  touch -d "2026-01-01 00:05:00 UTC" "$SANDBOX/proj/.clavain/quality-gates/fd-safety.md"
  run env PROJECT_ROOT="$SANDBOX/proj" DIFF_PATH="$SHIP_DIFF" \
    CLAVAIN_SOURCE_DIR="$ROOT" FLUX_DRIVE_STATUS=0 \
    bash "$PHASE2_GUARD"
  [ "$status" -eq 0 ]
}

@test "sprint.md Step 9 advances shipping->reflect before /clavain:reflect" {
  run python3 - "$SPRINT_DOC" <<'PY'
import re, sys
text = open(sys.argv[1], encoding="utf-8").read()
m = re.search(r"## Steps 8–9:.*?(?=## Step 10:)", text, re.S)
assert m, "Steps 8-9 section not found"
sec = m.group(0)
adv = sec.find('clavain-cli sprint-advance "$CLAVAIN_BEAD_ID" "shipping"')
ref = sec.find("/clavain:reflect")
assert adv != -1 and ref != -1 and adv < ref, f"Expected shipping advance before /clavain:reflect (adv={adv}, ref={ref})"
PY
  [ "$status" -eq 0 ]
}

@test "sprint.md Step 10 reflect gate fails closed when reflection artifact is missing" {
  mkdir -p "$SANDBOX/bin"
  cat > "$SANDBOX/bin/clavain-cli" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
  chmod +x "$SANDBOX/bin/clavain-cli"
  run env PATH="$SANDBOX/bin:$PATH" CLAVAIN_BEAD_ID="test-bead" bash "$REFLECT_GATE"
  [ "$status" -eq 1 ]
}

@test "sprint.md Step 10 reflect gate fails closed on hollow reflection (<3 substantive lines)" {
  local art="$SANDBOX/reflect-hollow.md"
  cat > "$art" <<'EOF'
---
bead: test-bead
---
line one
line two
EOF
  mkdir -p "$SANDBOX/bin"
  cat > "$SANDBOX/bin/clavain-cli" <<EOF
#!/usr/bin/env bash
echo "$art"
EOF
  chmod +x "$SANDBOX/bin/clavain-cli"
  run env PATH="$SANDBOX/bin:$PATH" CLAVAIN_BEAD_ID="test-bead" bash "$REFLECT_GATE"
  [ "$status" -eq 1 ]
}

@test "sprint.md Step 10 reflect gate passes with >=3 substantive lines" {
  local art="$SANDBOX/reflect-ok.md"
  cat > "$art" <<'EOF'
---
bead: test-bead
---
First substantive finding.
Second substantive finding.
Third substantive finding.
EOF
  mkdir -p "$SANDBOX/bin"
  cat > "$SANDBOX/bin/clavain-cli" <<EOF
#!/usr/bin/env bash
echo "$art"
EOF
  chmod +x "$SANDBOX/bin/clavain-cli"
  run env PATH="$SANDBOX/bin:$PATH" CLAVAIN_BEAD_ID="test-bead" bash "$REFLECT_GATE"
  [ "$status" -eq 0 ]
}
