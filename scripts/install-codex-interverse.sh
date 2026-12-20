#!/usr/bin/env bash
# Install Clavain + selected Interverse Codex capabilities via native skill discovery.
#
# What this script sets up:
# - Runs Clavain Codex install/doctor via scripts/install-codex.sh
# - Ensures all Interverse plugins in the selected agent-rig.json profile are cloned under ~/.codex
# - Installs Codex skill links for companion plugins that expose SKILL.md entrypoints
# - Generates Codex prompt wrappers for companion plugin commands under ~/.codex/prompts
# - Rewrites Clavain wrappers to route /inter*:command references to those prompts
# - Cleans up legacy ~/.codex/skills/<name> paths (symlink or directory)
#   using backup-first removal

set -euo pipefail

# --- Windows (Git Bash / MSYS) portability -----------------------------------
# Native Windows jq emits CRLF line endings; unwrapped `jq -r | read` loops
# then carry a trailing \r into values ("intercheck\r" -> invalid clone paths).
# Wrapping jq once here makes every call site safe, including future ones.
jq() { command jq "$@" | tr -d '\r'; return "${PIPESTATUS[0]}"; }

# MSYS `ln -s` degrades to a recursive copy unless Windows Developer Mode is
# enabled. Installers refresh such copies in place; doctors report them as
# valid-but-non-tracking installs instead of failing.
on_msys() { [[ -n "${MSYSTEM:-}" ]] || [[ "$(uname -s 2>/dev/null)" == MINGW* || "$(uname -s 2>/dev/null)" == MSYS* ]]; }

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SOURCE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"

ACTION="install"
if [[ $# -gt 0 && "${1#-}" == "$1" ]]; then
  ACTION="$1"
  shift
fi

CLONE_ROOT="${CLAVAIN_CLONE_ROOT:-$HOME/.codex}"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
CODEX_PROMPTS_DIR="${CODEX_PROMPTS_DIR:-$CODEX_HOME/prompts}"
SKILLS_DIR="${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}"
LEGACY_SKILLS_DIR="${CODEX_SKILLS_DIR:-$HOME/.codex/skills}"
BACKUP_ROOT="${CLAVAIN_BACKUP_ROOT:-$CLONE_ROOT/.clavain-backups}"
INSTALL_PROMPTS=1
DOCTOR_JSON=0
BACKUP_SESSION_ROOT=""
INTERVERSE_PROFILE="${CLAVAIN_INTERVERSE_PROFILE:-default}"

interverse_plugins_fallback() {
  # Keep this in sync with agent-rig.json for jq-less standalone installs.
  case "$INTERVERSE_PROFILE" in
    default)
      cat <<'EOF'
intercheck
interdev
interdoc
interlock
internext
interphase
intertest
tldr-swinton
tool-time
EOF
      ;;
    review)
      cat <<'EOF'
intercheck
interflux
interrank
intersynth
intertest
intertrace
EOF
      ;;
    docs)
      cat <<'EOF'
interdoc
intermem
interpath
interscribe
interwatch
EOF
      ;;
    research)
      cat <<'EOF'
interdeep
interknow
interlearn
intermonk
intersearch
EOF
      ;;
    ops)
      cat <<'EOF'
interhelm
interlab
interline
intermux
EOF
      ;;
    observability)
      cat <<'EOF'
intermap
interpulse
interspect
interstat
EOF
      ;;
    plugin-dev)
      cat <<'EOF'
intercraft
interdev
interplug
interpub
interskill
EOF
      ;;
    design)
      cat <<'EOF'
intersight
EOF
      ;;
    mcp)
      cat <<'EOF'
intermap
intermux
interrank
intersearch
tuivision
EOF
      ;;
    all|recommended)
      cat <<'EOF'
interdoc
interflux
interphase
interline
interpath
interwatch
interlock
intercheck
tldr-swinton
tool-time
intercraft
interdev
interdeep
interknow
intermonk
interplug
interpulse
interrank
interscribe
intersight
interskill
intertest
interpeer
intersynth
intermap
internext
intermem
interspect
intertrace
intertrust
EOF
      ;;
    *)
      echo "Unknown Interverse profile: $INTERVERSE_PROFILE" >&2
      return 1
      ;;
  esac
}

interverse_recommended_plugins() {
  local rig="$SOURCE_DIR/agent-rig.json"
  if command -v jq >/dev/null 2>&1 && [[ -f "$rig" ]]; then
    local query
    query='
      def src:
        if type == "string" then .
        elif type == "object" then (.source // "")
        else "" end;
      if ($profile == "all" or $profile == "recommended") then
        [
          .plugins.core?,
          .plugins.recommended[]?,
          .plugins.optional[]?
        ][] | src
      elif (.plugins.profiles[$profile]? != null) then
        .plugins.profiles[$profile][]? | src
      elif ($profile == "default") then
        .plugins.recommended[]? | src
      else
        empty
      end
      | select(endswith("@interagency-marketplace"))
      | split("@")[0]
    '
    local selected
    selected="$(jq -r --arg profile "$INTERVERSE_PROFILE" "$query" "$rig" | sort -u)"
    if [[ -n "$selected" ]]; then
      printf '%s\n' "$selected"
      return
    fi
    if [[ "$INTERVERSE_PROFILE" != "default" ]]; then
      echo "Unknown or empty Interverse profile in agent-rig.json: $INTERVERSE_PROFILE" >&2
      return 1
    fi
    interverse_plugins_fallback
    return
  fi
  interverse_plugins_fallback
}

skill_specs_overrides() {
  # Explicit overrides keep stable aliases and non-standard skill paths.
  # Format: plugin_name|skill_rel_path|link_name
  cat <<'EOF'
interdoc|skills/interdoc|interdoc
interphase|skills/beads-workflow|beads-workflow
interpath|skills/artifact-gen|artifact-gen
interwatch|skills/doc-watch|doc-watch
interlock|skills/coordination-protocol|coordination-protocol
interlock|skills/conflict-recovery|conflict-recovery
intercheck|skills/quality|quality
tldr-swinton|.codex/skills/tldrs-agent-workflow|tldrs-agent-workflow
tool-time|skills/tool-time-codex|tool-time
intercraft|skills/agent-native-architecture|agent-native-architecture
interdev|skills/mcp-cli|mcp-cli
interdev|skills/working-with-claude-code|working-with-claude-code
intertest|skills/systematic-debugging|systematic-debugging
intertest|skills/test-driven-development|test-driven-development
intertest|skills/verification-before-completion|verification-before-completion
internext|skills/next-work|next-work
EOF
}

usage() {
  cat <<'EOF'
Usage:
  install-codex-interverse.sh install [options]
  install-codex-interverse.sh update [options]
  install-codex-interverse.sh doctor [options]
  install-codex-interverse.sh uninstall [options]

Options:
  --source <path>             Clavain checkout path (default: script parent)
  --clone-root <path>         Clone root for companion repos (default: ~/.codex)
  --skills-dir <path>         Codex native skills dir (default: ~/.agents/skills)
  --legacy-skills-dir <path>  Legacy skills dir for symlink cleanup (default: ~/.codex/skills)
  --profile <name>            Interverse install profile (default: default; use all for full surface)
  --no-prompts                Skip Clavain prompt wrapper generation
  --json                      Emit doctor output as JSON
  -h, --help                  Show this help

Notes:
  - Native Codex skill discovery path is ~/.agents/skills
  - Interverse profiles come from agent-rig.json plugins.profiles (fallback lists if jq is unavailable)
  - Companion skills are auto-discovered from selected plugins (frontmatter name required)
  - Interverse command wrappers are generated into ~/.codex/prompts as <plugin>-<command>.md
  - Legacy ~/.codex/skills paths are removed with backup-first safety
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --source)
      SOURCE_DIR="${2:?missing value for --source}"
      shift 2
      ;;
    --clone-root)
      CLONE_ROOT="${2:?missing value for --clone-root}"
      shift 2
      ;;
    --skills-dir)
      SKILLS_DIR="${2:?missing value for --skills-dir}"
      shift 2
      ;;
    --legacy-skills-dir)
      LEGACY_SKILLS_DIR="${2:?missing value for --legacy-skills-dir}"
      shift 2
      ;;
    --profile)
      INTERVERSE_PROFILE="${2:?missing value for --profile}"
      shift 2
      ;;
    --profile=*)
      INTERVERSE_PROFILE="${1#--profile=}"
      shift
      ;;
    --no-prompts)
      INSTALL_PROMPTS=0
      shift
      ;;
    --json)
      DOCTOR_JSON=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

SOURCE_DIR="$(cd "$SOURCE_DIR" && pwd)"

is_clavain_root() {
  local dir="$1"
  [[ -f "$dir/README.md" && -d "$dir/skills" && -d "$dir/commands" && -d "$dir/scripts" ]]
}

plugin_repo_url() {
  local plugin="$1"
  printf 'https://github.com/mistakeknot/%s.git' "$plugin"
}

json_escape() {
  local input="$1"
  input="${input//\\/\\\\}"
  input="${input//\"/\\\"}"
  input="${input//$'\n'/\\n}"
  input="${input//$'\r'/}"
  input="${input//$'\t'/\\t}"
  printf '%s' "$input"
}

regex_escape() {
  printf '%s' "$1" | sed -e 's/[.[\*^$()+?{|\\]/\\&/g'
}

strip_frontmatter() {
  local file="$1"
  awk '
    NR == 1 && $0 == "---" { in_fm = 1; next }
    in_fm == 1 && $0 == "---" { in_fm = 0; next }
    in_fm == 0 { print }
  ' "$file"
}

command_name_from_markdown() {
  local file="$1"
  awk '
    NR == 1 && $0 == "---" { in_fm = 1; next }
    in_fm == 1 && $0 == "---" { exit }
    in_fm == 1 && $0 ~ /^name:[[:space:]]*/ {
      sub(/^name:[[:space:]]*/, "", $0)
      gsub(/^["'"'"']|["'"'"']$/, "", $0)
      print $0
      exit
    }
  ' "$file"
}

command_codex_aliases_from_markdown() {
  local file="$1"
  awk '
    NR == 1 && $0 == "---" { in_fm = 1; next }
    in_fm == 1 && $0 == "---" { exit }
    in_fm == 1 && $0 ~ /^codex-aliases:[[:space:]]*/ {
      sub(/^codex-aliases:[[:space:]]*/, "", $0)
      gsub(/^\[/, "", $0)
      gsub(/\]$/, "", $0)
      gsub(/["'"'"']/, "", $0)
      gsub(/,[[:space:]]*/, "\n", $0)
      print $0
      exit
    }
  ' "$file"
}

skill_name_from_markdown() {
  local file="$1"
  awk '
    NR == 1 && $0 == "---" { in_fm = 1; next }
    in_fm == 1 && $0 == "---" { exit }
    in_fm == 1 && $0 ~ /^name:[[:space:]]*/ {
      sub(/^name:[[:space:]]*/, "", $0)
      gsub(/^["'"'"']|["'"'"']$/, "", $0)
      print $0
      exit
    }
  ' "$file"
}

auto_discovered_skill_specs() {
  local plugin repo_dir skills_root skill_md skill_dir skill_rel link_name
  while IFS= read -r plugin; do
    [[ -n "$plugin" ]] || continue
    repo_dir="$CLONE_ROOT/$plugin"
    skills_root="$repo_dir/skills"
    [[ -d "$skills_root" ]] || continue

    while IFS= read -r skill_md; do
      [[ -f "$skill_md" ]] || continue
      skill_dir="$(dirname "$skill_md")"
      skill_rel="${skill_dir#$repo_dir/}"
      link_name="$(skill_name_from_markdown "$skill_md")"

      if [[ -z "$link_name" ]]; then
        echo "WARN: skipping skill missing frontmatter name: $skill_md" >&2
        continue
      fi

      if [[ ! "$link_name" =~ ^[A-Za-z0-9_.-]+$ ]]; then
        echo "WARN: skipping skill with unsupported name '$link_name': $skill_md" >&2
        continue
      fi

      echo "$plugin|$skill_rel|$link_name"
    done < <(find "$skills_root" -type f -name SKILL.md | sort)
  done < <(interverse_recommended_plugins)
}

skill_specs() {
  local plugin skill_rel link_name rel_key
  declare -A recommended_plugins=()
  declare -A seen_rel=()
  declare -A seen_link=()
  declare -A seen_link_source=()

  while IFS= read -r plugin; do
    [[ -n "$plugin" ]] || continue
    recommended_plugins["$plugin"]=1
  done < <(interverse_recommended_plugins)

  while IFS='|' read -r plugin skill_rel link_name; do
    [[ -n "$plugin" && -n "$skill_rel" && -n "$link_name" ]] || continue
    if [[ -z "${recommended_plugins[$plugin]+set}" ]]; then
      continue
    fi

    rel_key="$plugin|$skill_rel"

    if [[ -n "${seen_rel[$rel_key]+set}" ]]; then
      continue
    fi

    if [[ -n "${seen_link[$link_name]+set}" && "${seen_link[$link_name]}" != "$rel_key" ]]; then
      continue
    fi

    seen_rel["$rel_key"]=1
    seen_link["$link_name"]="$rel_key"
    seen_link_source["$link_name"]="override"
    echo "$plugin|$skill_rel|$link_name"
  done < <(skill_specs_overrides)

  while IFS='|' read -r plugin skill_rel link_name; do
    [[ -n "$plugin" && -n "$skill_rel" && -n "$link_name" ]] || continue
    if [[ -z "${recommended_plugins[$plugin]+set}" ]]; then
      continue
    fi

    rel_key="$plugin|$skill_rel"

    if [[ -n "${seen_rel[$rel_key]+set}" ]]; then
      continue
    fi

    if [[ -n "${seen_link[$link_name]+set}" && "${seen_link[$link_name]}" != "$rel_key" ]]; then
      if [[ "${seen_link_source[$link_name]:-}" == "override" ]]; then
        continue
      fi
      echo "WARN: skipping skill link name collision '$link_name' for $rel_key (already mapped to ${seen_link[$link_name]})" >&2
      continue
    fi

    seen_rel["$rel_key"]=1
    seen_link["$link_name"]="$rel_key"
    seen_link_source["$link_name"]="auto"
    echo "$plugin|$skill_rel|$link_name"
  done < <(auto_discovered_skill_specs)
}

build_namespace_prefix_regex() {
  local regex=""
  local plugin escaped
  while IFS= read -r plugin; do
    [[ -n "$plugin" ]] || continue
    escaped="$(regex_escape "$plugin")"
    regex+="${regex:+|}$escaped"
  done < <(interverse_recommended_plugins)
  printf '%s' "$regex"
}

interverse_command_entries() {
  local plugin repo_dir commands_dir src command_name aliases_csv
  while IFS= read -r plugin; do
    [[ -n "$plugin" ]] || continue
    repo_dir="$CLONE_ROOT/$plugin"
    commands_dir="$repo_dir/commands"
    [[ -d "$commands_dir" ]] || continue

    for src in "$commands_dir"/*.md; do
      [[ -f "$src" ]] || continue
      command_name="$(command_name_from_markdown "$src")"
      if [[ -z "$command_name" ]]; then
        command_name="$(basename "$src" .md)"
      fi
      [[ -n "$command_name" ]] || continue
      aliases_csv="$(command_codex_aliases_from_markdown "$src" | paste -sd, -)"
      printf '%s\t%s\t%s\t%s\n' "$plugin" "$command_name" "$src" "$aliases_csv"
    done
  done < <(interverse_recommended_plugins)
}

convert_interverse_body_for_codex() {
  local input_file="$1"
  local output_file="$2"
  local prefix_regex="$3"

  INTERVERSE_PREFIX_REGEX="$prefix_regex" perl -0777 - "$input_file" >"$output_file" <<'PERL'
use strict;
use warnings;

my $prefix = $ENV{INTERVERSE_PREFIX_REGEX} // '';
local $/;
my $content = <>;

if ($prefix ne '') {
  $content =~ s{(?<![A-Za-z0-9_./:-])/($prefix):([A-Za-z0-9_.-]+)(?=(?:$|[\s\)\]\}\.,;:\!\?\'\"`]))}{"/prompts:$1-$2"}ge;
}

$content =~ s{(?<![A-Za-z0-9_./:-])/clavain:([A-Za-z0-9_.-]+)(?=(?:$|[\s\)\]\}\.,;:\!\?\'\"`]))}{"/prompts:clavain-$1"}ge;
$content =~ s{\Q~/.claude/\E}{~/.codex/}g;
$content =~ s{(?<!~)\Q.claude/\E}{.codex/}g;

# AskUserQuestion is Claude-specific. Normalize to a Codex elicitation adapter contract.
$content =~ s/\bAskUserQuestion tool\b/Codex elicitation adapter/g;
$content =~ s/\bAskUserQuestion\b/Codex elicitation adapter/g;

print $content;
PERL
}

generate_interverse_prompts() {
  local prefix_regex
  prefix_regex="$(build_namespace_prefix_regex)"
  mkdir -p "$CODEX_PROMPTS_DIR"

  local expected_files plugin_list
  expected_files="$(mktemp)"
  plugin_list="$(mktemp)"
  interverse_recommended_plugins > "$plugin_list"

  local count=0
  local removed=0
  local plugin command_name src alias_csv out body_tmp converted_tmp
  declare -A seen_prompt_names=()

  while IFS=$'\t' read -r plugin command_name src alias_csv; do
    [[ -n "$plugin" && -n "$command_name" && -n "$src" ]] || continue

    body_tmp="$(mktemp)"
    converted_tmp="$(mktemp)"
    strip_frontmatter "$src" > "$body_tmp"
    convert_interverse_body_for_codex "$body_tmp" "$converted_tmp" "$prefix_regex"

    local prompt_name
    prompt_name="$plugin-$command_name"
    if [[ -z "${seen_prompt_names[$prompt_name]+set}" ]]; then
      out="$CODEX_PROMPTS_DIR/$prompt_name.md"
      printf '%s\n' "$out" >> "$expected_files"
      {
        echo "# Interverse Command: /$plugin:$command_name"
        echo
        echo "Interverse prompt wrapper generated from companion command source."
        echo
        echo "- Source: \`$src\`"
        echo "- Compatibility: interverse namespaces and .claude paths normalized for Codex."
        echo "- Elicitation adapter: if a prompt calls for AskUserQuestion, try future plan-mode escalation if host supports it, else use \`request_user_input\` when available, else ask in chat with numbered options and wait."
        echo
        echo "---"
        echo
        echo "## Codex Elicitation Adapter"
        echo
        echo "When instructions below mention the Codex elicitation adapter:"
        echo "1. If a host capability exists to switch from Default -> Plan mode, try once (non-fatal)."
        echo "2. If \`request_user_input\` is available, use it for structured elicitation."
        echo "3. Otherwise, ask in chat using a single concise question plus numbered options, then pause for user choice."
        echo "4. Normalize the answer, echo the resolved selection, and continue."
        echo
        cat "$converted_tmp"
      } > "$out"
      seen_prompt_names["$prompt_name"]=1
      count=$((count + 1))
    fi

    local namespaced_alias
    namespaced_alias="$plugin:$command_name"
    if [[ -z "${seen_prompt_names[$namespaced_alias]+set}" ]]; then
      out="$CODEX_PROMPTS_DIR/$namespaced_alias.md"
      printf '%s\n' "$out" >> "$expected_files"
      {
        echo "# Interverse Command Alias: /prompts:$namespaced_alias"
        echo
        echo "Interverse prompt wrapper generated from companion command source."
        echo
        echo "- Source: \`$src\`"
        echo "- Source command: \`/$plugin:$command_name\`"
        echo "- Codex alias: \`/prompts:$namespaced_alias\`"
        echo "- Compatibility: interverse namespaces and .claude paths normalized for Codex."
        echo "- Elicitation adapter: if a prompt calls for AskUserQuestion, try future plan-mode escalation if host supports it, else use \`request_user_input\` when available, else ask in chat with numbered options and wait."
        echo
        echo "---"
        echo
        echo "## Codex Elicitation Adapter"
        echo
        echo "When instructions below mention the Codex elicitation adapter:"
        echo "1. If a host capability exists to switch from Default -> Plan mode, try once (non-fatal)."
        echo "2. If \`request_user_input\` is available, use it for structured elicitation."
        echo "3. Otherwise, ask in chat using a single concise question plus numbered options, then pause for user choice."
        echo "4. Normalize the answer, echo the resolved selection, and continue."
        echo
        cat "$converted_tmp"
      } > "$out"
      seen_prompt_names["$namespaced_alias"]=1
      count=$((count + 1))
    fi

    if [[ -n "$alias_csv" ]]; then
      local alias
      local IFS=','
      read -r -a alias_list <<< "$alias_csv"
      for alias in "${alias_list[@]}"; do
        [[ -n "$alias" ]] || continue
        if [[ ! "$alias" =~ ^[A-Za-z0-9_.-]+$ ]]; then
          echo "WARN: skipping unsupported codex alias '$alias' for $plugin:$command_name" >&2
          continue
        fi
        if [[ -n "${seen_prompt_names[$alias]+set}" ]]; then
          echo "WARN: skipping duplicate codex alias '$alias' for $plugin:$command_name" >&2
          continue
        fi
        out="$CODEX_PROMPTS_DIR/$alias.md"
        printf '%s\n' "$out" >> "$expected_files"
        {
          echo "# Interverse Command Alias: /$alias"
          echo
          echo "Interverse prompt wrapper generated from companion command source."
          echo
          echo "- Source: \`$src\`"
          echo "- Source command: \`/$plugin:$command_name\`"
          echo "- Codex alias: \`/$alias\`"
          echo "- Compatibility: interverse namespaces and .claude paths normalized for Codex."
          echo "- Elicitation adapter: if a prompt calls for AskUserQuestion, try future plan-mode escalation if host supports it, else use \`request_user_input\` when available, else ask in chat with numbered options and wait."
          echo
          echo "---"
          echo
          echo "## Codex Elicitation Adapter"
          echo
          echo "When instructions below mention the Codex elicitation adapter:"
          echo "1. If a host capability exists to switch from Default -> Plan mode, try once (non-fatal)."
          echo "2. If \`request_user_input\` is available, use it for structured elicitation."
          echo "3. Otherwise, ask in chat using a single concise question plus numbered options, then pause for user choice."
          echo "4. Normalize the answer, echo the resolved selection, and continue."
          echo
          cat "$converted_tmp"
        } > "$out"
        seen_prompt_names["$alias"]=1
        count=$((count + 1))
      done
    fi

    rm -f "$body_tmp" "$converted_tmp"
  done < <(interverse_command_entries)

  local prompt_file base is_recommended plugin has_alias_marker
  for prompt_file in "$CODEX_PROMPTS_DIR"/*.md; do
    [[ -f "$prompt_file" ]] || continue
    grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_file" || continue
    if grep -Fxq "$prompt_file" "$expected_files" 2>/dev/null; then
      continue
    fi

    base="$(basename "$prompt_file")"
    is_recommended=false
    has_alias_marker=false
    while IFS= read -r plugin; do
      [[ -n "$plugin" ]] || continue
      if [[ "$base" == "$plugin"-* ]]; then
        is_recommended=true
        break
      fi
    done < "$plugin_list"

    if grep -Fq -- "- Codex alias: \`/" "$prompt_file"; then
      has_alias_marker=true
    fi

    if [[ "$is_recommended" == true || "$has_alias_marker" == true ]]; then
      rm -f "$prompt_file"
      removed=$((removed + 1))
    fi
  done

  rm -f "$expected_files" "$plugin_list"
  echo "Generated $count Interverse prompt wrappers in $CODEX_PROMPTS_DIR"
  echo "Removed $removed stale Interverse prompt wrappers in $CODEX_PROMPTS_DIR"
}

rewrite_clavain_prompt_refs() {
  local prefix_regex
  prefix_regex="$(build_namespace_prefix_regex)"
  [[ -n "$prefix_regex" ]] || return 0

  local changed=0
  local prompt_file tmp
  for prompt_file in "$CODEX_PROMPTS_DIR"/clavain-*.md; do
    [[ -f "$prompt_file" ]] || continue
    tmp="$(mktemp)"
    INTERVERSE_PREFIX_REGEX="$prefix_regex" perl -0777 - "$prompt_file" >"$tmp" <<'PERL'
use strict;
use warnings;

my $prefix = $ENV{INTERVERSE_PREFIX_REGEX} // '';
local $/;
my $content = <>;

if ($prefix ne '') {
  $content =~ s{(?<![A-Za-z0-9_./:-])/($prefix):([A-Za-z0-9_.-]+)(?=(?:$|[\s\)\]\}\.,;:\!\?\'\"`]))}{"/prompts:$1-$2"}ge;
}

print $content;
PERL

    if cmp -s "$prompt_file" "$tmp"; then
      rm -f "$tmp"
      continue
    fi

    mv "$tmp" "$prompt_file"
    changed=$((changed + 1))
  done

  echo "Rewrote Interverse namespace refs in $changed Clavain prompt wrappers."
}

remove_interverse_prompts() {
  local removed=0
  local prompt_file
  [[ -d "$CODEX_PROMPTS_DIR" ]] || return 0

  for prompt_file in "$CODEX_PROMPTS_DIR"/*.md; do
    [[ -f "$prompt_file" ]] || continue
    if grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_file"; then
      rm -f "$prompt_file"
      removed=$((removed + 1))
    fi
  done

  echo "Removed $removed Interverse prompt wrappers from $CODEX_PROMPTS_DIR"
}

start_backup_session() {
  if [[ -n "$BACKUP_SESSION_ROOT" ]]; then
    return 0
  fi
  local ts
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_SESSION_ROOT="$BACKUP_ROOT/$ts"
  mkdir -p "$BACKUP_SESSION_ROOT"
}

backup_move_path() {
  local src="$1"
  [[ -e "$src" || -L "$src" ]] || return 0
  start_backup_session
  local dest="$BACKUP_SESSION_ROOT/${src#/}"
  mkdir -p "$(dirname "$dest")"
  mv "$src" "$dest"
  echo "Moved to backup: $src -> $dest"
}

safe_link() {
  local target="$1"
  local link_path="$2"
  mkdir -p "$(dirname "$link_path")"

  if [[ -L "$link_path" ]]; then
    local current
    current="$(readlink "$link_path")"
    if [[ "$current" == "$target" ]]; then
      return 0
    fi
    rm -f "$link_path"
  elif [[ -e "$link_path" ]]; then
    if on_msys; then
      # A previous MSYS copy-fallback install; refresh the copy in place so
      # re-runs keep tracking the source checkout.
      rm -rf "$link_path"
    else
      echo "Non-symlink path blocks install: $link_path" >&2
      return 1
    fi
  fi

  ln -s "$target" "$link_path"
  return 0
}

cleanup_legacy_link() {
  local link_name="$1"
  local legacy_path="$LEGACY_SKILLS_DIR/$link_name"
  if [[ -L "$legacy_path" || -e "$legacy_path" ]]; then
    backup_move_path "$legacy_path"
  fi
}

cleanup_intercheck_legacy_status_link() {
  local legacy_link="$SKILLS_DIR/status"
  local expected_target="$CLONE_ROOT/intercheck/skills/status"
  local raw_target=""
  local resolved_target=""

  [[ -L "$legacy_link" ]] || return 0

  raw_target="$(readlink "$legacy_link" 2>/dev/null || true)"
  resolved_target="$(readlink -f "$legacy_link" 2>/dev/null || true)"
  if [[ "$raw_target" == "$expected_target" || "$resolved_target" == "$expected_target" ]]; then
    backup_move_path "$legacy_link"
    echo "Removed legacy intercheck skill link: $legacy_link"
  fi
}

cleanup_retired_interpeer_link() {
  if [[ "$ACTION" != "uninstall" ]]; then
    local selected_plugins=""
    if ! selected_plugins="$(interverse_recommended_plugins 2>/dev/null)"; then
      return 0
    fi
    if printf '%s\n' "$selected_plugins" | grep -Fxq "interpeer"; then
      return 0
    fi
  fi

  local clone_root="${CLONE_ROOT%/}"
  local legacy_link="$SKILLS_DIR/interpeer"
  local expected_target="$clone_root/interpeer/skills/interpeer"
  local canon_clone_root=""
  local canon_expected_target=""
  local raw_target=""
  local resolved_target=""

  if [[ -d "$clone_root" ]]; then
    canon_clone_root="$(cd "$clone_root" 2>/dev/null && pwd -P)" || canon_clone_root=""
  fi
  if [[ -n "$canon_clone_root" ]]; then
    canon_expected_target="$canon_clone_root/interpeer/skills/interpeer"
  fi

  if [[ -L "$legacy_link" ]]; then
    raw_target="$(readlink "$legacy_link" 2>/dev/null || true)"
    raw_target="${raw_target%/}"
    resolved_target="$(readlink -f "$legacy_link" 2>/dev/null || true)"
    resolved_target="${resolved_target%/}"
    if [[ "$raw_target" == "$expected_target" \
      || "$resolved_target" == "$expected_target" \
      || ( -n "$canon_expected_target" && ( "$raw_target" == "$canon_expected_target" || "$resolved_target" == "$canon_expected_target" ) ) ]]; then
      backup_move_path "$legacy_link"
      echo "Removed retired interpeer skill link: $legacy_link"
    fi
  fi

  if [[ -d "$CODEX_PROMPTS_DIR" ]]; then
    local prompt_file
    for prompt_file in "$CODEX_PROMPTS_DIR"/interpeer-*.md "$CODEX_PROMPTS_DIR"/interpeer:*.md; do
      [[ -f "$prompt_file" && ! -L "$prompt_file" ]] || continue
      grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_file" || continue
      if grep -Fq -- "- Source: \`$clone_root/interpeer/commands/" "$prompt_file" \
        || { [[ -n "$canon_clone_root" ]] && grep -Fq -- "- Source: \`$canon_clone_root/interpeer/commands/" "$prompt_file"; }; then
        backup_move_path "$prompt_file"
        echo "Removed retired interpeer prompt wrapper: $prompt_file"
      fi
    done
  fi
}

cleanup_legacy_predecessors() {
  # Remove superpowers and compound-engineering artifacts that conflict with Clavain.
  # Clean-break mode removes known legacy targets using backup-first semantics.
  local cleaned=0

  # 1. Superpowers Codex skills (real dirs installed by superpowers bootstrap)
  local sp_skills_dir="$LEGACY_SKILLS_DIR"
  local sp_known_skills=(interpeer cloudflare-deploy security-best-practices security-ownership-map)
  for skill in "${sp_known_skills[@]}"; do
    local skill_path="$sp_skills_dir/$skill"
    if [[ -L "$skill_path" || -d "$skill_path" || -f "$skill_path" ]]; then
      backup_move_path "$skill_path"
      cleaned=$((cleaned + 1))
    fi
  done

  # 2. Superpowers prompt wrappers (non-Clavain prompts in ~/.codex/prompts)
  local prompts_dir="${CODEX_PROMPTS_DIR:-$HOME/.codex/prompts}"
  if [[ -d "$prompts_dir" ]]; then
    local pf
    for pf in "$prompts_dir"/*.md; do
      [[ -f "$pf" ]] || continue
      local base
      base="$(basename "$pf")"
      # Keep clavain-* prompts, remove known superpowers/compound prompts
      case "$base" in
        clavain-*) continue ;;
        workflows-compound.md|workflows-brainstorm.md|workflows-plan.md|workflows-review.md|workflows-work.md)
          backup_move_path "$pf"
          cleaned=$((cleaned + 1))
          ;;
        agent-native-audit.md|changelog.md|create-agent-skill.md|deepen-plan.md|deploy-docs.md|feature-video.md|generate_command.md|heal-skill.md|lfg.md|plan_review.md|release-docs.md|report-bug.md|reproduce-bug.md|resolve_parallel.md|resolve_pr_parallel.md|resolve_todo_parallel.md|test-browser.md|triage.md|xcode-test.md)
          backup_move_path "$pf"
          cleaned=$((cleaned + 1))
          ;;
      esac
    done
  fi

  # 3. Superpowers clone directory
  local sp_clone="$CLONE_ROOT/superpowers"
  if [[ -d "$sp_clone/.git" ]]; then
    local sp_remote
    sp_remote="$(git -C "$sp_clone" remote get-url origin 2>/dev/null || true)"
    if [[ "$sp_remote" == *"superpowers"* ]]; then
      backup_move_path "$sp_clone"
      cleaned=$((cleaned + 1))
    fi
  fi

  if [[ "$cleaned" -gt 0 ]]; then
    echo "Cleaned $cleaned legacy superpowers/compound artifacts (backup-first)."
  fi

  # 4. Legacy intermem skill link cleanup (old 'synthesize' link name).
  local intermem_link="$SKILLS_DIR/synthesize"
  if [[ -L "$intermem_link" ]]; then
    local resolved
    resolved="$(readlink -f "$intermem_link" 2>/dev/null || true)"
    if [[ "$resolved" == "$CLONE_ROOT/intermem/skills/synthesize" ]]; then
      rm -f "$intermem_link"
      echo "Removed invalid intermem skill link: $intermem_link"
    fi
  fi

  cleanup_intercheck_legacy_status_link
  cleanup_retired_interpeer_link
}

ensure_repo() {
  local name="$1" repo_url="$2"
  local repo_dir="$CLONE_ROOT/$name"
  mkdir -p "$CLONE_ROOT"

  if [[ -d "$repo_dir/.git" ]]; then
    echo "Updating $name in $repo_dir"
    git -C "$repo_dir" pull --ff-only
    return 0
  fi

  if [[ -e "$repo_dir" ]]; then
    echo "Refusing to clone into existing non-git path: $repo_dir" >&2
    return 1
  fi

  echo "Cloning $repo_url -> $repo_dir"
  git clone "$repo_url" "$repo_dir"
}

ensure_recommended_repos() {
  local failures=0
  local plugin repo_url

  while IFS= read -r plugin; do
    [[ -n "$plugin" ]] || continue
    repo_url="$(plugin_repo_url "$plugin")"
    if ! ensure_repo "$plugin" "$repo_url"; then
      failures=$((failures + 1))
    fi
  done < <(interverse_recommended_plugins)

  return "$failures"
}

install_skill_links() {
  local failures=0
  local plugin skill_rel link_name
  declare -A seen_links=()

  while IFS='|' read -r plugin skill_rel link_name; do
    [[ -n "$plugin" ]] || continue

    local repo_dir="$CLONE_ROOT/$plugin"
    local skill_target="$repo_dir/$skill_rel"
    local link_path="$SKILLS_DIR/$link_name"

    if [[ ! -d "$repo_dir/.git" ]]; then
      echo "Missing repo for skill link ($plugin): $repo_dir" >&2
      failures=$((failures + 1))
      continue
    fi

    if [[ ! -d "$skill_target" ]]; then
      echo "Missing skill path for $plugin: $skill_target" >&2
      failures=$((failures + 1))
      continue
    fi

    if [[ -n "${seen_links[$link_name]+set}" && "${seen_links[$link_name]}" != "$skill_target" ]]; then
      echo "Conflicting link target for $link_name: ${seen_links[$link_name]} vs $skill_target" >&2
      failures=$((failures + 1))
      continue
    fi
    seen_links["$link_name"]="$skill_target"

    if ! safe_link "$skill_target" "$link_path"; then
      failures=$((failures + 1))
      continue
    fi

    cleanup_legacy_link "$link_name"
    echo "Linked: $link_path -> $skill_target"
  done < <(skill_specs)

  return "$failures"
}

install_companions() {
  local repo_failures=0
  local link_failures=0
  local prompt_failures=0

  if ensure_recommended_repos; then
    repo_failures=0
  else
    repo_failures=$?
  fi
  if install_skill_links; then
    link_failures=0
  else
    link_failures=$?
  fi

  if [[ "$INSTALL_PROMPTS" -eq 1 ]]; then
    if generate_interverse_prompts && rewrite_clavain_prompt_refs; then
      prompt_failures=0
    else
      prompt_failures=1
    fi
  fi

  if [[ "$repo_failures" -ne 0 || "$link_failures" -ne 0 || "$prompt_failures" -ne 0 ]]; then
    echo "Install failures: repos=$repo_failures skill_links=$link_failures prompts=$prompt_failures" >&2
    return 1
  fi
  return 0
}

clavain_install() {
  local args=(install --source "$SOURCE_DIR")
  if [[ "$INSTALL_PROMPTS" -eq 0 ]]; then
    args+=(--no-prompts)
  fi
  AGENTS_SKILLS_DIR="$SKILLS_DIR" \
  CODEX_SKILLS_DIR="$LEGACY_SKILLS_DIR" \
  bash "$SOURCE_DIR/scripts/install-codex.sh" "${args[@]}"
}

clavain_doctor() {
  local args=(doctor --source "$SOURCE_DIR")
  if [[ "$DOCTOR_JSON" -eq 1 ]]; then
    args+=(--json)
  fi
  AGENTS_SKILLS_DIR="$SKILLS_DIR" \
  CODEX_SKILLS_DIR="$LEGACY_SKILLS_DIR" \
  bash "$SOURCE_DIR/scripts/install-codex.sh" "${args[@]}"
}

prompt_wrapper_has_unconverted_tokens() {
  local prompt_file="$1"
  grep -Fv "if a prompt calls for AskUserQuestion" "$prompt_file" | grep -Eq '\bAskUserQuestion\b'
}

prompt_wrapper_entries() {
  local plugin command_name src alias_csv prompt_path
  while IFS=$'\t' read -r plugin command_name src alias_csv; do
    [[ -n "$plugin" && -n "$command_name" && -n "$src" ]] || continue
    prompt_path="$CODEX_PROMPTS_DIR/$plugin-$command_name.md"
    echo "$plugin|$command_name|$src|$prompt_path"
  done < <(interverse_command_entries)
}

doctor_prompt_wrappers_text() {
  local status=0
  local expected_files plugin_list
  local plugin command_name src prompt_path

  expected_files="$(mktemp)"
  plugin_list="$(mktemp)"
  interverse_recommended_plugins > "$plugin_list"

  echo
  echo "-- Prompt wrappers --"

  while IFS='|' read -r plugin command_name src prompt_path; do
    [[ -n "$plugin" ]] || continue
    printf '%s\n' "$prompt_path" >> "$expected_files"

    local ok=true
    if [[ ! -f "$prompt_path" ]]; then
      echo "[FAIL] prompt missing: $prompt_path"
      ok=false
    elif ! grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_path"; then
      echo "[FAIL] prompt missing managed marker: $prompt_path"
      ok=false
    elif ! grep -Fq -- "- Source: \`$src\`" "$prompt_path"; then
      echo "[FAIL] prompt source mismatch: $prompt_path"
      ok=false
    elif prompt_wrapper_has_unconverted_tokens "$prompt_path"; then
      echo "[FAIL] prompt contains unconverted Claude-only tokens: $prompt_path"
      ok=false
    fi

    if [[ "$ok" == true ]]; then
      echo "[OK]   prompt: $plugin-$command_name"
    else
      status=1
    fi
  done < <(prompt_wrapper_entries)

  local prompt_file base is_recommended plugin
  for prompt_file in "$CODEX_PROMPTS_DIR"/*.md; do
    [[ -f "$prompt_file" ]] || continue
    grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_file" || continue
    if grep -Fxq "$prompt_file" "$expected_files" 2>/dev/null; then
      continue
    fi

    base="$(basename "$prompt_file")"
    is_recommended=false
    while IFS= read -r plugin; do
      [[ -n "$plugin" ]] || continue
      if [[ "$base" == "$plugin"-* ]]; then
        is_recommended=true
        break
      fi
    done < "$plugin_list"

    if [[ "$is_recommended" == true ]]; then
      echo "[FAIL] stale prompt wrapper: $prompt_file"
      status=1
    fi
  done

  rm -f "$expected_files" "$plugin_list"
  return "$status"
}

doctor_prompt_wrappers_json() {
  local status=0
  local entries_file stale_file expected_files plugin_list
  local plugin command_name src prompt_path
  local prompt_count=0
  local stale_count=0
  local first=true

  entries_file="$(mktemp)"
  stale_file="$(mktemp)"
  expected_files="$(mktemp)"
  plugin_list="$(mktemp)"
  printf '[\n' > "$entries_file"
  printf '[\n' > "$stale_file"
  interverse_recommended_plugins > "$plugin_list"

  while IFS='|' read -r plugin command_name src prompt_path; do
    [[ -n "$plugin" ]] || continue
    printf '%s\n' "$prompt_path" >> "$expected_files"

    local prompt_ok=false
    local marker_ok=false
    local source_ok=false
    local converted_ok=false

    if [[ -f "$prompt_path" ]]; then
      prompt_ok=true
      grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_path" && marker_ok=true
      grep -Fq -- "- Source: \`$src\`" "$prompt_path" && source_ok=true
      if ! prompt_wrapper_has_unconverted_tokens "$prompt_path"; then
        converted_ok=true
      fi
    fi

    if [[ "$prompt_ok" != true || "$marker_ok" != true || "$source_ok" != true || "$converted_ok" != true ]]; then
      status=1
    fi

    if [[ "$first" != true ]]; then
      printf ',\n' >> "$entries_file"
    fi
    first=false

    printf '    {\n' >> "$entries_file"
    printf '      "plugin":"%s",\n' "$(json_escape "$plugin")" >> "$entries_file"
    printf '      "command_name":"%s",\n' "$(json_escape "$command_name")" >> "$entries_file"
    printf '      "source_path":"%s",\n' "$(json_escape "$src")" >> "$entries_file"
    printf '      "prompt_path":"%s",\n' "$(json_escape "$prompt_path")" >> "$entries_file"
    printf '      "prompt_ok":%s,\n' "$prompt_ok" >> "$entries_file"
    printf '      "marker_ok":%s,\n' "$marker_ok" >> "$entries_file"
    printf '      "source_ok":%s,\n' "$source_ok" >> "$entries_file"
    printf '      "converted_ok":%s\n' "$converted_ok" >> "$entries_file"
    printf '    }' >> "$entries_file"
    prompt_count=$((prompt_count + 1))
  done < <(prompt_wrapper_entries)
  printf '\n  ]\n' >> "$entries_file"

  first=true
  local prompt_file base is_recommended
  for prompt_file in "$CODEX_PROMPTS_DIR"/*.md; do
    [[ -f "$prompt_file" ]] || continue
    grep -Fq "Interverse prompt wrapper generated from companion command source." "$prompt_file" || continue
    if grep -Fxq "$prompt_file" "$expected_files" 2>/dev/null; then
      continue
    fi

    base="$(basename "$prompt_file")"
    is_recommended=false
    while IFS= read -r plugin; do
      [[ -n "$plugin" ]] || continue
      if [[ "$base" == "$plugin"-* ]]; then
        is_recommended=true
        break
      fi
    done < "$plugin_list"

    if [[ "$is_recommended" != true ]]; then
      continue
    fi

    status=1
    if [[ "$first" != true ]]; then
      printf ',\n' >> "$stale_file"
    fi
    first=false

    printf '    {\n' >> "$stale_file"
    printf '      "prompt_path":"%s"\n' "$(json_escape "$prompt_file")" >> "$stale_file"
    printf '    }' >> "$stale_file"
    stale_count=$((stale_count + 1))
  done
  printf '\n  ]\n' >> "$stale_file"

  local status_text="ok"
  if [[ "$status" -ne 0 ]]; then
    status_text="fail"
  fi

  printf '{\n'
  printf '  "status":"%s",\n' "$status_text"
  printf '  "counts":{\n'
  printf '    "prompt_wrapper_count":%s,\n' "$prompt_count"
  printf '    "stale_prompt_wrapper_count":%s\n' "$stale_count"
  printf '  },\n'
  printf '  "prompt_wrappers":'
  cat "$entries_file"
  printf ',\n'
  printf '  "stale_prompt_wrappers":'
  cat "$stale_file"
  printf '}\n'

  rm -f "$entries_file" "$stale_file" "$expected_files" "$plugin_list"
  return "$status"
}

doctor_companions_text() {
  local status=0
  local plugin skill_rel link_name

  echo "== Interverse Codex Companion Doctor =="
  echo "Profile: $INTERVERSE_PROFILE"
  echo "Clone root: $CLONE_ROOT"
  echo "Skills dir: $SKILLS_DIR"
  echo
  echo "-- Selected Interverse plugins --"

  while IFS= read -r plugin; do
    [[ -n "$plugin" ]] || continue
    local repo_dir="$CLONE_ROOT/$plugin"
    if [[ -d "$repo_dir/.git" ]]; then
      echo "[OK]   repo: $plugin"
    else
      echo "[FAIL] repo missing: $repo_dir"
      status=1
    fi
  done < <(interverse_recommended_plugins)

  echo
  echo "-- Skill links --"
  while IFS='|' read -r plugin skill_rel link_name; do
    [[ -n "$plugin" ]] || continue
    local repo_dir="$CLONE_ROOT/$plugin"
    local skill_target="$repo_dir/$skill_rel"
    local link_path="$SKILLS_DIR/$link_name"
    local ok=true

    if [[ ! -d "$repo_dir/.git" ]]; then
      echo "[FAIL] repo missing for skill: $repo_dir"
      ok=false
    fi
    if [[ ! -d "$skill_target" ]]; then
      echo "[FAIL] skill missing: $skill_target"
      ok=false
    fi
    if [[ -L "$link_path" ]]; then
      local resolved
      resolved="$(readlink -f "$link_path" 2>/dev/null || true)"
      if [[ "$resolved" != "$skill_target" ]]; then
        echo "[FAIL] link mismatch: $link_path -> $resolved (expected $skill_target)"
        ok=false
      fi
    elif on_msys && [[ -e "$link_path" ]]; then
      # MSYS symlink fallback: the skill is installed as a copy. Valid, but
      # non-tracking — the session-refresh hook (or a re-run) keeps it fresh.
      echo "[note] skill installed as copy (MSYS symlink fallback): $link_path"
    else
      echo "[FAIL] link missing: $link_path"
      ok=false
    fi

    if [[ "$ok" == true ]]; then
      echo "[OK]   skill: $link_name ($plugin)"
    else
      status=1
    fi
  done < <(skill_specs)

  if ! doctor_prompt_wrappers_text; then
    status=1
  fi

  return "$status"
}

doctor_companions_json() {
  local status=0
  local tier plugin skill_rel link_name
  local plugins_file recommended_file optional_file skills_file prompts_file
  local plugin_count=0
  local recommended_count=0
  local optional_count=0
  local skill_count=0

  plugins_file="$(mktemp)"
  recommended_file="$(mktemp)"
  optional_file="$(mktemp)"
  skills_file="$(mktemp)"
  prompts_file="$(mktemp)"
  printf '[\n' > "$plugins_file"
  printf '[\n' > "$recommended_file"
  printf '[\n' > "$optional_file"
  printf '[\n' > "$skills_file"

  local first=true
  local first_recommended=true
  local first_optional=true
  while IFS='|' read -r tier plugin; do
    [[ -n "$plugin" ]] || continue
    local repo_dir="$CLONE_ROOT/$plugin"
    local repo_ok=false
    local repo_url
    repo_url="$(plugin_repo_url "$plugin")"

    [[ -d "$repo_dir/.git" ]] && repo_ok=true
    if [[ "$repo_ok" != true ]]; then
      status=1
    fi

    if [[ "$first" != true ]]; then
      printf ',\n' >> "$plugins_file"
    fi
    first=false

    printf '    {\n' >> "$plugins_file"
    printf '      "tier":"%s",\n' "$(json_escape "$tier")" >> "$plugins_file"
    printf '      "name":"%s",\n' "$(json_escape "$plugin")" >> "$plugins_file"
    printf '      "repo_url":"%s",\n' "$(json_escape "$repo_url")" >> "$plugins_file"
    printf '      "repo_dir":"%s",\n' "$(json_escape "$repo_dir")" >> "$plugins_file"
    printf '      "repo_ok":%s\n' "$repo_ok" >> "$plugins_file"
    printf '    }' >> "$plugins_file"
    plugin_count=$((plugin_count + 1))

    if [[ "$tier" == "recommended" ]]; then
      if [[ "$first_recommended" != true ]]; then
        printf ',\n' >> "$recommended_file"
      fi
      first_recommended=false
      printf '    {\n' >> "$recommended_file"
      printf '      "name":"%s",\n' "$(json_escape "$plugin")" >> "$recommended_file"
      printf '      "repo_url":"%s",\n' "$(json_escape "$repo_url")" >> "$recommended_file"
      printf '      "repo_dir":"%s",\n' "$(json_escape "$repo_dir")" >> "$recommended_file"
      printf '      "repo_ok":%s\n' "$repo_ok" >> "$recommended_file"
      printf '    }' >> "$recommended_file"
      recommended_count=$((recommended_count + 1))
    elif [[ "$tier" == "optional" ]]; then
      if [[ "$first_optional" != true ]]; then
        printf ',\n' >> "$optional_file"
      fi
      first_optional=false
      printf '    {\n' >> "$optional_file"
      printf '      "name":"%s",\n' "$(json_escape "$plugin")" >> "$optional_file"
      printf '      "repo_url":"%s",\n' "$(json_escape "$repo_url")" >> "$optional_file"
      printf '      "repo_dir":"%s",\n' "$(json_escape "$repo_dir")" >> "$optional_file"
      printf '      "repo_ok":%s\n' "$repo_ok" >> "$optional_file"
      printf '    }' >> "$optional_file"
      optional_count=$((optional_count + 1))
    fi
  done < <(interverse_recommended_plugins | sed 's/^/recommended|/')
  printf '\n  ]\n' >> "$plugins_file"
  printf '\n  ]\n' >> "$recommended_file"
  printf '\n  ]\n' >> "$optional_file"

  first=true
  while IFS='|' read -r plugin skill_rel link_name; do
    [[ -n "$plugin" ]] || continue
    local repo_dir="$CLONE_ROOT/$plugin"
    local skill_target="$repo_dir/$skill_rel"
    local link_path="$SKILLS_DIR/$link_name"
    local repo_ok=false
    local skill_ok=false
    local link_ok=false
    local target=""

    [[ -d "$repo_dir/.git" ]] && repo_ok=true
    [[ -d "$skill_target" ]] && skill_ok=true
    if [[ -L "$link_path" ]]; then
      target="$(readlink -f "$link_path" 2>/dev/null || true)"
      # Canonicalize both sides: on macOS /var -> /private/var, so the
      # resolved link never string-matches an uncanonicalized expectation.
      local canon_skill_target
      canon_skill_target="$(cd "$skill_target" 2>/dev/null && pwd -P)" || canon_skill_target="$skill_target"
      if [[ "$target" == "$skill_target" || "$target" == "$canon_skill_target" ]]; then
        link_ok=true
      fi
    fi

    if [[ "$repo_ok" != true || "$skill_ok" != true || "$link_ok" != true ]]; then
      status=1
    fi

    if [[ "$first" != true ]]; then
      printf ',\n' >> "$skills_file"
    fi
    first=false

    printf '    {\n' >> "$skills_file"
    printf '      "plugin":"%s",\n' "$(json_escape "$plugin")" >> "$skills_file"
    printf '      "link_name":"%s",\n' "$(json_escape "$link_name")" >> "$skills_file"
    printf '      "repo_dir":"%s",\n' "$(json_escape "$repo_dir")" >> "$skills_file"
    printf '      "skill_path":"%s",\n' "$(json_escape "$skill_target")" >> "$skills_file"
    printf '      "link_path":"%s",\n' "$(json_escape "$link_path")" >> "$skills_file"
    printf '      "link_target":"%s",\n' "$(json_escape "$target")" >> "$skills_file"
    printf '      "repo_ok":%s,\n' "$repo_ok" >> "$skills_file"
    printf '      "skill_ok":%s,\n' "$skill_ok" >> "$skills_file"
    printf '      "link_ok":%s\n' "$link_ok" >> "$skills_file"
    printf '    }' >> "$skills_file"
    skill_count=$((skill_count + 1))
  done < <(skill_specs)
  printf '\n  ]\n' >> "$skills_file"

  if ! doctor_prompt_wrappers_json > "$prompts_file"; then
    status=1
  fi

  local status_text="ok"
  if [[ "$status" -ne 0 ]]; then
    status_text="fail"
  fi

  printf '{\n'
  printf '  "status":"%s",\n' "$status_text"
  printf '  "profile":"%s",\n' "$(json_escape "$INTERVERSE_PROFILE")"
  printf '  "clone_root":"%s",\n' "$(json_escape "$CLONE_ROOT")"
  printf '  "skills_dir":"%s",\n' "$(json_escape "$SKILLS_DIR")"
  printf '  "counts":{\n'
  printf '    "plugin_count":%s,\n' "$plugin_count"
  printf '    "recommended_plugin_count":%s,\n' "$recommended_count"
  printf '    "optional_plugin_count":%s,\n' "$optional_count"
  printf '    "skill_link_count":%s\n' "$skill_count"
  printf '  },\n'
  printf '  "plugins":'
  cat "$plugins_file"
  printf ',\n'
  printf '  "selected_plugins":'
  cat "$plugins_file"
  printf ',\n'
  printf '  "recommended_plugins":'
  cat "$recommended_file"
  printf ',\n'
  printf '  "optional_plugins":'
  cat "$optional_file"
  printf ',\n'
  printf '  "companions":'
  cat "$skills_file"
  printf ',\n'
  printf '  "prompts":'
  cat "$prompts_file"
  printf '}\n'

  rm -f "$plugins_file" "$recommended_file" "$optional_file" "$skills_file" "$prompts_file"
  return "$status"
}

if ! is_clavain_root "$SOURCE_DIR"; then
  echo "Invalid Clavain source directory: $SOURCE_DIR" >&2
  exit 1
fi

case "$ACTION" in
  install|update)
    cleanup_legacy_predecessors
    clavain_install
    if install_companions; then
      echo "Interverse profile '$INTERVERSE_PROFILE' plugin repos and Codex skill links installed."
      echo "Restart Codex so it reloads discovered skills."
      exit 0
    fi
    echo "Interverse companion install completed with errors." >&2
    exit 1
    ;;
  doctor)
    status=0

    if [[ "$DOCTOR_JSON" -eq 1 ]]; then
      if ! clavain_doctor >/tmp/clavain-codex-doctor.$$.json 2>/tmp/clavain-codex-doctor.$$.err; then
        status=1
      fi
      if ! doctor_companions_json >/tmp/interverse-codex-doctor.$$.json; then
        status=1
      fi

      if command -v jq >/dev/null 2>&1; then
        jq -n \
          --slurpfile clavain /tmp/clavain-codex-doctor.$$.json \
          --slurpfile companions /tmp/interverse-codex-doctor.$$.json \
          '{
             status: (if (($clavain[0].status // "fail") == "ok" and ($companions[0].status // "fail") == "ok") then "ok" else "fail" end),
             clavain: ($clavain[0] // {}),
             interverse_companions: ($companions[0] // {})
           }'
      else
        echo '{"status":"fail","error":"jq is required for --json composite output"}'
        status=1
      fi

      rm -f /tmp/clavain-codex-doctor.$$.json /tmp/clavain-codex-doctor.$$.err /tmp/interverse-codex-doctor.$$.json
      exit "$status"
    fi

    if ! clavain_doctor; then
      status=1
    fi
    echo
    if ! doctor_companions_text; then
      status=1
    fi
    exit "$status"
    ;;
  uninstall)
    local_failed=0
    cleanup_intercheck_legacy_status_link || local_failed=1
    cleanup_retired_interpeer_link || local_failed=1
    declare -A seen=()
    while IFS='|' read -r plugin skill_rel link_name; do
      [[ -n "$link_name" ]] || continue
      if [[ -n "${seen[$link_name]+set}" ]]; then
        continue
      fi
      seen["$link_name"]=1
      rm -f "$SKILLS_DIR/$link_name" || local_failed=1
      cleanup_legacy_link "$link_name"
      echo "Removed skill link: $SKILLS_DIR/$link_name"
    done < <(skill_specs)
    remove_interverse_prompts || local_failed=1

    if [[ "$local_failed" -eq 0 ]]; then
      echo "Interverse companion skill links removed."
      exit 0
    fi
    echo "Uninstall completed with errors." >&2
    exit 1
    ;;
  *)
    echo "Unknown action: $ACTION" >&2
    usage >&2
    exit 1
    ;;
esac
