#!/usr/bin/env bash
# clavain-doctor.sh — deterministic health check CLI for Clavain.
# Replaces 500+ lines of ad-hoc markdown bash blocks with a testable executable.
# Exit codes:
#   0  no FAIL checks (PASS / WARN / SKIP / INFO only)
#   1  one or more FAIL checks
#   2  invalid CLI arguments
set -uo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
PLUGIN_ROOT="${CLAVAIN_DOCTOR_PLUGIN_ROOT:-${CLAUDE_PLUGIN_ROOT:-$REPO_ROOT}}"
DOCTOR_HOME="${CLAVAIN_DOCTOR_HOME:-$HOME}"
PROJECT_DIR="."
CHECK_ONLY=false
JSON_OUTPUT=false
RAW_SCOPES=()

usage() {
  cat <<'EOF'
Usage: clavain-doctor.sh [OPTIONS]

Options:
  --scope=<scopes>       Comma- or space-separated scopes:
                         clavain (default), interlock, interwatch, interpath, notion, all
  --scope <scopes>       Same as --scope=<scopes>
  --check-only           Strictly read-only; skips safe local auto-fixes
                         (marketplace association and zombie-bead auto-close)
  --json                 Emit structured JSON report (schema_version: 1)
  --project-dir <dir>    Target project directory (default: current directory)
  -h, --help             Show this help
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --scope=*)
      val="${1#--scope=}"
      [[ -n "$val" ]] || { echo "clavain-doctor: --scope requires a value" >&2; exit 2; }
      IFS=',' read -r -a _parts <<< "$val"
      RAW_SCOPES+=("${_parts[@]}")
      shift
      ;;
    --scope)
      [[ $# -ge 2 && -n "${2:-}" ]] || { echo "clavain-doctor: --scope requires a value" >&2; exit 2; }
      IFS=',' read -r -a _parts <<< "$2"
      RAW_SCOPES+=("${_parts[@]}")
      shift 2
      ;;
    --check-only)
      CHECK_ONLY=true
      shift
      ;;
    --json)
      JSON_OUTPUT=true
      shift
      ;;
    --project-dir=*)
      PROJECT_DIR="${1#--project-dir=}"
      shift
      ;;
    --project-dir)
      [[ $# -ge 2 && -n "${2:-}" ]] || { echo "clavain-doctor: --project-dir requires a value" >&2; exit 2; }
      PROJECT_DIR="$2"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    clavain|interlock|interwatch|interpath|notion|all)
      RAW_SCOPES+=("$1")
      shift
      ;;
    *)
      echo "clavain-doctor: unknown argument: $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

if [[ ! -d "$PROJECT_DIR" ]]; then
  echo "clavain-doctor: project directory not found: $PROJECT_DIR" >&2
  exit 2
fi
PROJECT_DIR="$(cd "$PROJECT_DIR" && pwd)"

if [[ ${#RAW_SCOPES[@]} -eq 0 ]]; then
  RAW_SCOPES=("clavain")
fi

# Validate and expand scopes (preserving deterministic order, deduplicated).
RUN_CLAVAIN=false
RUN_INTERLOCK=false
RUN_INTERWATCH=false
RUN_INTERPATH=false
RUN_NOTION=false
EXPANDED_SCOPES=()

for _raw in "${RAW_SCOPES[@]}"; do
  for _s in $_raw; do
    case "$_s" in
      clavain) RUN_CLAVAIN=true ;;
      interlock) RUN_INTERLOCK=true ;;
      interwatch) RUN_INTERWATCH=true ;;
      interpath) RUN_INTERPATH=true ;;
      notion) RUN_NOTION=true ;;
      all)
        RUN_CLAVAIN=true
        RUN_INTERLOCK=true
        RUN_INTERWATCH=true
        RUN_INTERPATH=true
        RUN_NOTION=true
        ;;
      *)
        echo "clavain-doctor: unknown scope '$_s' (expected clavain|interlock|interwatch|interpath|notion|all)" >&2
        exit 2
        ;;
    esac
  done
done

$RUN_CLAVAIN && EXPANDED_SCOPES+=("clavain")
$RUN_INTERLOCK && EXPANDED_SCOPES+=("interlock")
$RUN_INTERWATCH && EXPANDED_SCOPES+=("interwatch")
$RUN_INTERPATH && EXPANDED_SCOPES+=("interpath")
$RUN_NOTION && EXPANDED_SCOPES+=("notion")

# Accumulate results as tab-free records in a temp NDJSON file (or parallel arrays).
PASS_COUNT=0
WARN_COUNT=0
FAIL_COUNT=0
SKIP_COUNT=0
INFO_COUNT=0

CHECK_IDS=()
CHECK_NAMES=()
CHECK_STATUSES=()
CHECK_DETAILS=()
CHECK_FIXES=()

record_check() {
  local id="$1" name="$2" status="$3" detail="$4" fix="${5:-}"
  detail="$(printf '%s' "$detail" | tr '\r\n\037' '   ')"
  fix="$(printf '%s' "$fix" | tr '\r\n\037' '   ')"
  CHECK_IDS+=("$id")
  CHECK_NAMES+=("$name")
  CHECK_STATUSES+=("$status")
  CHECK_DETAILS+=("$detail")
  CHECK_FIXES+=("$fix")
  case "$status" in
    PASS) PASS_COUNT=$((PASS_COUNT + 1)) ;;
    WARN) WARN_COUNT=$((WARN_COUNT + 1)) ;;
    FAIL) FAIL_COUNT=$((FAIL_COUNT + 1)) ;;
    SKIP) SKIP_COUNT=$((SKIP_COUNT + 1)) ;;
    INFO) INFO_COUNT=$((INFO_COUNT + 1)) ;;
  esac
}

_resolve_config_dir() {
  local c
  for c in "$PROJECT_DIR/config" "$PROJECT_DIR/os/clavain/config" "$PROJECT_DIR/os/Clavain/config" "$PLUGIN_ROOT/config"; do
    if [[ -d "$c" && -f "$c/routing.yaml" ]]; then
      printf '%s\n' "$c"
      return 0
    fi
  done
  return 1
}

check_external_tools() {
  local missing=() installed=() t
  for t in jq bd oracle codex claude qmd canongraph tmux bats gh; do
    if command -v "$t" >/dev/null 2>&1; then
      installed+=("$t")
    else
      missing+=("$t")
    fi
  done
  if [[ ${#missing[@]} -eq 0 ]]; then
    record_check "2" "external_tools" "PASS" "all ${#installed[@]} tools present"
  else
    record_check "2" "external_tools" "WARN" "present=${#installed[@]}, missing: ${missing[*]}" "Install missing tools if needed for your workflow"
  fi

  if command -v canongraph >/dev/null 2>&1; then
    if canongraph doctor >/dev/null 2>&1; then
      record_check "2a" "canongraph_doctor" "PASS" "profile healthy"
    else
      record_check "2a" "canongraph_doctor" "WARN" "profile unhealthy" "canongraph doctor"
    fi
  else
    record_check "2a" "canongraph_doctor" "SKIP" "canongraph not installed"
  fi
}

check_soft_deps() {
  local warns=()
  python3 -c "import yaml" 2>/dev/null || warns+=("python3+pyyaml")
  if ! (command -v yq >/dev/null 2>&1 && yq --version 2>/dev/null | grep -q 'v4'); then
    warns+=("yq-v4")
  fi
  command -v node >/dev/null 2>&1 || warns+=("node")
  [[ ":$PATH:" == *":$DOCTOR_HOME/.local/bin:"* ]] || warns+=("PATH(~/.local/bin)")
  if [[ ${#warns[@]} -eq 0 ]]; then
    record_check "2b" "soft_deps" "PASS" "pyyaml, yq v4, node, PATH ok"
  else
    record_check "2b" "soft_deps" "WARN" "missing/unconfigured: ${warns[*]}" "Install missing soft deps or add ~/.local/bin to PATH"
  fi
}

check_config_yaml() {
  local cfg_dir
  cfg_dir="$(_resolve_config_dir)" || {
    record_check "2c" "config_yaml" "SKIP" "no config/ directory with routing.yaml found"
    return 0
  }
  local bad=() checked=0 cfg p
  for cfg in agency-spec.yaml fleet-registry.yaml routing.yaml; do
    p="$cfg_dir/$cfg"
    [[ -f "$p" ]] || continue
    checked=$((checked + 1))
    if python3 -c "import sys, yaml; yaml.safe_load(open(sys.argv[1], encoding='utf-8'))" "$p" 2>/dev/null \
      || yq '.' "$p" >/dev/null 2>&1; then
      :
    else
      bad+=("$cfg")
    fi
  done
  if [[ "$checked" -eq 0 ]]; then
    record_check "2c" "config_yaml" "SKIP" "no target YAML configs found under $cfg_dir"
  elif [[ ${#bad[@]} -gt 0 ]]; then
    record_check "2c" "config_yaml" "FAIL" "malformed YAML: ${bad[*]}" "Fix YAML syntax under $cfg_dir"
  else
    record_check "2c" "config_yaml" "PASS" "$checked config file(s) valid ($cfg_dir)"
  fi
}

check_agency_specs() {
  local cfg_dir spec_dir=""
  cfg_dir="$(_resolve_config_dir)" || cfg_dir=""
  [[ -n "$cfg_dir" && -d "$cfg_dir/agency" ]] && spec_dir="$cfg_dir/agency"
  if ! command -v ic >/dev/null 2>&1; then
    record_check "2d" "agency_specs" "SKIP" "ic not available"
  elif [[ -z "$spec_dir" ]]; then
    record_check "2d" "agency_specs" "SKIP" "no config/agency/ directory"
  elif ic agency validate --all --spec-dir="$spec_dir" >/dev/null 2>&1; then
    record_check "2d" "agency_specs" "PASS" "agency specs valid ($spec_dir)"
  else
    record_check "2d" "agency_specs" "FAIL" "agency spec validation failed ($spec_dir)" "ic agency validate --all --spec-dir=$spec_dir"
  fi
}

check_hook_syntax() {
  local errs=0 checked=0 hook
  shopt -s nullglob
  for hook in "$PROJECT_DIR"/hooks/*.sh "$DOCTOR_HOME"/.claude/plugins/cache/*/*/hooks/*.sh; do
    [[ -f "$hook" ]] || continue
    checked=$((checked + 1))
    if ! bash -n "$hook" 2>/dev/null; then
      errs=$((errs + 1))
    fi
  done
  shopt -u nullglob
  if [[ "$checked" -eq 0 ]]; then
    record_check "2e" "hook_syntax" "SKIP" "no hook scripts found"
  elif [[ "$errs" -gt 0 ]]; then
    record_check "2e" "hook_syntax" "FAIL" "$errs of $checked hook script(s) failed bash -n" "Run bash -n hooks/*.sh to locate syntax errors"
  else
    record_check "2e" "hook_syntax" "PASS" "$checked hook script(s) passed bash -n"
  fi
}

check_worktree_contract() {
  local wt_root
  wt_root="$(git -C "$PROJECT_DIR" rev-parse --show-toplevel 2>/dev/null || true)"
  while [[ -n "$wt_root" && ! -x "$wt_root/scripts/check-worktree-nested-repos.sh" && "$wt_root" != "/" ]]; do
    wt_root="$(dirname "$wt_root")"
  done
  if [[ -n "$wt_root" && -x "$wt_root/scripts/check-worktree-nested-repos.sh" ]]; then
    local out
    if out="$("$wt_root/scripts/check-worktree-nested-repos.sh" 2>&1)"; then
      record_check "2e2" "worktree_contract" "PASS" "main checkout or nested-repo worktree"
    else
      record_check "2e2" "worktree_contract" "FAIL" "$(printf '%s' "$out" | head -c 200)" "Use a nested-repo worktree (docs/guide-worktree-first-coordination.md)"
    fi
  else
    record_check "2e2" "worktree_contract" "SKIP" "check-worktree-nested-repos.sh not found"
  fi
}

check_routing_status() {
  local cfg_dir routing_yaml=""
  cfg_dir="$(_resolve_config_dir)" || cfg_dir=""
  [[ -n "$cfg_dir" && -f "$cfg_dir/routing.yaml" ]] && routing_yaml="$cfg_dir/routing.yaml"
  if [[ -z "$routing_yaml" ]]; then
    record_check "2f" "routing_status" "SKIP" "routing.yaml not found"
    return 0
  fi
  local shadow=0 summary=() s mode
  for s in complexity calibration delegation; do
    mode=$(awk -v sec="${s}:" '$0==sec{f=1;next} f&&/^[a-z]/{exit} f&&/^[[:space:]]+mode:/{sub(/.*mode:[[:space:]]*/,"");sub(/[[:space:]]*#.*/,"");print;exit}' "$routing_yaml" 2>/dev/null)
    if [[ -z "$mode" ]]; then
      summary+=("$s=unset")
    elif [[ "$mode" == "off" || "$mode" == "shadow" ]]; then
      summary+=("$s=$mode")
      shadow=$((shadow + 1))
    else
      summary+=("$s=$mode")
    fi
  done
  if command -v ic >/dev/null 2>&1; then
    local sc
    sc=$(ic route list --json 2>/dev/null | jq '[.[] | select(.rule_matched | startswith("B2"))] | length' 2>/dev/null) || sc="0"
    summary+=("b2_shadow=$sc")
  fi
  if [[ "$shadow" -gt 0 ]]; then
    record_check "2f" "routing_status" "WARN" "${summary[*]}" "Review shadow-mode routing features when ready"
  else
    record_check "2f" "routing_status" "PASS" "${summary[*]}"
  fi
}

check_plugin_caches() {
  local cache_dir="$DOCTOR_HOME/.claude/plugins/cache/interagency-marketplace"
  if [[ ! -d "$cache_dir" ]]; then
    record_check "2g" "plugin_caches" "SKIP" "marketplace cache not present ($cache_dir)"
    return 0
  fi
  local warns=() checked=0 p pd latest n
  for p in interphase interline interspect interflux interpath interwatch interlock; do
    pd="$cache_dir/$p"
    [[ -d "$pd" ]] || continue
    checked=$((checked + 1))
    latest="$(find "$pd" -mindepth 1 -maxdepth 1 -type d 2>/dev/null | sort -V | tail -1)"
    if [[ -z "$latest" ]]; then
      warns+=("$p:no-version")
      continue
    fi
    n="$(find "$latest" -type f 2>/dev/null | wc -l | tr -d ' ')"
    if [[ "$n" -le 2 ]]; then
      warns+=("$p:${n}files")
    fi
  done
  if [[ "$checked" -eq 0 ]]; then
    record_check "2g" "plugin_caches" "SKIP" "no tracked plugins cached"
  elif [[ ${#warns[@]} -gt 0 ]]; then
    record_check "2g" "plugin_caches" "WARN" "suspect caches: ${warns[*]}" "Reinstall affected plugins"
  else
    record_check "2g" "plugin_caches" "PASS" "$checked plugin cache(s) healthy"
  fi
}

check_marketplace_association() {
  local script=""
  for c in "$PROJECT_DIR/scripts/modpack-associate.sh" "$PLUGIN_ROOT/scripts/modpack-associate.sh"; do
    [[ -f "$c" ]] && { script="$c"; break; }
  done
  if [[ -z "$script" && -d "$DOCTOR_HOME/.claude/plugins/cache" ]]; then
    script="$(find "$DOCTOR_HOME/.claude/plugins/cache" -path '*/clavain/*/scripts/modpack-associate.sh' 2>/dev/null | sort -V | tail -1)"
  fi
  if [[ -z "$script" ]]; then
    record_check "2h" "marketplace_association" "SKIP" "modpack-associate.sh not found"
    return 0
  fi
  local res count
  res="$(HOME="$DOCTOR_HOME" bash "$script" --dry-run --quiet 2>/dev/null)" || res=""
  if [[ -z "$res" ]]; then
    record_check "2h" "marketplace_association" "SKIP" "dry-run unavailable"
    return 0
  fi
  count="$(printf '%s' "$res" | jq '.would_associate | length' 2>/dev/null)" || count=0
  if [[ "$count" -eq 0 ]]; then
    record_check "2h" "marketplace_association" "PASS" "all cached plugins associated"
  elif $CHECK_ONLY; then
    record_check "2h" "marketplace_association" "WARN" "$count unassociated cached plugin(s) (skipped auto-fix: --check-only)" "bash $script"
  else
    if HOME="$DOCTOR_HOME" bash "$script" --quiet >/dev/null 2>&1; then
      record_check "2h" "marketplace_association" "PASS" "AUTO-FIXED: associated $count plugin(s)"
    else
      record_check "2h" "marketplace_association" "WARN" "$count unassociated plugin(s); auto-fix failed" "bash $script"
    fi
  fi
}

check_nested_repo_freshness() {
  local freshness="" c
  for c in "$PROJECT_DIR/scripts/nested-repo-freshness.sh" "$PROJECT_DIR/os/Clavain/scripts/nested-repo-freshness.sh"; do
    [[ -x "$c" ]] && { freshness="$c"; break; }
  done
  if [[ -z "$freshness" && -d "$DOCTOR_HOME/.claude/plugins/cache" ]]; then
    freshness="$(find "$DOCTOR_HOME/.claude/plugins/cache" -path '*/clavain/*/scripts/nested-repo-freshness.sh' 2>/dev/null | sort -V | tail -1)"
  fi
  if [[ -z "$freshness" ]]; then
    record_check "2i" "nested_repo_freshness" "SKIP" "nested-repo-freshness.sh not found"
    return 0
  fi
  local out
  out="$(cd "$PROJECT_DIR" && bash "$freshness" --quiet 2>/dev/null)" || true
  if [[ -z "$out" ]]; then
    record_check "2i" "nested_repo_freshness" "PASS" "clean or outside monorepo"
  else
    record_check "2i" "nested_repo_freshness" "WARN" "$(printf '%s' "$out" | tr '\n' ' ' | head -c 200)" "Run printed git -C <dir> pull --ff-only commands"
  fi
}

check_remontoire() {
  local adapter="${CLAVAIN_DOCTOR_REMONTOIRE_ADAPTER:-}" c
  if [[ -z "$adapter" ]]; then
    for c in \
      "$PLUGIN_ROOT/scripts/remontoire-operator.sh" \
      "$PROJECT_DIR/scripts/remontoire-operator.sh" \
      "$DOCTOR_HOME/.codex/clavain/scripts/remontoire-operator.sh" \
      "$DOCTOR_HOME/projects/Sylveste/os/Clavain/scripts/remontoire-operator.sh"; do
      [[ -f "$c" ]] && { adapter="$c"; break; }
    done
  fi
  if [[ -z "$adapter" || ! -f "$adapter" ]]; then
    record_check "2j" "remontoire" "SKIP" "Clavain operator adapter not installed"
    return 0
  fi
  local report
  if report="$(bash "$adapter" doctor 2>&1)"; then
    record_check "2j" "remontoire" "PASS" "read-only Remontoire doctor healthy"
  else
    local detail
    detail="$(printf '%s' "$report" | tr '\n' ' ' | head -c 240)"
    record_check "2j" "remontoire" "WARN" "$detail" "/clavain:remontoire doctor"
  fi
}

check_beads_suite() {
  if [[ ! -d "$PROJECT_DIR/.beads" ]]; then
    record_check "3" "beads_health" "SKIP" ".beads not initialized" "bd init"
    return 0
  fi
  if ! command -v bd >/dev/null 2>&1; then
    record_check "3" "beads_health" "WARN" "bd CLI not installed"
    return 0
  fi
  local stats_out
  if stats_out="$(cd "$PROJECT_DIR" && timeout 5 bd stats 2>&1 | head -3 | tr '\n' ' ')"; then
    record_check "3" "beads_health" "PASS" "${stats_out:-bd stats ok}"
  else
    record_check "3" "beads_health" "FAIL" "bd stats failed or timed out (5s)" "bash .beads/recover.sh"
    return 0
  fi

  # 3a. Shadow tracker detection
  local sc=0 f
  while IFS= read -r f; do
    [[ -n "$f" ]] || continue
    if head -10 "$f" 2>/dev/null | grep -qE '^status:[[:space:]]*(pending|open|done|complete|ready|in_progress)'; then
      sc=$((sc + 1))
    fi
  done < <(find "$PROJECT_DIR" -path '*/todos/*.md' -not -path '*/.git/*' -not -path '*/node_modules/*' 2>/dev/null)
  while IFS= read -r f; do
    [[ -n "$f" ]] && sc=$((sc + 1))
  done < <(find "$PROJECT_DIR" -name 'pending-beads*.md' -not -path '*/.git/*' 2>/dev/null)
  if [[ -e "$PROJECT_DIR/.beads/config" ]]; then
    while IFS= read -r f; do
      [[ -n "$f" && "$f" != */todos/* ]] || continue
      if head -10 "$f" 2>/dev/null | grep -qE '^status:[[:space:]]*(pending|open|done|complete|ready|in_progress)'; then
        sc=$((sc + 1))
      fi
    done < <(find "$PROJECT_DIR" -path '*/docs/*' -name '*.md' -not -path '*/.git/*' -not -path '*/node_modules/*' -newer "$PROJECT_DIR/.beads/config" 2>/dev/null | head -50)
  fi
  if [[ "$sc" -eq 0 ]]; then
    record_check "3a" "shadow_trackers" "PASS" "no shadow tracker files"
  else
    record_check "3a" "shadow_trackers" "WARN" "$sc shadow tracker file(s) outside beads" "/clavain:bead-sweep"
  fi

  # 3b. Zombie bead detection (auto-close via canonical scripts/gates/bead-close.sh unless --check-only)
  local close_gate="$PLUGIN_ROOT/scripts/gates/bead-close.sh"
  [[ -x "$close_gate" ]] || close_gate="$PROJECT_DIR/scripts/gates/bead-close.sh"
  local open_ids zc=0 zskip=0 zfound=0 id phase parent cur par
  open_ids="$(cd "$PROJECT_DIR" && (bd list --status=open --json 2>/dev/null; bd list --status=in_progress --json 2>/dev/null) | jq -r '.[].id' 2>/dev/null | sort -u)" || open_ids=""

  for id in $open_ids; do
    phase="$(cd "$PROJECT_DIR" && bd state "$id" phase 2>/dev/null)" || phase=""
    if [[ "$phase" == "done" ]]; then
      zfound=$((zfound + 1))
      if $CHECK_ONLY; then
        zskip=$((zskip + 1))
      elif [[ -x "$close_gate" ]] && (cd "$PROJECT_DIR" && "$close_gate" "$id" "Zombie sweep: phase=done" >/dev/null 2>&1); then
        zc=$((zc + 1))
      else
        zskip=$((zskip + 1))
      fi
      continue
    fi
    parent="$(printf '%s' "$id" | grep -oE '^[A-Za-z]+-[a-z0-9]+' 2>/dev/null)" || continue
    printf '%s' "$id" | grep -qE '\.[0-9]+$' || continue
    [[ "$parent" != "$id" ]] || continue
    cur="$(cd "$PROJECT_DIR" && bd show "$id" 2>/dev/null | head -1)" || continue
    printf '%s' "$cur" | grep -qE 'CLOSED|DEFERRED' && continue
    par="$(cd "$PROJECT_DIR" && bd show "$parent" 2>/dev/null | head -1)" || continue
    if printf '%s' "$par" | grep -q "CLOSED"; then
      zfound=$((zfound + 1))
      if $CHECK_ONLY; then
        zskip=$((zskip + 1))
      elif [[ -x "$close_gate" ]] && (cd "$PROJECT_DIR" && "$close_gate" "$id" "Zombie sweep: parent closed" >/dev/null 2>&1); then
        zc=$((zc + 1))
      else
        zskip=$((zskip + 1))
      fi
    fi
  done

  if [[ "$zfound" -eq 0 ]]; then
    record_check "3b" "zombie_beads" "PASS" "no zombie beads"
  elif $CHECK_ONLY; then
    record_check "3b" "zombie_beads" "WARN" "$zfound zombie bead(s) detected (skipped auto-close: --check-only)" "Re-run without --check-only or close via scripts/gates/bead-close.sh"
  elif [[ "$zskip" -gt 0 ]]; then
    record_check "3b" "zombie_beads" "WARN" "auto-closed $zc; skipped $zskip at canonical close gate" "Inspect skipped beads with bd show <id>"
  else
    record_check "3b" "zombie_beads" "PASS" "FIXED: auto-closed $zc zombie bead(s) via scripts/gates/bead-close.sh"
  fi

  # 3c. Orphan bead detection (strictly read-only; never auto-closes)
  local oc=0 hits="" pattern="" bid
  if [[ -n "$open_ids" ]] && git -C "$PROJECT_DIR" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
    pattern="$(printf '%s\n' "$open_ids" | tr '\n' '|' | sed 's/|$//')"
    hits="$(git -C "$PROJECT_DIR" log --since="90 days ago" --oneline --all 2>/dev/null | grep -oE "$pattern" | sort -u)" || hits=""
    for bid in $hits; do
      printf '%s\n' "$open_ids" | grep -qx "$bid" || continue
      oc=$((oc + 1))
    done
  fi
  if [[ "$oc" -eq 0 ]]; then
    record_check "3c" "orphan_beads" "PASS" "no open beads referenced in recent commits"
  else
    record_check "3c" "orphan_beads" "WARN" "$oc open bead(s) referenced in recent commits (never auto-closed)" "Review via bd show <id>; close shipped via scripts/gates/bead-close.sh <id> \"Already shipped\""
  fi
}

check_runtime_evidence_audit() {
  local _runtime_audit="${CLAVAIN_DOCTOR_RUNTIME_AUDIT:-}" c
  if [[ -z "$_runtime_audit" ]]; then
    for c in \
      "$PROJECT_DIR/scripts/runtime-evidence-audit.sh" \
      "$PROJECT_DIR/os/Clavain/scripts/runtime-evidence-audit.sh" \
      "$PLUGIN_ROOT/scripts/runtime-evidence-audit.sh"; do
      if [[ -f "$c" ]]; then _runtime_audit="$c"; break; fi
    done
    if [[ -z "$_runtime_audit" && -d "$DOCTOR_HOME/.claude/plugins/cache" ]]; then
      _runtime_audit="$(find "$DOCTOR_HOME/.claude/plugins/cache" -path '*/clavain/*/scripts/runtime-evidence-audit.sh' 2>/dev/null | sort -V | tail -1)"
    fi
  fi

  if [[ -z "$_runtime_audit" || ! -f "$_runtime_audit" ]]; then
    record_check "3d" "runtime_evidence_audit" "WARN" "runtime evidence audit: WARN (scripts/runtime-evidence-audit.sh not found)"
    return 0
  fi

  local _audit_json _audit_rc
  if _audit_json="$(cd "$PROJECT_DIR" && bash "$_runtime_audit" --json 2>/dev/null)"; then
    _audit_rc=0
  else
    _audit_rc=$?
  fi

  # Fail-closed evaluation order: schema -> rc > 1 -> supported != true -> findings.
  if ! echo "$_audit_json" | jq -e '.schema_version == 1 and (.supported | type == "boolean") and (.findings | type == "array")' >/dev/null 2>&1; then
    record_check "3d" "runtime_evidence_audit" "FAIL" "runtime evidence audit: FAIL (malformed audit output, rc=$_audit_rc)" "Run scripts/runtime-evidence-audit.sh --json"
  elif [ "$_audit_rc" -gt 1 ]; then
    record_check "3d" "runtime_evidence_audit" "FAIL" "runtime evidence audit: FAIL (audit could not complete, rc=$_audit_rc)" "Run scripts/runtime-evidence-audit.sh --json"
  elif [ "$(echo "$_audit_json" | jq -r '.supported')" != "true" ]; then
    local reason
    reason="$(echo "$_audit_json" | jq -r '.reason // "unsupported"')"
    record_check "3d" "runtime_evidence_audit" "WARN" "runtime evidence audit: WARN ($reason)"
  else
    local _audit_count _audit_errors
    _audit_count="$(echo "$_audit_json" | jq '.findings | length')"
    _audit_errors="$(echo "$_audit_json" | jq '[.findings[] | select(.severity == "error")] | length')"
    if [ "$_audit_rc" -eq 0 ] && [ "$_audit_count" -eq 0 ]; then
      record_check "3d" "runtime_evidence_audit" "PASS" "runtime evidence audit: PASS"
    elif [ "$_audit_errors" -gt 0 ]; then
      record_check "3d" "runtime_evidence_audit" "FAIL" "runtime evidence audit: FAIL ($_audit_count finding(s), rc=$_audit_rc)" "Run scripts/runtime-evidence-audit.sh for finding details"
    else
      record_check "3d" "runtime_evidence_audit" "WARN" "runtime evidence audit: WARN ($_audit_count finding(s))" "Run scripts/runtime-evidence-audit.sh for finding details"
    fi
  fi
}

check_calibration_stages() {
  local stages_file="$PROJECT_DIR/docs/calibration-stages.yaml"
  [[ -f "$stages_file" ]] || stages_file="$PLUGIN_ROOT/docs/calibration-stages.yaml"
  if [[ ! -f "$stages_file" ]]; then
    record_check "3e" "calibration_stages" "SKIP" "docs/calibration-stages.yaml not found"
    return 0
  fi
  local summary
  summary="$(awk '
    /^  [a-z_]+:$/ { domain = $1; sub(/:$/, "", domain) }
    /current_stage:/ && domain != "" {
      stage = $NF + 0
      if (stage >= 4) complete++
      total++
      domain = ""
    }
    END { printf "%d/%d domains at stage 4", complete+0, total+0 }
  ' "$stages_file")"
  record_check "3e" "calibration_stages" "PASS" "$summary"
}

check_companions() {
  local cache_root="$DOCTOR_HOME/.claude/plugins/cache"
  local missing=() p probe
  for p in interphase interline interpath interwatch; do
    case "$p" in
      interphase) probe="hooks/lib-gates.sh" ;;
      interline) probe="scripts/statusline.sh" ;;
      interpath) probe="scripts/interpath.sh" ;;
      interwatch) probe="scripts/interwatch.sh" ;;
    esac
    if ! find "$cache_root" -path "*/$p/*/$probe" 2>/dev/null | head -1 | grep -q .; then
      missing+=("$p")
    fi
  done
  if [[ ${#missing[@]} -eq 0 ]]; then
    record_check "3f0" "companions" "PASS" "interphase, interline, interpath, interwatch installed"
  else
    record_check "3f0" "companions" "INFO" "optional companions not cached: ${missing[*]}"
  fi
}

check_agent_memory() {
  if [[ ! -d "$PROJECT_DIR/.clavain" ]]; then
    record_check "3f" "agent_memory" "INFO" ".clavain not initialized in $PROJECT_DIR" "/clavain:clavain-init"
    return 0
  fi
  local warns=()
  grep -qF '.clavain/scratch/' "$PROJECT_DIR/.gitignore" 2>/dev/null || warns+=(".clavain/scratch/ not in .gitignore")
  local hf=""
  [[ -f "$PROJECT_DIR/.clavain/scratch/handoff-latest.md" ]] && hf="$PROJECT_DIR/.clavain/scratch/handoff-latest.md"
  [[ -z "$hf" && -f "$PROJECT_DIR/.clavain/scratch/handoff.md" ]] && hf="$PROJECT_DIR/.clavain/scratch/handoff.md"
  if [[ -n "$hf" ]]; then
    local mt age
    mt="$(stat -c %Y "$hf" 2>/dev/null || stat -f %m "$hf" 2>/dev/null || echo 0)"
    if [[ "$mt" -gt 0 ]]; then
      age=$(( ($(date +%s) - mt) / 86400 ))
      [[ "$age" -gt 7 ]] && warns+=("stale handoff (${age}d)")
    fi
  fi
  local lc=0
  shopt -s nullglob
  local lf=("$PROJECT_DIR"/.clavain/learnings/*.md)
  lc=${#lf[@]}
  shopt -u nullglob
  if [[ ${#warns[@]} -gt 0 ]]; then
    record_check "3f" "agent_memory" "WARN" "${warns[*]} (learnings=$lc)"
  else
    record_check "3f" "agent_memory" "PASS" ".clavain initialized (learnings=$lc)"
  fi
}

check_conflicts_and_peers() {
  local settings="$DOCTOR_HOME/.claude/settings.json"
  if [[ ! -f "$settings" ]]; then
    record_check "4" "conflicting_plugins" "SKIP" "settings.json not found ($settings)"
    record_check "4b" "peer_rigs" "SKIP" "settings.json not found ($settings)"
    return 0
  fi
  local parsed
  parsed="$(python3 - "$settings" <<'PY' 2>/dev/null
import json, sys
try:
    plugins = json.load(open(sys.argv[1], encoding="utf-8")).get("enabledPlugins", {})
except Exception:
    print("ERR")
    sys.exit(0)
conflicts = [
    "code-review@claude-plugins-official",
    "pr-review-toolkit@claude-plugins-official",
    "code-simplifier@claude-plugins-official",
    "commit-commands@claude-plugins-official",
    "feature-dev@claude-plugins-official",
    "claude-md-management@claude-plugins-official",
    "frontend-design@claude-plugins-official",
    "hookify@claude-plugins-official",
]
peers = [
    "superpowers@superpowers-marketplace",
    "compound-engineering@every-marketplace",
    "gsd-plugin@jnuyens",
]
active_c = [p for p in conflicts if plugins.get(p, False)]
active_p = [p for p in peers if plugins.get(p, False)]
print("C:" + ",".join(active_c))
print("P:" + ",".join(active_p))
PY
)"
  if [[ "$parsed" == "ERR" || -z "$parsed" ]]; then
    record_check "4" "conflicting_plugins" "WARN" "unable to parse $settings"
    record_check "4b" "peer_rigs" "SKIP" "unable to parse $settings"
    return 0
  fi
  local c_list p_list
  c_list="$(printf '%s\n' "$parsed" | awk -F'^C:' '/^C:/{print $2}')"
  p_list="$(printf '%s\n' "$parsed" | awk -F'^P:' '/^P:/{print $2}')"
  if [[ -n "$c_list" ]]; then
    record_check "4" "conflicting_plugins" "WARN" "enabled conflicts: $c_list" "/clavain:setup"
  else
    record_check "4" "conflicting_plugins" "PASS" "all conflicting plugins disabled"
  fi
  if [[ -n "$p_list" ]]; then
    record_check "4b" "peer_rigs" "INFO" "peer rig active: $p_list" "/clavain:peers"
  else
    record_check "4b" "peer_rigs" "INFO" "no peer rigs enabled"
  fi
}

check_skill_budget_and_help() {
  local lib=""
  for c in "$PROJECT_DIR/hooks/lib.sh" "$PLUGIN_ROOT/hooks/lib.sh"; do
    [[ -f "$c" ]] && { lib="$c"; break; }
  done
  if [[ -z "$lib" && -d "$DOCTOR_HOME/.claude/plugins/cache" ]]; then
    lib="$(find "$DOCTOR_HOME/.claude/plugins/cache" -path '*/clavain/*/hooks/lib.sh' 2>/dev/null | sort -V | tail -1)"
  fi
  if [[ -n "$lib" ]]; then
    local skills_dir out errs warns
    skills_dir="$(cd "$(dirname "$lib")/.." && pwd)/skills"
    if [[ -d "$skills_dir" ]]; then
      out="$(bash -c 'source "$1" && declare -F skill_check_budget >/dev/null && skill_check_budget "$2" 16000 32000' _ "$lib" "$skills_dir" 2>/dev/null || true)"
      errs="$(printf '%s\n' "$out" | grep -c '^ERROR' || true)"
      warns="$(printf '%s\n' "$out" | grep -c '^WARN' || true)"
      if [[ "$errs" -gt 0 ]]; then
        record_check "5" "skill_budget" "FAIL" "$errs skill(s) over 32K budget" "Trim SKILL.md or extract to references/"
      elif [[ "$warns" -gt 0 ]]; then
        record_check "5" "skill_budget" "WARN" "$warns skill(s) over 16K budget" "Trim SKILL.md or extract to references/"
      else
        record_check "5" "skill_budget" "PASS" "all skills within budget"
      fi
    else
      record_check "5" "skill_budget" "SKIP" "skills/ directory not found"
    fi
  else
    record_check "5" "skill_budget" "SKIP" "hooks/lib.sh not found"
  fi

  local help_file=""
  for c in "$PROJECT_DIR/commands/clavain-help.md" "$PLUGIN_ROOT/commands/clavain-help.md"; do
    [[ -f "$c" ]] && { help_file="$c"; break; }
  done
  if [[ -n "$help_file" ]]; then
    local cmd_dir missing=() cmd name
    cmd_dir="$(dirname "$help_file")"
    shopt -s nullglob
    for cmd in "$cmd_dir"/*.md; do
      name="$(head -5 "$cmd" | awk -F': ' '/^name:/{print $2; exit}')"
      [[ -z "$name" || "$name" == "clavain-help" || "$name" == "help" ]] && continue
      grep -q "/clavain:${name}" "$help_file" 2>/dev/null || missing+=("$name")
    done
    shopt -u nullglob
    if [[ ${#missing[@]} -eq 0 ]]; then
      record_check "5b" "help_sync" "PASS" "all commands documented in clavain-help.md"
    else
      record_check "5b" "help_sync" "WARN" "commands missing from clavain-help.md: ${missing[*]}" "Update commands/clavain-help.md"
    fi
  else
    record_check "5b" "help_sync" "SKIP" "commands/clavain-help.md not found"
  fi

  local pj="" ver="unknown"
  for c in "$PROJECT_DIR/.claude-plugin/plugin.json" "$PLUGIN_ROOT/.claude-plugin/plugin.json"; do
    [[ -f "$c" ]] && { pj="$c"; break; }
  done
  if [[ -n "$pj" ]]; then
    ver="$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get("version","unknown"))' "$pj" 2>/dev/null || echo unknown)"
  fi
  record_check "6" "plugin_version" "INFO" "v$ver"
}

check_scope_interlock() {
  local cache_root="$DOCTOR_HOME/.claude/plugins/cache"
  if find "$cache_root" -path '*/interlock/*/scripts/interlock-register.sh' 2>/dev/null | head -1 | grep -q .; then
    if curl -sf --connect-timeout 2 http://127.0.0.1:7338/health >/dev/null 2>&1; then
      if ls /tmp/interlock-agent-*.json >/dev/null 2>&1; then
        record_check "scope:interlock" "interlock" "PASS" "installed, intermute healthy, agent registered"
      else
        record_check "scope:interlock" "interlock" "WARN" "intermute healthy, agent not registered" "/interlock:join"
      fi
    else
      record_check "scope:interlock" "interlock" "WARN" "installed, intermute service not reachable on :7338" "/clavain:setup --scope interlock"
    fi
  else
    record_check "scope:interlock" "interlock" "SKIP" "interlock not installed" "claude plugin install interlock@interagency-marketplace"
  fi
}

check_scope_companion() {
  local name="$1" probe="$2"
  local cache_root="$DOCTOR_HOME/.claude/plugins/cache"
  if find "$cache_root" -path "*/$name/*/$probe" 2>/dev/null | head -1 | grep -q .; then
    record_check "scope:$name" "$name" "PASS" "installed ($probe present)"
  else
    record_check "scope:$name" "$name" "SKIP" "$name not installed" "claude plugin install ${name}@interagency-marketplace"
  fi
}

check_scope_notion() {
  local cache_root="$DOCTOR_HOME/.claude/plugins/cache"
  if find "$cache_root" -path '*/interkasten/*' -maxdepth 4 2>/dev/null | head -1 | grep -q .; then
    record_check "scope:notion" "notion_interkasten" "INFO" "interkasten cached (Notion sync is optional/legacy)"
  else
    record_check "scope:notion" "notion_interkasten" "SKIP" "interkasten not installed (Notion sync inactive)"
  fi
}

# Execute requested scopes.
if $RUN_CLAVAIN; then
  check_external_tools
  check_soft_deps
  check_config_yaml
  check_agency_specs
  check_hook_syntax
  check_worktree_contract
  check_routing_status
  check_plugin_caches
  check_marketplace_association
  check_nested_repo_freshness
  check_remontoire
  check_beads_suite
  check_runtime_evidence_audit
  check_calibration_stages
  check_companions
  check_agent_memory
  check_conflicts_and_peers
  check_skill_budget_and_help
fi
$RUN_INTERLOCK && check_scope_interlock
$RUN_INTERWATCH && check_scope_companion "interwatch" "scripts/interwatch.sh"
$RUN_INTERPATH && check_scope_companion "interpath" "scripts/interpath.sh"
$RUN_NOTION && check_scope_notion

OVERALL="PASS"
[[ "$WARN_COUNT" -gt 0 ]] && OVERALL="WARN"
[[ "$FAIL_COUNT" -gt 0 ]] && OVERALL="FAIL"

if $JSON_OUTPUT; then
  _py_json='
import json, sys
overall = sys.argv[1]
check_only = sys.argv[2] == "true"
counts = {
    "pass": int(sys.argv[3]),
    "warn": int(sys.argv[4]),
    "fail": int(sys.argv[5]),
    "skip": int(sys.argv[6]),
    "info": int(sys.argv[7]),
}
scopes = [s for s in sys.argv[8].split() if s]
checks = []
for line in sys.stdin:
    parts = line.rstrip("\n").split("\x1f")
    if len(parts) < 5:
        continue
    entry = {"id": parts[0], "name": parts[1], "status": parts[2], "detail": parts[3]}
    if parts[4]:
        entry["fix"] = parts[4]
    checks.append(entry)
print(json.dumps({
    "schema_version": 1,
    "scopes": scopes,
    "check_only": check_only,
    "overall": overall,
    "counts": counts,
    "checks": checks,
}, indent=2))
'
  for ((i = 0; i < ${#CHECK_IDS[@]}; i++)); do
    printf '%s\x1f%s\x1f%s\x1f%s\x1f%s\n' \
      "${CHECK_IDS[$i]}" "${CHECK_NAMES[$i]}" "${CHECK_STATUSES[$i]}" \
      "${CHECK_DETAILS[$i]}" "${CHECK_FIXES[$i]}"
  done | python3 -c "$_py_json" "$OVERALL" "$CHECK_ONLY" "$PASS_COUNT" "$WARN_COUNT" "$FAIL_COUNT" "$SKIP_COUNT" "$INFO_COUNT" "${EXPANDED_SCOPES[*]}"
else
  printf '| Check | Status | Details |\n'
  printf '|---|---|---|\n'
  for ((i = 0; i < ${#CHECK_IDS[@]}; i++)); do
    detail="${CHECK_DETAILS[$i]}"
    [[ -n "${CHECK_FIXES[$i]}" ]] && detail="${detail} — Fix: ${CHECK_FIXES[$i]}"
    printf '| %s (%s) | %s | %s |\n' "${CHECK_NAMES[$i]}" "${CHECK_IDS[$i]}" "${CHECK_STATUSES[$i]}" "$detail"
  done
  printf '\nSummary: %s (pass=%d warn=%d fail=%d skip=%d info=%d; scopes=%s; check_only=%s)\n' \
    "$OVERALL" "$PASS_COUNT" "$WARN_COUNT" "$FAIL_COUNT" "$SKIP_COUNT" "$INFO_COUNT" "${EXPANDED_SCOPES[*]}" "$CHECK_ONLY"
fi

[[ "$FAIL_COUNT" -eq 0 ]] && exit 0 || exit 1
