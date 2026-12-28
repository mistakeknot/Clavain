#!/usr/bin/env bash
# Independent fleet CI recipe: the "Plugin Tests / structural-and-shell" job of
# .github/workflows/test.yml, run in a fresh fleet guest (task mk-ag2s.25).
#
# It keeps every check that job runs, with the same commands and the same pass
# rule:
#   1. ShellCheck over hooks/*.sh and scripts/*.sh (top level, lib-* excluded),
#      advisory exactly as in the workflow (`|| true`).
#   2. Structural pytest: `uv run pytest structural/ -v --tb=short`.
#   3. Task attribution and fixed worker pytest.
#   4. The full recursive Bats suite as TAP, summarized by scripts/suite-report.py
#      against tests/fixtures/shell-skip-baselines.json. Report exit 3 (coverage
#      changed) is a warning, any other non-zero exit fails, as in the workflow.
#   5. The bounded verification pilot this fleet row ran before (task mk-ag2s.25),
#      unchanged: scripts/ci-verification.sh with its pinned contract
#      tests/verification-pilot.json (at least 200 executed, zero skipped) and
#      its evidence export. A non-zero exit fails the job.
#
# Differences from the workflow, all on the runner side (design choices):
#   - Tools come from pinned upstream releases, each checked against a sha256,
#     instead of apt/npm "latest". The guest image already has jq, sqlite3,
#     tmux, gawk, bc, git, curl, Node 22 and Python 3.12.3.
#   - uv runs with UV_LOCKED=1, so the pytest dependencies come from the
#     committed uv.lock and a stale lock fails instead of being re-resolved.
#   - LANG is set to C.UTF-8, the hosted runner's locale, because the worker
#     starts the recipe with an empty environment.
#   - The interstat checkout is fetched from GitHub at the same pinned commit
#     and its commit id is checked; the directory layout is the workflow's
#     (os/Clavain next to interverse/interstat).
#   - All five checks run even when an earlier one fails, so one run times all
#     of them; the job still fails if any of 2-5 fails.
#   - Every Bats TAP line is written to the log as it arrives, prefixed with
#     the seconds since Bats started, so a run stopped by the job deadline
#     keeps its partial TAP and its timing. The unprefixed TAP is what
#     suite-report.py reads, so the skip accounting is unchanged. A failed
#     tee or timestamp write fails the job, so a truncated TAP file cannot pass.
set -uo pipefail

[[ "${CI:-}" == true && -n "${CI_SOURCE_SHA:-}" ]] || {
  echo "fresh CI clone and CI_SOURCE_SHA required" >&2; exit 2;
}
[[ -d .git && "$(git rev-parse HEAD)" == "$CI_SOURCE_SHA" ]] || {
  echo "source checkout does not match admitted commit" >&2; exit 2;
}

INTERSTAT_REPO=https://github.com/mistakeknot/interstat
INTERSTAT_SHA=ede848c682f0e7e8a3787169b944d8f73229e6dc   # same pin as test.yml

# name|url|sha256
TOOLS=(
  "bats-core|https://github.com/bats-core/bats-core/archive/refs/tags/v1.10.0.tar.gz|a1a9f7875aa4b6a9480ca384d5865f1ccf1b0b1faead6b47aa47d79709a5c5fd"
  "bats-support|https://github.com/bats-core/bats-support/archive/refs/tags/v0.3.0.tar.gz|7815237aafeb42ddcc1b8c698fc5808026d33317d8701d5ec2396e9634e2918f"
  "bats-assert|https://github.com/bats-core/bats-assert/archive/refs/tags/v2.1.0.tar.gz|98ca3b685f8b8993e48ec057565e6e2abcc541034ed5b0e81f191505682037fd"
  "shellcheck|https://github.com/koalaman/shellcheck/releases/download/v0.9.0/shellcheck-v0.9.0.linux.x86_64.tar.xz|700324c6dd0ebea0117591c6cc9d7350d9c7c5c287acbad7630fa17b1d4d9e2f"
  "uv|https://github.com/astral-sh/uv/releases/download/0.9.5/uv-x86_64-unknown-linux-gnu.tar.gz|2cf10babba653310606f8b49876cfb679928669e7ddaa1fb41fb00ce73e64f66"
  "yq|https://github.com/mikefarah/yq/releases/download/v4.45.1/yq_linux_amd64|654d2943ca1d3be2024089eb4f270f4070f491a0610481d128509b2834870049"
)

RUN_START=$(date +%s)
declare -A PHASE_SECONDS PHASE_RC
phase_begin() { PHASE_NAME=$1; PHASE_T0=$(date +%s); echo; echo "::phase-begin $1 at +$((PHASE_T0 - RUN_START))s"; }
phase_end() {
  local rc=$1 t1; t1=$(date +%s)
  PHASE_SECONDS[$PHASE_NAME]=$((t1 - PHASE_T0)); PHASE_RC[$PHASE_NAME]=$rc
  echo "::phase-end $PHASE_NAME rc=$rc seconds=$((t1 - PHASE_T0)) at +$((t1 - RUN_START))s"
}
summary() {
  echo; echo "::timing-summary total_seconds=$(( $(date +%s) - RUN_START ))"
  local p; for p in setup shellcheck pytest-structural pytest-task-delivery verification-pilot bats suite-report; do
    [[ -n "${PHASE_SECONDS[$p]:-}" ]] && echo "::timing $p seconds=${PHASE_SECONDS[$p]} rc=${PHASE_RC[$p]}"
  done
}
trap summary EXIT

# Keep generated paths free of group write permission, including ancestors
# of quota fixtures. The guest starts with an empty environment.
umask 022
USER=$(id -un) || exit 1
export USER
if ! W=$(mktemp -d "$HOME/clavain-ci.XXXXXX") || [[ ! -d "$W" ]]; then
  echo "cannot create work directory" >&2; exit 1
fi
BIN=$W/tools/bin
mkdir -p "$BIN" "$W/dl" "$W/os" "$W/interverse" || { echo "cannot create work directories" >&2; exit 1; }
export PATH="$BIN:$PATH"
export UV_CACHE_DIR=$W/uv-cache UV_PYTHON_DOWNLOADS=never UV_PYTHON=/usr/bin/python3 UV_LOCKED=1
# Paths under HOME are abbreviated in reports. Use a private directory
# outside HOME for fixtures in this disposable guest.
TMPDIR=$(mktemp -d /tmp/clavain-tests.XXXXXX) || exit 1
export TMPDIR
# The worker starts the recipe with an empty environment; hosted runners use C.UTF-8,
# and the verdict parsers under test read UTF-8 dashes.
export LANG=C.UTF-8

phase_begin setup
setup() {
  local entry name url sum file
  for entry in "${TOOLS[@]}"; do
    IFS='|' read -r name url sum <<<"$entry"
    file=$W/dl/$name
    curl -fsSL --retry 3 -o "$file" "$url" || { echo "download failed: $name" >&2; return 1; }
    echo "$sum  $file" | sha256sum -c --quiet - || { echo "sha256 mismatch: $name" >&2; return 1; }
  done
  tar -xzf "$W/dl/bats-core" -C "$W/dl" && "$W/dl/bats-core-1.10.0/install.sh" "$W/tools" >/dev/null || return 1
  tar -xJf "$W/dl/shellcheck" -C "$W/dl" && install -m 0755 "$W/dl/shellcheck-v0.9.0/shellcheck" "$BIN/" || return 1
  tar -xzf "$W/dl/uv" -C "$W/dl" && install -m 0755 "$W/dl/uv-x86_64-unknown-linux-gnu/uv" "$BIN/" || return 1
  install -m 0755 "$W/dl/yq" "$BIN/yq" || return 1

  # The workflow's layout: os/Clavain and interverse/interstat side by side.
  git clone -q --no-hardlinks "$PWD" "$W/os/Clavain" && git -C "$W/os/Clavain" checkout -q --detach "$CI_SOURCE_SHA" || return 1
  [[ "$(git -C "$W/os/Clavain" rev-parse HEAD)" == "$CI_SOURCE_SHA" ]] || return 1
  git clone -q "$INTERSTAT_REPO" "$W/interverse/interstat" && git -C "$W/interverse/interstat" checkout -q --detach "$INTERSTAT_SHA" || return 1
  [[ "$(git -C "$W/interverse/interstat" rev-parse HEAD)" == "$INTERSTAT_SHA" ]] || return 1

  # Helpers where test_helper.bash looks first (tests/node_modules); the
  # workflow gets the same two packages from `npm install -g`.
  local libs=$W/os/Clavain/tests/node_modules
  mkdir -p "$libs"
  tar -xzf "$W/dl/bats-support" -C "$libs" && mv "$libs/bats-support-0.3.0" "$libs/bats-support" || return 1
  tar -xzf "$W/dl/bats-assert" -C "$libs" && mv "$libs/bats-assert-2.1.0" "$libs/bats-assert" || return 1

  python3 --version; bats --version; shellcheck --version | sed -n 2p; uv --version; yq --version
  jq --version; sqlite3 --version | cut -d' ' -f1; node --version; git --version
}
setup; rc=$?; phase_end "$rc"
[[ $rc -eq 0 ]] || exit 1

cd "$W/os/Clavain" || exit 1
failed=0

phase_begin shellcheck
# Advisory, exactly as in the workflow.
find hooks/ -maxdepth 1 -name '*.sh' ! -name 'lib-*' ! -name 'lib.sh' -print0 \
  | xargs -0 shellcheck --severity=warning --shell=bash || true
find scripts/ -maxdepth 1 -name '*.sh' ! -name 'lib-*' -print0 \
  | xargs -0 shellcheck --severity=warning --shell=bash || true
phase_end 0

phase_begin pytest-structural
(cd tests && uv run pytest structural/ -v --tb=short); rc=$?
phase_end "$rc"; [[ $rc -eq 0 ]] || failed=1

phase_begin pytest-task-delivery
(cd tests && uv run pytest test_task_delivery.py test_flere_worker.py -v --tb=short); rc=$?
phase_end "$rc"; [[ $rc -eq 0 ]] || failed=1

phase_begin verification-pilot
# The row's previous recipe, run as is so its JUnit contract still gates admission.
bash scripts/ci-verification.sh; rc=$?
phase_end "$rc"; [[ $rc -eq 0 ]] || failed=1

phase_begin bats
tap_file=$W/clavain-shell.tap
summary_file=$W/clavain-shell-summary.json
bats_us0=${EPOCHREALTIME/./}
bats tests/shell/ --recursive --tap 2>&1 | tee "$tap_file" \
  | while IFS= read -r line; do
      tenths=$(( (${EPOCHREALTIME/./} - bats_us0) / 100000 ))
      printf '[+%d.%ds] %s\n' $((tenths / 10)) $((tenths % 10)) "$line" || exit 1
    done
pipe_rc=("${PIPESTATUS[@]}")
suite_rc=${pipe_rc[0]}
phase_end "$suite_rc"
if [[ ${pipe_rc[1]} -ne 0 || ${pipe_rc[2]} -ne 0 ]]; then
  echo "::error:: TAP capture failed (tee rc=${pipe_rc[1]}, timestamp rc=${pipe_rc[2]})"
  failed=1
fi

phase_begin suite-report
report_rc=0
python3 scripts/suite-report.py --format tap --input "$tap_file" \
  --exit-code "$suite_rc" \
  --actions-skip-baseline tests/fixtures/shell-skip-baselines.json \
  --output-json "$summary_file" || report_rc=$?
phase_end "$report_rc"
echo "::suite-summary-json"; cat "$summary_file" 2>/dev/null; echo
if [[ $report_rc -eq 3 ]]; then
  echo "::warning:: Shell coverage changed against the skip baseline; see the delta above."
elif [[ $report_rc -ne 0 ]]; then
  failed=1
fi

[[ $failed -eq 0 ]] || { echo "::result FAIL"; exit 1; }
echo "::result PASS"
