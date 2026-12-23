#!/usr/bin/env bash
# routing-b5-shadow-report.sh — Analyze Track B5 (local model) shadow routing logs.
# Shows would-route-locally count, ineligible count, unavailable count, and enforce readiness.
#
# Usage: bash routing-b5-shadow-report.sh [--days N | --tasks | --receipts]
#   A bare number is also read as the day count. --json is accepted but the
#   report is text only.

set -euo pipefail

# Explicit offline replay. Never scan session logs or contact a backend here.
if [[ $# == 1 && "$1" == --receipts ]]; then
  exec python3 "$(dirname "${BASH_SOURCE[0]}")/clavain_selector/b5_shadow.py" --shadow --receipts
fi
if [[ $# == 1 && "$1" == --tasks ]]; then
  exec python3 "$(dirname "${BASH_SOURCE[0]}")/clavain_selector/b5_shadow.py" --shadow
fi

DAYS=7
while [[ $# -gt 0 ]]; do
  case "$1" in
    --days)
      [[ "${2:-}" =~ ^[0-9]+$ ]] || { echo "ERROR: --days needs a whole number" >&2; exit 2; }
      DAYS="$2"
      shift 2
      ;;
    --days=*)
      [[ "${1#--days=}" =~ ^[0-9]+$ ]] || { echo "ERROR: --days needs a whole number" >&2; exit 2; }
      DAYS="${1#--days=}"
      shift
      ;;
    --json)
      # Accepted for compatibility; the report is text only.
      shift
      ;;
    *)
      # A bare number is the older positional form of --days.
      [[ "$1" =~ ^[0-9]+$ ]] || { echo "ERROR: unknown argument: $1" >&2; exit 2; }
      DAYS="$1"
      shift
      ;;
  esac
done

echo "=== Track B5 Local Model Routing Shadow Report ==="
echo "Period: last ${DAYS} days"
echo ""

# Search for [B5-shadow] lines
SHADOW_LINES=""
if command -v cass >/dev/null 2>&1; then
  SHADOW_LINES=$(cass search "B5-shadow" --robot --limit 500 --mode hybrid --since "${DAYS}d" 2>/dev/null | grep -o '\[B5-shadow\].*' || true)
fi

# Fallback: grep interstat session logs
if [[ -z "$SHADOW_LINES" ]]; then
  SHADOW_LINES=$(find /tmp -maxdepth 1 -name 'interstat-*' -mtime "-${DAYS}" -exec grep -h '\[B5-shadow\]' {} + 2>/dev/null || true)
fi

if [[ -z "$SHADOW_LINES" ]]; then
  echo "No [B5-shadow] log lines found in the last ${DAYS} days."
  echo ""
  echo "This means either:"
  echo "  1. B5 shadow mode is not active (mode=off in routing.yaml)"
  echo "  2. interfer server has not been running during sessions"
  echo "  3. No complexity-routed tasks have been dispatched"
  echo ""
  echo "Readiness verdict: NOT READY (no shadow data)"
  exit 0
fi

# Parse shadow lines
echo "--- Event Distribution ---"
TOTAL=$(echo "$SHADOW_LINES" | wc -l | tr -d ' ')
# grep -c prints 0 itself when nothing matches (and exits 1), so only the
# exit status needs absorbing.
WOULD_ROUTE=$(echo "$SHADOW_LINES" | grep -c 'would route locally' || true)
INELIGIBLE=$(echo "$SHADOW_LINES" | grep -c 'ineligible' || true)
UNAVAILABLE=$(echo "$SHADOW_LINES" | grep -c 'unavailable' || true)

echo "  Total events:      $TOTAL"
echo "  Would route local: $WOULD_ROUTE"
echo "  Ineligible:        $INELIGIBLE (safety floor agents)"
echo "  Unavailable:       $UNAVAILABLE (interfer down)"
echo ""

echo "--- Would-Route-Locally Breakdown ---"
WOULD_ROUTE_BREAKDOWN=$(printf '%s\n' "$SHADOW_LINES" | awk '
  /would route locally/ {
    n = split($0, parts, "→ ")
    for (i = 2; i <= n; i++) {
      val = parts[i]
      sub(/ .*/, "", val)
      if (val != "") print val
    }
  }
' | sort | uniq -c | sort -rn)
if [[ -n "$WOULD_ROUTE_BREAKDOWN" ]]; then
  printf '%s\n' "$WOULD_ROUTE_BREAKDOWN"
else
  echo "  (none)"
fi
echo ""

echo "--- Per-Complexity Tier ---"
TIER_BREAKDOWN=$(printf '%s\n' "$SHADOW_LINES" | awk '
  {
    rest = $0
    while (match(rest, /complexity=C[0-9]/)) {
      print substr(rest, RSTART + 11, RLENGTH - 11)
      rest = substr(rest, RSTART + RLENGTH)
    }
  }
' | sort | uniq -c | sort -rn)
if [[ -n "$TIER_BREAKDOWN" ]]; then
  printf '%s\n' "$TIER_BREAKDOWN"
else
  echo "  (no tier data)"
fi
echo ""

echo "--- Ineligible Agents ---"
INELIGIBLE_BREAKDOWN=$(printf '%s\n' "$SHADOW_LINES" | awk '
  /ineligible/ {
    rest = $0
    while (match(rest, /ineligible: [^ ]+/)) {
      print substr(rest, RSTART + 12, RLENGTH - 12)
      rest = substr(rest, RSTART + RLENGTH)
    }
  }
' | sort | uniq -c | sort -rn)
if [[ -n "$INELIGIBLE_BREAKDOWN" ]]; then
  printf '%s\n' "$INELIGIBLE_BREAKDOWN"
else
  echo "  (none)"
fi
echo ""

# Readiness verdict
echo "--- Enforce Readiness ---"
if [[ "$WOULD_ROUTE" -gt 0 && "$UNAVAILABLE" -eq 0 ]]; then
  echo "  Verdict: READY TO ENFORCE"
  echo "  $WOULD_ROUTE tasks would route locally, interfer was always available."
elif [[ "$WOULD_ROUTE" -gt 0 && "$UNAVAILABLE" -gt 0 ]]; then
  AVAIL_PCT=$(( (TOTAL - UNAVAILABLE) * 100 / TOTAL ))
  echo "  Verdict: CAUTION — interfer availability ${AVAIL_PCT}%"
  echo "  $UNAVAILABLE events found interfer unavailable. Start the server before enforcing."
else
  echo "  Verdict: NOT READY — no eligible tasks routed locally"
  echo "  All $TOTAL events were ineligible or unavailable."
fi
