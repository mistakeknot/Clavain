#!/usr/bin/env bash
# lib-truncate.sh — Output truncation utilities
#
# Provides 40/60 head/tail truncation for command output.
# When output exceeds a limit, keeps first 40% (error messages appear early)
# and last 60% (most recent/relevant output).
#
# Usage:
#   source lib-truncate.sh
#   truncated=$(echo "$long_output" | truncate_head_tail 50000)
#   truncated_lines=$(echo "$long_output" | truncate_head_tail_lines 200)
#   preview=$(some_command 2>&1 | spill_head_tail_lines 150 8192)

# truncate_head_tail MAX_CHARS
# Reads stdin, truncates to MAX_CHARS using 40/60 head/tail split.
# If input is within limit, passes through unchanged.
truncate_head_tail() {
    local max_chars="${1:-50000}"
    local input
    input=$(cat)

    local len=${#input}
    if (( len <= max_chars )); then
        printf '%s' "$input"
        return 0
    fi

    local head_chars=$(( max_chars * 2 / 5 ))  # 40%
    local tail_chars=$(( max_chars - head_chars ))  # 60%
    local omitted=$(( len - head_chars - tail_chars ))

    printf '%s' "${input:0:$head_chars}"
    printf '\n\n... [OUTPUT TRUNCATED — %d chars omitted out of %d total] ...\n\n' "$omitted" "$len"
    printf '%s' "${input: -$tail_chars}"
}

# truncate_head_tail_lines MAX_LINES
# Reads stdin, truncates to MAX_LINES using 40/60 head/tail split by line count.
truncate_head_tail_lines() {
    local max_lines="${1:-200}"
    local input
    input=$(cat)

    local total_lines
    total_lines=$(echo "$input" | wc -l)

    if (( total_lines <= max_lines )); then
        printf '%s' "$input"
        return 0
    fi

    local head_lines=$(( max_lines * 2 / 5 ))  # 40%
    local tail_lines=$(( max_lines - head_lines ))  # 60%
    local omitted=$(( total_lines - head_lines - tail_lines ))

    echo "$input" | head -n "$head_lines"
    printf '\n... [%d lines omitted out of %d total] ...\n\n' "$omitted" "$total_lines"
    echo "$input" | tail -n "$tail_lines"
}

# _clv_spill_without_scratch MAX_LINES MAX_BYTES
# Fallback for spill_head_tail_lines when there is nowhere to buffer stdin.
# Shell variables cannot hold NUL bytes, so this needs python3. It keeps at most
# about MAX_BYTES from each end of the stream. Unlike the main path, the output
# never exceeds MAX_BYTES, even if that cuts the notice short.
_clv_spill_without_scratch() {
    if ! command -v python3 >/dev/null 2>&1; then
        printf 'spill_head_tail_lines: no scratch space and no python3; output discarded\n' >&2
        cat >/dev/null  # so that the producer is not killed by SIGPIPE
        return 1
    fi
    python3 -I -c '
import sys

max_lines, max_bytes = int(sys.argv[1]), int(sys.argv[2])
head, tail = bytearray(), bytearray()
total = newlines = 0
last = b""
while True:
    chunk = sys.stdin.buffer.read(65536)
    if not chunk:
        break
    total += len(chunk)
    newlines += chunk.count(b"\n")
    last = chunk[-1:]
    if len(head) <= max_bytes:
        head += chunk[:max_bytes + 1 - len(head)]
    tail += chunk
    del tail[:-max_bytes]

def count(data):
    return data.count(b"\n") + (len(data) > 0 and not data.endswith(b"\n"))

lines = newlines + (total > 0 and last != b"\n")
if lines <= max_lines and total <= max_bytes:
    sys.stdout.buffer.write(head)
    sys.exit()

notice = b"[full output not saved: scratch unavailable] total %d lines, %d bytes; omitted %d lines, %d bytes\n"
budget = max(max_bytes - len(notice % (lines, total, lines, total)) - 1, 0)
head_budget = budget * 2 // 5
tail_budget = budget - head_budget
first, rest = head, tail
if lines > max_lines:
    head_lines = max_lines * 2 // 5
    end = 0
    for _ in range(head_lines):
        newline = head.find(b"\n", end)
        if newline < 0:
            end = len(head)
            break
        end = newline + 1
    first = head[:end]
    position = len(tail) - 1 if tail.endswith(b"\n") else len(tail)
    for _ in range(max_lines - head_lines):
        position = tail.rfind(b"\n", 0, position)
        if position < 0:
            break
    rest = tail[position + 1:]
first = first[:head_budget]
rest = rest[max(len(rest) - tail_budget, 0):]

omitted_lines = max(lines - count(first) - count(rest), 0)
notice %= (lines, total, omitted_lines, total - len(first) - len(rest))
if first and not first.endswith(b"\n"):
    first += b"\n"
sys.stdout.buffer.write((first + notice + rest)[:max_bytes])
' "$1" "$2"
}

# spill_head_tail_lines [MAX_LINES] [MAX_BYTES] [SPILL_DIR]
# Like truncate_head_tail_lines, but saves the full input to a 0600 file before
# cutting it. Within both limits, stdin passes through byte for byte and no file
# is left behind. Over either limit, prints a 40/60 head/tail preview around a
# pointer line that names the spill file. The whole output stays within
# MAX_BYTES unless MAX_BYTES is too small to hold the pointer line itself.
#
# Defaults: MAX_LINES=150, MAX_BYTES=8192 (invalid values fall back to these),
# SPILL_DIR=${CLAVAIN_SPILL_DIR:-${CLAUDE_CODE_TMPDIR:-/tmp}/clavain-spill}.
# If SPILL_DIR cannot be used safely (a symlink, not ours, sticky, unwritable),
# the preview is still printed and says that the full output was not saved.
# If no temporary work dir can be made, python3 applies the same limits in
# memory and nothing is saved; without python3 the call fails with status 1.
#
# The body is a subshell so that its trap, umask, locale and cd do not leak.
spill_head_tail_lines() (
    set +e +C +o pipefail
    export LC_ALL=C  # count and cut by bytes
    umask 077

    # Every name is prefixed: a caller's readonly variable is inherited here,
    # and "local" cannot shadow it.
    local _clv_spill_max_lines _clv_spill_max_bytes _clv_spill_spill_dir
    local _clv_spill_work _clv_spill_input _clv_spill_pending=""
    local _clv_spill_total_bytes _clv_spill_total_lines
    local _clv_spill_saved="" _clv_spill_reason="" _clv_spill_name _clv_spill_where
    local _clv_spill_format _clv_spill_pointer _clv_spill_budget
    local _clv_spill_head_budget _clv_spill_tail_budget
    local _clv_spill_head_lines _clv_spill_tail_lines
    local _clv_spill_shown_lines _clv_spill_omitted_lines _clv_spill_omitted_bytes

    _clv_spill_max_lines="${1:-150}"
    _clv_spill_max_bytes="${2:-8192}"
    _clv_spill_spill_dir="${3:-${CLAVAIN_SPILL_DIR:-${CLAUDE_CODE_TMPDIR:-/tmp}/clavain-spill}}"
    [[ "$_clv_spill_max_lines" =~ ^[1-9][0-9]{0,8}$ ]] || _clv_spill_max_lines=150
    [[ "$_clv_spill_max_bytes" =~ ^[1-9][0-9]{0,8}$ ]] || _clv_spill_max_bytes=8192

    # Buffer on disk: a shell variable would drop NULs and trailing newlines.
    if ! _clv_spill_work=$(mktemp -d "${TMPDIR:-/tmp}/clavain-spill-work.XXXXXX" 2>/dev/null); then
        _clv_spill_without_scratch "$_clv_spill_max_lines" "$_clv_spill_max_bytes"
        return
    fi
    [[ "$_clv_spill_work" == /* ]] || _clv_spill_work="$PWD/$_clv_spill_work"
    # _clv_spill_pending is the unpublished spill file, relative to the spill dir.
    trap 'rm -rf -- "$_clv_spill_work"; [[ -z "$_clv_spill_pending" ]] || rm -f -- "$_clv_spill_pending"' EXIT
    trap 'exit 129' HUP
    trap 'exit 130' INT
    trap 'exit 143' TERM
    _clv_spill_input="$_clv_spill_work/input"
    if ! cat > "$_clv_spill_input"; then
        printf 'spill_head_tail_lines: could not buffer all of stdin\n' >&2
        head -c "$_clv_spill_max_bytes" "$_clv_spill_input"
        return 1
    fi

    _clv_spill_total_bytes=$(( $(wc -c < "$_clv_spill_input") ))
    _clv_spill_total_lines=$(( $(awk 'END { print NR }' < "$_clv_spill_input") ))
    if (( _clv_spill_total_lines <= _clv_spill_max_lines && _clv_spill_total_bytes <= _clv_spill_max_bytes )); then
        cat "$_clv_spill_input"
        return
    fi

    # "link/" and "link/." would get past the -L test, so strip those first.
    while [[ "$_clv_spill_spill_dir" == ?*/ || "$_clv_spill_spill_dir" == ?*/. ]]; do
        _clv_spill_spill_dir="${_clv_spill_spill_dir%/*}"
    done
    [[ "$_clv_spill_spill_dir" == /* ]] || _clv_spill_spill_dir="$PWD/$_clv_spill_spill_dir"

    if [[ -L "$_clv_spill_spill_dir" ]]; then
        _clv_spill_reason="spill dir is a symlink"
    elif [[ "$_clv_spill_spill_dir" == */.. ]]; then
        _clv_spill_reason="spill dir ends in .."
    elif ! mkdir -p -- "$_clv_spill_spill_dir" 2>/dev/null; then  # umask 077 => 0700
        _clv_spill_reason="cannot create spill dir"
    elif ! cd -P -- "$_clv_spill_spill_dir" 2>/dev/null; then
        _clv_spill_reason="cannot enter spill dir"
    # Everything below acts on ".", so a later swap of the path cannot redirect it.
    elif [[ -L "$_clv_spill_spill_dir" || ! . -ef "$_clv_spill_spill_dir" ]]; then
        _clv_spill_reason="spill dir changed while opening it"
    elif [[ ! -O . || -k . || . -ef / ]]; then
        _clv_spill_reason="spill dir is shared or not owned by this user"
    elif ! chmod 700 . 2>/dev/null; then
        _clv_spill_reason="cannot make spill dir private"
    elif ! _clv_spill_pending=$(mktemp "./spill-$(date -u +%Y%m%dT%H%M%SZ)-${BASHPID:-$$}-XXXXXX" 2>/dev/null); then
        _clv_spill_reason="cannot create spill file"
    else
        # Add .log after mktemp: BSD mktemp only expands trailing X's.
        _clv_spill_name="${_clv_spill_pending#./}.log"
        if cat "$_clv_spill_input" > "$_clv_spill_pending" 2>/dev/null &&
            chmod 600 "$_clv_spill_pending" &&
            mv -f -- "$_clv_spill_pending" "./$_clv_spill_name"; then
            _clv_spill_pending=""
            _clv_spill_saved="$_clv_spill_spill_dir/$_clv_spill_name"
        else
            rm -f -- "$_clv_spill_pending"
            _clv_spill_pending=""
            _clv_spill_reason="cannot write spill file"
        fi
    fi

    if [[ -n "$_clv_spill_saved" ]]; then
        _clv_spill_where="full output: $_clv_spill_saved"
    else
        _clv_spill_where="full output NOT saved: $_clv_spill_reason"
    fi
    _clv_spill_format='... [spill: total %d lines, %d bytes; omitted %d lines, %d bytes; %s] ...'
    # Reserve room for the pointer (at its widest) and two newlines.
    # shellcheck disable=SC2059
    printf -v _clv_spill_pointer "$_clv_spill_format" "$_clv_spill_total_lines" "$_clv_spill_total_bytes" "$_clv_spill_total_lines" "$_clv_spill_total_bytes" "$_clv_spill_where"
    _clv_spill_budget=$(( _clv_spill_max_bytes - ${#_clv_spill_pointer} - 2 ))
    (( _clv_spill_budget > 0 )) || _clv_spill_budget=0
    _clv_spill_head_budget=$(( _clv_spill_budget * 2 / 5 ))  # 40%
    _clv_spill_tail_budget=$(( _clv_spill_budget - _clv_spill_head_budget ))  # 60%

    : > "$_clv_spill_work/head"
    : > "$_clv_spill_work/tail"
    if (( _clv_spill_total_lines > _clv_spill_max_lines )); then
        _clv_spill_head_lines=$(( _clv_spill_max_lines * 2 / 5 ))
        _clv_spill_tail_lines=$(( _clv_spill_max_lines - _clv_spill_head_lines ))
        if (( _clv_spill_head_lines > 0 && _clv_spill_head_budget > 0 )); then
            head -n "$_clv_spill_head_lines" "$_clv_spill_input" | head -c "$_clv_spill_head_budget" > "$_clv_spill_work/head"
        fi
        if (( _clv_spill_tail_budget > 0 )); then
            tail -n "$_clv_spill_tail_lines" "$_clv_spill_input" | tail -c "$_clv_spill_tail_budget" > "$_clv_spill_work/tail"
        fi
    else
        # Only the byte limit is exceeded (e.g. one minified line): cut by bytes.
        # total_bytes > max_bytes > budget, so head and tail cannot overlap.
        if (( _clv_spill_head_budget > 0 )); then head -c "$_clv_spill_head_budget" "$_clv_spill_input" > "$_clv_spill_work/head"; fi
        if (( _clv_spill_tail_budget > 0 )); then tail -c "$_clv_spill_tail_budget" "$_clv_spill_input" > "$_clv_spill_work/tail"; fi
    fi

    _clv_spill_shown_lines=$(( $(awk 'END { print NR }' < "$_clv_spill_work/head") + $(awk 'END { print NR }' < "$_clv_spill_work/tail") ))
    _clv_spill_omitted_lines=$(( _clv_spill_total_lines > _clv_spill_shown_lines ? _clv_spill_total_lines - _clv_spill_shown_lines : 0 ))
    _clv_spill_omitted_bytes=$(( _clv_spill_total_bytes - $(wc -c < "$_clv_spill_work/head") - $(wc -c < "$_clv_spill_work/tail") ))

    if [[ -s "$_clv_spill_work/head" ]]; then
        cat "$_clv_spill_work/head"
        (( $(tail -c 1 "$_clv_spill_work/head" | wc -l) )) || printf '\n'
    fi
    # shellcheck disable=SC2059
    printf "$_clv_spill_format\n" "$_clv_spill_total_lines" "$_clv_spill_total_bytes" "$_clv_spill_omitted_lines" "$_clv_spill_omitted_bytes" "$_clv_spill_where"
    cat "$_clv_spill_work/tail"
)
