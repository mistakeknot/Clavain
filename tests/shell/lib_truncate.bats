#!/usr/bin/env bats
# mk-evo0c.4: hooks/lib-truncate.sh — spill_head_tail_lines, plus regression
# checks that pin the two older truncate functions.

setup() {
    load test_helper
    T="$(mktemp -d)"
    LIB="$HOOKS_DIR/lib-truncate.sh"
    # Keep the function's work files inside the test dir so leaks are visible.
    export TMPDIR="$T/work"
    mkdir "$TMPDIR"
    SPILL="$T/spill"
    unset CLAVAIN_SPILL_DIR CLAUDE_CODE_TMPDIR
    # shellcheck disable=SC1090
    source "$LIB"
}
teardown() { cd "$BATS_TEST_DIRNAME" && rm -rf "$T"; }

mode_of() { stat -c %a "$1" 2>/dev/null || stat -f %Lp "$1"; }
size_of() { echo $(( $(wc -c < "$1") )); }
spill_files() { find "$1" -type f -name 'spill-*.log' 2>/dev/null; }
spill_count() { echo $(( $(spill_files "$1" | wc -l) )); }
no_work_files_left() { [ -z "$(ls -A "$TMPDIR")" ]; }
numbered_lines() { seq 1 "$1" | sed 's/^/line-/'; }
one_long_line() { printf 'BEGIN'; head -c "$1" /dev/zero | tr '\0' x; printf 'END'; }

# --- passthrough -------------------------------------------------------------

@test "spill: under both limits passes stdin through byte for byte, no spill dir" {
    printf 'a\n\n  b\\n %%s $x\ttab\r\nnul:\0:é\n\n\n' > "$T/in"
    spill_head_tail_lines 150 8192 "$SPILL" < "$T/in" > "$T/out"
    cmp "$T/in" "$T/out"
    [ ! -e "$SPILL" ]
    no_work_files_left
}

@test "spill: no trailing newline and empty input are preserved" {
    printf 'no newline' > "$T/in"
    spill_head_tail_lines 150 8192 "$SPILL" < "$T/in" > "$T/out"
    cmp "$T/in" "$T/out"
    spill_head_tail_lines 150 8192 "$SPILL" < /dev/null > "$T/out"
    [ "$(size_of "$T/out")" -eq 0 ]
    [ ! -e "$SPILL" ]
}

@test "spill: input exactly at both limits is not spilled" {
    printf '1\n2\n3\n4\n5\n' > "$T/in"
    spill_head_tail_lines 5 10 "$SPILL" < "$T/in" > "$T/out"
    cmp "$T/in" "$T/out"
    [ ! -e "$SPILL" ]
}

# --- over the line limit -----------------------------------------------------

@test "spill: over the line limit prints 40/60 head/tail and saves the full input 0600" {
    numbered_lines 100 > "$T/in"
    spill_head_tail_lines 10 8192 "$SPILL" < "$T/in" > "$T/out"

    [ "$(spill_count "$SPILL")" -eq 1 ]
    f="$(spill_files "$SPILL")"
    cmp "$T/in" "$f"
    [ "$(mode_of "$f")" = 600 ]
    [ "$(mode_of "$SPILL")" = 700 ]
    [[ "$(basename "$f")" =~ ^spill-[0-9]{8}T[0-9]{6}Z-[0-9]+-[A-Za-z0-9]{6}\.log$ ]]

    { numbered_lines 4
      sed -n 5p "$T/out"
      numbered_lines 100 | tail -n 6; } > "$T/want"
    cmp "$T/want" "$T/out"
    pointer="$(sed -n 5p "$T/out")"
    [[ "$pointer" == *"total 100 lines, $(size_of "$T/in") bytes"* ]]
    [[ "$pointer" == *"omitted 90 lines, "* ]]
    [[ "$pointer" == *"full output: $f]"* ]]
    no_work_files_left
}

@test "spill: one line over the limit, without a trailing newline, counts" {
    printf '1\n2\n3\n4\n5\n6' > "$T/in"
    spill_head_tail_lines 5 8192 "$SPILL" < "$T/in" > "$T/out"
    cmp "$T/in" "$(spill_files "$SPILL")"
    grep -q 'total 6 lines, 11 bytes; omitted 1 lines, 2 bytes' "$T/out"
    [ "$(tail -c 1 "$T/out")" = 6 ]
}

@test "spill: MAX_LINES=1 keeps only the last line" {
    numbered_lines 3 > "$T/in"
    spill_head_tail_lines 1 8192 "$SPILL" < "$T/in" > "$T/out"
    [ "$(sed -n 2p "$T/out")" = line-3 ]
    [ "$(wc -l < "$T/out")" -eq 2 ]
}

@test "spill: successive spills get distinct files" {
    numbered_lines 20 | spill_head_tail_lines 5 8192 "$SPILL" > /dev/null
    numbered_lines 20 | spill_head_tail_lines 5 8192 "$SPILL" > /dev/null
    [ "$(spill_count "$SPILL")" -eq 2 ]
}

# --- over the byte limit -----------------------------------------------------

@test "spill: a massive single line is bounded to MAX_BYTES and saved in full" {
    one_long_line 2000000 > "$T/in"
    spill_head_tail_lines 150 8192 "$SPILL" < "$T/in" > "$T/out"

    [ "$(size_of "$T/out")" -le 8192 ]
    [ "$(size_of "$T/out")" -gt 7900 ]
    f="$(spill_files "$SPILL")"
    cmp "$T/in" "$f"
    [ "$(mode_of "$f")" = 600 ]
    [ "$(head -c 5 "$T/out")" = BEGIN ]
    [ "$(tail -c 3 "$T/out")" = END ]
    grep -a -q "total 1 lines, 2000008 bytes; omitted 0 lines, " "$T/out"
    grep -a -qF "full output: $f]" "$T/out"
    no_work_files_left
}

@test "spill: many long lines over both limits stay within MAX_BYTES" {
    for i in $(seq 1 400); do printf '%s:%0200d\n' "$i" 0; done > "$T/in"
    spill_head_tail_lines 150 4096 "$SPILL" < "$T/in" > "$T/out"
    [ "$(size_of "$T/out")" -le 4096 ]
    [ "$(head -c 2 "$T/out")" = "1:" ]
    [[ "$(tail -n 1 "$T/out")" == 400:* ]]
    cmp "$T/in" "$(spill_files "$SPILL")"
}

@test "spill: under the line limit but over the byte limit cuts by bytes" {
    for i in $(seq 1 100); do printf '%s:%0200d\n' "$i" 0; done > "$T/in"
    spill_head_tail_lines 150 4096 "$SPILL" < "$T/in" > "$T/out"
    [ "$(size_of "$T/out")" -le 4096 ]
    [[ "$(tail -n 1 "$T/out")" == 100:* ]]
    cmp "$T/in" "$(spill_files "$SPILL")"
}

@test "spill: binary input is saved exactly" {
    head -c 100000 /dev/urandom > "$T/in"
    spill_head_tail_lines 150 8192 "$SPILL" < "$T/in" > "$T/out"
    [ "$(size_of "$T/out")" -le 8192 ]
    cmp "$T/in" "$(spill_files "$SPILL")"
}

@test "spill: a tiny MAX_BYTES still prints the pointer" {
    numbered_lines 50 > "$T/in"
    spill_head_tail_lines 150 1 "$SPILL" < "$T/in" > "$T/out"
    [ "$(wc -l < "$T/out")" -eq 1 ]
    grep -qF "full output: $(spill_files "$SPILL")]" "$T/out"
}

# --- arguments and environment -----------------------------------------------

@test "spill: defaults are 150 lines and 8192 bytes" {
    numbered_lines 150 | CLAVAIN_SPILL_DIR="$SPILL" spill_head_tail_lines > "$T/out"
    [ ! -e "$SPILL" ]
    numbered_lines 151 | CLAVAIN_SPILL_DIR="$SPILL" spill_head_tail_lines > "$T/out"
    [ "$(spill_count "$SPILL")" -eq 1 ]
    one_long_line 8185 | CLAVAIN_SPILL_DIR="$SPILL" spill_head_tail_lines > "$T/out"
    [ "$(spill_count "$SPILL")" -eq 2 ]
}

@test "spill: invalid integer arguments fall back to the defaults" {
    numbered_lines 151 > "$T/in"
    for bad in abc -5 0 08 1.5 '1+1' 'a[$(touch '"$T"'/pwned)]' 99999999999999999999; do
        rm -rf "$SPILL"
        numbered_lines 150 | spill_head_tail_lines "$bad" "$bad" "$SPILL" > "$T/out"
        [ ! -e "$SPILL" ]
        spill_head_tail_lines "$bad" "$bad" "$SPILL" < "$T/in" > "$T/out"
        [ "$(spill_count "$SPILL")" -eq 1 ]
    done
    [ ! -e "$T/pwned" ]
}

@test "spill: CLAUDE_CODE_TMPDIR gives the default dir, CLAVAIN_SPILL_DIR overrides it" {
    mkdir "$T/cc"
    numbered_lines 20 | CLAUDE_CODE_TMPDIR="$T/cc" spill_head_tail_lines 5 > /dev/null
    [ "$(spill_count "$T/cc/clavain-spill")" -eq 1 ]
    numbered_lines 20 | CLAUDE_CODE_TMPDIR="$T/cc" CLAVAIN_SPILL_DIR="$T/own" \
        spill_head_tail_lines 5 > /dev/null
    [ "$(spill_count "$T/own")" -eq 1 ]
}

@test "spill: a relative SPILL_DIR with spaces is reported as an absolute path" {
    cd "$T"
    numbered_lines 20 | spill_head_tail_lines 5 8192 'rel dir/' > "$T/out"
    f="$(spill_files "$T/rel dir")"
    grep -qF "full output: $f]" "$T/out"
    [ "$PWD" = "$T" ]
}

@test "spill: an existing world-readable SPILL_DIR is tightened to 0700" {
    mkdir "$SPILL"
    chmod 755 "$SPILL"
    numbered_lines 20 | spill_head_tail_lines 5 8192 "$SPILL" > /dev/null
    [ "$(mode_of "$SPILL")" = 700 ]
}

@test "spill: works under set -euo pipefail and noclobber without changing the caller" {
    numbered_lines 5000 > "$T/in"
    run bash -c '
        set -euo pipefail -o noclobber
        source "$1"
        umask 022
        trap "echo caller-exit-trap" EXIT
        spill_head_tail_lines 10 8192 "$2" < "$3" > "$4"
        printf "%s %s %s\n" "$(umask)" "${LC_ALL:-unset}" "$PWD"
    ' _ "$LIB" "$SPILL" "$T/in" "$T/out"
    [ "$status" -eq 0 ]
    [ "${lines[0]}" = "0022 ${LC_ALL:-unset} $PWD" ]
    [ "${lines[1]}" = caller-exit-trap ]
    [ "${#lines[@]}" -eq 2 ]
    cmp "$T/in" "$(spill_files "$SPILL")"
    no_work_files_left
}

# --- unsafe spill dirs -------------------------------------------------------

@test "spill: a symlinked SPILL_DIR is refused and nothing is written through it" {
    mkdir "$T/target"
    chmod 755 "$T/target"
    ln -s "$T/target" "$SPILL"
    one_long_line 100000 > "$T/in"
    for dir in "$SPILL" "$SPILL/" "$SPILL/." "$SPILL//./"; do
        spill_head_tail_lines 150 8192 "$dir" < "$T/in" > "$T/out"
        [ -z "$(ls -A "$T/target")" ]
        [ "$(mode_of "$T/target")" = 755 ]
        [ "$(size_of "$T/out")" -le 8192 ]
        [ "$(head -c 5 "$T/out")" = BEGIN ]
        [ "$(tail -c 3 "$T/out")" = END ]
        grep -a -q "full output NOT saved: spill dir is a symlink" "$T/out"
    done
    [ -L "$SPILL" ]
    no_work_files_left
}

@test "spill: a dangling symlink SPILL_DIR is refused and its target not created" {
    ln -s "$T/absent" "$SPILL"
    numbered_lines 20 | spill_head_tail_lines 5 8192 "$SPILL" > "$T/out"
    [ ! -e "$T/absent" ]
    grep -q "NOT saved" "$T/out"
}

@test "spill: a sticky shared dir or a '..' path is refused and left unchanged" {
    mkdir "$T/shared" "$T/shared/sub"
    chmod 1777 "$T/shared"
    chmod 755 "$T/shared/sub"
    for dir in "$T/shared" "$T/shared/sub/.."; do
        numbered_lines 20 | spill_head_tail_lines 5 8192 "$dir" > "$T/out"
        grep -q "NOT saved" "$T/out"
        [ "$(spill_count "$T/shared")" -eq 0 ]
    done
    [ -k "$T/shared" ]
}

@test "spill: a SPILL_DIR that cannot be created falls back to a truncated preview" {
    printf 'occupied' > "$SPILL"
    numbered_lines 100 | spill_head_tail_lines 10 8192 "$SPILL" > "$T/out"
    [ "$(cat "$SPILL")" = occupied ]
    [ "$(wc -l < "$T/out")" -eq 11 ]
    grep -q "full output NOT saved: cannot create spill dir" "$T/out"
}

@test "spill: if no work dir can be made, output is still truncated" {
    numbered_lines 5000 | TMPDIR="$T/absent" spill_head_tail_lines 150 200 "$SPILL" > "$T/out" 2>/dev/null
    grep -a -q "OUTPUT TRUNCATED" "$T/out"
    [ "$(size_of "$T/out")" -lt 400 ]
}

# --- existing functions ------------------------------------------------------

@test "truncate_head_tail: within the limit passes through" {
    [ "$(printf 'abcdefghij' | truncate_head_tail 10)" = abcdefghij ]
    [ "$(printf 'short' | truncate_head_tail)" = short ]
}

@test "truncate_head_tail: over the limit keeps 40/60 with its marker" {
    printf 'abcdefghijKLMNOPQRST' | truncate_head_tail 10 > "$T/out"
    printf 'abcd\n\n... [OUTPUT TRUNCATED — 10 chars omitted out of 20 total] ...\n\nOPQRST' > "$T/want"
    cmp "$T/want" "$T/out"
}

@test "truncate_head_tail_lines: within the limit passes through" {
    printf '1\n2\n3' | truncate_head_tail_lines 3 > "$T/out"
    printf '1\n2\n3' > "$T/want"
    cmp "$T/want" "$T/out"
}

@test "truncate_head_tail_lines: over the limit keeps 40/60 with its marker" {
    seq 1 20 | truncate_head_tail_lines 10 > "$T/out"
    { seq 1 4; printf '\n... [10 lines omitted out of 20 total] ...\n\n'; seq 15 20; } > "$T/want"
    cmp "$T/want" "$T/out"
}
