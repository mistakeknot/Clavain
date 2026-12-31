#!/usr/bin/env bats
# Tests for the plan-execution helpers shared by subagent-driven-development and
# executing-plans: sdd-workspace resolves a self-ignoring, per-plan directory
# under .clavain/sdd/; task-brief and review-package write into it; task-start
# and task-done keep the ledger. Ported from superpowers' test-sdd-workspace.sh
# and test-executing-plans-scripts.sh. Scripts run through bash, as the skills
# invoke them, so a stripped exec bit cannot break them.

setup() {
    REPO_ROOT="$(cd "$BATS_TEST_DIRNAME/../.." && pwd)"
    SDD="$REPO_ROOT/skills/executing-plans/scripts"
    EP="$REPO_ROOT/skills/executing-plans/scripts"
    export GIT_AUTHOR_NAME=t GIT_AUTHOR_EMAIL=t@example.com
    export GIT_COMMITTER_NAME=t GIT_COMMITTER_EMAIL=t@example.com
    export GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null
    git init -q -b main "$BATS_TEST_TMPDIR/repo"
    REPO="$(cd "$BATS_TEST_TMPDIR/repo" && git rev-parse --show-toplevel)"
    cd "$REPO"
    printf '# Plan A\n\n## Task 1: First thing\n\nDo the first thing.\n\n## Task 2: Second\n\nSecond.\n' > plan-a.md
    printf '# Plan B\n\n## Task 1: Other thing\n\nDo the other thing.\n' > plan-b.md
    git add plan-a.md plan-b.md
    git commit -qm fixture
}

# The workspace of the plan at LOCATION (repo-relative, or absolute outside it).
ws() {
    local name; name="$(basename "$1" .md)"
    printf '%s/.clavain/sdd/%s-%s\n' "${2:-$REPO}" "$name" "$(printf '%s' "$1" | git hash-object --stdin | cut -c1-12)"
}

commit_file() {
    printf '%s\n' "$1" > "$1.txt"
    git add "$1.txt"
    git commit -qm "$1"
}

@test "sdd-workspace rejects a missing argument or plan file with exit 2" {
    run bash "$SDD/sdd-workspace"
    [ "$status" -eq 2 ]
    run bash "$SDD/sdd-workspace" no-such-plan.md
    [ "$status" -eq 2 ]
}

@test "sdd-workspace gives each plan its own directory under .clavain/sdd" {
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 0 ]
    [ "$output" = "$(ws plan-a.md)" ]
    dir_b="$(bash "$SDD/sdd-workspace" plan-b.md)"
    [ "$dir_b" = "$(ws plan-b.md)" ]
    [ -d "$output" ]
    [ -d "$dir_b" ]
    [ "$(cat "$output/plan-path")" = "plan-a.md" ]
}

@test "the workspace is invisible to git status and git add" {
    dir="$(bash "$SDD/sdd-workspace" plan-a.md)"
    [ "$(cat "$REPO/.clavain/sdd/.gitignore")" = "*" ]
    printf 'x\n' > "$dir/artifact.md"
    [ -z "$(git status --porcelain)" ]
    git add -A
    [ -z "$(git diff --cached --name-only)" ]
}

@test "an existing .clavain/sdd/.gitignore is not overwritten" {
    own=$'*\n!.gitignore\n!*/\n!*/progress.md'
    mkdir -p .clavain/sdd
    printf '%s\n' "$own" > .clavain/sdd/.gitignore
    git add -f .clavain/sdd/.gitignore
    git commit -qm own-ignore
    bash "$SDD/sdd-workspace" plan-a.md >/dev/null
    [ "$(cat .clavain/sdd/.gitignore)" = "$own" ]
    [ -z "$(git status --porcelain -- .clavain/sdd/.gitignore)" ]
}

@test "sdd-workspace fails and creates nothing when run outside a git repository" {
    mkdir -p "$BATS_TEST_TMPDIR/nogit"
    printf '# P\n' > "$BATS_TEST_TMPDIR/nogit/plan.md"
    cd "$BATS_TEST_TMPDIR/nogit"
    run env GIT_CEILING_DIRECTORIES="$BATS_TEST_TMPDIR" bash "$SDD/sdd-workspace" plan.md
    [ "$status" -ne 0 ]
    [ ! -e "$BATS_TEST_TMPDIR/nogit/.clavain" ]
    [ ! -e "$BATS_TEST_TMPDIR/.clavain" ]
}

@test "sdd-workspace refuses a .clavain/sdd/.gitignore that is not a regular file" {
    mkdir -p .clavain/sdd/.gitignore
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [[ "$output" == *"not a regular file"* ]]
}

@test "sdd-workspace refuses a symlinked .clavain/sdd/.gitignore even to a regular file" {
    mkdir -p .clavain/sdd
    printf '*\n' > "$BATS_TEST_TMPDIR/real-ignore"
    ln -s "$BATS_TEST_TMPDIR/real-ignore" .clavain/sdd/.gitignore
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [[ "$output" == *"not a regular file"* ]]
}

@test "same-basename plans get distinct workspaces and keep both briefs" {
    mkdir -p docs/alpha docs/beta
    printf '# A\n\n## Task 1: Alpha\n\nAlpha-only requirement text.\n' > docs/alpha/plan.md
    printf '# B\n\n## Task 1: Beta\n\nBeta-only requirement text.\n' > docs/beta/plan.md
    dir_alpha="$(bash "$SDD/sdd-workspace" docs/alpha/plan.md)"
    dir_beta="$(bash "$SDD/sdd-workspace" docs/beta/plan.md)"
    [ "$dir_alpha" = "$(ws docs/alpha/plan.md)" ]
    [ "$dir_beta" = "$(ws docs/beta/plan.md)" ]
    bash "$SDD/task-brief" docs/alpha/plan.md 1 >/dev/null
    bash "$SDD/task-brief" docs/beta/plan.md 1 >/dev/null
    grep -q "Alpha-only requirement text." "$dir_alpha/task-1-brief.md"
    grep -q "Beta-only requirement text." "$dir_beta/task-1-brief.md"
}

@test "relative, absolute and ../ spellings of one plan share a workspace" {
    mkdir -p docs/alpha docs/beta
    printf '# A\n\n## Task 1: Alpha\n\nAlpha.\n' > docs/alpha/plan.md
    rel="$(bash "$SDD/sdd-workspace" docs/alpha/plan.md)"
    [ "$rel" = "$(bash "$SDD/sdd-workspace" .//docs/./alpha//plan.md)" ]
    abs="$(bash "$SDD/sdd-workspace" "$REPO/docs/alpha/plan.md")"
    dotdot="$(cd docs/beta && bash "$SDD/sdd-workspace" ../alpha/plan.md)"
    [ "$rel" = "$abs" ]
    [ "$rel" = "$dotdot" ]
    [ "$(cat "$rel/plan-path")" = "docs/alpha/plan.md" ]
}

@test "a non-empty markerless directory is never adopted" {
    printf '# Foo\n\n## Task 1: Foo\n\nFoo.\n' > foo.md
    mkdir -p .clavain/sdd/foo
    printf 'ledger\n' > .clavain/sdd/foo/progress.md
    run bash "$SDD/sdd-workspace" foo.md
    [ "$status" -eq 0 ]
    [ "$output" = "$(ws foo.md)" ]
    [ ! -e .clavain/sdd/foo/plan-path ]
    [ "$(cat .clavain/sdd/foo/progress.md)" = "ledger" ]
}

@test "an unwritable workspace base fails fast instead of looping" {
    printf '# Foo\n\n## Task 1: Foo\n\nFoo.\n' > foo.md
    mkdir -p .clavain
    printf 'not a directory\n' > .clavain/sdd
    run timeout 10 bash "$SDD/sdd-workspace" foo.md
    [ "$status" -eq 2 ]
    [[ "$output" == *"cannot create SDD workspace"* ]]
}

@test "a plan in progress keeps the workspace an earlier version gave it" {
    mkdir -p docs/one docs/two docs/three docs/four
    for d in one two three four; do printf '# P\n' > "docs/$d/plan.md"; done
    mkdir -p .clavain/sdd/plan .clavain/sdd/plan-two .clavain/sdd/plan-three-2
    printf 'docs/one/plan.md\n' > .clavain/sdd/plan/plan-path
    printf 'docs/two/plan.md\n' > .clavain/sdd/plan-two/plan-path
    printf 'docs/three/plan.md\n' > .clavain/sdd/plan-three-2/plan-path
    printf 'ledger one\n' > .clavain/sdd/plan/progress.md
    [ "$(bash "$SDD/sdd-workspace" docs/one/plan.md)" = "$REPO/.clavain/sdd/plan" ]
    [ "$(bash "$SDD/sdd-workspace" docs/two/plan.md)" = "$REPO/.clavain/sdd/plan-two" ]
    [ "$(bash "$SDD/sdd-workspace" docs/three/plan.md)" = "$REPO/.clavain/sdd/plan-three-2" ]
    # Another plan of the same name never gets one of them.
    [ "$(bash "$SDD/sdd-workspace" docs/four/plan.md)" = "$(ws docs/four/plan.md)" ]
    [ "$(cat .clavain/sdd/plan/progress.md)" = "ledger one" ]
    # A workspace made here stays, even if an earlier version later makes one.
    mkdir .clavain/sdd/plan-four
    printf 'docs/four/plan.md\n' > .clavain/sdd/plan-four/plan-path
    [ "$(bash "$SDD/sdd-workspace" docs/four/plan.md)" = "$(ws docs/four/plan.md)" ]
    # The earlier workspace is still found once the plan is deleted.
    rm docs/two/plan.md
    [ "$(bash "$SDD/sdd-workspace" docs/two/plan.md)" = "$REPO/.clavain/sdd/plan-two" ]
}

@test "an out-of-repo plan gets a basename slug and an absolute marker" {
    mkdir -p "$BATS_TEST_TMPDIR/outside"
    printf '# R\n\n## Task 1: R\n\nR.\n' > "$BATS_TEST_TMPDIR/outside/remote-plan.md"
    outside="$(cd "$BATS_TEST_TMPDIR/outside" && pwd -P)/remote-plan.md"
    run bash "$SDD/sdd-workspace" "$BATS_TEST_TMPDIR/outside/remote-plan.md"
    [ "$output" = "$(ws "$outside")" ]
    [ "$(cat "$output/plan-path")" = "$outside" ]
}

@test "a linked worktree resolves its own workspace" {
    main_dir="$(bash "$SDD/sdd-workspace" plan-a.md)"
    git worktree add -q "$BATS_TEST_TMPDIR/wt" -b wt-feature
    wt_root="$(cd "$BATS_TEST_TMPDIR/wt" && git rev-parse --show-toplevel)"
    wt_dir="$(cd "$wt_root" && bash "$SDD/sdd-workspace" plan-a.md)"
    [ "$wt_dir" = "$(ws plan-a.md "$wt_root")" ]
    [ "$wt_dir" != "$main_dir" ]
    printf 'y\n' > "$wt_dir/artifact.md"
    [ -z "$(cd "$wt_root" && git status --porcelain)" ]
}

@test "task-brief extracts only the named task and ignores headings inside fences" {
    printf '# P\n\n## Task 1: One\n\n```md\n## Task 2: fenced\n```\n\nOne body.\n\n## Task 10: Ten\n\nTen body.\n' > fenced.md
    run bash "$SDD/task-brief" fenced.md 1
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws fenced.md)/task-1-brief.md: "*" lines" ]]
    brief="$(ws fenced.md)/task-1-brief.md"
    grep -q "One body." "$brief"
    grep -q "## Task 2: fenced" "$brief"
    run grep -q "Ten body." "$brief"
    [ "$status" -eq 1 ]
    run bash "$SDD/task-brief" fenced.md 7
    [ "$status" -eq 3 ]
}

@test "task-brief works when sdd-workspace has lost its exec bit" {
    mkdir -p "$BATS_TEST_TMPDIR/stripped"
    cp "$SDD/sdd-repo" "$SDD/sdd-workspace" "$SDD/task-brief" "$BATS_TEST_TMPDIR/stripped/"
    chmod -x "$BATS_TEST_TMPDIR/stripped/"*
    run bash "$BATS_TEST_TMPDIR/stripped/task-brief" plan-b.md 1
    [ "$status" -eq 0 ]
    [ -f "$(ws plan-b.md)/task-1-brief.md" ]
}

@test "review-package writes a per-range diff under the plan's workspace" {
    commit_file c1
    run bash "$SDD/review-package" plan-a.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws plan-a.md)/review-"*".diff: 1 commit(s), "* ]]
    run bash "$SDD/review-package" plan-a.md HEAD~1 HEAD "$BATS_TEST_TMPDIR/explicit.diff"
    [ "$status" -eq 0 ]
    grep -q "^## Diff" "$BATS_TEST_TMPDIR/explicit.diff"
    run bash "$SDD/review-package" HEAD~1 HEAD
    [ "$status" -eq 2 ]
}

@test "review-package rejects non-descendant and empty ranges with exit 3" {
    commit_file c1
    divergent="$(git commit-tree 'HEAD~1^{tree}' -p HEAD~1 -m divergent)"
    run bash "$SDD/review-package" plan-a.md "$divergent" HEAD
    [ "$status" -eq 3 ]
    [[ "$output" == *"not a descendant"* ]]
    run bash "$SDD/review-package" plan-a.md HEAD HEAD
    [ "$status" -eq 3 ]
    [[ "$output" == *"empty commit range"* ]]
}

@test "task-start prints the brief path and BASE in one call" {
    run bash "$EP/task-start" plan-a.md
    [ "$status" -eq 2 ]
    base="$(git rev-parse HEAD)"
    run bash "$EP/task-start" plan-a.md 1
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = "brief: $(ws plan-a.md)/task-1-brief.md" ]
    [ "${lines[1]}" = "base: $base" ]
    [ -s "$(ws plan-a.md)/task-1-brief.md" ]
}

@test "task-done records a passing task with its range and result" {
    base="$(git rev-parse HEAD)"
    commit_file task1
    head="$(git rev-parse HEAD)"
    run bash "$EP/task-done" plan-a.md 1 "$base" -- sh -c 'echo "Ran 3 tests"; echo OK'
    [ "$status" -eq 0 ]
    [[ "$output" == *"OK"* ]]
    ledger="$(ws plan-a.md)/progress.md"
    [ "$(head -n 1 "$ledger")" = "# SDD ledger — plan: plan-a.md" ]
    grep -qF "Task 1: complete (commits ${base:0:7}..${head:0:7}, tests: sh -c 'echo \"Ran 3 tests\"; echo OK' → exit 0 — OK (log: task-1-tests.log))" "$ledger"
    [ -s "$(ws plan-a.md)/task-1-tests.log" ]
}

@test "task-done refuses to record a failing task" {
    base="$(git rev-parse HEAD)"
    run bash "$EP/task-done" plan-a.md 2 "$base" -- sh -c 'echo "FAILED (errors=1)"; exit 1'
    [ "$status" -eq 1 ]
    [[ "$output" == *"FAILED"* ]]
    [[ "$output" == *"NOT recorded"* ]]
    run grep -qs "Task 2: complete" "$(ws plan-a.md)/progress.md"
    [ "$status" -ne 0 ]
    run bash "$EP/task-done" plan-a.md 2 "$base" sh -c true
    [ "$status" -eq 2 ]
}

@test "task-start and task-done work with stripped exec bits" {
    mkdir -p "$BATS_TEST_TMPDIR/pkg/executing-plans/scripts"
    cp "$EP/task-start" "$EP/task-done" "$SDD/sdd-repo" "$SDD/sdd-workspace" "$SDD/task-brief" "$BATS_TEST_TMPDIR/pkg/executing-plans/scripts/"
    chmod -x "$BATS_TEST_TMPDIR"/pkg/executing-plans/scripts/*
    base="$(git rev-parse HEAD)"
    run bash "$BATS_TEST_TMPDIR/pkg/executing-plans/scripts/task-start" plan-b.md 1
    [ "$status" -eq 0 ]
    commit_file t1
    run bash "$BATS_TEST_TMPDIR/pkg/executing-plans/scripts/task-done" plan-b.md 1 "$base" -- true
    [ "$status" -eq 0 ]
    grep -qF "tests: true → exit 0 (no output), log: task-1-tests.log)" "$(ws plan-b.md)/progress.md"
}

@test "sdd-repo --with-commit refuses a git repository with no commits yet" {
    git init -q -b main "$BATS_TEST_TMPDIR/empty-repo"
    cd "$BATS_TEST_TMPDIR/empty-repo"
    run bash "$SDD/sdd-repo"
    [ "$status" -eq 0 ]
    run bash "$SDD/sdd-repo" --with-commit
    [ "$status" -eq 2 ]
    [[ "$output" == *"with at least one commit"* ]]
    [[ "$output" == *"git said:"* ]]
}

@test "sdd-workspace, task-brief, and review-package accept -C DIR" {
    git worktree add -q "$BATS_TEST_TMPDIR/wt-c" -b wt-c-branch
    wt_root="$(cd "$BATS_TEST_TMPDIR/wt-c" && git rev-parse --show-toplevel)"
    (cd "$wt_root" && printf 'wt\n' > wt.txt && git add wt.txt && git commit -qm "wt change")
    cd "$BATS_TEST_TMPDIR"
    run bash "$SDD/sdd-workspace" -C "$wt_root" plan-a.md
    [ "$status" -eq 0 ]
    [ "$output" = "$(ws plan-a.md "$wt_root")" ]
    run bash "$SDD/task-brief" -C "$wt_root" plan-a.md 1
    [ "$status" -eq 0 ]
    [ -f "$(ws plan-a.md "$wt_root")/task-1-brief.md" ]
    run bash "$SDD/review-package" -C "$wt_root" plan-a.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws plan-a.md "$wt_root")/review-"* ]]
    run bash "$SDD/sdd-workspace" -C "$BATS_TEST_TMPDIR/no-such-dir" plan-a.md
    [ "$status" -eq 2 ]
}

@test "deleted plan resolves claimed workspace, cached brief, and review package" {
    mkdir -p docs/tmpplan
    printf '# Del\n\n## Task 1: Delete me\n\nRemove plan later.\n' > docs/tmpplan/gone.md
    ws="$(bash "$SDD/sdd-workspace" docs/tmpplan/gone.md)"
    bash "$SDD/task-brief" docs/tmpplan/gone.md 1 >/dev/null
    commit_file after-plan
    rm -rf docs/tmpplan
    run bash "$SDD/sdd-workspace" docs/tmpplan/gone.md
    [ "$status" -eq 0 ]
    [ "$output" = "$ws" ]
    run bash "$SDD/task-brief" docs/tmpplan/gone.md 1
    [ "$status" -eq 0 ]
    [[ "$output" == *"serving cached brief"* ]]
    run bash "$SDD/review-package" docs/tmpplan/gone.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $ws/review-"* ]]
    run bash "$SDD/review-package" docs/tmpplan/never-claimed.md HEAD~1 HEAD "$BATS_TEST_TMPDIR/out.diff"
    [ "$status" -eq 2 ]
}

@test "review-package rejects non-commit objects and emits full commit messages" {
    printf 'hello\n' > body.txt
    git add body.txt
    git commit -qm $'subject line\n\ndetailed body text'
    run bash "$SDD/review-package" plan-a.md 'HEAD^{tree}' HEAD
    [ "$status" -eq 2 ]
    [[ "$output" == *"bad BASE"* ]]
    out="$BATS_TEST_TMPDIR/pkg.diff"
    run bash "$SDD/review-package" plan-a.md HEAD~1 HEAD "$out"
    [ "$status" -eq 0 ]
    grep -q "detailed body text" "$out"
}

@test "task-brief supports flexible IDs, plan header preamble, and final-task footer bound" {
    cat > flex.md <<'EOF'
# Flex Plan

> **For agentic workers:** REQUIRED SUB-SKILL: executing-plans

## Global Constraints
- Must stay deterministic.

---

## Phase 1: Setup

## Task A1: Alpha

Alpha step.

## Task 6: Six

Six step.

### Task 6b: Six-B

Six-B step.

## Task 2.1: Final task

Final step.

## Post-Plan Verification

Closing check outside briefs.
EOF
    bash "$SDD/task-brief" flex.md A1 >/dev/null
    brief_a1="$(ws flex.md)/task-A1-brief.md"
    grep -q "Must stay deterministic." "$brief_a1"
    run grep -q "For agentic workers" "$brief_a1"
    [ "$status" -eq 1 ]
    grep -q "Alpha step." "$brief_a1"
    run grep -q "Six step." "$brief_a1"
    [ "$status" -eq 1 ]

    bash "$SDD/task-brief" flex.md 6 >/dev/null
    brief_6="$(ws flex.md)/task-6-brief.md"
    grep -q "Six step." "$brief_6"
    grep -q "Six-B step." "$brief_6"

    bash "$SDD/task-brief" flex.md 6b >/dev/null
    brief_6b="$(ws flex.md)/task-6b-brief.md"
    grep -q "Six-B step." "$brief_6b"
    run grep -q "Six step." "$brief_6b"
    [ "$status" -eq 1 ]

    run bash "$SDD/task-brief" flex.md 2.1
    [ "$status" -eq 0 ]
    [[ "$output" == *"Post-Plan Verification"* ]]
    brief_last="$(ws flex.md)/task-2.1-brief.md"
    grep -q "Final step." "$brief_last"
    run grep -q "Closing check outside briefs." "$brief_last"
    [ "$status" -eq 1 ]
}

@test "task-brief refuses unclosed fence hiding tasks, hints on non-English headings, and rejects symlink output" {
    cat > unclosed.md <<'EOF'
# Unclosed

## Task 1: First

```bash
echo oops

## Task 2: Hidden
EOF
    run bash "$SDD/task-brief" unclosed.md 1
    [ "$status" -eq 4 ]
    [[ "$output" == *"never closes"* ]]

    cat > spanish.md <<'EOF'
# Plan

## Tarea 1: Uno

Contenido.
EOF
    run bash "$SDD/task-brief" spanish.md 1
    [ "$status" -eq 3 ]
    [[ "$output" == *'English word "Task"'* ]]
    [[ "$output" == *"## Tarea 1: Uno"* ]]

    ln -s "$BATS_TEST_TMPDIR/target.md" "$BATS_TEST_TMPDIR/link.md"
    run bash "$SDD/task-brief" plan-a.md 1 "$BATS_TEST_TMPDIR/link.md"
    [ "$status" -eq 2 ]
    [[ "$output" == *"symlink"* ]]
}

@test "deleted-plan recovery enforces .gitignore invariant on missing, symlink, and directory" {
    mkdir -p docs/delcheck
    printf '# DelCheck\n\n## Task 1: One\n\nBody.\n' > docs/delcheck/plan.md
    ws="$(bash "$SDD/sdd-workspace" docs/delcheck/plan.md)"
    rm -rf docs/delcheck

    # Missing .gitignore is recreated so the workspace stays git-ignored
    rm -f "$REPO/.clavain/sdd/.gitignore"
    run bash "$SDD/sdd-workspace" docs/delcheck/plan.md
    [ "$status" -eq 0 ]
    [ "$output" = "$ws" ]
    [ -f "$REPO/.clavain/sdd/.gitignore" ]
    [ ! -L "$REPO/.clavain/sdd/.gitignore" ]
    [ "$(cat "$REPO/.clavain/sdd/.gitignore")" = "*" ]

    # Symlinked .gitignore is refused
    rm -f "$REPO/.clavain/sdd/.gitignore"
    printf '*\n' > "$BATS_TEST_TMPDIR/fake-ignore"
    ln -s "$BATS_TEST_TMPDIR/fake-ignore" "$REPO/.clavain/sdd/.gitignore"
    run bash "$SDD/sdd-workspace" docs/delcheck/plan.md
    [ "$status" -eq 2 ]
    [[ "$output" == *"not a regular file"* ]]

    # Directory .gitignore is refused
    rm -f "$REPO/.clavain/sdd/.gitignore"
    mkdir -p "$REPO/.clavain/sdd/.gitignore"
    run bash "$SDD/sdd-workspace" docs/delcheck/plan.md
    [ "$status" -eq 2 ]
    [[ "$output" == *"not a regular file"* ]]
}

@test "task-brief preserves Global Constraints when plan title starts with a phase word" {
    cat > phase-title.md <<'EOF'
# Phase 2 Deployment Plan

**Goal:** Ship safely.

## Global Constraints
- Never skip smoke checks.

---

## Phase 1: Setup

Phase intro text that should be skipped.

## Task 1: Deploy

Run deploy step.
EOF
    run bash "$SDD/task-brief" phase-title.md 1
    [ "$status" -eq 0 ]
    brief="$(ws phase-title.md)/task-1-brief.md"
    grep -q "Phase 2 Deployment Plan" "$brief"
    grep -q "Never skip smoke checks." "$brief"
    run grep -q "Phase intro text that should be skipped." "$brief"
    [ "$status" -eq 1 ]
    grep -q "Run deploy step." "$brief"
}

@test "task-brief keeps a level-one phase intro after the plan title out of briefs" {
    cat > h1-phases.md <<'EOF'
# Rollout Plan

**Goal:** Ship safely.

# Phase 1: Setup

Phase one intro.

# Global Constraints
- Never skip smoke checks.

# Phase 2: Deploy

Phase two intro.

## Task 1: Deploy

Run deploy step.
EOF
    run bash "$SDD/task-brief" h1-phases.md 1
    [ "$status" -eq 0 ]
    brief="$(ws h1-phases.md)/task-1-brief.md"
    grep -q "Ship safely." "$brief"
    grep -q "Never skip smoke checks." "$brief"
    grep -q "Run deploy step." "$brief"
    run grep -E "Phase (1|2|one|two)" "$brief"
    [ "$status" -eq 1 ]
}

@test "a plan reached through a symlink and .. gets its real plan's workspace" {
    mkdir -p beta/sub
    printf '# Root\n\n## Task 1: A\n\nroot text\n' > plan.md
    printf '# Beta\n\n## Task 1: B\n\nbeta text\n' > beta/plan.md
    ln -s beta/sub link
    grep -q "beta text" link/../plan.md
    root_dir=$(bash "$SDD/sdd-workspace" plan.md)
    link_dir=$(bash "$SDD/sdd-workspace" link/../plan.md)
    [ "$root_dir" != "$link_dir" ]
    [ "$link_dir" = "$(bash "$SDD/sdd-workspace" beta/plan.md)" ]
    bash "$SDD/task-brief" plan.md 1
    bash "$SDD/task-brief" link/../plan.md 1
    grep -q "root text" "$root_dir/task-1-brief.md"
    grep -q "beta text" "$link_dir/task-1-brief.md"
    # Once deleted, each spelling still finds the same workspace.
    rm beta/plan.md
    [ "$(bash "$SDD/sdd-workspace" link/../plan.md)" = "$link_dir" ]
}

@test "many simultaneous starts of one plan share one workspace" {
    mkdir -p a b
    printf '# A\n' > a/race.md; printf '# B\n' > b/race.md
    pids=()
    for i in 1 2 3 4 5 6 7 8 9 10; do
        bash "$SDD/sdd-workspace" a/race.md > "$BATS_TEST_TMPDIR/a.$i" &
        pids+=("$!")
        bash "$SDD/sdd-workspace" b/race.md > "$BATS_TEST_TMPDIR/b.$i" &
        pids+=("$!")
    done
    for pid in "${pids[@]}"; do
        wait "$pid"
    done
    for i in 1 2 3 4 5 6 7 8 9 10; do
        [ "$(wc -l < "$BATS_TEST_TMPDIR/a.$i" | tr -d ' ')" -eq 1 ]
        [ "$(cat "$BATS_TEST_TMPDIR/a.$i")" = "$(ws a/race.md)" ]
        [ "$(wc -l < "$BATS_TEST_TMPDIR/b.$i" | tr -d ' ')" -eq 1 ]
        [ "$(cat "$BATS_TEST_TMPDIR/b.$i")" = "$(ws b/race.md)" ]
    done
    [ "$(cat "$(ws a/race.md)/plan-path")" = "a/race.md" ]
    [ "$(cat "$(ws b/race.md)/plan-path")" = "b/race.md" ]
}

@test "a start paused before it wrote plan-path does not split the progress" {
    printf '# Race\n' > race.md
    # What a second start finds at that moment: the directory, no plan-path
    # yet or an empty one. No hard links or locks are involved.
    mkdir -p "$(ws race.md)"
    [ "$(bash "$SDD/sdd-workspace" race.md)" = "$(ws race.md)" ]
    : > "$(ws race.md)/plan-path"
    [ "$(bash "$SDD/sdd-workspace" race.md)" = "$(ws race.md)" ]
    [ "$(cat "$(ws race.md)/plan-path")" = "race.md" ]
}

@test "a deleted plan's unclear path is refused, not matched to another plan" {
    mkdir -p beta/sub real
    printf '# Root\n\n## Task 1: A\n\nroot text\n' > plan.md
    printf '# Beta\n\n## Task 1: B\n\nbeta text\n' > beta/plan.md
    printf '# Real\n\n## Task 1: R\n\nreal text\n' > real/plan.md
    ln -s beta/sub link; ln -s real alias
    for p in plan.md link/../plan.md alias/plan.md; do bash "$SDD/task-brief" "$p" 1; done
    root_dir=$(bash "$SDD/sdd-workspace" plan.md)
    base=$(git rev-parse HEAD)
    rmdir beta/sub; rm -r real
    for p in link/../plan.md "$REPO/link/../plan.md" gone/../plan.md alias/plan.md; do
        run bash "$SDD/sdd-workspace" "$p"
        [ "$status" -eq 2 ]
        [[ "$output" == *"unclear"* ]]
        run bash "$EP/task-start" "$p" 1
        [ "$status" -eq 2 ]
        run bash "$EP/task-done" "$p" 1 "$base" -- true
        [ "$status" -eq 2 ]
    done
    [ ! -e "$root_dir/progress.md" ]
    # The plain paths still work, before and after deletion.
    [ "$(bash "$SDD/sdd-workspace" beta/plan.md)" = "$(ws beta/plan.md)" ]
    [ "$(bash "$SDD/sdd-workspace" real/plan.md)" = "$(ws real/plan.md)" ]
}

@test "-C DIR follows a symlink and .. to the checkout git would use" {
    git worktree add -q "$BATS_TEST_TMPDIR/linked" -b linked-branch
    wt_root="$(cd "$BATS_TEST_TMPDIR/linked" && git rev-parse --show-toplevel)"
    mkdir "$wt_root/sub"
    (cd "$wt_root" && commit_file linked-change)
    ln -s "$wt_root/sub" wtlink
    for d in wtlink/.. "$REPO/wtlink/.."; do
        [ "$(git -C "$d" rev-parse --show-toplevel)" = "$wt_root" ]
        [ "$(bash "$SDD/sdd-workspace" -C "$d" plan-a.md)" = "$(ws plan-a.md "$wt_root")" ]
        run bash "$SDD/task-brief" -C "$d" plan-a.md 1
        [[ "$output" == "wrote $(ws plan-a.md "$wt_root")/"* ]]
        run bash "$SDD/review-package" -C "$d" plan-a.md HEAD~1 HEAD
        [[ "$output" == "wrote $(ws plan-a.md "$wt_root")/"* ]]
    done
    [ ! -e "$REPO/.clavain" ]
}

@test "task-brief reads a plan whose file name contains an equals sign" {
    printf '# P\n\n## Task 1: A\n\nequals text\n' > p=q.md
    run bash "$SDD/task-brief" p=q.md 1 </dev/null
    [ "$status" -eq 0 ]
    grep -q "equals text" "$(ws p=q.md)/task-1-brief.md"
}

@test "relative -C DIR ignores CDPATH and produces clean stdout" {
    mkdir -p "$BATS_TEST_TMPDIR/decoy/relwt" "$BATS_TEST_TMPDIR/parent"
    git worktree add -q "$BATS_TEST_TMPDIR/parent/relwt" -b wt-cdpath-branch
    wt_root="$(cd "$BATS_TEST_TMPDIR/parent/relwt" && git rev-parse --show-toplevel)"
    (cd "$wt_root" && printf 'cdpath\n' > cdpath.txt && git add cdpath.txt && git commit -qm "cdpath commit")
    cd "$BATS_TEST_TMPDIR/parent"

    run env CDPATH="$BATS_TEST_TMPDIR/decoy" bash "$SDD/sdd-workspace" -C relwt plan-a.md
    [ "$status" -eq 0 ]
    [ "$output" = "$(ws plan-a.md "$wt_root")" ]

    run env CDPATH="$BATS_TEST_TMPDIR/decoy" bash "$SDD/task-brief" -C relwt plan-a.md 1
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws plan-a.md "$wt_root")/task-1-brief.md: "*" lines" ]]

    run env CDPATH="$BATS_TEST_TMPDIR/decoy" bash "$SDD/review-package" -C relwt plan-a.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws plan-a.md "$wt_root")/review-"* ]]
}

mode_of() {
    stat -c '%04a' -- "$1" 2>/dev/null || stat -f '%04Lp' -- "$1"
}

@test "sdd-workspace refuses a folder whose plan-path names another plan" {
    plan_hash="$(printf '%s' "plan.md" | git hash-object --stdin | cut -c1-12)"
    other="plan-${plan_hash}.md"
    printf '# New\n\n## Task 1: New\n\nNew text.\n' > plan.md
    printf '# Old\n\n## Task 1: Old\n\nOld text.\n' > "$other"
    # Earlier version gave plan-<hash>.md the folder .clavain/sdd/plan-<hash>.
    mkdir -p ".clavain/sdd/plan-${plan_hash}"
    printf '%s\n' "$other" > ".clavain/sdd/plan-${plan_hash}/plan-path"
    printf 'old brief\n' > ".clavain/sdd/plan-${plan_hash}/task-1-brief.md"

    run bash "$SDD/sdd-workspace" plan.md
    [ "$status" -eq 2 ]
    run bash "$SDD/task-brief" plan.md 1
    [ "$status" -eq 2 ]
    [ "$(cat ".clavain/sdd/plan-${plan_hash}/plan-path")" = "$other" ]
    [ "$(cat ".clavain/sdd/plan-${plan_hash}/task-1-brief.md")" = "old brief" ]
    # The original owner still keeps its folder.
    [ "$(bash "$SDD/sdd-workspace" "$other")" = "$REPO/.clavain/sdd/plan-${plan_hash}" ]
    # A deleted plan.md must not adopt the other plan's folder either.
    rm plan.md
    run bash "$SDD/sdd-workspace" plan.md
    [ "$status" -eq 2 ]
    # If plan.md already had a legacy workspace, it still finds that one.
    printf '# New\n' > plan.md
    mkdir -p ".clavain/sdd/plan"
    printf 'plan.md\n' > ".clavain/sdd/plan/plan-path"
    [ "$(bash "$SDD/sdd-workspace" plan.md)" = "$REPO/.clavain/sdd/plan" ]
}

@test "sdd-workspace refuses symlinked .clavain, .clavain/sdd, or workspace folders" {
    outside="$BATS_TEST_TMPDIR/outside-ws"
    mkdir -p "$outside"

    # Symlinked .clavain (live and dangling)
    ln -s "$outside" .clavain
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ -z "$(ls -A "$outside")" ]
    rm .clavain
    ln -s "$BATS_TEST_TMPDIR/dangling-clavain" .clavain
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -e "$BATS_TEST_TMPDIR/dangling-clavain" ]
    rm .clavain

    # Symlinked .clavain/sdd (live and dangling)
    mkdir -p .clavain
    ln -s "$outside" .clavain/sdd
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ -z "$(ls -A "$outside")" ]
    rm .clavain/sdd
    ln -s "$BATS_TEST_TMPDIR/dangling-sdd" .clavain/sdd
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -e "$BATS_TEST_TMPDIR/dangling-sdd" ]
    rm .clavain/sdd

    # Symlinked hashed workspace folder (live and dangling)
    mkdir -p .clavain/sdd
    ln -s "$outside" "$(ws plan-a.md)"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ -z "$(ls -A "$outside")" ]
    rm "$(ws plan-a.md)"
    ln -s "$BATS_TEST_TMPDIR/dangling-ws" "$(ws plan-a.md)"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -e "$BATS_TEST_TMPDIR/dangling-ws" ]
    rm "$(ws plan-a.md)"

    # Symlinked legacy workspace folder matching this plan
    printf 'plan-a.md\n' > "$outside/plan-path"
    ln -s "$outside" .clavain/sdd/plan-a
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
}

@test "sdd-workspace refuses a non-empty workspace without a valid plan-path" {
    mkdir -p "$(ws plan-a.md)"
    printf 'existing\n' > "$(ws plan-a.md)/progress.md"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -e "$(ws plan-a.md)/plan-path" ]
    [ "$(cat "$(ws plan-a.md)/progress.md")" = "existing" ]

    # Empty plan-path alongside other files is still a foreign non-empty dir.
    : > "$(ws plan-a.md)/plan-path"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -s "$(ws plan-a.md)/plan-path" ]
    [ "$(cat "$(ws plan-a.md)/progress.md")" = "existing" ]

    # Hidden file only is also non-empty.
    mkdir -p "$(ws plan-b.md)"
    printf 'hidden\n' > "$(ws plan-b.md)/.stray"
    run bash "$SDD/sdd-workspace" plan-b.md
    [ "$status" -eq 2 ]
    [ ! -e "$(ws plan-b.md)/plan-path" ]
}

@test "sdd-workspace refuses symlinked or non-regular plan-path without following links" {
    mkdir -p "$(ws plan-a.md)"

    # Dangling symlink must be refused and its target never created.
    ln -s "$BATS_TEST_TMPDIR/escaped-plan-path" "$(ws plan-a.md)/plan-path"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -e "$BATS_TEST_TMPDIR/escaped-plan-path" ]
    rm "$(ws plan-a.md)/plan-path"

    # Live symlink to an empty file must be refused and target untouched.
    : > "$BATS_TEST_TMPDIR/empty-target"
    ln -s "$BATS_TEST_TMPDIR/empty-target" "$(ws plan-a.md)/plan-path"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    [ ! -s "$BATS_TEST_TMPDIR/empty-target" ]
    rm "$(ws plan-a.md)/plan-path"

    # Live symlink to a file naming this plan must still be refused.
    printf 'plan-a.md\n' > "$BATS_TEST_TMPDIR/matching-target"
    ln -s "$BATS_TEST_TMPDIR/matching-target" "$(ws plan-a.md)/plan-path"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    rm "$(ws plan-a.md)/plan-path"

    # Directory and FIFO plan-path must be refused without hanging.
    mkdir "$(ws plan-a.md)/plan-path"
    run bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
    rmdir "$(ws plan-a.md)/plan-path"

    mkfifo "$(ws plan-a.md)/plan-path"
    run timeout 5 bash "$SDD/sdd-workspace" plan-a.md
    [ "$status" -eq 2 ]
}

@test "task-brief refuses read-only targets and preserves existing file modes without widening" {
    umask 0022
    bash "$SDD/task-brief" plan-a.md 1 >/dev/null
    brief="$(ws plan-a.md)/task-1-brief.md"

    # Read-only existing brief is refused and left unchanged.
    printf 'keep brief\n' > "$brief"
    chmod 0444 "$brief"
    run bash "$SDD/task-brief" plan-a.md 1
    [ "$status" -eq 2 ]
    [ "$(cat "$brief")" = "keep brief" ]
    chmod 0600 "$brief"

    # Refreshing a 0600 brief keeps mode 0600 under umask 0022, and never widens tmpout.
    wrapbin="$BATS_TEST_TMPDIR/wrapbin"
    mkdir -p "$wrapbin"
    real_chmod="$(command -v chmod)"
    real_mv="$(command -v mv)"
    cat > "$wrapbin/chmod" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$*" >> "$BATS_TEST_TMPDIR/chmod.log"
exec "$real_chmod" "\$@"
EOF
    cat > "$wrapbin/mv" <<EOF
#!/usr/bin/env bash
src=""
for a in "\$@"; do
  case "\$a" in
    -*) ;;
    *) src="\$a"; break ;;
  esac
done
if [ -f "\$src" ]; then
  stat -c '%04a' -- "\$src" 2>/dev/null || stat -f '%04Lp' -- "\$src"
fi >> "$BATS_TEST_TMPDIR/mv-mode.log"
exec "$real_mv" "\$@"
EOF
    chmod +x "$wrapbin/chmod" "$wrapbin/mv"

    run env PATH="$wrapbin:$PATH" bash "$SDD/task-brief" plan-a.md 1
    [ "$status" -eq 0 ]
    [ "$(mode_of "$brief")" = "0600" ]
    grep -q "Do the first thing." "$brief"
    # No chmod call widened group/other bits, and tmpout was 0600 at rename time.
    [ "$(cat "$BATS_TEST_TMPDIR/mv-mode.log")" = "0600" ]
    while IFS= read -r line; do
        [[ "$line" == 0600\ * ]]
    done < "$BATS_TEST_TMPDIR/chmod.log"

    # Read-only explicit OUTFILE is refused and unchanged; 0600 and 0640 keep their modes.
    out="$BATS_TEST_TMPDIR/explicit-brief.md"
    printf 'keep explicit\n' > "$out"
    chmod 0444 "$out"
    run bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 2 ]
    [ "$(cat "$out")" = "keep explicit" ]

    chmod 0600 "$out"
    run bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(mode_of "$out")" = "0600" ]
    grep -q "Do the first thing." "$out"

    chmod 0640 "$out"
    run bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(mode_of "$out")" = "0640" ]

    # Deleted-plan cached-brief copy to OUTFILE enforces the same rules and refuses symlink to cached.
    rm plan-a.md
    printf 'keep cached out\n' > "$out"
    chmod 0444 "$out"
    run bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 2 ]
    [ "$(cat "$out")" = "keep cached out" ]

    chmod 0600 "$out"
    run bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(mode_of "$out")" = "0600" ]
    grep -q "Do the first thing." "$out"

    ln -s "$brief" "$BATS_TEST_TMPDIR/link-to-cached.md"
    run bash "$SDD/task-brief" plan-a.md 1 "$BATS_TEST_TMPDIR/link-to-cached.md"
    [ "$status" -eq 2 ]
}

@test "sdd-workspace treats leading double-slash paths the same as single-slash paths" {
    mkdir -p "$BATS_TEST_TMPDIR/dbl"
    printf '# D\n\n## Task 1: D\n\nD.\n' > "$BATS_TEST_TMPDIR/dbl/plan.md"
    phys="$(cd "$BATS_TEST_TMPDIR/dbl" && pwd -P)/plan.md"
    # Out-of-repo //path vs /path
    single="$(bash "$SDD/sdd-workspace" "$phys")"
    double="$(bash "$SDD/sdd-workspace" "/$phys")"
    [ "$double" = "$single" ]
    [ "$(cat "$single/plan-path")" = "$phys" ]

    # Deleted out-of-repo //path vs /path
    rm -rf "$BATS_TEST_TMPDIR/dbl"
    [ "$(bash "$SDD/sdd-workspace" "/$phys")" = "$single" ]

    # In-repo //path vs /path vs relative
    rel="$(bash "$SDD/sdd-workspace" plan-a.md)"
    [ "$(bash "$SDD/sdd-workspace" "/$REPO/plan-a.md")" = "$rel" ]
    [ "$(cat "$rel/plan-path")" = "plan-a.md" ]
}

@test "task-brief prints exact line count for write-only 0200 target without making it readable" {
    ref="$BATS_TEST_TMPDIR/ref-brief.md"
    bash "$SDD/task-brief" plan-a.md 1 "$ref" >/dev/null
    expected_lines="$(wc -l < "$ref" | tr -d ' ')"

    out="$BATS_TEST_TMPDIR/write-only-brief.md"
    printf 'old secret\n' > "$out"
    chmod 0200 "$out"

    wrapbin="$BATS_TEST_TMPDIR/wrap0200"
    mkdir -p "$wrapbin"
    real_chmod="$(command -v chmod)"
    real_mv="$(command -v mv)"
    cat > "$wrapbin/chmod" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> "$BATS_TEST_TMPDIR/chmod-0200.log"
exec "$real_chmod" "\$@"
EOF
    cat > "$wrapbin/mv" <<EOF
#!/usr/bin/env bash
src=""
for a in "\$@"; do
  case "\$a" in
    -*) ;;
    *) src="\$a"; break ;;
  esac
done
if [ -f "\$src" ]; then
  stat -c '%04a' -- "\$src" 2>/dev/null || stat -f '%04Lp' -- "\$src"
fi >> "$BATS_TEST_TMPDIR/mv-0200.log"
exec "$real_mv" "\$@"
EOF
    chmod +x "$wrapbin/chmod" "$wrapbin/mv"

    run env PATH="$wrapbin:$PATH" bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$output" = "wrote $out: $expected_lines lines" ]
    [ "$(mode_of "$out")" = "0200" ]
    [ "$(cat "$BATS_TEST_TMPDIR/mv-0200.log")" = "0200" ]
    while IFS= read -r m; do
        [ "$(( 8#$m & 0444 ))" -eq 0 ]
    done < "$BATS_TEST_TMPDIR/chmod-0200.log"

    chmod 0600 "$out"
    cmp -s "$ref" "$out"
}

@test "task-brief preserves setuid, setgid, and sticky bits across GNU stat, BSD stat, and ls fallback" {
    out="$BATS_TEST_TMPDIR/special-brief.md"
    printf 'old\n' > "$out"

    # Real filesystem check (GNU stat on Linux) for setuid+setgid+sticky (7644) and sticky+write-only (1200).
    chmod 7644 "$out"
    if [ "$(mode_of "$out")" = "7644" ]; then
        run bash "$SDD/task-brief" plan-a.md 1 "$out"
        [ "$status" -eq 0 ]
        [ "$(mode_of "$out")" = "7644" ]
    fi

    chmod 1200 "$out"
    if [ "$(mode_of "$out")" = "1200" ]; then
        ref="$BATS_TEST_TMPDIR/ref-special.md"
        bash "$SDD/task-brief" plan-a.md 1 "$ref" >/dev/null
        expected_lines="$(wc -l < "$ref" | tr -d ' ')"
        run bash "$SDD/task-brief" plan-a.md 1 "$out"
        [ "$status" -eq 0 ]
        [ "$output" = "wrote $out: $expected_lines lines" ]
        [ "$(mode_of "$out")" = "1200" ]
        chmod 0600 "$out"
    fi

    # Deterministic checks for all three file_mode branches via shimmed stat/ls and logged chmod.
    real_chmod="$(command -v chmod)"

    # 1. GNU stat (-c %a) returning 7644
    gnu_bin="$BATS_TEST_TMPDIR/gnu-bin"
    mkdir -p "$gnu_bin"
    cat > "$gnu_bin/stat" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "-c" ]; then
  printf '7644\n'
  exit 0
fi
exit 1
EOF
    cat > "$gnu_bin/chmod" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> "$BATS_TEST_TMPDIR/gnu-chmod.log"
exec "$real_chmod" 0644 "\$2"
EOF
    chmod +x "$gnu_bin/stat" "$gnu_bin/chmod"
    chmod 0644 "$out"
    run env PATH="$gnu_bin:$PATH" bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(tail -n 1 "$BATS_TEST_TMPDIR/gnu-chmod.log")" = "7644" ]

    # 2. BSD stat (-f %p) returning 107644 (regular file + 7644)
    bsd_bin="$BATS_TEST_TMPDIR/bsd-bin"
    mkdir -p "$bsd_bin"
    cat > "$bsd_bin/stat" <<'EOF'
#!/usr/bin/env bash
if [ "${1:-}" = "-f" ]; then
  printf '107644\n'
  exit 0
fi
exit 1
EOF
    cat > "$bsd_bin/chmod" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> "$BATS_TEST_TMPDIR/bsd-chmod.log"
exec "$real_chmod" 0644 "\$2"
EOF
    chmod +x "$bsd_bin/stat" "$bsd_bin/chmod"
    run env PATH="$bsd_bin:$PATH" bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(tail -n 1 "$BATS_TEST_TMPDIR/bsd-chmod.log")" = "7644" ]

    # 3. POSIX ls -ld fallback: uppercase S/T (no exec -> 7644) and lowercase s/t (with exec -> 7755)
    ls_bin="$BATS_TEST_TMPDIR/ls-bin"
    mkdir -p "$ls_bin"
    cat > "$ls_bin/stat" <<'EOF'
#!/usr/bin/env bash
exit 1
EOF
    cat > "$ls_bin/ls" <<'EOF'
#!/usr/bin/env bash
shift $(( $# - 1 ))
printf '%s 1 user group 0 Jan  1 00:00 %s\n' "$FAKE_LS_MODE" "$1"
EOF
    cat > "$ls_bin/chmod" <<EOF
#!/usr/bin/env bash
printf '%s\n' "\$1" >> "$BATS_TEST_TMPDIR/ls-chmod.log"
exec "$real_chmod" 0644 "\$2"
EOF
    chmod +x "$ls_bin/stat" "$ls_bin/ls" "$ls_bin/chmod"

    run env PATH="$ls_bin:$PATH" FAKE_LS_MODE="-rwSr-Sr-T" bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(tail -n 1 "$BATS_TEST_TMPDIR/ls-chmod.log")" = "7644" ]

    run env PATH="$ls_bin:$PATH" FAKE_LS_MODE="-rwsr-sr-t" bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -eq 0 ]
    [ "$(tail -n 1 "$BATS_TEST_TMPDIR/ls-chmod.log")" = "7755" ]
}

@test "task-brief ends a task before the next phase heading without cutting subsections or fences" {
    cat > phased.md <<'EOF'
# Phased Plan

## Global Constraints
- Keep phases separate.

## Phase 1: Setup

Phase 1 intro that belongs in no brief.

### Task 1: First

First body.

#### Implementation
Keep this subsection.

#### Phase 1 details
Keep this phase-named subsection of Task 1.

```md
## Phase 2: Fenced heading
Fenced phase intro.
```

After fence in Task 1.

## Phase 2: Core

Phase 2 intro that must not leak into Task 1.

### Task 2: Second

Second body.
EOF

    err="$BATS_TEST_TMPDIR/phased.err"
    run bash -c 'bash "$1" "$2" "$3" 2>"$4"' _ "$SDD/task-brief" phased.md 1 "$err"
    [ "$status" -eq 0 ]
    # Non-final task warns on stderr with the non-final cut message (not the last-task footer warning).
    [[ "$output" == "wrote $(ws phased.md)/task-1-brief.md: "*" lines" ]]
    [ "$(cat "$err")" = 'task-brief: Task 1 brief ends before the heading "## Phase 2: Core", and the text from that heading to the next task is in no brief' ]
    brief1="$(ws phased.md)/task-1-brief.md"
    grep -q "Keep phases separate." "$brief1"
    grep -q "First body." "$brief1"
    grep -q "Keep this subsection." "$brief1"
    grep -q "Keep this phase-named subsection of Task 1." "$brief1"
    grep -q "## Phase 2: Fenced heading" "$brief1"
    grep -q "After fence in Task 1." "$brief1"
    run grep -q "Phase 1 intro that belongs in no brief." "$brief1"
    [ "$status" -eq 1 ]
    run grep -q "## Phase 2: Core" "$brief1"
    [ "$status" -eq 1 ]
    run grep -q "Phase 2 intro that must not leak into Task 1." "$brief1"
    [ "$status" -eq 1 ]
    run grep -q "Second body." "$brief1"
    [ "$status" -eq 1 ]

    # Same-depth phase and task headings (## Phase 2 after ## Task 1)
    cat > flat-phased.md <<'EOF'
# Flat Phased Plan

## Phase 1: Alpha

Alpha intro.

## Task 1: One

One body.

### Phase 1 Notes
Keep deeper phase-named subsection.

## Phase 2: Beta

Beta intro that must not leak.

## Task 2: Two

Two body.
EOF
    run bash "$SDD/task-brief" flat-phased.md 1
    [ "$status" -eq 0 ]
    flat1="$(ws flat-phased.md)/task-1-brief.md"
    grep -q "One body." "$flat1"
    grep -q "Keep deeper phase-named subsection." "$flat1"
    run grep -q "## Phase 2: Beta" "$flat1"
    [ "$status" -eq 1 ]
    run grep -q "Beta intro that must not leak." "$flat1"
    [ "$status" -eq 1 ]

    # Level-one phase headings (# Phase 2 after ## Task 1)
    cat > h1-between.md <<'EOF'
# Big Plan

# Phase 1: Start

Start intro.

## Task 1: Begin

Begin body.

### Details
Keep details.

# Phase 2: Finish

Finish intro that must not leak.

## Task 2: End

End body.
EOF
    run bash "$SDD/task-brief" h1-between.md 1
    [ "$status" -eq 0 ]
    h1_1="$(ws h1-between.md)/task-1-brief.md"
    grep -q "Begin body." "$h1_1"
    grep -q "Keep details." "$h1_1"
    run grep -q "# Phase 2: Finish" "$h1_1"
    [ "$status" -eq 1 ]
    run grep -q "Finish intro that must not leak." "$h1_1"
    [ "$status" -eq 1 ]
}

@test "task-brief warns on stderr when a shallower heading cuts a non-final task" {
    cat > notes-cut.md <<'EOF'
# Plan

### Task 1: First

First body.

## Notes

MUST keep this.

### Task 2: Second

Second body.
EOF
    err="$BATS_TEST_TMPDIR/notes-cut.err"
    run bash -c 'bash "$1" "$2" "$3" 2>"$4"' _ "$SDD/task-brief" notes-cut.md 1 "$err"
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws notes-cut.md)/task-1-brief.md: "*" lines" ]]
    [ "$(wc -l < "$err" | tr -d ' ')" -eq 1 ]
    [ "$(cat "$err")" = 'task-brief: Task 1 brief ends before the heading "## Notes", and the text from that heading to the next task is in no brief' ]
    brief="$(ws notes-cut.md)/task-1-brief.md"
    grep -q "First body." "$brief"
    run grep -q "## Notes" "$brief"
    [ "$status" -eq 1 ]
    run grep -q "MUST keep this." "$brief"
    [ "$status" -eq 1 ]
}

@test "task-brief warns on stderr when a phase heading cuts a non-final task" {
    cat > phase-warn.md <<'EOF'
# Phased

## Phase 1: Setup

### Task 1: One

One body.

## Phase 2: Build

Phase 2 intro text.

## Phase 2 Notes

Extra intro text.

### Task 2: Two

Two body.
EOF
    err="$BATS_TEST_TMPDIR/phase-warn.err"
    run bash -c 'bash "$1" "$2" "$3" 2>"$4"' _ "$SDD/task-brief" phase-warn.md 1 "$err"
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws phase-warn.md)/task-1-brief.md: "*" lines" ]]
    [ "$(wc -l < "$err" | tr -d ' ')" -eq 1 ]
    [ "$(cat "$err")" = 'task-brief: Task 1 brief ends before the heading "## Phase 2: Build", and the text from that heading to the next task is in no brief' ]

    cat > flat-phase-warn.md <<'EOF'
# Flat Phased

## Task 1: One

One body.

## Phase 2: Ship

Ship intro text.

## Task 2: Two

Two body.
EOF
    err2="$BATS_TEST_TMPDIR/flat-phase-warn.err"
    run bash -c 'bash "$1" "$2" "$3" 2>"$4"' _ "$SDD/task-brief" flat-phase-warn.md 1 "$err2"
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws flat-phase-warn.md)/task-1-brief.md: "*" lines" ]]
    [ "$(wc -l < "$err2" | tr -d ' ')" -eq 1 ]
    [ "$(cat "$err2")" = 'task-brief: Task 1 brief ends before the heading "## Phase 2: Ship", and the text from that heading to the next task is in no brief' ]
}

@test "task-brief emits no stderr warning when no heading cuts a non-final task" {
    cat > plain-tasks.md <<'EOF'
# Plain

## Task 1: One

One body.

### Sub

Sub body.

## Task 2: Two

Two body.
EOF
    err="$BATS_TEST_TMPDIR/plain-tasks.err"
    run bash -c 'bash "$1" "$2" "$3" 2>"$4"' _ "$SDD/task-brief" plain-tasks.md 1 "$err"
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $(ws plain-tasks.md)/task-1-brief.md: "*" lines" ]]
    [ ! -s "$err" ]
}

@test "task-brief leaves existing brief untouched and removes temp file when write fails" {
    mkdir -p "$BATS_TEST_TMPDIR/fail-dir"
    out="$BATS_TEST_TMPDIR/fail-dir/brief.md"
    orig="$BATS_TEST_TMPDIR/orig-brief.md"
    printf 'original brief bytes\n' > "$out"
    cp "$out" "$orig"

    failbin="$BATS_TEST_TMPDIR/failbin"
    mkdir -p "$failbin"
    cat > "$failbin/tee" <<'EOF'
#!/usr/bin/env bash
for a in "$@"; do
  case "$a" in
    --) ;;
    *) printf 'partial\n' > "$a" ;;
  esac
done
exit 1
EOF
    chmod +x "$failbin/tee"

    run env PATH="$failbin:$PATH" bash "$SDD/task-brief" plan-a.md 1 "$out"
    [ "$status" -ne 0 ]
    cmp -s "$orig" "$out"
    [ "$(ls -A "$BATS_TEST_TMPDIR/fail-dir")" = "brief.md" ]
}
