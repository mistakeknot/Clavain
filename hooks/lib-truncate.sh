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
#
# The body is a subshell so that its trap, umask, locale and cd do not leak.
spill_head_tail_lines() (
    set +e +C +o pipefail
    export LC_ALL=C  # count and cut by bytes
    umask 077

    max_lines="${1:-150}"
    max_bytes="${2:-8192}"
    spill_dir="${3:-${CLAVAIN_SPILL_DIR:-${CLAUDE_CODE_TMPDIR:-/tmp}/clavain-spill}}"
    [[ "$max_lines" =~ ^[1-9][0-9]{0,8}$ ]] || max_lines=150
    [[ "$max_bytes" =~ ^[1-9][0-9]{0,8}$ ]] || max_bytes=8192

    # Buffer on disk: a shell variable would drop NULs and trailing newlines.
    if ! work=$(mktemp -d "${TMPDIR:-/tmp}/clavain-spill-work.XXXXXX"); then
        truncate_head_tail "$max_bytes"
        return
    fi
    [[ "$work" == /* ]] || work="$PWD/$work"
    trap 'rm -rf -- "$work"' EXIT
    input="$work/input"
    if ! cat > "$input"; then
        printf 'spill_head_tail_lines: could not buffer all of stdin\n' >&2
        head -c "$max_bytes" "$input"
        return 1
    fi

    total_bytes=$(( $(wc -c < "$input") ))
    total_lines=$(( $(awk 'END { print NR }' < "$input") ))
    if (( total_lines <= max_lines && total_bytes <= max_bytes )); then
        cat "$input"
        return
    fi

    # "link/" and "link/." would get past the -L test, so strip those first.
    while [[ "$spill_dir" == ?*/ || "$spill_dir" == ?*/. ]]; do
        spill_dir="${spill_dir%/*}"
    done
    [[ "$spill_dir" == /* ]] || spill_dir="$PWD/$spill_dir"

    saved="" reason="" tmp=""
    if [[ -L "$spill_dir" ]]; then
        reason="spill dir is a symlink"
    elif [[ "$spill_dir" == */.. ]]; then
        reason="spill dir ends in .."
    elif ! mkdir -p -- "$spill_dir" 2>/dev/null; then  # umask 077 => 0700
        reason="cannot create spill dir"
    elif ! cd -P -- "$spill_dir" 2>/dev/null; then
        reason="cannot enter spill dir"
    # Everything below acts on ".", so a later swap of the path cannot redirect it.
    elif [[ -L "$spill_dir" || ! . -ef "$spill_dir" ]]; then
        reason="spill dir changed while opening it"
    elif [[ ! -O . || -k . || . -ef / ]]; then
        reason="spill dir is shared or not owned by this user"
    elif ! chmod 700 . 2>/dev/null; then
        reason="cannot make spill dir private"
    elif ! tmp=$(mktemp "./spill-$(date -u +%Y%m%dT%H%M%SZ)-${BASHPID:-$$}-XXXXXX" 2>/dev/null); then
        reason="cannot create spill file"
    else
        # Add .log after mktemp: BSD mktemp only expands trailing X's.
        name="${tmp#./}.log"
        if cat "$input" > "$tmp" 2>/dev/null && chmod 600 "$tmp" && mv -f -- "$tmp" "./$name"; then
            saved="$spill_dir/$name"
        else
            rm -f -- "$tmp"
            reason="cannot write spill file"
        fi
    fi

    if [[ -n "$saved" ]]; then
        where="full output: $saved"
    else
        where="full output NOT saved: $reason"
    fi
    format='... [spill: total %d lines, %d bytes; omitted %d lines, %d bytes; %s] ...'
    # Reserve room for the pointer (at its widest) and two newlines.
    # shellcheck disable=SC2059
    printf -v pointer "$format" "$total_lines" "$total_bytes" "$total_lines" "$total_bytes" "$where"
    budget=$(( max_bytes - ${#pointer} - 2 ))
    (( budget > 0 )) || budget=0
    head_budget=$(( budget * 2 / 5 ))              # 40%
    tail_budget=$(( budget - head_budget ))        # 60%

    : > "$work/head"
    : > "$work/tail"
    if (( total_lines > max_lines )); then
        head_lines=$(( max_lines * 2 / 5 ))
        tail_lines=$(( max_lines - head_lines ))
        if (( head_lines > 0 && head_budget > 0 )); then
            head -n "$head_lines" "$input" | head -c "$head_budget" > "$work/head"
        fi
        if (( tail_budget > 0 )); then
            tail -n "$tail_lines" "$input" | tail -c "$tail_budget" > "$work/tail"
        fi
    else
        # Only the byte limit is exceeded (e.g. one minified line): cut by bytes.
        # total_bytes > max_bytes > budget, so head and tail cannot overlap.
        if (( head_budget > 0 )); then head -c "$head_budget" "$input" > "$work/head"; fi
        if (( tail_budget > 0 )); then tail -c "$tail_budget" "$input" > "$work/tail"; fi
    fi

    shown_lines=$(( $(awk 'END { print NR }' < "$work/head") + $(awk 'END { print NR }' < "$work/tail") ))
    omitted_lines=$(( total_lines > shown_lines ? total_lines - shown_lines : 0 ))
    omitted_bytes=$(( total_bytes - $(wc -c < "$work/head") - $(wc -c < "$work/tail") ))

    if [[ -s "$work/head" ]]; then
        cat "$work/head"
        (( $(tail -c 1 "$work/head" | wc -l) )) || printf '\n'
    fi
    # shellcheck disable=SC2059
    printf "$format\n" "$total_lines" "$total_bytes" "$omitted_lines" "$omitted_bytes" "$where"
    cat "$work/tail"
)
