#!/bin/sh
# time-check.sh -- read-only check of the time on the boards. Run it on the Orin. It prints words only,
# never an offset, and changes nothing.
#
#   time-check.sh [--orin] [--guest [USER@]HOST] [--pi4-host] [--pi5 --serial SERIAL] [--allow-own]
#
#   orin: network | own | own-step | unsynced | unreadable   from the gate's state word and `chronyc -c tracking`, which only root
#                                         can read (no UDP command port): `sudo -n` is tried, then `unreadable`
#   guest: synced | unsynced | unreachable   `chronyc -c tracking` over ssh
#   pi4-host: synced | unsynced | unreachable   `ntpq -pn` output of the Pi 4's console, read from stdin
#   pi5: near | far | unreachable         `date +%s` through orin-adb, within 2 s of the Orin's own
#
# "synced" needs a selected source and a remaining correction under 0.5 s: chrony can call itself
# synchronised while it still slews. For the guest the last answer must also be under 600 s old (chrony goes on calling
# itself synchronised when the Orin is gone); for the Pi 4 host ntpq's offset column is the correction. Exit 0 only when every board asked for is good (the Orin is good on
# `network`, or on `own` with --allow-own). Test hooks: SDV_TIME_CHRONYC, SDV_TIME_STATE_DIR,
# SDV_TIME_SUDO, SDV_TIME_SSH, SDV_TIME_ORIN_ADB, SDV_TIME_DATE.
here=$(cd "$(dirname "$0")" && pwd)
chronyc=${SDV_TIME_CHRONYC:-chronyc}
dir=${SDV_TIME_STATE_DIR:-/run/sdv-time}
sudox=${SDV_TIME_SUDO:-sudo}
sshx=${SDV_TIME_SSH:-ssh}
adb=${SDV_TIME_ORIN_ADB:-$here/../aaos/orin-adb}
datex=${SDV_TIME_DATE:-date}
do_orin=0
guest=
do_pi4=0
do_pi5=0
serial=
allow_own=0

while [ $# -gt 0 ]; do
    case $1 in
        --orin) do_orin=1; shift ;;
        --guest) [ $# -ge 2 ] || exit 2; guest=$2; shift 2 ;;
        --pi4-host) do_pi4=1; shift ;;
        --pi5) do_pi5=1; shift ;;
        --serial) [ $# -ge 2 ] || exit 2; serial=$2; shift 2 ;;
        --allow-own) allow_own=1; shift ;;
        *) echo "usage: $0 [--orin] [--guest HOST] [--pi4-host] [--pi5 --serial S] [--allow-own]" >&2; exit 2 ;;
    esac
done
[ "$do_orin$do_pi4$do_pi5" != "000" ] || [ -n "$guest" ] || { echo "usage: nothing asked for" >&2; exit 2; }
[ "$do_pi5" = 0 ] || [ -n "$serial" ] || { echo "usage: --pi5 needs --serial" >&2; exit 2; }

rc=0
bad() { rc=1; }

# stdin: one line of `chronyc -c tracking`. prints ok when a real source is selected and the remaining
# correction is under 0.5 s; "local" when the reference is the local clock. $1, when given: the time now; the last
# answer must then be under 600 s old.
judge() {
    awk -F, -v now="${1:-0}" '
        NF >= 14 {
            id = toupper($1); st = $3 + 0; c = $5 + 0; if (c < 0) c = -c
            if (id == "7F7F0101") { print "local"; exit }
            age = now - $4; if (age < 0) age = -age
            if (now > 0 && age >= 600) exit
            if (id != "00000000" && st < 16 && c < 0.5) { print "ok"; exit }
        }'
}

if [ "$do_orin" = 1 ]; then
    word=unsynced
    st=$(cat "$dir/state" 2>/dev/null | tr -d '\r\n ')
    out=$("$chronyc" -c tracking 2>/dev/null) || out=$("$sudox" -n "$chronyc" -c tracking 2>/dev/null) || out=
    j=$(printf '%s\n' "$out" | judge)
    [ -n "$out" ] || word=unreadable
    case $st:$j in
        network:ok) word=network ;;
        own:ok|own:local) word=own ;;
        own-step:*) [ -z "$out" ] || word=own-step ;;
    esac
    echo "orin: $word"
    case $word in
        network) ;;
        own) [ "$allow_own" = 1 ] || bad ;;
        *) bad ;;
    esac
fi

if [ -n "$guest" ]; then
    out=$("$sshx" -o BatchMode=yes -o ConnectTimeout=5 "$guest" chronyc -c tracking </dev/null 2>/dev/null)
    if [ $? -ne 0 ] || [ -z "$out" ]; then
        echo "guest: unreachable"
        bad
    elif [ "$(printf '%s\n' "$out" | judge "$("$datex" +%s)")" = ok ]; then
        echo "guest: synced"
    else
        echo "guest: unsynced"
        bad
    fi
fi

if [ "$do_pi4" = 1 ]; then
    txt=$(tr -d '\r' || true)
    if [ -z "$txt" ]; then
        echo "pi4-host: unreachable"
        bad
    elif printf '%s\n' "$txt" | awk '/^[ \t]*\*[0-9]/ && $9 ~ /^[-+]?[0-9.]+$/ { o = $9 + 0; if (o < 0) o = -o; if (o < 500) ok = 1 }
            END { exit !ok }'; then
        echo "pi4-host: synced"
    else
        echo "pi4-host: unsynced"
        bad
    fi
fi

if [ "$do_pi5" = 1 ]; then
    ANDROID_SERIAL=$serial
    export ANDROID_SERIAL
    dev=$("$adb" shell date +%s </dev/null 2>/dev/null | tr -d '\r\n ' | grep -E '^[0-9]+$')
    now=$("$datex" +%s)
    if [ -z "$dev" ]; then
        echo "pi5: unreachable"
        bad
    else
        d=$((now - dev))
        [ "$d" -lt 0 ] && d=$((0 - d))
        if [ "$d" -le 2 ]; then
            echo "pi5: near"
        else
            echo "pi5: far"
            bad
        fi
    fi
fi
exit $rc
