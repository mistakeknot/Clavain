#!/usr/bin/env bash
# Install Clavain for Codex native skill discovery.
#
# What this script sets up:
# - ~/.agents/skills/clavain  -> <clavain>/skills
# - ~/.codex/prompts/clavain-*.md prompt wrappers generated from commands/*.md
# - ~/.codex/AGENTS.md managed Clavain Codex tool map block
# - ~/.codex/config.toml managed MCP server block synced from .claude-plugin/plugin.json
# - ~/.codex/hooks.json merged SessionStart hooks: Remontoire attention +
#   codex-session-refresh (daily source pull + reinstall when upstream moves)
#
# Clean-break policy:
# - Removes legacy ~/.codex/skills/clavain path (symlink or directory) with backup-first safety.

set -euo pipefail

# --- Windows (Git Bash / MSYS) portability -----------------------------------
# Native Windows jq emits CRLF line endings; unwrapped `jq -r | read` loops
# then carry a trailing \r into values that become invalid paths. Wrapping jq
# once here makes every call site safe, including future ones.
jq() { command jq "$@" | tr -d '\r'; return "${PIPESTATUS[0]}"; }

# MSYS `ln -s` degrades to a recursive copy unless Windows Developer Mode is
# enabled. Installers refresh such copies in place; doctors report them as
# valid-but-non-tracking installs instead of failing.
on_msys() { [[ -n "${MSYSTEM:-}" ]] || [[ "$(uname -s 2>/dev/null)" == MINGW* || "$(uname -s 2>/dev/null)" == MSYS* ]]; }

REPO_URL_DEFAULT="https://github.com/mistakeknot/Clavain.git"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

ACTION="${1:-install}"
shift || true

SOURCE_DIR=""
SOURCE_EXPLICIT=0
CLONE_DIR="${CLAVAIN_CLONE_DIR:-$HOME/.codex/clavain}"
REPO_URL="${CLAVAIN_REPO_URL:-$REPO_URL_DEFAULT}"
INSTALL_PROMPTS=1
REMOVE_CLONE=0
DOCTOR_JSON=0
DRY_RUN=0

AGENTS_SKILLS_DIR="${AGENTS_SKILLS_DIR:-$HOME/.agents/skills}"
CODEX_HOME="${CODEX_HOME:-$HOME/.codex}"
CODEX_PROMPTS_DIR="${CODEX_PROMPTS_DIR:-$CODEX_HOME/prompts}"
CODEX_SKILLS_DIR="${CODEX_SKILLS_DIR:-$CODEX_HOME/skills}"
CODEX_AGENTS_FILE="${CODEX_AGENTS_FILE:-$CODEX_HOME/AGENTS.md}"
CODEX_CONFIG_FILE="${CODEX_CONFIG_FILE:-$CODEX_HOME/config.toml}"
CODEX_HOOKS_FILE="${CODEX_HOOKS_FILE:-$CODEX_HOME/hooks.json}"
LOCAL_BIN_DIR="${LOCAL_BIN_DIR:-$HOME/.local/bin}"
CLAVAIN_CLI_LINK="${CLAVAIN_CLI_LINK:-$LOCAL_BIN_DIR/clavain-cli}"
BACKUP_ROOT="${CLAVAIN_BACKUP_ROOT:-$CODEX_HOME/.clavain-backups}"
CONVERSION_REPORT_FILE="${CLAVAIN_CONVERSION_REPORT_FILE:-$CODEX_PROMPTS_DIR/.clavain-conversion-report.json}"

AGENTS_BLOCK_START="<!-- BEGIN CLAVAIN CODEX TOOL MAP -->"
AGENTS_BLOCK_END="<!-- END CLAVAIN CODEX TOOL MAP -->"
MCP_BLOCK_START="# BEGIN CLAVAIN MCP SERVERS"
MCP_BLOCK_END="# END CLAVAIN MCP SERVERS"

BACKUP_SESSION_ROOT=""

usage() {
  cat <<'USAGE'
Usage:
  install-codex.sh install [options]
  install-codex.sh update [options]
  install-codex.sh sync-instructions --source <checkout> [--dry-run]
  install-codex.sh doctor [--json]
  install-codex.sh uninstall [--remove-clone]

Options:
  --source <path>      Use an existing Clavain checkout as source.
  --dry-run            Preview sync-instructions without writing any files.
  --clone-dir <path>   Clone/update target (default: ~/.codex/clavain)
  --repo-url <url>     Repo URL for clone/update.
  --no-prompts         Skip generating prompt wrappers in ~/.codex/prompts.
  --remove-clone       With uninstall, delete clone dir too.
  --json               Output doctor check results as JSON.
  --codex-home <path>  Override Codex home root (default: ~/.codex).
  -h, --help           Show this help.
USAGE
}

while [[ $# -gt 0 ]]; do
  if [[ "$ACTION" == "sync-instructions" ]]; then
    case "$1" in
      --source|--codex-home|--dry-run|-h|--help) ;;
      *) echo "Unsupported sync-instructions option: $1" >&2; exit 1 ;;
    esac
  fi
  case "$1" in
    --dry-run)
      [[ "$ACTION" == "sync-instructions" ]] || { echo "--dry-run requires sync-instructions" >&2; exit 1; }
      DRY_RUN=1
      shift
      ;;
    --source)
      SOURCE_DIR="$2"
      SOURCE_EXPLICIT=1
      shift 2
      ;;
    --clone-dir)
      CLONE_DIR="$2"
      shift 2
      ;;
    --repo-url)
      REPO_URL="$2"
      shift 2
      ;;
    --no-prompts)
      INSTALL_PROMPTS=0
      shift
      ;;
    --remove-clone)
      REMOVE_CLONE=1
      shift
      ;;
    --json)
      DOCTOR_JSON=1
      shift
      ;;
    --codex-home)
      CODEX_HOME="$2"
      CODEX_PROMPTS_DIR="$CODEX_HOME/prompts"
      CODEX_SKILLS_DIR="$CODEX_HOME/skills"
      CODEX_AGENTS_FILE="$CODEX_HOME/AGENTS.md"
      CODEX_CONFIG_FILE="$CODEX_HOME/config.toml"
      CODEX_HOOKS_FILE="$CODEX_HOME/hooks.json"
      LOCAL_BIN_DIR="$HOME/.local/bin"
      CLAVAIN_CLI_LINK="$LOCAL_BIN_DIR/clavain-cli"
      BACKUP_ROOT="$CODEX_HOME/.clavain-backups"
      CONVERSION_REPORT_FILE="$CODEX_PROMPTS_DIR/.clavain-conversion-report.json"
      shift 2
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

is_clavain_root() {
  local dir="$1"
  [[ -f "$dir/README.md" && -d "$dir/skills" && -d "$dir/commands" && -d "$dir/scripts" ]]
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

start_backup_session() {
  if [[ -n "$BACKUP_SESSION_ROOT" ]]; then
    return 0
  fi
  local ts
  ts="$(date -u +%Y%m%dT%H%M%SZ)"
  BACKUP_SESSION_ROOT="$BACKUP_ROOT/$ts"
  mkdir -p "$BACKUP_SESSION_ROOT"
}

backup_copy_file() {
  local src="$1"
  [[ -f "$src" ]] || return 0
  start_backup_session
  local dest="$BACKUP_SESSION_ROOT/${src#/}"
  mkdir -p "$(dirname "$dest")"
  cp -a "$src" "$dest"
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

ensure_clone() {
  mkdir -p "$(dirname "$CLONE_DIR")"
  if [[ -d "$CLONE_DIR/.git" ]]; then
    echo "Updating clone at $CLONE_DIR"
    git -C "$CLONE_DIR" pull --ff-only
  else
    if [[ -e "$CLONE_DIR" ]]; then
      echo "Refusing to clone into existing non-git path: $CLONE_DIR" >&2
      exit 1
    fi
    echo "Cloning $REPO_URL -> $CLONE_DIR"
    git clone "$REPO_URL" "$CLONE_DIR"
  fi
}

resolve_source_dir() {
  if [[ -n "$SOURCE_DIR" ]]; then
    SOURCE_DIR="$(cd "$SOURCE_DIR" && pwd -P)"
    if ! is_clavain_root "$SOURCE_DIR"; then
      echo "Invalid --source path (not a Clavain root): $SOURCE_DIR" >&2
      exit 1
    fi
    return
  fi

  # Infer from existing install: if the skills symlink points to a valid
  # Clavain root, use that. This handles marketplace-based installs where
  # the links point to the plugin cache, not the local source checkout.
  local agents_link="$AGENTS_SKILLS_DIR/clavain"
  if [[ -L "$agents_link" ]]; then
    local link_target
    link_target="$(readlink -f "$agents_link" 2>/dev/null || readlink "$agents_link")"
    # link_target is <clavain-root>/skills — parent should be the root
    local inferred_root="${link_target%/skills}"
    if [[ "$inferred_root" != "$link_target" ]] && is_clavain_root "$inferred_root"; then
      SOURCE_DIR="$inferred_root"
      return
    fi
  fi

  local script_root
  script_root="$(cd "$SCRIPT_DIR/.." && pwd)"
  if is_clavain_root "$script_root"; then
    SOURCE_DIR="$script_root"
    return
  fi

  ensure_clone
  SOURCE_DIR="$CLONE_DIR"
}

safe_link() {
  local target="$1"
  local link_path="$2"
  mkdir -p "$(dirname "$link_path")"

  if [[ -L "$link_path" ]]; then
    local current
    current="$(readlink "$link_path")"
    if [[ "$current" == "$target" ]]; then
      echo "OK symlink: $link_path -> $target"
      return 0
    fi
    rm -f "$link_path"
  elif [[ -e "$link_path" ]]; then
    if on_msys; then
      # A previous MSYS copy-fallback install; refresh the copy in place so
      # re-runs keep tracking the source checkout.
      rm -rf "$link_path"
    else
      echo "Skip non-symlink path (manual cleanup needed): $link_path" >&2
      return 1
    fi
  fi

  ln -s "$target" "$link_path"
  echo "Linked: $link_path -> $target"
}

remove_managed_link() {
  local expected_target="$1"
  local link_path="$2"

  [[ -L "$link_path" ]] || return 0

  local current_target
  current_target="$(readlink -f "$link_path" 2>/dev/null || readlink "$link_path")"
  if [[ "$current_target" == "$expected_target" ]]; then
    rm -f "$link_path"
    echo "Removed managed link: $link_path"
  else
    echo "Skip non-managed link: $link_path -> $current_target" >&2
  fi
}

regex_escape() {
  printf '%s' "$1" | sed -e 's/[.[\*^$()+?{|\\]/\\&/g'
}

toml_key() {
  local key="$1"
  if [[ "$key" =~ ^[A-Za-z0-9_-]+$ ]]; then
    printf '%s' "$key"
  else
    printf '%s' "\"$(json_escape "$key")\""
  fi
}

toml_string() {
  local value="$1"
  if command -v jq >/dev/null 2>&1; then
    jq -Rn --arg v "$value" -r '$v|@json'
  else
    printf '"%s"' "$(json_escape "$value")"
  fi
}

strip_frontmatter() {
  local file="$1"
  awk '
    NR == 1 && $0 == "---" { in_fm = 1; next }
    in_fm == 1 && $0 == "---" { in_fm = 0; next }
    in_fm == 0 { print }
  ' "$file"
}

collect_command_names() {
  local commands_dir="$1"
  local out_file="$2"
  : > "$out_file"
  local src name
  for src in "$commands_dir"/*.md; do
    [[ -f "$src" ]] || continue
    name="$(basename "$src" .md)"
    echo "$name" >> "$out_file"
  done
}

collect_skill_names() {
  local skills_dir="$1"
  local out_file="$2"
  : > "$out_file"
  local skill_dir
  for skill_dir in "$skills_dir"/*; do
    [[ -d "$skill_dir" ]] || continue
    [[ -f "$skill_dir/SKILL.md" ]] || continue
    basename "$skill_dir" >> "$out_file"
  done
}

build_command_regex() {
  local names_file="$1"
  local regex=""
  local name escaped
  while IFS= read -r name; do
    [[ -n "$name" ]] || continue
    escaped="$(regex_escape "$name")"
    regex+="${regex:+|}$escaped"
  done < "$names_file"
  printf '%s' "$regex"
}

convert_body_for_codex() {
  local input_file="$1"
  local output_file="$2"
  local stats_file="$3"
  local command_regex="$4"

  CLAVAIN_COMMAND_REGEX="$command_regex" CLAVAIN_PLUGIN_ROOT_SUBST="${SOURCE_DIR:-}" perl -0777 - "$input_file" >"$output_file" 2>"$stats_file" <<'PERL'
use strict;
use warnings;

my $re = $ENV{CLAVAIN_COMMAND_REGEX} // '';
my $plugin_root = $ENV{CLAVAIN_PLUGIN_ROOT_SUBST} // '';
local $/;
my $content = <>;
my ($namespaced, $bare, $path, $elicitation) = (0, 0, 0, 0);

if ($re ne '') {
  $namespaced += ($content =~ s{(?<![A-Za-z0-9_./:-])/clavain:($re)(?=(?:$|[\s\)\]\}\.,;:\!\?\'\"`]))}{"/prompts:clavain-$1"}ge);
  $bare += ($content =~ s{(?<![A-Za-z0-9_./:-])/(?!prompts:)(($re))(?=(?:$|[\s\)\]\}\.,;:\!\?\'\"`]))}{"/prompts:clavain-$1"}ge);
}

$path += ($content =~ s{\Q~/.claude/\E}{~/.codex/}g);
$path += ($content =~ s{(?<!~)\Q.claude/\E}{.codex/}g);

# Substitute ${CLAUDE_PLUGIN_ROOT} AFTER .claude/ -> .codex/ normalization so
# source paths inside ~/.claude/plugins/cache/... are never corrupted (PR #312 I3).
if ($plugin_root ne '') {
  $path += ($content =~ s/\$\{CLAUDE_PLUGIN_ROOT\}/$plugin_root/g);
  $path += ($content =~ s/\$CLAUDE_PLUGIN_ROOT(?![A-Za-z0-9_])/$plugin_root/g);
}

# AskUserQuestion is Claude-specific. Normalize to a Codex elicitation adapter contract.
$elicitation += ($content =~ s/\bAskUserQuestion tool\b/Codex elicitation adapter/g);
$elicitation += ($content =~ s/\bAskUserQuestion\b/Codex elicitation adapter/g);

print $content;
print STDERR "namespaced=$namespaced bare=$bare path=$path elicitation=$elicitation\n";
PERL
}

update_file_with_block() {
  local file="$1"
  local start_marker="$2"
  local end_marker="$3"
  local block_content="$4"

  local candidate
  candidate="$(mktemp)"

  # Write block content to temp file — BSD awk (macOS) doesn't allow newlines in -v values
  local block_file
  block_file="$(mktemp)"
  printf '%s\n' "$block_content" > "$block_file"

  if [[ ! -f "$file" ]]; then
    cp "$block_file" "$candidate"
  else
    awk -v start="$start_marker" -v end="$end_marker" -v blockfile="$block_file" '
      BEGIN { in_block = 0; replaced = 0 }
      index($0, start) {
        if (!replaced) { while ((getline line < blockfile) > 0) print line; close(blockfile); replaced = 1 }
        in_block = 1; next
      }
      index($0, end)   { in_block = 0; next }
      !in_block        { print }
      END {
        if (!replaced) {
          if (NR > 0) print ""
          while ((getline line < blockfile) > 0) print line; close(blockfile)
        }
      }
    ' "$file" > "$candidate"
  fi
  rm -f "$block_file"

  if [[ -f "$file" ]] && cmp -s "$file" "$candidate"; then
    rm -f "$candidate"
    return 1
  fi

  if [[ -f "$file" ]]; then
    backup_copy_file "$file"
  fi

  mkdir -p "$(dirname "$file")"
  mv "$candidate" "$file"
  return 0
}

remove_block_from_file() {
  local file="$1"
  local start_marker="$2"
  local end_marker="$3"

  [[ -f "$file" ]] || return 1
  if ! grep -Fq "$start_marker" "$file" || ! grep -Fq "$end_marker" "$file"; then
    return 1
  fi

  local candidate
  candidate="$(mktemp)"

  awk -v start="$start_marker" -v end="$end_marker" '
    BEGIN { in_block = 0 }
    index($0, start) { in_block = 1; next }
    index($0, end)   { in_block = 0; next }
    !in_block        { print }
  ' "$file" > "$candidate"

  if cmp -s "$file" "$candidate"; then
    rm -f "$candidate"
    return 1
  fi

  backup_copy_file "$file"
  mv "$candidate" "$file"
  return 0
}

sync_instructions() {
  # Never call ensure_clone or the broad installer from this action.
  [[ "$SOURCE_EXPLICIT" -eq 1 ]] || { echo "sync-instructions requires --source <checkout>" >&2; exit 1; }
  resolve_source_dir
  install_managed_agents_block
}

render_mcp_block() {
  local manifest="$1"
  local output_file="$2"

  python3 "$SCRIPT_DIR/sync-codex-mcp.py" --validate-manifest "$manifest" || return 1

  {
    echo "$MCP_BLOCK_START"
    echo "# Managed by Clavain install-codex.sh"
    echo ""
  } > "$output_file"

  if ! command -v jq >/dev/null 2>&1; then
    echo "MCP sync requires jq; configuration unchanged" >&2
    return 1
  fi

  jq -e 'type == "object" and ((.mcpServers // {}) | type == "object")' "$manifest" >/dev/null 2>&1 || {
    echo "Invalid plugin MCP manifest; configuration unchanged" >&2
    return 1
  }

  local server_count
  server_count="$(jq -r '(.mcpServers // {}) | length' "$manifest")"
  if [[ "$server_count" == "0" ]]; then
    {
      echo "# No MCP servers declared in plugin manifest"
      echo "$MCP_BLOCK_END"
    } >> "$output_file"
    return 0
  fi

  local server_name
  while IFS= read -r server_name; do
    [[ -n "$server_name" ]] || continue

    local server_json
    server_json="$(jq -c --arg n "$server_name" --arg root "$SOURCE_DIR" '
      .mcpServers[$n] | walk(
        if type == "string" then split("${CLAUDE_PLUGIN_ROOT}") | join($root)
        else . end)
    ' "$manifest")"

    local table_key
    table_key="$(toml_key "$server_name")"

    echo "[mcp_servers.$table_key]" >> "$output_file"

    local command_val url_val args_line headers_line
    command_val="$(jq -r '.command // empty' <<<"$server_json")"
    url_val="$(jq -r '.url // empty' <<<"$server_json")"

    if [[ -n "$command_val" ]]; then
      echo "command = $(toml_string "$command_val")" >> "$output_file"
    fi

    args_line="$(jq -r 'if ((((.args // null) | type) == "array") and (((.args // []) | length) > 0)) then "args = [" + ((.args // []) | map(@json) | join(", ")) + "]" else empty end' <<<"$server_json")"
    if [[ -n "$args_line" ]]; then
      echo "$args_line" >> "$output_file"
    fi

    if [[ -n "$url_val" ]]; then
      echo "url = $(toml_string "$url_val")" >> "$output_file"
    fi

    headers_line="$(jq -r '
      if ((((.headers // null) | type) == "object") and (((.headers // {}) | length) > 0)) then
        "http_headers = { " + (
          (.headers // {})
          | to_entries
          | map(
              ((if (.key|test("^[A-Za-z0-9_-]+$")) then .key else (.key|@json) end)
               + " = " + (.value|@json))
            )
          | join(", ")
        ) + " }"
      else
        empty
      end
    ' <<<"$server_json")"
    if [[ -n "$headers_line" ]]; then
      echo "$headers_line" >> "$output_file"
    fi

    local env_count
    env_count="$(jq -r 'if (((.env // null) | type) == "object") then ((.env // {}) | length) else 0 end' <<<"$server_json")"
    if [[ "$env_count" != "0" ]]; then
      echo "" >> "$output_file"
      echo "[mcp_servers.$table_key.env]" >> "$output_file"
      while IFS= read -r kv; do
        [[ -n "$kv" ]] || continue
        local k v
        k="$(jq -r '.key' <<<"$kv")"
        v="$(jq -r '.value' <<<"$kv")"
        echo "$(toml_key "$k") = $(toml_string "$v")" >> "$output_file"
      done < <(jq -c '.env | to_entries[]' <<<"$server_json")
    fi

    echo "" >> "$output_file"
  done < <(jq -r '.mcpServers // {} | keys[]' "$manifest")

  echo "$MCP_BLOCK_END" >> "$output_file"
}

remove_legacy_codex_skills_path() {
  local legacy_path="$CODEX_SKILLS_DIR/clavain"
  if [[ -L "$legacy_path" || -d "$legacy_path" || -f "$legacy_path" ]]; then
    backup_move_path "$legacy_path"
  fi
}

cleanup_known_legacy_wrappers() {
  local prompts_dir="$CODEX_PROMPTS_DIR"
  [[ -d "$prompts_dir" ]] || return 0

  local pf base cleaned=0
  for pf in "$prompts_dir"/*.md; do
    [[ -f "$pf" ]] || continue
    base="$(basename "$pf")"
    case "$base" in
      clavain-*)
        continue
        ;;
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

  if [[ "$cleaned" -gt 0 ]]; then
    echo "Removed $cleaned legacy prompt wrappers (backup-first)."
  fi
}

generate_prompts() {
  local commands_dir="$SOURCE_DIR/commands"

  mkdir -p "$CODEX_PROMPTS_DIR"

  local expected_files
  expected_files="$(mktemp)"
  local command_names
  command_names="$(mktemp)"
  local skill_names
  skill_names="$(mktemp)"
  local unresolved_refs
  unresolved_refs="$(mktemp)"

  collect_command_names "$commands_dir" "$command_names"
  collect_skill_names "$SOURCE_DIR/skills" "$skill_names"

  local command_regex
  command_regex="$(build_command_regex "$command_names")"

  local count=0
  local alias_count=0
  local removed=0
  local namespaced_rewrites=0
  local bare_rewrites=0
  local path_rewrites=0
  local elicitation_rewrites=0

  local src
  for src in "$commands_dir"/*.md; do
    [[ -f "$src" ]] || continue

    local name out body_tmp converted_tmp stats_tmp
    name="$(basename "$src" .md)"
    out="$CODEX_PROMPTS_DIR/clavain-$name.md"
    printf '%s\n' "$out" >> "$expected_files"

    body_tmp="$(mktemp)"
    converted_tmp="$(mktemp)"
    stats_tmp="$(mktemp)"

    strip_frontmatter "$src" > "$body_tmp"
    convert_body_for_codex "$body_tmp" "$converted_tmp" "$stats_tmp" "$command_regex"

    local ns_count bare_count path_count elicit_count
    ns_count="$(sed -n 's/.*namespaced=\([0-9][0-9]*\).*/\1/p' "$stats_tmp" | head -1)"
    bare_count="$(sed -n 's/.*bare=\([0-9][0-9]*\).*/\1/p' "$stats_tmp" | head -1)"
    path_count="$(sed -n 's/.*path=\([0-9][0-9]*\).*/\1/p' "$stats_tmp" | head -1)"
    elicit_count="$(sed -n 's/.*elicitation=\([0-9][0-9]*\).*/\1/p' "$stats_tmp" | head -1)"
    ns_count="${ns_count:-0}"
    bare_count="${bare_count:-0}"
    path_count="${path_count:-0}"
    elicit_count="${elicit_count:-0}"

    namespaced_rewrites=$((namespaced_rewrites + ns_count))
    bare_rewrites=$((bare_rewrites + bare_count))
    path_rewrites=$((path_rewrites + path_count))
    elicitation_rewrites=$((elicitation_rewrites + elicit_count))

    local unresolved_token ref_name
    while IFS= read -r unresolved_token; do
      [[ -n "$unresolved_token" ]] || continue
      ref_name="${unresolved_token#/clavain:}"

      # Skill references are expected to remain /clavain:<skill>.
      if grep -Fxq "$ref_name" "$skill_names" 2>/dev/null; then
        continue
      fi

      # Anything else remaining as /clavain:<name> is unresolved for Codex wrappers.
      echo "$name|$unresolved_token" >> "$unresolved_refs"
    done < <(grep -oE '/clavain:[A-Za-z0-9_.-]+' "$converted_tmp" 2>/dev/null || true)

    {
      echo "# Clavain Command: /clavain:$name"
      echo
      echo "Codex prompt wrapper generated from Clavain command source."
      echo
      echo "- Source: \`$SOURCE_DIR/commands/$name.md\`"
      echo "- Rule: if this command references a skill, load that Clavain skill first."
      echo "- Compatibility: slash-command and .claude path references normalized for Codex."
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

    local alias_out
    alias_out="$CODEX_PROMPTS_DIR/clavain:$name.md"
    printf '%s\n' "$alias_out" >> "$expected_files"
    {
      echo "# Clavain Command Alias: /prompts:clavain:$name"
      echo
      echo "Codex prompt wrapper generated from Clavain command source."
      echo
      echo "- Source: \`$SOURCE_DIR/commands/$name.md\`"
      echo "- Source command: \`/clavain:$name\`"
      echo "- Codex alias: \`/prompts:clavain:$name\`"
      echo "- Compatibility: slash-command and .claude path references normalized for Codex."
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
    } > "$alias_out"

    rm -f "$body_tmp" "$converted_tmp" "$stats_tmp"
    count=$((count + 1))
    alias_count=$((alias_count + 1))
  done

  local wrapper_file wrapper_name command_name
  while IFS= read -r wrapper_file; do
    [[ -f "$wrapper_file" ]] || continue
    if grep -Fxq "$wrapper_file" "$expected_files" 2>/dev/null; then
      continue
    fi

    wrapper_name="$(basename "$wrapper_file")"
    if [[ "$wrapper_name" == clavain-*.md || "$wrapper_name" == clavain:*.md ]] || \
       grep -Fq -- "- Codex alias: \`/prompts:clavain:" "$wrapper_file" 2>/dev/null; then
      rm -f "$wrapper_file"
      removed=$((removed + 1))
    fi
  done < <(find "$CODEX_PROMPTS_DIR" -maxdepth 1 -type f \( -name 'clavain-*.md' -o -name 'clavain:*.md' \) | sort)

  local unresolved_unique unresolved_json unresolved_count
  unresolved_unique="$(mktemp)"
  sort -u "$unresolved_refs" > "$unresolved_unique" || true
  unresolved_count="$(grep -c . "$unresolved_unique" 2>/dev/null || true)"
  unresolved_count="${unresolved_count:-0}"

  unresolved_json='[]'
  if [[ "$unresolved_count" != "0" ]] && command -v jq >/dev/null 2>&1; then
    unresolved_json="$(jq -R -s 'split("\n") | map(select(length > 0))' "$unresolved_unique")"
  fi

  if command -v jq >/dev/null 2>&1; then
    jq -n \
      --arg generated_at "$(date -u +%Y-%m-%dT%H:%M:%SZ)" \
      --arg source_dir "$SOURCE_DIR" \
      --arg prompts_dir "$CODEX_PROMPTS_DIR" \
      --argjson command_count "$count" \
      --argjson wrappers_generated "$((count + alias_count))" \
      --argjson stale_removed "$removed" \
      --argjson namespaced_rewrites "$namespaced_rewrites" \
      --argjson bare_rewrites "$bare_rewrites" \
      --argjson path_rewrites "$path_rewrites" \
      --argjson elicitation_rewrites "$elicitation_rewrites" \
      --argjson unresolved "$unresolved_json" \
      '{
        generated_at: $generated_at,
        source_dir: $source_dir,
        prompts_dir: $prompts_dir,
        command_count: $command_count,
        wrappers_generated: $wrappers_generated,
        stale_removed: $stale_removed,
        rewrites: {
          namespaced: $namespaced_rewrites,
          bare: $bare_rewrites,
          path: $path_rewrites,
          elicitation: $elicitation_rewrites
        },
        unresolved_refs: $unresolved,
        unresolved_count: ($unresolved | length),
        status: (if (($unresolved | length) == 0) then "ok" else "warn" end)
      }' > "$CONVERSION_REPORT_FILE"
  else
    cat > "$CONVERSION_REPORT_FILE" <<REPORT
{
  "generated_at":"$(date -u +%Y-%m-%dT%H:%M:%SZ)",
  "source_dir":"$(json_escape "$SOURCE_DIR")",
  "prompts_dir":"$(json_escape "$CODEX_PROMPTS_DIR")",
  "command_count":$count,
  "wrappers_generated":$((count + alias_count)),
  "stale_removed":$removed,
  "rewrites":{"namespaced":$namespaced_rewrites,"bare":$bare_rewrites,"path":$path_rewrites,"elicitation":$elicitation_rewrites},
  "unresolved_refs":[],
  "unresolved_count":$unresolved_count,
  "status":"$( [[ "$unresolved_count" == "0" ]] && echo ok || echo warn )"
}
REPORT
  fi

  rm -f "$expected_files" "$command_names" "$skill_names" "$unresolved_refs" "$unresolved_unique"

  echo "Generated $count prompt wrappers and $alias_count aliases in $CODEX_PROMPTS_DIR"
  echo "Removed $removed stale prompt wrappers in $CODEX_PROMPTS_DIR"
  echo "Wrote conversion report: $CONVERSION_REPORT_FILE"
  if [[ "$unresolved_count" != "0" ]]; then
    echo "WARN: conversion report has $unresolved_count unresolved reference(s)."
  fi
}

remove_prompts() {
  local removed=0
  if [[ -d "$CODEX_PROMPTS_DIR" ]]; then
    local file
    for file in "$CODEX_PROMPTS_DIR"/clavain-*.md "$CODEX_PROMPTS_DIR"/clavain:*.md; do
      [[ -f "$file" ]] || continue
      rm -f "$file"
      removed=$((removed + 1))
    done
    rm -f "$CONVERSION_REPORT_FILE"
  fi
  echo "Removed $removed prompt wrappers from $CODEX_PROMPTS_DIR"
}

install_managed_agents_block() {
  # Keep the array nonempty: Bash 3.2 treats an empty array as unset under -u.
  local args=(--file "$CODEX_AGENTS_FILE" --source "$SOURCE_DIR" --host codex)
  [[ "$DRY_RUN" -eq 0 ]] || args+=(--dry-run)
  if [[ "$ACTION" != "sync-instructions" && -f "$CODEX_AGENTS_FILE" ]]; then
    local preview
    preview="$(python3 "$SCRIPT_DIR/sync-agent-instructions.py" "${args[@]}" --dry-run)" || return 1
    if [[ -n "$preview" ]]; then
      # Back up the contents, rather than a symlink that would follow the update.
      local target
      target="$(python3 -c 'import pathlib,sys; print(pathlib.Path(sys.argv[1]).resolve())' "$CODEX_AGENTS_FILE")" || return 1
      backup_copy_file "$target"
    fi
  fi
  python3 "$SCRIPT_DIR/sync-agent-instructions.py" "${args[@]}"
}

sync_mcp_servers() {
  # Unlike legacy-path removal, MCP updates do not duplicate the full config
  # into backups: it may contain credentials. The helper validates old/new
  # semantics, preserves unmanaged bytes and permissions, guards concurrent
  # edits, then atomically replaces the target. Rejected updates leave it intact.
  local manifest="$SOURCE_DIR/.claude-plugin/plugin.json"
  if [[ ! -f "$manifest" ]]; then
    echo "Plugin manifest missing; MCP configuration unchanged: $manifest" >&2
    return 1
  fi

  local block_file
  block_file="$(mktemp)"
  if ! render_mcp_block "$manifest" "$block_file"; then
    rm -f "$block_file"
    return 1
  fi
  local result=0
  python3 "$SCRIPT_DIR/sync-codex-mcp.py" --file "$CODEX_CONFIG_FILE" --block "$block_file" "$@" || result=$?
  rm -f "$block_file"
  return "$result"
}

codex_remontoire_hook_command() {
  local hook_script="$SOURCE_DIR/scripts/remontoire-attention.sh"
  local quoted_hook_script
  printf -v quoted_hook_script '%q' "$hook_script"
  printf 'CLAVAIN_AGENT_SURFACE=codex bash %s' "$quoted_hook_script"
}

codex_context_gateway_hook_command() {
  local hook_script="$SOURCE_DIR/hooks/context-gateway.sh"
  local quoted_hook_script
  printf -v quoted_hook_script '%q' "$hook_script"
  printf 'bash %s codex' "$quoted_hook_script"
}

codex_session_refresh_hook_command() {
  local hook_script="$SOURCE_DIR/scripts/codex-session-refresh.sh"
  local quoted_hook_script
  printf -v quoted_hook_script '%q' "$hook_script"
  printf 'bash %s' "$quoted_hook_script"
}

validate_codex_hooks_file() {
  local file="$1"
  jq -e '
    type == "object"
    and ((.hooks // {}) | type) == "object"
    and ((.hooks.SessionStart // []) | type) == "array"
    and ((.hooks.UserPromptSubmit // []) | type) == "array"
    and all((.hooks.SessionStart // [])[];
      type == "object" and ((.hooks // []) | type) == "array")
    and all((.hooks.UserPromptSubmit // [])[];
      type == "object" and ((.hooks // []) | type) == "array")
  ' "$file" >/dev/null 2>&1
}

sync_codex_remontoire_hook() {
  local preview_only="${1:-}"
  command -v jq >/dev/null 2>&1 || {
    echo "jq is required to merge Codex hooks safely." >&2
    exit 1
  }

  local hook_script="$SOURCE_DIR/scripts/remontoire-attention.sh"
  if [[ ! -x "$hook_script" ]]; then
    echo "Missing executable Remontoire attention hook: $hook_script" >&2
    exit 1
  fi
  local context_gateway_hook="$SOURCE_DIR/hooks/context-gateway.sh"
  if [[ ! -x "$context_gateway_hook" ]]; then
    echo "Missing executable context gateway hook: $context_gateway_hook" >&2
    exit 1
  fi
  local session_refresh_hook="$SOURCE_DIR/scripts/codex-session-refresh.sh"
  if [[ ! -f "$session_refresh_hook" ]]; then
    echo "Missing session refresh hook: $session_refresh_hook" >&2
    exit 1
  fi

  local source_file
  source_file="$(mktemp)"
  if [[ -f "$CODEX_HOOKS_FILE" ]]; then
    if ! validate_codex_hooks_file "$CODEX_HOOKS_FILE"; then
      rm -f "$source_file"
      echo "Refusing to overwrite malformed Codex hooks file: $CODEX_HOOKS_FILE" >&2
      exit 1
    fi
    cp -f "$CODEX_HOOKS_FILE" "$source_file"
  else
    printf '{"hooks":{}}\n' > "$source_file"
  fi

  local hook_command context_gateway_command session_refresh_command candidate
  hook_command="$(codex_remontoire_hook_command)"
  context_gateway_command="$(codex_context_gateway_hook_command)"
  session_refresh_command="$(codex_session_refresh_hook_command)"
  candidate="$(mktemp)"
  jq --arg command "$hook_command" --arg context_command "$context_gateway_command" --arg refresh_command "$session_refresh_command" '
    def without_remontoire:
      . as $group
      | .hooks = [
          ($group.hooks // [])[]
          | select(
              (((.command // "") | contains("remontoire-attention.sh"))
               or ((.command // "") | contains("codex-session-refresh.sh")))
              | not)
        ];
    .hooks = (.hooks // {})
    | .hooks.SessionStart = (
        [(.hooks.SessionStart // [])[]
          | without_remontoire
          | select((.hooks | length) > 0)]
        + [{
            hooks: [{
              type: "command",
              command: $command,
              timeout: 15
            }]
          },
          {
            hooks: [{
              type: "command",
              command: $refresh_command,
              timeout: 90
            }]
          }]
      )
    | .hooks.UserPromptSubmit = (
        [(.hooks.UserPromptSubmit // [])[]
          | .hooks = [
              (.hooks // [])[]
              | select(((.command // "") | contains("context-gateway.sh")) | not)
            ]
          | select((.hooks | length) > 0)]
        + [{
            hooks: [{
              type: "command",
              command: $context_command,
              timeout: 30
            }]
          }]
      )
  ' "$source_file" > "$candidate"
  rm -f "$source_file"

  if [[ "$preview_only" == "--dry-run" ]]; then
    rm -f "$candidate"
    return 0
  fi

  if [[ -f "$CODEX_HOOKS_FILE" ]] && cmp -s "$CODEX_HOOKS_FILE" "$candidate"; then
    rm -f "$candidate"
    echo "Managed Codex hooks already up to date: $CODEX_HOOKS_FILE"
    return 0
  fi

  backup_copy_file "$CODEX_HOOKS_FILE"
  mkdir -p "$(dirname "$CODEX_HOOKS_FILE")"
  mv -f "$candidate" "$CODEX_HOOKS_FILE"
  echo "Updated managed Codex hooks: $CODEX_HOOKS_FILE"
  echo "Codex will request its normal one-time trust decision for the hook at next launch."
}

remove_codex_remontoire_hook() {
  [[ -f "$CODEX_HOOKS_FILE" ]] || return 0
  if ! command -v jq >/dev/null 2>&1 || ! validate_codex_hooks_file "$CODEX_HOOKS_FILE"; then
    echo "Skip malformed Codex hooks file during uninstall: $CODEX_HOOKS_FILE" >&2
    return 1
  fi

  local candidate
  candidate="$(mktemp)"
  jq '
    def without_remontoire:
      . as $group
      | .hooks = [
          ($group.hooks // [])[]
          | select(
              (((.command // "") | contains("remontoire-attention.sh"))
               or ((.command // "") | contains("codex-session-refresh.sh")))
              | not)
        ];
    .hooks.SessionStart = [
      (.hooks.SessionStart // [])[]
      | without_remontoire
      | select((.hooks | length) > 0)
    ]
    | .hooks.UserPromptSubmit = [
      (.hooks.UserPromptSubmit // [])[]
      | .hooks = [
          (.hooks // [])[]
          | select(((.command // "") | contains("context-gateway.sh")) | not)
        ]
      | select((.hooks | length) > 0)
    ]
  ' "$CODEX_HOOKS_FILE" > "$candidate"

  if cmp -s "$CODEX_HOOKS_FILE" "$candidate"; then
    rm -f "$candidate"
    return 0
  fi

  backup_copy_file "$CODEX_HOOKS_FILE"
  mv -f "$candidate" "$CODEX_HOOKS_FILE"
  echo "Removed managed Codex hooks: $CODEX_HOOKS_FILE"
}

install_all() {
  command -v python3 >/dev/null 2>&1 || { echo "Instruction sync requires python3" >&2; exit 1; }
  resolve_source_dir
  if [[ "$SOURCE_EXPLICIT" -eq 0 ]]; then
    ensure_clone
  fi
  [[ -r "$SOURCE_DIR/config/agent-instructions.md" ]] || {
    echo "Missing instruction template: $SOURCE_DIR/config/agent-instructions.md" >&2
    exit 1
  }
  if [[ -d "$CODEX_HOME" ]]; then
    python3 "$SCRIPT_DIR/sync-agent-instructions.py" --file "$CODEX_AGENTS_FILE" \
      --source "$SOURCE_DIR" --host codex --dry-run >/dev/null || exit 1
  fi
  # Validate the full TOML and proposed managed update before any consumer writes.
  sync_mcp_servers --dry-run || exit 1
  sync_codex_remontoire_hook --dry-run || exit 1

  local skills_target="$SOURCE_DIR/skills"
  local cli_target="$SOURCE_DIR/bin/clavain-cli"
  if [[ ! -d "$skills_target" ]]; then
    echo "Missing skills directory: $skills_target" >&2
    exit 1
  fi

  if [[ ! -x "$cli_target" ]]; then
    echo "Missing executable clavain-cli shim: $cli_target" >&2
    exit 1
  fi

  mkdir -p "$CODEX_HOME"
  mkdir -p "$LOCAL_BIN_DIR"
  safe_link "$skills_target" "$AGENTS_SKILLS_DIR/clavain" || true
  safe_link "$cli_target" "$CLAVAIN_CLI_LINK" || true

  remove_legacy_codex_skills_path
  cleanup_known_legacy_wrappers

  install_managed_agents_block
  sync_mcp_servers
  sync_codex_remontoire_hook

  if [[ "$INSTALL_PROMPTS" -eq 1 ]]; then
    generate_prompts
  else
    echo "Skipping prompt generation (--no-prompts)."
  fi

  echo
  echo "Install complete."
  echo "Restart Codex so it reloads discovered skills/prompts."
}

doctor() {
  resolve_source_dir

  local skills_target="$SOURCE_DIR/skills"
  local commands_dir="$SOURCE_DIR/commands"
  local scripts_dir="$SOURCE_DIR/scripts"
  local agents_link="$AGENTS_SKILLS_DIR/clavain"
  local legacy_link="$CODEX_SKILLS_DIR/clavain"
  local cli_target="$SOURCE_DIR/bin/clavain-cli"

  local status=0
  local issues=()

  local root_ok="false"
  local agents_link_ok="false"
  local agents_link_match="false"
  local source_agents_link=""
  local legacy_path_absent="true"
  local helper_dispatch_status="missing"
  local helper_debate_status="missing"
  local codex_present="false"
  local clavain_cli_link_ok="false"
  local clavain_cli_link_match="false"
  local clavain_cli_target=""
  local command_dir_ok="false"
  local prompts_dir_ok="false"
  local agents_block_ok="false"
  local mcp_block_ok="false"
  local codex_hooks_file_ok="false"
  local remontoire_hook_present="false"
  local remontoire_hook_match="false"
  local session_refresh_hook_match="false"
  local context_gateway_user_prompt_hook_present="false"
  local context_gateway_user_prompt_hook_match="false"
  local context_gateway_tldrs_executable="false"
  local context_gateway_packet_schema="false"
  local context_gateway_receipt_directory="false"
  local conversion_report_ok="false"

  local skill_dir_count=0
  local command_count=0
  local expected_wrappers=0
  local present_wrappers=0
  local missing_wrappers=0
  local stale_wrappers=0
  local wrapper_count=0
  local conversion_unresolved=0

  if [[ "$DOCTOR_JSON" -eq 0 ]]; then
    echo "== Clavain Codex Doctor =="
    echo "Source dir: $SOURCE_DIR"
    echo
  fi

  if ! is_clavain_root "$SOURCE_DIR"; then
    issues+=("Source dir missing required Clavain structure: $SOURCE_DIR")
    status=1
  else
    root_ok="true"
  fi

  if [[ -L "$agents_link" ]]; then
    agents_link_ok="true"
    source_agents_link="$(readlink -f "$agents_link" 2>/dev/null || readlink "$agents_link")"
    if [[ "$source_agents_link" == "$skills_target" ]]; then
      agents_link_match="true"
      if [[ "$DOCTOR_JSON" -eq 0 ]]; then
        echo "agents skills link: $agents_link -> $source_agents_link"
      fi
    else
      issues+=("agents skills link target mismatch: $agents_link -> $source_agents_link (expected $skills_target)")
      status=1
    fi
  elif on_msys && [[ -d "$agents_link" ]]; then
    # MSYS symlink fallback: skills installed as a copy. Valid but
    # non-tracking; the session-refresh hook (or a re-run) keeps it fresh.
    agents_link_ok="true"
    agents_link_match="true"
    if [[ "$DOCTOR_JSON" -eq 0 ]]; then
      echo "agents skills copy:  $agents_link (MSYS symlink fallback)"
    fi
  else
    issues+=("agents skills link missing: $agents_link")
    status=1
  fi

  if [[ -e "$legacy_link" || -L "$legacy_link" ]]; then
    legacy_path_absent="false"
    issues+=("legacy codex skills path present (clean break expects removal): $legacy_link")
    status=1
  fi

  if [[ ! -x "$cli_target" ]]; then
    issues+=("source clavain-cli shim missing or not executable: $cli_target")
    status=1
  fi

  if [[ -L "$CLAVAIN_CLI_LINK" ]]; then
    clavain_cli_link_ok="true"
    clavain_cli_target="$(readlink -f "$CLAVAIN_CLI_LINK" 2>/dev/null || readlink "$CLAVAIN_CLI_LINK")"
    if [[ "$clavain_cli_target" == "$cli_target" ]]; then
      clavain_cli_link_match="true"
      if [[ "$DOCTOR_JSON" -eq 0 ]]; then
        echo "clavain-cli link:      $CLAVAIN_CLI_LINK -> $clavain_cli_target"
      fi
    else
      issues+=("clavain-cli link target mismatch: $CLAVAIN_CLI_LINK -> $clavain_cli_target (expected $cli_target)")
      status=1
    fi
  elif [[ -x "$CLAVAIN_CLI_LINK" ]]; then
    # Sylveste install.sh may place a standalone executable here instead of the
    # managed symlink used by install-codex.sh. That shape is still valid.
    clavain_cli_link_ok="true"
    clavain_cli_link_match="true"
    clavain_cli_target="$CLAVAIN_CLI_LINK"
    if [[ "$DOCTOR_JSON" -eq 0 ]]; then
      echo "clavain-cli executable: $CLAVAIN_CLI_LINK"
    fi
  else
    issues+=("clavain-cli link missing: $CLAVAIN_CLI_LINK")
    status=1
  fi

  local required_helper
  for required_helper in dispatch.sh debate.sh; do
    if [[ ! -f "$scripts_dir/$required_helper" ]]; then
      issues+=("required helper missing: $scripts_dir/$required_helper")
      status=1
    else
      if [[ "$required_helper" == "dispatch.sh" ]]; then
        helper_dispatch_status="present"
      else
        helper_debate_status="present"
      fi
    fi
  done

  if command -v codex >/dev/null 2>&1; then
    codex_present="true"
  fi

  if [[ "$DOCTOR_JSON" -eq 0 ]]; then
    if [[ "$codex_present" == "true" ]]; then
      echo "codex CLI:            present"
    else
      echo "codex CLI:            missing"
    fi
  fi

  if [[ -d "$skills_target" ]]; then
    skill_dir_count="$(find "$skills_target" -mindepth 1 -maxdepth 1 -type d | wc -l | tr -d ' ')"
  fi

  if [[ -d "$commands_dir" ]]; then
    command_dir_ok="true"
    local command_file command_name
    while IFS= read -r command_file; do
      [[ -f "$command_file" ]] || continue
      command_name="$(basename "$command_file" .md)"
      command_count=$((command_count + 1))
      expected_wrappers=$((expected_wrappers + 1))
      if [[ -f "$CODEX_PROMPTS_DIR/clavain-$command_name.md" ]]; then
        present_wrappers=$((present_wrappers + 1))
      else
        missing_wrappers=$((missing_wrappers + 1))
        issues+=("missing wrapper: $CODEX_PROMPTS_DIR/clavain-$command_name.md")
        status=1
      fi
    done < <(find "$commands_dir" -maxdepth 1 -type f -name '*.md')
  else
    issues+=("commands dir missing: $commands_dir")
    status=1
  fi

  if [[ -d "$CODEX_PROMPTS_DIR" ]]; then
    prompts_dir_ok="true"
    wrapper_count="$(find "$CODEX_PROMPTS_DIR" -maxdepth 1 -type f -name 'clavain-*.md' | wc -l | tr -d ' ')"

    local wrapper_file wrapper_name command_name
    while IFS= read -r wrapper_file; do
      [[ -f "$wrapper_file" ]] || continue
      wrapper_name="$(basename "$wrapper_file" .md)"
      command_name="${wrapper_name#clavain-}"
      if [[ ! -f "$commands_dir/$command_name.md" ]]; then
        stale_wrappers=$((stale_wrappers + 1))
        issues+=("stale wrapper: $wrapper_file")
        status=1
      fi
    done < <(find "$CODEX_PROMPTS_DIR" -maxdepth 1 -type f -name 'clavain-*.md')
  fi

  if [[ -f "$CODEX_AGENTS_FILE" ]] \
    && grep -Fq "$AGENTS_BLOCK_START" "$CODEX_AGENTS_FILE" \
    && grep -Fq "$AGENTS_BLOCK_END" "$CODEX_AGENTS_FILE"; then
    agents_block_ok="true"
  else
    issues+=("managed AGENTS block missing or malformed: $CODEX_AGENTS_FILE")
    status=1
  fi

  local mcp_check_error
  if mcp_check_error="$(sync_mcp_servers --check 2>&1)"; then
    mcp_block_ok="true"
  else
    issues+=("managed MCP config invalid: $mcp_check_error")
    status=1
  fi

  if [[ -f "$CODEX_HOOKS_FILE" ]] && validate_codex_hooks_file "$CODEX_HOOKS_FILE"; then
    codex_hooks_file_ok="true"
    local expected_hook_command managed_hook_count matching_hook_count
    expected_hook_command="$(codex_remontoire_hook_command)"
    managed_hook_count="$(jq -r '
      [.hooks.SessionStart[]?.hooks[]?
       | select((.command // "") | contains("remontoire-attention.sh"))]
      | length
    ' "$CODEX_HOOKS_FILE")"
    matching_hook_count="$(jq -r --arg command "$expected_hook_command" '
      [.hooks.SessionStart[]?.hooks[]?
       | select(
           .type == "command"
           and .command == $command
           and ((.timeout | type) == "number")
           and (.timeout > 0 and .timeout <= 15)
         )]
      | length
    ' "$CODEX_HOOKS_FILE")"

    if [[ "$managed_hook_count" -gt 0 ]]; then
      remontoire_hook_present="true"
    else
      issues+=("managed Remontoire SessionStart hook missing: $CODEX_HOOKS_FILE")
      status=1
    fi
    if [[ "$managed_hook_count" -eq 1 && "$matching_hook_count" -eq 1 ]]; then
      remontoire_hook_match="true"
    else
      issues+=("managed Remontoire SessionStart hook differs from source or is duplicated: $CODEX_HOOKS_FILE")
      status=1
    fi

    local expected_refresh_command refresh_hook_count matching_refresh_count
    expected_refresh_command="$(codex_session_refresh_hook_command)"
    refresh_hook_count="$(jq -r '
      [.hooks.SessionStart[]?.hooks[]?
       | select((.command // "") | contains("codex-session-refresh.sh"))] | length
    ' "$CODEX_HOOKS_FILE")"
    matching_refresh_count="$(jq -r --arg command "$expected_refresh_command" '
      [.hooks.SessionStart[]?.hooks[]?
       | select(.type == "command" and .command == $command
           and ((.timeout | type) == "number") and (.timeout > 0 and .timeout <= 90))] | length
    ' "$CODEX_HOOKS_FILE")"
    if [[ "$refresh_hook_count" -eq 1 && "$matching_refresh_count" -eq 1 ]]; then
      session_refresh_hook_match="true"
    else
      issues+=("managed session refresh hook missing, different from source, or duplicated: $CODEX_HOOKS_FILE")
      status=1
    fi

    local expected_context_command context_hook_count matching_context_count
    expected_context_command="$(codex_context_gateway_hook_command)"
    context_hook_count="$(jq -r '
      [.hooks.UserPromptSubmit[]?.hooks[]?
       | select((.command // "") | contains("context-gateway.sh"))]
      | length
    ' "$CODEX_HOOKS_FILE")"
    matching_context_count="$(jq -r --arg command "$expected_context_command" '
      [.hooks.UserPromptSubmit[]?.hooks[]?
       | select(
           .type == "command"
           and .command == $command
           and ((.timeout | type) == "number")
           and (.timeout > 0 and .timeout <= 30)
         )]
      | length
    ' "$CODEX_HOOKS_FILE")"
    if [[ "$context_hook_count" -gt 0 ]]; then
      context_gateway_user_prompt_hook_present="true"
    else
      issues+=("managed context gateway UserPromptSubmit hook missing: $CODEX_HOOKS_FILE")
      status=1
    fi
    if [[ "$context_hook_count" -eq 1 && "$matching_context_count" -eq 1 ]]; then
      context_gateway_user_prompt_hook_match="true"
    else
      issues+=("managed context gateway UserPromptSubmit hook differs from source or is duplicated: $CODEX_HOOKS_FILE")
      status=1
    fi
  else
    issues+=("Codex hooks file missing or malformed: $CODEX_HOOKS_FILE")
    status=1
  fi

  local gateway_doctor="$SOURCE_DIR/scripts/context-gateway.py"
  local gateway_report=""
  if [[ -x "$gateway_doctor" ]]; then
    gateway_report="$("$gateway_doctor" doctor --project "$SOURCE_DIR" --json 2>/dev/null)" || true
    if [[ -n "$gateway_report" ]] && jq -e '.checks.tldrs_executable.ok == true' <<<"$gateway_report" >/dev/null 2>&1; then
      context_gateway_tldrs_executable="true"
    else
      issues+=("context gateway cannot resolve tldrs executable")
      status=1
    fi
    if [[ -n "$gateway_report" ]] && jq -e '.checks.packet_schema.ok == true' <<<"$gateway_report" >/dev/null 2>&1; then
      context_gateway_packet_schema="true"
    else
      local packet_issue="context gateway tldrs packet schema check failed"
      # Older gateways already return the code. Keep arbitrary report text out of diagnostics.
      if jq -es 'length == 1 and (.[0].checks.packet_schema | .ok == false and .detail == "tldrs_exit_2")' <<<"$gateway_report" >/dev/null 2>&1; then
        packet_issue+=" (tldrs_exit_2). Check that tldrs supports --machine packet. Set CLAVAIN_TLDRS_BIN to select a compatible executable for this process."
      fi
      issues+=("$packet_issue")
      if [[ "$DOCTOR_JSON" -eq 0 ]]; then
        echo "$packet_issue" >&2
      fi
      status=1
    fi
    if [[ -n "$gateway_report" ]] && jq -e '.checks.receipt_directory.ok == true' <<<"$gateway_report" >/dev/null 2>&1; then
      context_gateway_receipt_directory="true"
    else
      issues+=("context gateway receipt directory is not writable")
      status=1
    fi
  else
    issues+=("context gateway missing or not executable: $gateway_doctor")
    status=1
  fi

  if [[ -f "$CONVERSION_REPORT_FILE" ]]; then
    conversion_report_ok="true"
    if command -v jq >/dev/null 2>&1; then
      conversion_unresolved="$(jq -r '.unresolved_count // 0' "$CONVERSION_REPORT_FILE" 2>/dev/null || echo 0)"
      conversion_unresolved="${conversion_unresolved:-0}"
      if [[ "$conversion_unresolved" != "0" ]]; then
        issues+=("conversion report has unresolved refs: $conversion_unresolved ($CONVERSION_REPORT_FILE)")
        status=1
      fi
    fi
  else
    issues+=("conversion report missing: $CONVERSION_REPORT_FILE")
    status=1
  fi

  if [[ "$DOCTOR_JSON" -eq 1 ]]; then
    local status_text="fail"
    if [[ "$status" -eq 0 ]]; then
      status_text="ok"
    fi

    printf '{\n'
    printf '  "status":"%s",\n' "$status_text"
    printf '  "source_dir":"%s",\n' "$(json_escape "$SOURCE_DIR")"
    printf '  "issues_count":%s,\n' "${#issues[@]}"
    printf '  "checks":{\n'
    printf '    "clavain_root":%s,\n' "$root_ok"
    printf '    "agents_skills_link_exists":%s,\n' "$agents_link_ok"
    printf '    "agents_skills_link_match":%s,\n' "$agents_link_match"
    printf '    "agents_skills_link_target":"%s",\n' "$(json_escape "$source_agents_link")"
    printf '    "legacy_codex_skills_path_absent":%s,\n' "$legacy_path_absent"
    printf '    "clavain_cli_link_exists":%s,\n' "$clavain_cli_link_ok"
    printf '    "clavain_cli_link_match":%s,\n' "$clavain_cli_link_match"
    printf '    "clavain_cli_target":"%s",\n' "$(json_escape "$clavain_cli_target")"
    printf '    "helpers":{\n'
      printf '      "dispatch.sh":"%s",\n' "$helper_dispatch_status"
      printf '      "debate.sh":"%s"\n' "$helper_debate_status"
    printf '    },\n'
    printf '    "codex_cli_present":%s,\n' "$codex_present"
    printf '    "commands_dir_exists":%s,\n' "$command_dir_ok"
    printf '    "prompts_dir_exists":%s,\n' "$prompts_dir_ok"
    printf '    "managed_agents_block_present":%s,\n' "$agents_block_ok"
    printf '    "managed_mcp_block_present":%s,\n' "$mcp_block_ok"
    printf '    "codex_hooks_file_present":%s,\n' "$codex_hooks_file_ok"
    printf '    "remontoire_session_start_hook_present":%s,\n' "$remontoire_hook_present"
    printf '    "remontoire_session_start_hook_match":%s,\n' "$remontoire_hook_match"
    printf '    "session_refresh_hook_match":%s,\n' "$session_refresh_hook_match"
    printf '    "context_gateway_user_prompt_hook_present":%s,\n' "$context_gateway_user_prompt_hook_present"
    printf '    "context_gateway_user_prompt_hook_match":%s,\n' "$context_gateway_user_prompt_hook_match"
    printf '    "context_gateway_tldrs_executable":%s,\n' "$context_gateway_tldrs_executable"
    printf '    "context_gateway_packet_schema":%s,\n' "$context_gateway_packet_schema"
    printf '    "context_gateway_receipt_directory":%s,\n' "$context_gateway_receipt_directory"
    printf '    "conversion_report_present":%s\n' "$conversion_report_ok"
    printf '  },\n'
    printf '  "counts":{\n'
    printf '    "skill_dirs":%s,\n' "$skill_dir_count"
    printf '    "command_count":%s,\n' "$command_count"
    printf '    "expected_wrappers":%s,\n' "$expected_wrappers"
    printf '    "present_wrappers":%s,\n' "$present_wrappers"
    printf '    "missing_wrappers":%s,\n' "$missing_wrappers"
    printf '    "stale_wrappers":%s,\n' "$stale_wrappers"
    printf '    "prompt_wrapper_total":%s,\n' "$wrapper_count"
    printf '    "conversion_unresolved_refs":%s\n' "$conversion_unresolved"
    printf '  },\n'
    printf '  "paths":{\n'
    printf '    "codex_home":"%s",\n' "$(json_escape "$CODEX_HOME")"
    printf '    "clavain_cli_link":"%s",\n' "$(json_escape "$CLAVAIN_CLI_LINK")"
    printf '    "agents_file":"%s",\n' "$(json_escape "$CODEX_AGENTS_FILE")"
    printf '    "config_file":"%s",\n' "$(json_escape "$CODEX_CONFIG_FILE")"
    printf '    "hooks_file":"%s",\n' "$(json_escape "$CODEX_HOOKS_FILE")"
    printf '    "conversion_report":"%s"\n' "$(json_escape "$CONVERSION_REPORT_FILE")"
    printf '  },\n'
    printf '  "issues":['

    local comma="" issue
    for issue in "${issues[@]}"; do
      printf '%s\n    "%s"' "$comma" "$(json_escape "$issue")"
      comma=","
    done
    printf '\n  ]\n'
    printf '}\n'

    if [[ "$status" -eq 0 ]]; then
      return 0
    fi
    return 1
  fi

  echo
  echo "skill dirs in source:   $skill_dir_count"
  echo "commands in source:     $command_count"
  echo "prompt wrappers:        $present_wrappers/$expected_wrappers present; $missing_wrappers missing; $stale_wrappers stale; $wrapper_count total"
  echo "Remontoire hook:        present=$remontoire_hook_present match=$remontoire_hook_match"
  echo "Context gateway hook:   present=$context_gateway_user_prompt_hook_present match=$context_gateway_user_prompt_hook_match"
  echo "Context gateway doctor: tldrs=$context_gateway_tldrs_executable schema=$context_gateway_packet_schema receipts=$context_gateway_receipt_directory"
  echo "conversion unresolved:  $conversion_unresolved"
  echo

  if [[ "$status" -eq 0 ]]; then
    echo "Doctor checks passed."
    return 0
  fi

  echo "Doctor checks completed with issues." >&2
  return 1
}

uninstall_all() {
  resolve_source_dir

  # Reject malformed TOML before removing any of this install's consumer links.
  python3 "$SCRIPT_DIR/sync-codex-mcp.py" --file "$CODEX_CONFIG_FILE" --remove --dry-run || return 1

  local cli_target="$SOURCE_DIR/bin/clavain-cli"

  rm -f "$AGENTS_SKILLS_DIR/clavain"
  remove_managed_link "$cli_target" "$CLAVAIN_CLI_LINK"
  remove_legacy_codex_skills_path || true
  remove_prompts
  remove_block_from_file "$CODEX_AGENTS_FILE" "$AGENTS_BLOCK_START" "$AGENTS_BLOCK_END" || true
  python3 "$SCRIPT_DIR/sync-codex-mcp.py" --file "$CODEX_CONFIG_FILE" --remove
  remove_codex_remontoire_hook || true

  if [[ "$REMOVE_CLONE" -eq 1 ]]; then
    rm -rf "$CLONE_DIR"
    echo "Removed clone: $CLONE_DIR"
  fi

  echo "Uninstall complete."
}

case "$ACTION" in
  sync-instructions)
    sync_instructions
    ;;
  install)
    install_all
    ;;
  update)
    install_all
    ;;
  doctor)
    doctor
    ;;
  uninstall)
    uninstall_all
    ;;
  *)
    echo "Unknown action: $ACTION" >&2
    usage >&2
    exit 1
    ;;
esac
