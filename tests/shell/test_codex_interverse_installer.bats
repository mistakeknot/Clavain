#!/usr/bin/env bats
# Integration tests for scripts/install-codex-interverse.sh

bats_require_minimum_version 1.5.0

setup() {
    load test_helper

    command -v jq >/dev/null 2>&1 || skip "jq is required"

    SCRIPT_UNDER_TEST="$BATS_TEST_DIRNAME/../../scripts/install-codex-interverse.sh"
    TEST_DIR="$(mktemp -d)"

    SOURCE_DIR="$TEST_DIR/clavain"
    CLONE_ROOT="$TEST_DIR/clones"
    SKILLS_DIR="$TEST_DIR/skills"
    BIN_DIR="$TEST_DIR/bin"
    SYSTEM_GIT="$(command -v git)"

    mkdir -p "$SOURCE_DIR/scripts" "$SOURCE_DIR/skills" "$SOURCE_DIR/commands" "$BIN_DIR"
    mkdir -p "$CLONE_ROOT" "$SKILLS_DIR"
    CODEX_HOME="$TEST_DIR/codex-home"
    CODEX_PROMPTS_DIR="$CODEX_HOME/prompts"
    CLAVAIN_BACKUP_ROOT="$TEST_DIR/backups"
    export CODEX_HOME CODEX_PROMPTS_DIR CLAVAIN_BACKUP_ROOT
    mkdir -p "$CODEX_PROMPTS_DIR"

    _write_stub_git_binary
    export PATH="$BIN_DIR:$PATH"

    _write_stub_clavain_source
}

teardown() {
    [[ -d "$TEST_DIR" ]] && rm -rf "$TEST_DIR"
}

_write_stub_clavain_source() {
    cat > "$SOURCE_DIR/README.md" <<'EOF'
# Stub Clavain
EOF

    cat > "$SOURCE_DIR/scripts/install-codex.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

action="${1:-}"
if [[ "$action" == "doctor" ]]; then
  if [[ " $* " == *" --json "* ]]; then
    echo '{"status":"ok"}'
  else
    echo "Doctor checks passed."
  fi
  exit 0
fi

exit 0
EOF
    chmod +x "$SOURCE_DIR/scripts/install-codex.sh"
}

_write_agent_rig() {
    jq -n --args '$ARGS.positional | {
      plugins: {
        recommended: map({source: (. + "@interagency-marketplace")})
      }
    }' "$@" > "$SOURCE_DIR/agent-rig.json"
}

_write_stub_git_binary() {
    cat > "$BIN_DIR/git" <<EOF
#!/usr/bin/env bash
set -euo pipefail

if [[ "\${1:-}" == "-C" ]]; then
  shift 2
fi

case "\${1:-}" in
  pull)
    exit 0
    ;;
  clone)
    mkdir -p "\${3:?}/.git"
    exit 0
    ;;
  *)
    exec "$SYSTEM_GIT" "\$@"
    ;;
esac
EOF
    chmod +x "$BIN_DIR/git"
}

_make_plugin_skill_repo() {
    local plugin="$1"
    local skill_rel="$2"
    local skill_name="$3"
    local include_name="${4:-1}"
    local repo_dir="$CLONE_ROOT/$plugin"
    local skill_dir="$repo_dir/$skill_rel"

    mkdir -p "$repo_dir/.git" "$skill_dir"

    if [[ "$include_name" == "1" ]]; then
        cat > "$skill_dir/SKILL.md" <<EOF
---
name: $skill_name
description: test skill
---
# $skill_name
EOF
    else
        cat > "$skill_dir/SKILL.md" <<'EOF'
---
description: invalid skill missing name
---
# Invalid Skill
EOF
    fi
}

_make_plugin_command_repo() {
    local plugin="$1"
    local command_name="$2"
    local repo_dir="$CLONE_ROOT/$plugin"
    local command_dir="$repo_dir/commands"

    mkdir -p "$repo_dir/.git" "$command_dir"

    cat > "$command_dir/$command_name.md" <<EOF
---
name: $command_name
description: test command
---
# /$plugin:$command_name

Use AskUserQuestion if needed.
EOF
}

_write_prompt_wrapper() {
    local plugin="$1"
    local command_name="$2"
    local source_path="$3"
    local prompt_path="$CODEX_PROMPTS_DIR/$plugin-$command_name.md"
    local body="${4:-Converted content.}"

    cat > "$prompt_path" <<EOF
# Interverse Command: /$plugin:$command_name

Interverse prompt wrapper generated from companion command source.

- Source: \`$source_path\`
- Compatibility: interverse namespaces and .claude paths normalized for Codex.
- Elicitation adapter: if a prompt calls for AskUserQuestion, try future plan-mode escalation if host supports it, else use \`request_user_input\` when available, else ask in chat with numbered options and wait.

---

## Codex Elicitation Adapter

$body
EOF
}

@test "doctor auto-discovers companion skills for recommended plugins" {
    _write_agent_rig alpha beta
    _make_plugin_skill_repo alpha skills alpha-skill
    _make_plugin_skill_repo beta skills/custom beta-custom

    ln -s "$CLONE_ROOT/alpha/skills" "$SKILLS_DIR/alpha-skill"
    ln -s "$CLONE_ROOT/beta/skills/custom" "$SKILLS_DIR/beta-custom"

    run --separate-stderr "$SCRIPT_UNDER_TEST" doctor \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --json

    [ "$status" -eq 0 ]
    [ "$(echo "$output" | jq -r '.status')" = "ok" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.counts.recommended_plugin_count')" = "2" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.counts.skill_link_count')" = "2" ]

    echo "$output" | jq -e '
      .interverse_companions.companions[]
      | select(
          .plugin == "alpha"
          and .link_name == "alpha-skill"
          and .repo_ok
          and .skill_ok
          and .link_ok
        )
    ' >/dev/null

    echo "$output" | jq -e '
      .interverse_companions.companions[]
      | select(
          .plugin == "beta"
          and .link_name == "beta-custom"
          and .repo_ok
          and .skill_ok
          and .link_ok
        )
    ' >/dev/null
}

@test "doctor skips invalid skills missing frontmatter name" {
    _write_agent_rig alpha gamma
    _make_plugin_skill_repo alpha skills alpha-skill
    _make_plugin_skill_repo gamma skills invalid 0

    ln -s "$CLONE_ROOT/alpha/skills" "$SKILLS_DIR/alpha-skill"

    run --separate-stderr "$SCRIPT_UNDER_TEST" doctor \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --json

    [ "$status" -eq 0 ]
    [ "$(echo "$output" | jq -r '.status')" = "ok" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.counts.recommended_plugin_count')" = "2" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.counts.skill_link_count')" = "1" ]

    echo "$output" | jq -e '
      .interverse_companions.companions[]
      | select(.plugin == "alpha" and .link_name == "alpha-skill")
    ' >/dev/null

    ! echo "$output" | jq -e '
      .interverse_companions.companions[]
      | select(.plugin == "gamma")
    ' >/dev/null
}

_link_retired_companions() {
    mkdir -p "$SKILLS_DIR"
    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"
    ln -s "$CLONE_ROOT/intercheck/skills/status" "$SKILLS_DIR/status"
    # Not ours to touch: someone's own alias for the same skill, a known name
    # that points elsewhere, and a real folder with a known name.
    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/my-private-alias"
    ln -s "$TEST_DIR/elsewhere/quality" "$SKILLS_DIR/quality"
    mkdir "$SKILLS_DIR/dialectic"
}

_assert_only_retired_links_moved() {
    [ ! -L "$SKILLS_DIR/interpeer" ]
    [ ! -L "$SKILLS_DIR/status" ]
    [ -L "$SKILLS_DIR/my-private-alias" ]
    [ -L "$SKILLS_DIR/quality" ]
    [ -d "$SKILLS_DIR/dialectic" ]
    [ "$(find "$CLAVAIN_BACKUP_ROOT" -type l | wc -l)" -eq 2 ]
}

# A PATH with every program of the system except jq.
_path_without_jq() {
    local dir="$TEST_DIR/no-jq" program
    mkdir -p "$dir"
    for program in bash env cat grep sed awk sort find readlink dirname basename mktemp mkdir mv rm ln date tr head wc uname git realpath id; do
        ln -sf "$(command -v "$program")" "$dir/$program"
    done
    echo "$dir"
}

@test "install moves links of retired companions to the backup and leaves other links" {
    _write_agent_rig alpha
    _make_plugin_skill_repo alpha skills/alpha-skill alpha-skill
    _link_retired_companions

    run --separate-stderr "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --no-prompts

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/alpha-skill" ]
    _assert_only_retired_links_moved
}

@test "uninstall moves links of retired companions and leaves other links" {
    _write_agent_rig alpha
    _make_plugin_skill_repo alpha skills/alpha-skill alpha-skill
    _link_retired_companions

    run --separate-stderr "$SCRIPT_UNDER_TEST" uninstall \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR"

    [ "$status" -eq 0 ]
    _assert_only_retired_links_moved
}

@test "a companion the rig lists keeps its link even when another profile is chosen" {
    jq -n '{plugins: {
      recommended: [{source: "interpeer@interagency-marketplace"}],
      profiles: {design: [{source: "alpha@interagency-marketplace"}]}
    }}' > "$SOURCE_DIR/agent-rig.json"
    _make_plugin_skill_repo alpha skills/alpha-skill alpha-skill
    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"

    run --separate-stderr "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile design \
        --no-prompts

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/alpha-skill" ]
    [ -L "$SKILLS_DIR/interpeer" ]
}

@test "install without jq stops before anything changes" {
    _write_agent_rig alpha
    _link_retired_companions

    PATH="$(_path_without_jq)" run --separate-stderr "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --no-prompts

    [ "$status" -eq 1 ]
    [[ "$stderr" == *"jq is required"* ]]
    [ -L "$SKILLS_DIR/interpeer" ]
    [ ! -d "$CLAVAIN_BACKUP_ROOT" ]
}

@test "uninstall without jq uses the fallback list" {
    _write_agent_rig alpha
    _make_plugin_skill_repo interdoc skills/interdoc interdoc
    ln -s "$CLONE_ROOT/interdoc/skills/interdoc" "$SKILLS_DIR/interdoc"

    PATH="$(_path_without_jq)" run --separate-stderr "$SCRIPT_UNDER_TEST" uninstall \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR"

    [ "$status" -eq 0 ]
    [ ! -L "$SKILLS_DIR/interdoc" ]
}

_own_files_named_like_companion_skills() {
    printf 'mine\n' > "$SKILLS_DIR/mcp-cli"
    mkdir -p "$TEST_DIR/own/tool" "$SKILLS_DIR/doc-watch" "$TEST_DIR/legacy"
    ln -s "$TEST_DIR/own/tool" "$SKILLS_DIR/tool-time"
    printf 'mine\n' > "$TEST_DIR/legacy/interdoc"
    ln -s "$CLONE_ROOT/interdoc/skills/interdoc" "$SKILLS_DIR/interdoc"
}

_assert_own_files_kept() {
    [ "$(cat "$SKILLS_DIR/mcp-cli")" = mine ]
    [ -d "$SKILLS_DIR/doc-watch" ]
    [ "$(readlink "$SKILLS_DIR/tool-time")" = "$TEST_DIR/own/tool" ]
    [ "$(cat "$TEST_DIR/legacy/interdoc")" = mine ]
    [ ! -L "$SKILLS_DIR/interdoc" ]
}

_uninstall_default() {
    run --separate-stderr "$SCRIPT_UNDER_TEST" uninstall \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --legacy-skills-dir "$TEST_DIR/legacy"
}

@test "install keeps a backup of a link that it replaces" {
    _write_agent_rig alpha
    _make_plugin_skill_repo alpha skills/alpha-skill alpha-skill
    ln -s "$TEST_DIR/own/alpha" "$SKILLS_DIR/alpha-skill"
    run --separate-stderr "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" --clone-root "$CLONE_ROOT" --skills-dir "$SKILLS_DIR" --no-prompts
    [ "$status" -eq 0 ]
    [ "$(readlink "$SKILLS_DIR/alpha-skill")" = "$CLONE_ROOT/alpha/skills/alpha-skill" ]
    [ "$(find "$CLAVAIN_BACKUP_ROOT" -type l -name alpha-skill -exec readlink {} +)" = "$TEST_DIR/own/alpha" ]
}

@test "uninstall keeps own files that have the name of a companion skill" {
    _write_agent_rig interdoc interdev interwatch tool-time
    _own_files_named_like_companion_skills
    _uninstall_default
    [ "$status" -eq 0 ]
    [[ "$output" == *"Kept, not made by this installer: $SKILLS_DIR/mcp-cli"* ]]
    _assert_own_files_kept
}

@test "uninstall without jq keeps own files that have the name of a companion skill" {
    _write_agent_rig interdoc
    _own_files_named_like_companion_skills
    PATH="$(_path_without_jq)" _uninstall_default
    [ "$status" -eq 0 ]
    _assert_own_files_kept
}

@test "an empty companion list file is an error" {
    : > "$SOURCE_DIR/agent-rig.json"
    _link_retired_companions
    _uninstall_default
    [ "$status" -eq 1 ]
    [[ "$stderr" == *"Cannot read the companion list"* ]]
    [ -L "$SKILLS_DIR/interpeer" ]
}

@test "an unreadable companion list is an error, not an empty install" {
    echo '{"plugins": ' > "$SOURCE_DIR/agent-rig.json"
    _link_retired_companions

    run --separate-stderr "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --no-prompts

    [ "$status" -eq 1 ]
    [[ "$stderr" == *"Cannot read the companion list"* ]]
    [ -L "$SKILLS_DIR/interpeer" ]
}

@test "doctor validates generated prompt wrappers for command-based companions" {
    _write_agent_rig alpha
    _make_plugin_command_repo alpha sync
    _write_prompt_wrapper alpha sync "$CLONE_ROOT/alpha/commands/sync.md"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" doctor \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --json

    [ "$status" -eq 0 ]
    [ "$(echo "$output" | jq -r '.interverse_companions.prompts.status')" = "ok" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.prompts.counts.prompt_wrapper_count')" = "1" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.prompts.prompt_wrappers[0].prompt_ok')" = "true" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.prompts.prompt_wrappers[0].converted_ok')" = "true" ]
}

@test "doctor fails when a generated prompt wrapper still contains Claude-only tokens" {
    _write_agent_rig alpha
    _make_plugin_command_repo alpha sync
    _write_prompt_wrapper alpha sync "$CLONE_ROOT/alpha/commands/sync.md" "AskUserQuestion remains here."

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" doctor \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --json

    [ "$status" -eq 1 ]
    [ "$(echo "$output" | jq -r '.status')" = "fail" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.prompts.status')" = "fail" ]
    [ "$(echo "$output" | jq -r '.interverse_companions.prompts.prompt_wrappers[0].converted_ok')" = "false" ]
}

@test "interverse installer fetches pollard from the repository of its former name" {
    eval "$(sed -n '/^plugin_repo_url()/,/^}/p' "$SCRIPT_UNDER_TEST")"

    run plugin_repo_url pollard
    [ "$output" = "https://github.com/mistakeknot/interflux.git" ]
    run plugin_repo_url interspect
    [ "$output" = "https://github.com/mistakeknot/interspect.git" ]
}
