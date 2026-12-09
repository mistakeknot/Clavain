#!/usr/bin/env bash
# Confined Neon review runner for --role cross-lab-review.
# Runs the operator-pinned neon-executor review <checkout> <prompt-file> <fresh-out-dir> --effort xhigh
# with no write-capable flags, and copies <out-dir>/review.md to -o OUTPUT (mode 0600).

# Account-database home of the effective user. Never taken from $HOME, which
# the caller controls.
_neon_operator_home() {
  /usr/bin/python3 -I -c 'import os, pwd; print(pwd.getpwuid(os.geteuid()).pw_dir)' 2>/dev/null
}

# True when $1 is a regular executable that only root or the current user can
# change, reached through directories that only root or the current user can
# change. Every ancestor of the path, and of the path after resolving symlinks,
# is checked. A directory writable by others is refused unless it is sticky.
# Group write is accepted only when the group has no other members.
_neon_trusted_executable() {
  /usr/bin/python3 -I - "$1" <<'PY' 2>/dev/null
import grp, os, pwd, stat, sys

me = os.geteuid()
me_name = pwd.getpwuid(me).pw_name
owners = {0, me}


def private_group(gid):
    if gid != os.getegid():
        return False
    try:
        members = grp.getgrgid(gid).gr_mem
    except KeyError:
        return False
    return all(m == me_name for m in members) and all(
        account.pw_name == me_name for account in pwd.getpwall() if account.pw_gid == gid
    )


def writable_by_others(st, directory):
    if st.st_mode & 0o002:
        return not (directory and st.st_mode & stat.S_ISVTX)
    if st.st_mode & 0o020:
        return not private_group(st.st_gid)
    return False


def dir_ok(path):
    st = os.stat(path)
    return (
        stat.S_ISDIR(st.st_mode)
        and st.st_uid in owners
        and not writable_by_others(st, True)
    )


def chain_ok(path):
    parts = [p for p in path.split("/") if p]
    cur = "/"
    if not dir_ok(cur):
        return False
    for part in parts[:-1]:
        cur = os.path.join(cur, part)
        lst = os.lstat(cur)
        if stat.S_ISLNK(lst.st_mode):
            if lst.st_uid not in owners:
                return False
            continue
        if not dir_ok(cur):
            return False
    last = os.path.join(cur, parts[-1]) if parts else cur
    if os.path.islink(last) and os.lstat(last).st_uid not in owners:
        return False
    return True


try:
    lexical = os.path.abspath(sys.argv[1])
    real = os.path.realpath(sys.argv[1])
    st = os.stat(real)
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        sys.exit(1)
    if st.st_uid not in owners or writable_by_others(st, False):
        sys.exit(1)
    if not (chain_ok(lexical) and chain_ok(real)):
        sys.exit(1)
    # the real file's own directories, including the resolved parent
    parent = os.path.dirname(real)
    cur = "/"
    for part in [p for p in parent.split("/") if p]:
        cur = os.path.join(cur, part)
        if not dir_ok(cur):
            sys.exit(1)
except OSError:
    sys.exit(1)
sys.exit(0)
PY
}

_neon_operator_path() {
  local home
  home="$(_neon_operator_home)" || return 1
  [[ "$home" == /* ]] || return 1
  printf '%s/.local/bin/%s\n' "$home" "$1"
}

_neon_executor_path() { # NEON-EXECUTOR-PIN
  _neon_operator_path neon-executor
}

_neon_git() {
  /usr/bin/env -i PATH=/usr/bin:/bin GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    GIT_ATTR_NOSYSTEM=1 GIT_NO_REPLACE_OBJECTS=1 GIT_TERMINAL_PROMPT=0 \
    GIT_OPTIONAL_LOCKS=0 GIT_ALLOW_PROTOCOL=file /usr/bin/git \
    -c core.hooksPath=/dev/null -c core.fsmonitor=false "$@"
}

# dispatch.sh sources only the shared path and Git helpers.
[[ "${BASH_SOURCE[0]}" == "$0" ]] || return 0
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

CHECKOUT=""
OUTPUT=""
PROMPT_FILE=""
OUT_DIR=""
EFFORT="xhigh"
OWN_PROMPT_FILE=""
OWN_OUT_DIR=""
STAGED=""
EXPECT_HEAD=""
OWN_PIN_DIR=""

_neon_review_cleanup() {
  if [[ -n "$OWN_PIN_DIR" ]]; then
    rm -rf -- "$OWN_PIN_DIR" 2>/dev/null || true
  fi
  if [[ -n "$STAGED" ]]; then
    rm -f -- "$STAGED" 2>/dev/null || true
  fi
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
    --expect-head)
      require_arg "$1" "${2:-}"
      EXPECT_HEAD="$2"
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

if [[ -n "$EXPECT_HEAD" && ! "$EXPECT_HEAD" =~ ^([0-9a-f]{40}|[0-9a-f]{64})$ ]]; then
  echo "Error: neon-review: --expect-head must be a full lowercase commit id" >&2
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

if [[ "$(_neon_git -C "$CHECKOUT" rev-parse --is-inside-work-tree 2>/dev/null || true)" != "true" ]]; then
  echo "Error: neon-review: workdir is not a git checkout: $CHECKOUT" >&2
  exit 1
fi
if [[ -z "$EXPECT_HEAD" ]]; then
  echo "Error: neon-review: --expect-head is required" >&2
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
# Validate the destination before any spend or write: an existing non-regular
# file or a missing/symlinked parent is refused here, and a private staging file
# beside the destination proves it is writable. The review is published only by
# the final rename; nothing touches $OUTPUT until then.
OUTPUT_PARENT="$(dirname -- "$OUTPUT")"
if [[ ! -d "$OUTPUT_PARENT" || -L "$OUTPUT_PARENT" ]]; then
  echo "Error: neon-review: output parent must be an existing non-symlink directory: $OUTPUT_PARENT" >&2
  exit 1
fi
if [[ -e "$OUTPUT" && ! -f "$OUTPUT" ]]; then
  echo "Error: neon-review: output path exists and is not a regular file: $OUTPUT" >&2
  exit 1
fi
STAGED="$(umask 077; mktemp "$OUTPUT_PARENT/.neon-review-stage.XXXXXX")" || {
  STAGED=""
  echo "Error: neon-review: cannot stage output beside $OUTPUT" >&2
  exit 1
}

if [[ -n "$PROMPT_FILE" ]]; then
  if [[ ! -f "$PROMPT_FILE" || -L "$PROMPT_FILE" || ! -r "$PROMPT_FILE" ]]; then
    echo "Error: neon-review: prompt file must be a readable regular file: $PROMPT_FILE" >&2
    exit 1
  fi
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

EXECUTOR="$(_neon_executor_path)" || exit 127
if ! _neon_trusted_executable "$EXECUTOR"; then
  echo "Error: neon-review: operator-pinned executor is missing or untrusted" >&2
  exit 127
fi

# The executor reviews whatever HEAD its source path has when it clones. Hand it
# a private snapshot instead of the live checkout, taken at the expected commit
# and verified to be that commit, so the review cannot be made against a commit
# that changed after the caller checked it.
OWN_PIN_DIR="$(umask 077; mktemp -d "${TMPDIR:-/tmp}/clavain-neon-pin.XXXXXX")"
PIN_REPO="$OWN_PIN_DIR/repo"
objects="$(_neon_git -C "$CHECKOUT" rev-parse --path-format=absolute --git-path objects)"
fetched="$(_neon_git -C "$CHECKOUT" rev-parse --verify 'HEAD^{commit}')"
if [[ "$fetched" != "$EXPECT_HEAD" ]]; then
  echo "Error: neon-review: checkout HEAD ($fetched) is not the expected commit ($EXPECT_HEAD)" >&2
  exit 1
fi
if [[ ! -d "$objects" || "$objects" == *$'\n'* ]] \
   || ! _neon_git init --quiet --template= -- "$PIN_REPO" \
   || ! printf '%s\n' "$objects" > "$PIN_REPO/.git/objects/info/alternates"; then
  echo "Error: neon-review: could not open a private repository for the snapshot" >&2
  exit 1
fi
if ! _neon_git -C "$PIN_REPO" checkout -q --detach "$EXPECT_HEAD" >/dev/null 2>&1 \
   || [[ "$(_neon_git -C "$PIN_REPO" rev-parse HEAD 2>/dev/null || true)" != "$EXPECT_HEAD" ]]; then
  echo "Error: neon-review: pinned snapshot is not at the expected commit" >&2
  exit 1
fi

rc=0
operator_home="$(_neon_operator_home)"
# Keep only BB's owning-thread identity and use the operator's state and binaries.
# In particular caller PATH, XDG_STATE_HOME, NEON_SEAT and BB_CLI cannot change admission.
/usr/bin/env -i HOME="$operator_home" PATH="$operator_home/.local/bin:/usr/local/bin:/usr/bin:/bin" \
  LANG=C.UTF-8 BB_THREAD_ID="${BB_THREAD_ID:-}" BB_PROJECT_ID="${BB_PROJECT_ID:-}" \
  "$EXECUTOR" review "$PIN_REPO" "$PROMPT_FILE" "$OUT_DIR" --effort xhigh < /dev/null >&2 || rc=$?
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

# The review is copied into the private staging file created above and
# published with one rename, so the destination never holds partial or
# wider-mode content.
cat -- "$REVIEW_MD" > "$STAGED" || {
  echo "Error: neon-review: failed to copy $REVIEW_MD to staging file" >&2
  exit 1
}
chmod 0600 -- "$STAGED" || {
  echo "Error: neon-review: failed to set mode 0600 on staged output" >&2
  exit 1
}
mv -fT -- "$STAGED" "$OUTPUT" || {
  echo "Error: neon-review: failed to publish review to $OUTPUT" >&2
  exit 1
}
STAGED=""
