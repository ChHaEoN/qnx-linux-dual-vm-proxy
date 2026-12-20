#!/bin/sh
# aaos-time.sh -- set the Pi 5's AAOS clock once, from the Orin's. Run it on the Orin, after adb is up
# and before the AAOS bridge's sink starts.
#
#   aaos-time.sh --serial SERIAL
#
# It goes through sdv/aaos/orin-adb only. It refuses when:
#   - no serial is given,
#   - /run/sdv-time/state is not there (the Orin's gate has not ended),
#   - the AAOS bridge's sink (vhal_sink) is running.
# It reads the device's `date +%s`. Within 2 s of the Orin's own it changes nothing. Otherwise it sets the
# clock with `cmd alarm set-time <ms>`, reads it back, and says near or far. It never touches auto_time.
# Output: one word -- near, far or unreachable -- or a "refused:" line. Exit 0 only on near.
#
# Test hooks: SDV_TIME_ORIN_ADB, SDV_TIME_STATE_DIR, SDV_TIME_PS (the ps to call), SDV_TIME_DATE (the date to call).
here=$(cd "$(dirname "$0")" && pwd)
adb=${SDV_TIME_ORIN_ADB:-$here/../aaos/orin-adb}
dir=${SDV_TIME_STATE_DIR:-/run/sdv-time}
psx=${SDV_TIME_PS:-ps}
datex=${SDV_TIME_DATE:-date}
serial=

while [ $# -gt 0 ]; do
    case $1 in
        --serial)
            [ $# -ge 2 ] || { echo "refused: no serial" >&2; exit 2; }
            serial=$2
            shift 2
            ;;
        *) echo "usage: $0 --serial SERIAL" >&2; exit 2 ;;
    esac
done
[ -n "$serial" ] || { echo "refused: no serial" >&2; exit 2; }
[ -f "$dir/state" ] || { echo "refused: the Orin's gate has not ended" >&2; exit 2; }
if "$psx" -eo args 2>/dev/null | grep '[v]hal_sink' >/dev/null 2>&1; then
    echo "refused: the AAOS bridge's sink is running" >&2
    exit 2
fi

ANDROID_SERIAL=$serial
export ANDROID_SERIAL

# one number from the device, digits only
devsecs() {
    "$adb" shell date +%s 2>/dev/null | tr -d '\r\n ' | grep -E '^[0-9]+$'
}
# distance in seconds between the Orin's clock and the device's, "1" when within 2 s
near() {
    dev=$1
    now=$("$datex" +%s) || return 1
    d=$((now - dev))
    [ "$d" -lt 0 ] && d=$((0 - d))
    [ "$d" -le 2 ]
}

dev=$(devsecs) || { echo unreachable; exit 1; }
if near "$dev"; then
    echo near
    exit 0
fi
ms=$("$datex" +%s)000
"$adb" shell cmd alarm set-time "$ms" >/dev/null 2>&1
dev=$(devsecs) || { echo unreachable; exit 1; }
if near "$dev"; then
    echo near
    exit 0
fi
echo far
exit 1
