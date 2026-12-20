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
    export CODEX_SKILLS_DIR="$TEST_DIR/legacy-skills"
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

@test "doctor prefers intercheck quality skill over legacy status path" {
    _write_agent_rig intercheck
    _make_plugin_skill_repo intercheck skills/quality quality

    ln -s "$CLONE_ROOT/intercheck/skills/quality" "$SKILLS_DIR/quality"

    run --separate-stderr "$SCRIPT_UNDER_TEST" doctor \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --json

    [ "$status" -eq 0 ]
    [ "$(echo "$output" | jq -r '.status')" = "ok" ]

    echo "$output" | jq -e '
      .interverse_companions.companions[]
      | select(
          .plugin == "intercheck"
          and .link_name == "quality"
          and (.skill_path | endswith("/intercheck/skills/quality"))
          and .repo_ok
          and .skill_ok
          and .link_ok
        )
    ' >/dev/null

    ! echo "$output" | jq -e '
      .interverse_companions.companions[]
      | select(.plugin == "intercheck" and .link_name == "status")
    ' >/dev/null
}

@test "install replaces legacy intercheck status link with quality" {
    _write_agent_rig intercheck
    _make_plugin_skill_repo intercheck skills/quality quality

    ln -s "$CLONE_ROOT/intercheck/skills/status" "$SKILLS_DIR/status"

    run --separate-stderr "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --no-prompts

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/quality" ]
    [ "$(readlink "$SKILLS_DIR/quality")" = "$CLONE_ROOT/intercheck/skills/quality" ]
    [ ! -e "$SKILLS_DIR/status" ]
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

_write_option_a_profiled_agent_rig() {
    cat > "$SOURCE_DIR/agent-rig.json" <<'EOF'
{
  "plugins": {
    "recommended": [
      {"source": "intercheck@interagency-marketplace"},
      {"source": "interflux@interagency-marketplace"},
      {"source": "interpeer@interagency-marketplace"}
    ],
    "profiles": {
      "default": [
        "intercheck@interagency-marketplace"
      ],
      "review": [
        "intercheck@interagency-marketplace",
        "interflux@interagency-marketplace"
      ]
    }
  }
}
EOF
}

@test "default profile upgrade removes retired interpeer link and managed wrappers while preserving custom artifacts" {
    _write_option_a_profiled_agent_rig
    _make_plugin_skill_repo intercheck skills/quality quality
    _make_plugin_skill_repo interpeer skills/interpeer interpeer
    _make_plugin_command_repo interpeer interpeer

    # Simulate pre-Option-A default layout: standalone interpeer skill link + managed wrappers.
    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"
    cat > "$CODEX_PROMPTS_DIR/interpeer:interpeer.md" <<EOF
# Interverse Command Alias: /prompts:interpeer:interpeer

Interverse prompt wrapper generated from companion command source.

- Source: \`$CLONE_ROOT/interpeer/commands/interpeer.md\`
- Source command: \`/interpeer:interpeer\`
- Codex alias: \`/prompts:interpeer:interpeer\`
EOF

    # Negative controls: user-authored prompt (no managed marker) and unrelated-source wrapper.
    cat > "$CODEX_PROMPTS_DIR/interpeer-custom.md" <<'EOF'
# Custom user prompt
Do not delete me.
EOF
    _write_prompt_wrapper interpeer other "$CLONE_ROOT/other/commands/other.md"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/quality" ]
    [ ! -e "$SKILLS_DIR/interpeer" ]
    [ ! -L "$SKILLS_DIR/interpeer" ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer:interpeer.md" ]
    [ -f "$CODEX_PROMPTS_DIR/interpeer-custom.md" ]
    [ -f "$CODEX_PROMPTS_DIR/interpeer-other.md" ]
}

@test "review profile upgrade removes retired interpeer link and wrapper while installing interflux interpeer-engine" {
    _write_option_a_profiled_agent_rig
    _make_plugin_skill_repo intercheck skills/quality quality
    _make_plugin_skill_repo interflux skills/interpeer-engine interpeer-engine
    _make_plugin_command_repo interflux interpeer
    _make_plugin_skill_repo interpeer skills/interpeer interpeer
    _make_plugin_command_repo interpeer interpeer

    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"
    cat > "$CODEX_PROMPTS_DIR/interpeer-custom.md" <<'EOF'
# Custom user prompt
EOF

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile review

    [ "$status" -eq 0 ]
    [ ! -e "$SKILLS_DIR/interpeer" ]
    [ ! -L "$SKILLS_DIR/interpeer" ]
    [ -L "$SKILLS_DIR/interpeer-engine" ]
    [ "$(readlink "$SKILLS_DIR/interpeer-engine")" = "$CLONE_ROOT/interflux/skills/interpeer-engine" ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]
    [ -f "$CODEX_PROMPTS_DIR/interflux-interpeer.md" ]
    [ -f "$CODEX_PROMPTS_DIR/interpeer-custom.md" ]
}

@test "upgrade preserves custom non-interpeer symlink and keeps interpeer when selected in profile all" {
    _write_option_a_profiled_agent_rig
    _make_plugin_skill_repo intercheck skills/quality quality
    _make_plugin_skill_repo interflux skills/interpeer-engine interpeer-engine
    _make_plugin_skill_repo interpeer skills/interpeer interpeer

    # Negative control: user's unrelated custom interpeer symlink must NEVER be deleted.
    local custom_skill="$TEST_DIR/custom-skills/interpeer"
    mkdir -p "$custom_skill"
    printf -- '---\nname: interpeer\ndescription: custom\n---\n' > "$custom_skill/SKILL.md"
    ln -s "$custom_skill" "$SKILLS_DIR/interpeer"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default \
        --no-prompts

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/interpeer" ]
    [ "$(readlink "$SKILLS_DIR/interpeer")" = "$custom_skill" ]

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile review \
        --no-prompts

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/interpeer" ]
    [ "$(readlink "$SKILLS_DIR/interpeer")" = "$custom_skill" ]

    # Positive preservation: when interpeer IS selected (profile=all), keep its link and wrapper.
    rm -f "$SKILLS_DIR/interpeer"
    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile all \
        --no-prompts

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/interpeer" ]
    [ "$(readlink "$SKILLS_DIR/interpeer")" = "$CLONE_ROOT/interpeer/skills/interpeer" ]
    [ -f "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]
}

@test "uninstall cleans retired interpeer link while preserving custom interpeer symlink" {
    _write_option_a_profiled_agent_rig

    # Dangling retired interpeer link (clone removed) + managed wrapper.
    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" uninstall \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default

    [ "$status" -eq 0 ]
    [ ! -e "$SKILLS_DIR/interpeer" ]
    [ ! -L "$SKILLS_DIR/interpeer" ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]

    # Custom non-interpeer symlink must survive uninstall too.
    local custom_skill="$TEST_DIR/custom-skills/interpeer"
    mkdir -p "$custom_skill"
    ln -s "$custom_skill" "$SKILLS_DIR/interpeer"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" uninstall \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default

    [ "$status" -eq 0 ]
    [ -L "$SKILLS_DIR/interpeer" ]
    [ "$(readlink "$SKILLS_DIR/interpeer")" = "$custom_skill" ]
}

@test "cleanup preserves user interpeer prompt with matching Source line when managed marker is absent" {
    _write_option_a_profiled_agent_rig
    _make_plugin_skill_repo intercheck skills/quality quality
    _make_plugin_skill_repo interpeer skills/interpeer interpeer
    _make_plugin_command_repo interpeer interpeer

    # Positive control: genuine managed wrapper is removed.
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"

    # Safeguard (a): user-authored prompt quoting - Source: ... WITHOUT the managed marker must survive.
    cat > "$CODEX_PROMPTS_DIR/interpeer-custom.md" <<EOF
# User notes referencing legacy interpeer command

- Source: \`$CLONE_ROOT/interpeer/commands/interpeer.md\`
Keep this custom prompt intact.
EOF

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default

    [ "$status" -eq 0 ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]
    [ -f "$CODEX_PROMPTS_DIR/interpeer-custom.md" ]
    grep -Fq "Keep this custom prompt intact." "$CODEX_PROMPTS_DIR/interpeer-custom.md"
}

@test "cleanup preserves removed legacy interpeer link and managed wrapper under CLAVAIN_BACKUP_ROOT" {
    _write_option_a_profiled_agent_rig
    _make_plugin_skill_repo intercheck skills/quality quality
    _make_plugin_skill_repo interpeer skills/interpeer interpeer
    _make_plugin_command_repo interpeer interpeer

    ln -s "$CLONE_ROOT/interpeer/skills/interpeer" "$SKILLS_DIR/interpeer"
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default

    [ "$status" -eq 0 ]
    [ ! -e "$SKILLS_DIR/interpeer" ]
    [ ! -L "$SKILLS_DIR/interpeer" ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]

    # Safeguard (b): removed legacy interpeer link and managed wrapper must be backed up, not rm -f'd.
    local backed_up_links=()
    while IFS= read -r path; do
        backed_up_links+=("$path")
    done < <(find "$CLAVAIN_BACKUP_ROOT" -type l -path "*/${SKILLS_DIR#/}/interpeer")
    [ "${#backed_up_links[@]}" -eq 1 ]
    [ "$(readlink "${backed_up_links[0]}")" = "$CLONE_ROOT/interpeer/skills/interpeer" ]

    local backed_up_prompts=()
    while IFS= read -r path; do
        backed_up_prompts+=("$path")
    done < <(find "$CLAVAIN_BACKUP_ROOT" -type f -path "*/${CODEX_PROMPTS_DIR#/}/interpeer-interpeer.md")
    [ "${#backed_up_prompts[@]}" -eq 1 ]
}

@test "cleanup preserves symlinked interpeer prompt wrapper even when target matches managed markers" {
    _write_option_a_profiled_agent_rig
    _make_plugin_skill_repo intercheck skills/quality quality
    _make_plugin_skill_repo interpeer skills/interpeer interpeer
    _make_plugin_command_repo interpeer interpeer

    # Positive control: regular managed wrapper is removed.
    _write_prompt_wrapper interpeer interpeer "$CLONE_ROOT/interpeer/commands/interpeer.md"

    # Safeguard (c): symlinked interpeer-linked.md prompt must survive the ! -L guard even when
    # its target contains both the managed marker and the matching - Source: line.
    local external_dir="$TEST_DIR/external-prompts"
    local external_prompt="$external_dir/interpeer-linked.md"
    mkdir -p "$external_dir"
    cat > "$external_prompt" <<EOF
# Interverse Command: /interpeer:linked

Interverse prompt wrapper generated from companion command source.

- Source: \`$CLONE_ROOT/interpeer/commands/interpeer.md\`
External linked prompt body.
EOF
    ln -s "$external_prompt" "$CODEX_PROMPTS_DIR/interpeer-linked.md"

    run --separate-stderr env CODEX_HOME="$CODEX_HOME" CODEX_PROMPTS_DIR="$CODEX_PROMPTS_DIR" \
        "$SCRIPT_UNDER_TEST" install \
        --source "$SOURCE_DIR" \
        --clone-root "$CLONE_ROOT" \
        --skills-dir "$SKILLS_DIR" \
        --profile default

    [ "$status" -eq 0 ]
    [ ! -e "$CODEX_PROMPTS_DIR/interpeer-interpeer.md" ]
    [ -L "$CODEX_PROMPTS_DIR/interpeer-linked.md" ]
    [ "$(readlink "$CODEX_PROMPTS_DIR/interpeer-linked.md")" = "$external_prompt" ]
    [ -f "$external_prompt" ]
    grep -Fq "External linked prompt body." "$external_prompt"
}
