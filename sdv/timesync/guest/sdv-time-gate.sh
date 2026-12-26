#!/bin/sh
# sdv-time-gate.sh -- the one place that steps the clock, and only at boot.
#
#   sdv-time-gate.sh --server ADDR1 ADDR2   the Orin: wait for a network source, step once,
#                                           then serve ADDR1 and ADDR2 only
#   sdv-time-gate.sh --follower [--again]   a follower: wait for the Orin, step once
#   sdv-time-gate.sh --floor FILE           the Orin, before chronyd starts, once a boot: a clock behind FILE's last
#                                           change is set to it, never back
#   sdv-time-gate.sh --late                 after a gate that ended `own` (the Orin) or `none` (a follower): looks every
#                                           60 s, steps nothing, and writes `network` or `orin` once chronyd follows a
#                                           source and the clock agrees with it
#
# State word, in $SDV_TIME_STATE_DIR/state (default /run/sdv-time/state):
#   server:   network | own | own-step     follower: orin | none     (the README's table says what each means)
# A state file that is already there means this is a restart of chronyd: nothing is
# stepped again. --again (by hand, follower only) ignores the file.
# It fails soft: every path ends with a state word and exit 0, so the units ordered
# after it start. Only a wrong command line gives 2. Never run it on a host whose
# clock is shared with other work.
#
# Test hooks: SDV_TIME_CHRONYC (the chronyc to call), SDV_TIME_DATE, SDV_TIME_STATE_DIR, SDV_TIME_LATE_WAIT (seconds),
# SDV_TIME_LATE_LOOKS (0: no limit).
chronyc=${SDV_TIME_CHRONYC:-chronyc}
datex=${SDV_TIME_DATE:-date}
dir=${SDV_TIME_STATE_DIR:-/run/sdv-time}
state=$dir/state
mode=
file=
again=0
a1=
a2=

usage() {
    echo "usage: $0 --server ADDR1 ADDR2 | --follower [--again] | --floor FILE | --late" >&2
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
        --floor)
            mode=floor
            [ $# -eq 2 ] || usage
            file=$2
            shift 2
            ;;
        --late)
            mode=late
            [ $# -eq 1 ] || usage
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

put_state() {
    # $1 = state word
    mkdir -p "$dir" 2>/dev/null
    if printf '%s\n' "$1" >"$state.tmp" 2>/dev/null && mv -f "$state.tmp" "$state" 2>/dev/null; then
        say "state $1"
    else
        say "state $1 (not written)"
        return 1
    fi
}
finish() {
    put_state "$1"
    exit 0
}

serve() {
    # the Orin's server side: the local reference, then the two clients, nobody else
    "$chronyc" local stratum 10 >/dev/null 2>&1 || say "local failed"
    "$chronyc" allow "$a1" >/dev/null 2>&1 || say "allow $a1 failed"
    "$chronyc" allow "$a2" >/dev/null 2>&1 || say "allow $a2 failed"
}

if [ "$mode" = floor ]; then
    # once a boot: at a later start of chronyd the clock is the gate's
    if [ -f "$dir/floor" ] || [ -f "$state" ]; then
        say "floor: done in this boot"
        exit 0
    fi
    mkdir -p "$dir" 2>/dev/null && : 2>/dev/null >"$dir/floor"
    last=$(stat -c %Y "$file" 2>/dev/null)
    now=$("$datex" +%s)
    case $last:$now in :* | *: | *[!0-9:]*) say "floor: not read"; exit 0 ;; esac
    if [ "$now" -ge "$last" ]; then
        say "floor: the clock is not behind"
    elif "$datex" -s "@$last" >/dev/null 2>&1; then
        say "floor: the clock was behind the drift file and starts from its last write"
    else
        say "floor: the clock is behind and could not be set"
    fi
    exit 0
fi

if [ "$mode" = late ]; then
    # Programs run by now, so the clock is not stepped here: chronyd slews it, and a large difference stays until a boot.
    # waitsync does not count the own clock (`local`) as a source; its second number is the correction still open, in
    # seconds, the same limit as time-check.sh's.
    n=0
    while :; do
        word=$(cat "$state" 2>/dev/null)
        case $word in own | own-step) good=network ;; none) good=orin ;; *) exit 0 ;; esac
        if "$chronyc" waitsync 1 0.5 0 1 >/dev/null 2>&1; then
            now=$good
        elif [ "$good" = orin ]; then
            now=none
        elif "$chronyc" waitsync 1 0 0 1 >/dev/null 2>&1; then
            now=own-step
        else
            now=own
        fi
        if [ "$now" != "$word" ] && put_state "$now" && [ "$now" = "$good" ]; then exit 0; fi
        n=$((n + 1))
        [ "$n" != "${SDV_TIME_LATE_LOOKS:-0}" ] || exit 0
        sleep "${SDV_TIME_LATE_WAIT:-60}"
    done
fi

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
# 60 tries 5 s apart: at most 300 s. The Orin serves only after its own gate, 90 s after its chronyd's start at the
# latest, and the boards are switched on together or the Orin a little later.
if "$chronyc" waitsync 60 0 0 5 >/dev/null 2>&1; then
    if "$chronyc" makestep >/dev/null 2>&1; then
        finish orin
    fi
    say "makestep failed"
    finish none
fi
say "no answer from the Orin"
finish none
