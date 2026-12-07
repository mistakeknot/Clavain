#!/usr/bin/env bash
# Confined Neon review runner for --role cross-lab-review.
# Runs ${CLAVAIN_NEON_EXECUTOR:-neon-executor} review <checkout> <prompt-file> <fresh-out-dir> --effort xhigh
# with no write-capable flags, and copies <out-dir>/review.md to -o OUTPUT (mode 0600).

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CHECKOUT=""
OUTPUT=""
PROMPT_FILE=""
OUT_DIR=""
EFFORT="xhigh"
OWN_PROMPT_FILE=""
OWN_OUT_DIR=""

_neon_review_cleanup() {
  if [[ -n "$OWN_PROMPT_FILE" ]]; then
    rm -f -- "$OWN_PROMPT_FILE" 2>/dev/null || true
  fi
  if [[ -n "$OWN_OUT_DIR" ]]; then
    rm -rf -- "$OWN_OUT_DIR" 2>/dev/null || true
  fi
}
trap '_neon_review_cleanup' EXIT

require_arg() {
  if [[ $# -lt 2 || -z "${2:-}" ]]; then
    echo "Error: neon-review: $1 requires a value" >&2
    exit 1
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    -C|--checkout)
      require_arg "$1" "${2:-}"
      CHECKOUT="$2"
      shift 2
      ;;
    -o|--output)
      require_arg "$1" "${2:-}"
      OUTPUT="$2"
      shift 2
      ;;
    --prompt-file)
      require_arg "$1" "${2:-}"
      PROMPT_FILE="$2"
      shift 2
      ;;
    --out-dir)
      require_arg "$1" "${2:-}"
      OUT_DIR="$2"
      shift 2
      ;;
    --effort)
      require_arg "$1" "${2:-}"
      EFFORT="$2"
      shift 2
      ;;
    --review-scratch)
      echo "Error: neon-review: --review-scratch is refused (confined Neon reviews are strictly read-only)" >&2
      exit 1
      ;;
    *)
      echo "Error: neon-review: unsupported argument '$1'" >&2
      exit 1
      ;;
  esac
done

if [[ "${REVIEW_SCRATCH:-false}" == true ]]; then
  echo "Error: neon-review: --review-scratch is refused (confined Neon reviews are strictly read-only)" >&2
  exit 1
fi

if [[ "$EFFORT" != "xhigh" ]]; then
  echo "Error: neon-review: unsupported effort '$EFFORT' (only xhigh is supported)" >&2
  exit 1
fi

if [[ -z "$CHECKOUT" || ! -d "$CHECKOUT" ]]; then
  echo "Error: neon-review: workdir is missing or not a directory: ${CHECKOUT:-<none>}" >&2
  exit 1
fi

if [[ "$(GIT_TERMINAL_PROMPT=0 git -C "$CHECKOUT" rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]]; then
  echo "Error: neon-review: workdir is not a git checkout: $CHECKOUT" >&2
  exit 1
fi

if [[ -z "$OUTPUT" ]]; then
  echo "Error: neon-review: -o/--output is required" >&2
  exit 1
fi
if [[ -L "$OUTPUT" ]]; then
  echo "Error: neon-review: refusing symlink output path: $OUTPUT" >&2
  exit 1
fi

if [[ -n "$PROMPT_FILE" ]]; then
  if [[ ! -f "$PROMPT_FILE" || -L "$PROMPT_FILE" || ! -r "$PROMPT_FILE" ]]; then
    echo "Error: neon-review: prompt file must be a readable regular file: $PROMPT_FILE" >&2
    exit 1
  fi
  chmod 0600 -- "$PROMPT_FILE" 2>/dev/null || true
else
  raw_prompt="$(cat)"
  if [[ -z "$raw_prompt" ]]; then
    echo "Error: neon-review: empty prompt on stdin" >&2
    exit 1
  fi
  if [[ -r "$SCRIPT_DIR/review-role-preamble.md" ]]; then
    review_preamble="$(cat "$SCRIPT_DIR/review-role-preamble.md")"
    if ! grep -Fxq -- "$review_preamble" <<< "$raw_prompt"; then
      raw_prompt="${review_preamble}"$'\n\n'"${raw_prompt}"
    fi
  fi
  OWN_PROMPT_FILE="$(umask 077; mktemp "${TMPDIR:-/tmp}/clavain-neon-prompt.XXXXXX")"
  printf '%s' "$raw_prompt" > "$OWN_PROMPT_FILE"
  PROMPT_FILE="$OWN_PROMPT_FILE"
fi

# neon-executor creates the evidence directory itself (mode 0700) and refuses a
# path that already exists, so --out-dir names a NEW path under an existing,
# non-symlink parent. Without --out-dir the wrapper makes a private parent and
# uses a fresh child of it.
if [[ -n "$OUT_DIR" ]]; then
  OUT_PARENT="$(dirname -- "$OUT_DIR")"
  if [[ -e "$OUT_DIR" || -L "$OUT_DIR" ]]; then
    echo "Error: neon-review: --out-dir must be a new path (neon-executor creates it): $OUT_DIR" >&2
    exit 1
  fi
  if [[ ! -d "$OUT_PARENT" || -L "$OUT_PARENT" ]]; then
    echo "Error: neon-review: --out-dir parent must be an existing non-symlink directory: $OUT_PARENT" >&2
    exit 1
  fi
else
  OWN_OUT_DIR="$(umask 077; mktemp -d "${TMPDIR:-/tmp}/clavain-neon-out.XXXXXX")"
  OUT_DIR="$OWN_OUT_DIR/run"
fi

EXECUTOR="${CLAVAIN_NEON_EXECUTOR:-neon-executor}"
if ! command -v "$EXECUTOR" >/dev/null 2>&1; then
  echo "Error: neon-review: executor binary not found: $EXECUTOR" >&2
  exit 127
fi

rc=0
"$EXECUTOR" review "$CHECKOUT" "$PROMPT_FILE" "$OUT_DIR" --effort xhigh < /dev/null >&2 || rc=$?
if [[ "$rc" -ne 0 ]]; then
  exit "$rc"
fi

REVIEW_MD="$OUT_DIR/review.md"
if [[ ! -f "$REVIEW_MD" || -L "$REVIEW_MD" ]]; then
  echo "Error: neon-review: executor exited 0 without producing regular file $REVIEW_MD" >&2
  exit 1
fi
if [[ ! -s "$REVIEW_MD" ]]; then
  echo "Error: neon-review: executor produced an empty $REVIEW_MD" >&2
  exit 1
fi

# Stage the review privately beside the destination and publish it with one
# rename, so the destination never holds partial or wider-mode content.
STAGED=""
trap '_neon_review_cleanup; [[ -z "$STAGED" ]] || rm -f -- "$STAGED" 2>/dev/null || true' EXIT
STAGED="$(umask 077; mktemp "$(dirname -- "$OUTPUT")/.neon-review-stage.XXXXXX")" || {
  echo "Error: neon-review: cannot stage output beside $OUTPUT" >&2
  exit 1
}
cat -- "$REVIEW_MD" > "$STAGED" || {
  echo "Error: neon-review: failed to copy $REVIEW_MD to staging file" >&2
  exit 1
}
chmod 0600 -- "$STAGED" || {
  echo "Error: neon-review: failed to set mode 0600 on staged output" >&2
  exit 1
}
mv -f -- "$STAGED" "$OUTPUT" || {
  echo "Error: neon-review: failed to publish review to $OUTPUT" >&2
  exit 1
}
STAGED=""
