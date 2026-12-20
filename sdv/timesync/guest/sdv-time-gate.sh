#!/bin/sh
# sdv-time-gate.sh -- the one place that steps the clock.
#
#   sdv-time-gate.sh --server ADDR1 ADDR2   the Orin: wait for a network source, step once,
#                                           then serve ADDR1 and ADDR2 only
#   sdv-time-gate.sh --follower [--again]   a follower: wait for the Orin, step once
#
# State word, in $SDV_TIME_STATE_DIR/state (default /run/sdv-time/state):
#   server:   network (a source answered, stepped once)   own (no source: the own clock, served)
#   follower: orin    (the Orin answered, stepped once)   none (no answer)
# A state file that is already there means this is a restart of chronyd: nothing is
# stepped again. --again (by hand, follower only) ignores the file.
# It fails soft: every path ends with a state word and exit 0, so the units ordered
# after it start. Only a wrong command line gives 2. Never run it on a host whose
# clock is shared with other work.
#
# Test hooks: SDV_TIME_CHRONYC (the chronyc to call), SDV_TIME_STATE_DIR.
chronyc=${SDV_TIME_CHRONYC:-chronyc}
dir=${SDV_TIME_STATE_DIR:-/run/sdv-time}
state=$dir/state
mode=
again=0
a1=
a2=

usage() {
    echo "usage: $0 --server ADDR1 ADDR2 | --follower [--again]" >&2
    exit 2
}
isaddr() {
    case $1 in
        *[!0-9.]*|'') return 1 ;;
    esac
    case $1 in
        *.*.*.*) return 0 ;;
    esac
    return 1
}

while [ $# -gt 0 ]; do
    case $1 in
        --server)
            mode=server
            [ $# -ge 3 ] || usage
            a1=$2
            a2=$3
            shift 3
            ;;
        --follower)
            mode=follower
            shift
            ;;
        --again)
            again=1
            shift
            ;;
        *) usage ;;
    esac
done
[ -n "$mode" ] || usage
[ "$again" = 0 ] || [ "$mode" = follower ] || usage
if [ "$mode" = server ]; then
    isaddr "$a1" && isaddr "$a2" || usage
fi

say() { echo "sdv-time-gate: $*"; }

finish() {
    # $1 = state word
    mkdir -p "$dir" 2>/dev/null
    if printf '%s\n' "$1" >"$state.tmp" 2>/dev/null && mv -f "$state.tmp" "$state" 2>/dev/null; then
        say "state $1"
    else
        say "state $1 (not written)"
    fi
    exit 0
}

serve() {
    # the Orin's server side: the local reference, then the two clients, nobody else
    "$chronyc" local stratum 10 >/dev/null 2>&1 || say "local failed"
    "$chronyc" allow "$a1" >/dev/null 2>&1 || say "allow $a1 failed"
    "$chronyc" allow "$a2" >/dev/null 2>&1 || say "allow $a2 failed"
}

have_state=0
[ -f "$state" ] && have_state=1
[ "$again" = 1 ] && have_state=0

if [ "$mode" = server ]; then
    if [ "$have_state" = 1 ]; then
        say "restart: serving again, no step"
        serve
        exit 0
    fi
    # 30 tries 3 s apart: at most 90 s
    if "$chronyc" waitsync 30 0 0 3 >/dev/null 2>&1; then
        if "$chronyc" makestep >/dev/null 2>&1; then
            serve
            finish network
        fi
        say "makestep failed"
        serve
        finish own
    fi
    say "no network source"
    serve
    finish own
fi

# follower
if [ "$have_state" = 1 ]; then
    say "restart: no step"
    exit 0
fi
# 12 tries 5 s apart: at most 60 s
if "$chronyc" waitsync 12 0 0 5 >/dev/null 2>&1; then
    if "$chronyc" makestep >/dev/null 2>&1; then
        finish orin
    fi
    say "makestep failed"
    finish none
fi
say "no answer from the Orin"
finish none
