#!/usr/bin/env bash
# Regression test for Task 7 vetting-signal writes.
#
# Ensures /work Phase 3, /sprint Step 6/7, and executing-plans Step 2D all
# contain bd set-state calls for vetted_at / vetted_sha / tests_passed /
# sprint_or_work_flow. A rename or refactor that drops these calls breaks
# the auto-proceed gate silently — this test catches that regression.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"

fail=0

check_file() {
  local path="$1" context="$2"
  local full="${ROOT}/${path}"
  if [[ ! -f "$full" ]]; then
    echo "FAIL [${context}]: file not found: ${path}"
    fail=1
    return
  fi

  local keys=(vetted_at vetted_sha tests_passed sprint_or_work_flow)
  for key in "${keys[@]}"; do
    if ! grep -q "bd set-state.*${key}" "$full"; then
      echo "FAIL [${context}]: missing 'bd set-state ... ${key}' in ${path}"
      fail=1
    fi
  done
}

check_file "commands/work.md"                    "/clavain:work Phase 3"
check_file "scripts/sprint-gate.sh"              "/clavain:sprint Step 6/7 gate"
check_file "skills/executing-plans/SKILL.md"     "executing-plans Step 2D"

# sprint.md must delegate Step 6 and Step 7 vetting writes to scripts/sprint-gate.sh,
# and sprint-gate.sh must contain >= 2 non-empty vetted_at writes (Step 6 + Step 7 refresh).
if ! grep -q 'scripts/sprint-gate.sh' "${ROOT}/commands/sprint.md" \
  || ! grep -q 'step6-vetting' "${ROOT}/commands/sprint.md" \
  || ! grep -q 'step7-gate' "${ROOT}/commands/sprint.md"; then
  echo "FAIL: commands/sprint.md must delegate step6-vetting and step7-gate to scripts/sprint-gate.sh"
  fail=1
fi
count="$(grep -c 'bd set-state.*vetted_at="\$(' "${ROOT}/scripts/sprint-gate.sh" || true)"
if [[ "${count:-0}" -lt 2 ]]; then
  echo "FAIL: scripts/sprint-gate.sh should have >=2 non-empty vetted_at bd set-state writes (step 6 + step 7), got ${count}"
  fail=1
fi

if [[ "$fail" == "0" ]]; then
  echo "PASS: vetting-writes regression (4 keys × 3 files + sprint-step-7 refresh)"
else
  exit 1
fi
