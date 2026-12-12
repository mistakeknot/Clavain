#!/usr/bin/env bats
# scripts/lib-flock.sh: the python3 flock(1) fallback used where util-linux
# flock is missing (macOS). Tests call _clavain_flock_py directly so they run
# the fallback even on hosts that have a real flock.

setup() {
    T="$(mktemp -d)"
    LIB="$BATS_TEST_DIRNAME/../../scripts/lib-flock.sh"
    # shellcheck source=../../scripts/lib-flock.sh
    source "$LIB"
    : > "$T/lock"
}

teardown() { rm -rf "$T"; }

@test "a lock taken by the helper stays held after it exits, until unlocked" {
    exec 9>"$T/lock"
    run _clavain_flock_py 9
    [ "$status" -eq 0 ]
    # a second open file description cannot take it
    run bash -c 'source "$1"; exec 8>"$2"; _clavain_flock_py -n 8' _ "$LIB" "$T/lock"
    [ "$status" -eq 1 ]
    run _clavain_flock_py -u 9
    [ "$status" -eq 0 ]
    run bash -c 'source "$1"; exec 8>"$2"; _clavain_flock_py -n 8' _ "$LIB" "$T/lock"
    [ "$status" -eq 0 ]
    exec 9>&-
}

@test "-E sets the conflict exit code" {
    exec 9>"$T/lock"
    _clavain_flock_py 9
    run bash -c 'source "$1"; exec 8>"$2"; _clavain_flock_py -n -E 75 8' _ "$LIB" "$T/lock"
    [ "$status" -eq 75 ]
    exec 9>&-
}

@test "-w waits up to the timeout and then reports a conflict" {
    exec 9>"$T/lock"
    _clavain_flock_py 9
    start=$(date +%s)
    run bash -c 'source "$1"; exec 8>"$2"; _clavain_flock_py -w 1 8' _ "$LIB" "$T/lock"
    [ "$status" -eq 1 ]
    [ $(( $(date +%s) - start )) -ge 1 ]
    exec 9>&-
}

@test "-w succeeds once the holder releases within the timeout" {
    ( exec 9>"$T/lock"; _clavain_flock_py 9; sleep 0.5 ) &
    sleep 0.2
    run bash -c 'source "$1"; exec 8>"$2"; _clavain_flock_py -w 5 8' _ "$LIB" "$T/lock"
    [ "$status" -eq 0 ]
    wait
}

@test "a usage error exits 64 and names the fallback" {
    run _clavain_flock_py -q 9
    [ "$status" -eq 64 ]
    [[ "$output" == *"clavain fallback"* ]]
}

@test "flock becomes a function only where no flock command exists" {
    mkdir "$T/bin"
    ln -s "$(command -v python3)" "$T/bin/python3"
    run env PATH="$T/bin" "$BASH" -c 'source "$1"; type -t flock' _ "$LIB"
    [ "$output" = function ]
    if type -P flock >/dev/null 2>&1; then
        run bash -c 'source "$1"; type -t flock' _ "$LIB"
        [ "$output" = file ]
    fi
}

@test "CLAVAIN_FLOCK_FALLBACK=0 leaves flock undefined where no flock command exists" {
    mkdir "$T/bin"
    ln -s "$(command -v python3)" "$T/bin/python3"
    run env PATH="$T/bin" CLAVAIN_FLOCK_FALLBACK=0 "$BASH" -c 'source "$1"; type -t flock || echo none' _ "$LIB"
    [ "$output" = none ]
}
