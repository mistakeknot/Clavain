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
    [ "$output" = "$REPO/.clavain/sdd/plan-a" ]
    dir_b="$(bash "$SDD/sdd-workspace" plan-b.md)"
    [ "$dir_b" = "$REPO/.clavain/sdd/plan-b" ]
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
    [ "$dir_alpha" = "$REPO/.clavain/sdd/plan" ]
    [ "$dir_beta" = "$REPO/.clavain/sdd/plan-beta" ]
    bash "$SDD/task-brief" docs/alpha/plan.md 1 >/dev/null
    bash "$SDD/task-brief" docs/beta/plan.md 1 >/dev/null
    grep -q "Alpha-only requirement text." "$dir_alpha/task-1-brief.md"
    grep -q "Beta-only requirement text." "$dir_beta/task-1-brief.md"
}

@test "relative, absolute and ../ spellings of one plan share a workspace" {
    mkdir -p docs/alpha docs/beta
    printf '# A\n\n## Task 1: Alpha\n\nAlpha.\n' > docs/alpha/plan.md
    rel="$(bash "$SDD/sdd-workspace" docs/alpha/plan.md)"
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
    [ "$output" = "$REPO/.clavain/sdd/foo-repo" ]
    [ ! -e .clavain/sdd/foo/plan-path ]
    [ "$(cat .clavain/sdd/foo/progress.md)" = "ledger" ]

    printf '# Stray\n\n## Task 1: Stray\n\nStray.\n' > stray.md
    mkdir -p .clavain/sdd/stray
    printf 'abandoned\n' > .clavain/sdd/stray/.plan-path.99999
    run bash "$SDD/sdd-workspace" stray.md
    [ "$status" -eq 0 ]
    [ "$output" = "$REPO/.clavain/sdd/stray-repo" ]
    [ ! -e .clavain/sdd/stray/plan-path ]
    [ "$(cat .clavain/sdd/stray/.plan-path.99999)" = "abandoned" ]
}

@test "an unwritable workspace base fails fast instead of looping" {
    printf '# Foo\n\n## Task 1: Foo\n\nFoo.\n' > foo.md
    mkdir -p .clavain
    printf 'not a directory\n' > .clavain/sdd
    run timeout 10 bash "$SDD/sdd-workspace" foo.md
    [ "$status" -eq 2 ]
    [[ "$output" == *"cannot create SDD workspace"* ]]
}

@test "a workspace owned by another plan is left alone; collisions fall back to a counter" {
    printf '# Bar\n\n## Task 1: Bar\n\nBar.\n' > bar.md
    mkdir -p .clavain/sdd/bar
    printf 'elsewhere/bar.md\n' > .clavain/sdd/bar/plan-path
    printf 'other ledger\n' > .clavain/sdd/bar/progress.md
    run bash "$SDD/sdd-workspace" bar.md
    [ "$output" = "$REPO/.clavain/sdd/bar-repo" ]
    [ "$(cat .clavain/sdd/bar/plan-path)" = "elsewhere/bar.md" ]
    [ "$(cat .clavain/sdd/bar/progress.md)" = "other ledger" ]

    printf '# Baz\n\n## Task 1: Baz\n\nBaz.\n' > baz.md
    mkdir -p .clavain/sdd/baz .clavain/sdd/baz-repo
    printf 'one/baz.md\n' > .clavain/sdd/baz/plan-path
    printf 'two/baz.md\n' > .clavain/sdd/baz-repo/plan-path
    run bash "$SDD/sdd-workspace" baz.md
    [ "$output" = "$REPO/.clavain/sdd/baz-repo-2" ]
    [ "$(cat .clavain/sdd/baz-repo-2/plan-path)" = "baz.md" ]
}

@test "an out-of-repo plan gets a basename slug and an absolute marker" {
    mkdir -p "$BATS_TEST_TMPDIR/outside"
    printf '# R\n\n## Task 1: R\n\nR.\n' > "$BATS_TEST_TMPDIR/outside/remote-plan.md"
    outside="$(cd "$BATS_TEST_TMPDIR/outside" && pwd -P)/remote-plan.md"
    run bash "$SDD/sdd-workspace" "$BATS_TEST_TMPDIR/outside/remote-plan.md"
    [ "$output" = "$REPO/.clavain/sdd/remote-plan" ]
    [ "$(cat "$output/plan-path")" = "$outside" ]
}

@test "a linked worktree resolves its own workspace" {
    main_dir="$(bash "$SDD/sdd-workspace" plan-a.md)"
    git worktree add -q "$BATS_TEST_TMPDIR/wt" -b wt-feature
    wt_root="$(cd "$BATS_TEST_TMPDIR/wt" && git rev-parse --show-toplevel)"
    wt_dir="$(cd "$wt_root" && bash "$SDD/sdd-workspace" plan-a.md)"
    [ "$wt_dir" = "$wt_root/.clavain/sdd/plan-a" ]
    [ "$wt_dir" != "$main_dir" ]
    printf 'y\n' > "$wt_dir/artifact.md"
    [ -z "$(cd "$wt_root" && git status --porcelain)" ]
}

@test "task-brief extracts only the named task and ignores headings inside fences" {
    printf '# P\n\n## Task 1: One\n\n```md\n## Task 2: fenced\n```\n\nOne body.\n\n## Task 10: Ten\n\nTen body.\n' > fenced.md
    run bash "$SDD/task-brief" fenced.md 1
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $REPO/.clavain/sdd/fenced/task-1-brief.md: "*" lines" ]]
    brief="$REPO/.clavain/sdd/fenced/task-1-brief.md"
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
    [ -f "$REPO/.clavain/sdd/plan-b/task-1-brief.md" ]
}

@test "review-package writes a per-range diff under the plan's workspace" {
    commit_file c1
    run bash "$SDD/review-package" plan-a.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $REPO/.clavain/sdd/plan-a/review-"*".diff: 1 commit(s), "* ]]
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
    [ "${lines[0]}" = "brief: $REPO/.clavain/sdd/plan-a/task-1-brief.md" ]
    [ "${lines[1]}" = "base: $base" ]
    [ -s "$REPO/.clavain/sdd/plan-a/task-1-brief.md" ]
}

@test "task-done records a passing task with its range and result" {
    base="$(git rev-parse HEAD)"
    commit_file task1
    head="$(git rev-parse HEAD)"
    run bash "$EP/task-done" plan-a.md 1 "$base" -- sh -c 'echo "Ran 3 tests"; echo OK'
    [ "$status" -eq 0 ]
    [[ "$output" == *"OK"* ]]
    ledger="$REPO/.clavain/sdd/plan-a/progress.md"
    [ "$(head -n 1 "$ledger")" = "# SDD ledger — plan: plan-a.md" ]
    grep -qF "Task 1: complete (commits ${base:0:7}..${head:0:7}, tests: sh -c 'echo \"Ran 3 tests\"; echo OK' → exit 0 — OK (log: task-1-tests.log))" "$ledger"
    [ -s "$REPO/.clavain/sdd/plan-a/task-1-tests.log" ]
}

@test "task-done refuses to record a failing task" {
    base="$(git rev-parse HEAD)"
    run bash "$EP/task-done" plan-a.md 2 "$base" -- sh -c 'echo "FAILED (errors=1)"; exit 1'
    [ "$status" -eq 1 ]
    [[ "$output" == *"FAILED"* ]]
    [[ "$output" == *"NOT recorded"* ]]
    run grep -qs "Task 2: complete" "$REPO/.clavain/sdd/plan-a/progress.md"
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
    grep -qF "tests: true → exit 0 (no output), log: task-1-tests.log)" "$REPO/.clavain/sdd/plan-b/progress.md"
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
    [ "$output" = "$wt_root/.clavain/sdd/plan-a" ]
    run bash "$SDD/task-brief" -C "$wt_root" plan-a.md 1
    [ "$status" -eq 0 ]
    [ -f "$wt_root/.clavain/sdd/plan-a/task-1-brief.md" ]
    run bash "$SDD/review-package" -C "$wt_root" plan-a.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $wt_root/.clavain/sdd/plan-a/review-"* ]]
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
    brief_a1="$REPO/.clavain/sdd/flex/task-A1-brief.md"
    grep -q "Must stay deterministic." "$brief_a1"
    run grep -q "For agentic workers" "$brief_a1"
    [ "$status" -eq 1 ]
    grep -q "Alpha step." "$brief_a1"
    run grep -q "Six step." "$brief_a1"
    [ "$status" -eq 1 ]

    bash "$SDD/task-brief" flex.md 6 >/dev/null
    brief_6="$REPO/.clavain/sdd/flex/task-6-brief.md"
    grep -q "Six step." "$brief_6"
    grep -q "Six-B step." "$brief_6"

    bash "$SDD/task-brief" flex.md 6b >/dev/null
    brief_6b="$REPO/.clavain/sdd/flex/task-6b-brief.md"
    grep -q "Six-B step." "$brief_6b"
    run grep -q "Six step." "$brief_6b"
    [ "$status" -eq 1 ]

    run bash "$SDD/task-brief" flex.md 2.1
    [ "$status" -eq 0 ]
    [[ "$output" == *"Post-Plan Verification"* ]]
    brief_last="$REPO/.clavain/sdd/flex/task-2.1-brief.md"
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
    brief="$REPO/.clavain/sdd/phase-title/task-1-brief.md"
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
    brief="$REPO/.clavain/sdd/h1-phases/task-1-brief.md"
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
    [ "$(bash "$SDD/sdd-workspace" beta/gone/../plan.md)" = "$link_dir" ]
}

@test "a start that loses the claim race joins the same workspace" {
    printf '# Race\n' > race.md
    # Deterministic race: this copy lets a second start claim and fill the
    # workspace right after the first start's marker check.
    mkdir racing && cp "$SDD"/* racing/
    awk -v real="$SDD/sdd-workspace" '
      /^  if \[ -d "\$cand" \]; then$/ && !done {
        print "  bash \"" real "\" race.md >/dev/null; echo ledger > \"$cand/progress.md\""
        done = 1
      }
      { print }
      END { exit !done }' "$SDD/sdd-workspace" > racing/sdd-workspace
    first=$(bash racing/sdd-workspace race.md)
    [ "$first" = "$(bash "$SDD/sdd-workspace" race.md)" ]
    grep -q ledger "$first/progress.md"
}

@test "task-brief reads a plan whose file name contains an equals sign" {
    printf '# P\n\n## Task 1: A\n\nequals text\n' > p=q.md
    run bash "$SDD/task-brief" p=q.md 1 </dev/null
    [ "$status" -eq 0 ]
    grep -q "equals text" "$REPO/.clavain/sdd/p=q/task-1-brief.md"
}

@test "relative -C DIR ignores CDPATH and produces clean stdout" {
    mkdir -p "$BATS_TEST_TMPDIR/decoy/relwt" "$BATS_TEST_TMPDIR/parent"
    git worktree add -q "$BATS_TEST_TMPDIR/parent/relwt" -b wt-cdpath-branch
    wt_root="$(cd "$BATS_TEST_TMPDIR/parent/relwt" && git rev-parse --show-toplevel)"
    (cd "$wt_root" && printf 'cdpath\n' > cdpath.txt && git add cdpath.txt && git commit -qm "cdpath commit")
    cd "$BATS_TEST_TMPDIR/parent"

    run env CDPATH="$BATS_TEST_TMPDIR/decoy" bash "$SDD/sdd-workspace" -C relwt plan-a.md
    [ "$status" -eq 0 ]
    [ "$output" = "$wt_root/.clavain/sdd/plan-a" ]

    run env CDPATH="$BATS_TEST_TMPDIR/decoy" bash "$SDD/task-brief" -C relwt plan-a.md 1
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $wt_root/.clavain/sdd/plan-a/task-1-brief.md: "*" lines" ]]

    run env CDPATH="$BATS_TEST_TMPDIR/decoy" bash "$SDD/review-package" -C relwt plan-a.md HEAD~1 HEAD
    [ "$status" -eq 0 ]
    [[ "$output" == "wrote $wt_root/.clavain/sdd/plan-a/review-"* ]]
}
