#!/system/bin/sh
# car_units_persist: keep the AAOS display-unit settings (and the row-1 temperatures) across a reboot of the Pi 5.
#
# The reference VHAL loads its defaults at each start and stores nothing, so a unit chosen in the Settings UI resets on
# every boot. This script, run once per boot as root:
#   1. waits until sys.boot_completed is 1 and car_service answers a get;
#   2. restores the saved values from $STATE_DIR/units.txt, one `key value` per line, each line checked against the
#      property list and the property's allowed values below, anything else skipped and logged;
#      Each set is read back: a key that does not read the saved value is logged as `restore of KEY failed` and held,
#      so its saved line stays in the file while it reads the boot default (see snapshot);
#   3. sets vendor.sdv.units_restored to 1 when the restore pass has ended, a failed set included (never before; the
#      property is not persist, so each boot starts without it; a second start in one boot restores again with the
#      marker already set). The cockpit app cannot read a vendor property, so the same is said to it in Android's global
#      setting sdv_units_restored: the boot's own count when the pass has ended, 0 from this script's start and while the
#      marker is 0. A count of an earlier boot says nothing, so a boot starts without it here too;
#   4. then polls every POLL_S seconds and, when a value changed, writes the file anew (a temp file, then a rename);
#   5. when the VHAL has restarted without a reboot (its process id, asked with `dumpsys --pid` after each round's reads,
#      changed), saves nothing of that round, sets the marker to 0, and starts again at the restore. While the VHAL is
#      down it saves nothing and the marker is 0. An image that gives no process id saves nothing at all, since a restart
#      could not be told from a change. A change made in the last seconds before a restart and not yet saved is lost.
# Saving starts only after the restore, and a held key saves its saved value, so the boot defaults never overwrite the
# saved file. The temp file is synced before the rename. A saved file with no valid line in it (empty after a power cut)
# is no saved state: the first values read are then only what a change is held against, and are not written.
# A user who picks the boot default for a held key is not told apart from the default: that one choice is not saved until
# the key reads another value.
#
# Keys: a global property by its id (0x1140050e), an area property as id:area (0x15600503:0x1). Values as the file
# holds them: a VehicleUnit code in decimal, true or false, a temperature in Celsius as NN.0 or NN.5.
# The allowed values are the AVD's configArrays; a temperature off the 17.5-32.5 grid in 0.5 steps is skipped, never
# rounded. A property the board shows read-only is to be dropped from KEYS.
#
# Started by the OTA launcher (its vendor copy or a slot's) or by init.car_units_persist.rc; it assumes neither, and
# waits for the boot itself. Runs as root under permissive SELinux (a limit, not a policy). Log tag: car_units_persist.
# CAR_UNITS_DIR, CAR_UNITS_POLL_S and CAR_UNITS_ROUNDS are for tests; init sets none of them.
# Plain POSIX sh (Android's mksh, toybox): no bash-only syntax.

TAG=car_units_persist
MARKER=vendor.sdv.units_restored
APP_MARK=sdv_units_restored
VHAL=android.hardware.automotive.vehicle.IVehicle/default
STATE_DIR=${CAR_UNITS_DIR:-/data/vendor/car_units}
STATE=$STATE_DIR/units.txt
POLL_S=${CAR_UNITS_POLL_S:-5}
ROUNDS=${CAR_UNITS_ROUNDS:-}

case $POLL_S in ''|*[!0-9]*) POLL_S=5 ;; esac
case $ROUNDS in *[!0-9]*) ROUNDS= ;; esac

KEYS='0x1140050e 0x11400600 0x11400601 0x11400602 0x11400603 0x11200604 0x11400605 0x15600503:0x1 0x15600503:0x4'

NL='
'

say() {
    log -t "$TAG" "$*" 2>/dev/null
}

# one_of VALUE ALLOWED...: CANON=VALUE when it is one of ALLOWED.
one_of() {
    oo_v=$1
    shift
    for oo_a in "$@"; do
        if [ "$oo_v" = "$oo_a" ]; then
            CANON=$oo_v
            return 0
        fi
    done
    return 1
}

# grid VALUE: CANON=NN.0 or NN.5 when VALUE is a temperature from 17.5 to 32.5 on the 0.5 grid; never rounded.
grid() {
    g_v=$1
    case $g_v in ''|.*|*.|*[!0-9.]*|*.*.*) return 1 ;; esac
    g_i=${g_v%%.*}
    g_f=
    case $g_v in *.*) g_f=${g_v#*.} ;; esac
    case $g_i in 1[7-9]|2[0-9]|3[0-2]) ;; *) return 1 ;; esac
    while :; do
        case $g_f in *0) g_f=${g_f%0} ;; *) break ;; esac
    done
    case $g_f in
    '') [ "$g_i" = 17 ] && return 1
       CANON=$g_i.0 ;;
    5) CANON=$g_i.5 ;;
    *) return 1 ;;
    esac
    return 0
}

# canon KEY VALUE: CANON=the file's form of VALUE when KEY is in the list and VALUE is one of its allowed values.
canon() {
    CANON=
    case $1 in
    0x1140050e) one_of "$2" 49 48 ;;
    0x11400600) one_of "$2" 35 36 ;;
    0x11400601) one_of "$2" 65 66 ;;
    0x11400602) one_of "$2" 112 113 114 ;;
    0x11400603) one_of "$2" 96 100 101 ;;
    0x11200604) one_of "$2" true false ;;
    0x11400605) one_of "$2" 1 144 145 ;;
    0x15600503:0x1|0x15600503:0x4) grid "$2" ;;
    *) return 1 ;;
    esac
}

# get KEY: prints car_service's reply to a get of KEY.
get() {
    case $1 in
    *:*) cmd car_service get-property-value "${1%%:*}" "${1#*:}" 2>/dev/null ;;
    *) cmd car_service get-property-value "$1" 2>/dev/null ;;
    esac
}

# read_key KEY: CANON=KEY's current value in the file's form; fails on any other reply.
read_key() {
    CANON=
    rk_p=${1%%:*}
    rk_a=0x0
    case $1 in *:*) rk_a=${1#*:} ;; esac
    rk_out=$(get "$1")
    rk_l=${rk_out%%"$NL"*}
    case $rk_l in
    *"Property ID: "*"($rk_p), Area ID: "*"($rk_a), "*"Status: AVAILABLE"*", Value: "*"}") ;;
    *) return 1 ;;
    esac
    rk_v=${rk_l#*, Value: }
    rk_v=${rk_v%"}"}
    case $1 in
    0x15600503:*)
        [ "${rk_v#* }" = CELSIUS ] || return 1
        canon "$1" "${rk_v%% *}" ;;
    0x11200604)
        case $rk_v in
        TRUE) canon "$1" true ;;
        FALSE) canon "$1" false ;;
        *) return 1 ;;
        esac ;;
    *)
        case $rk_v in *"(0x"*")") rk_v=${rk_v##*"("}; rk_v=${rk_v%")"} ;; esac
        case $rk_v in
        0x*)
            rk_x=${rk_v#0x}
            case $rk_x in ''|*[!0-9a-fA-F]*) return 1 ;; esac
            [ ${#rk_x} -le 4 ] || return 1
            rk_v=$((0x$rk_x)) ;;
        ''|*[!0-9]*) return 1 ;;
        esac
        canon "$1" "$rk_v" ;;
    esac
}

# set_key KEY VALUE: writes VALUE through car_service, as the Settings UI does, and reads KEY back. A key that does
# not read VALUE (the set refused, or not yet in effect) is held: HELD gets `KEY SEEN`, SEEN the value read back, or -
# when nothing could be read. car_service's own exit status and reply are only logged.
set_key() {
    sk_a=0
    case $1 in *:*) sk_a=${1#*:} ;; esac
    sk_out=$(cmd car_service set-property-value "${1%%:*}" "$sk_a" "$2" 2>&1)
    sk_r=
    read_key "$1" && sk_r=$CANON
    if [ "$sk_r" = "$2" ]; then
        say "restored $1 $2"
        return 0
    fi
    HELD="$HELD$1 ${sk_r:--}$NL"
    say "restore of $1 failed: set $2, reads ${sk_r:-nothing}${sk_out:+ ($sk_out)}"
    return 1
}

# lookup KEY TEXT: prints KEY's value in TEXT (lines `key value`).
lookup() {
    printf '%s\n' "$2" | while read -r lk_k lk_v; do
        if [ "$lk_k" = "$1" ]; then
            printf '%s' "$lk_v"
            break
        fi
    done
}

# held_drop KEY: KEY is no longer held.
held_drop() {
    HELD=$(printf '%s' "$HELD" | while read -r hd_k hd_v; do
        if [ -n "$hd_k" ] && [ "$hd_k" != "$1" ]; then
            printf '%s %s\n' "$hd_k" "$hd_v"
        fi
    done)
    [ -n "$HELD" ] && HELD="$HELD$NL"
}

# restore: sets every valid saved line once (the first line of a key wins); LAST becomes the restored state, a held
# key's saved value included.
restore() {
    LAST=
    HELD=
    UNSAVED=
    if [ ! -f "$STATE" ]; then
        say "no saved state at $STATE"
        return 0
    fi
    rs_n=0
    rs_done=' '
    while IFS= read -r rs_ln <&3 || [ -n "$rs_ln" ]; do
        rs_n=$((rs_n + 1))
        set -f
        # shellcheck disable=SC2086
        set -- $rs_ln
        set +f
        if [ $# -ne 2 ] || ! canon "$1" "$2"; then
            say "skipped line $rs_n: not a key and an allowed value"
            continue
        fi
        case $rs_done in
        *" $1 "*)
            say "skipped line $rs_n: $1 already restored"
            continue ;;
        esac
        rs_done="$rs_done$1 "
        rs_v=$CANON
        set_key "$1" "$rs_v"
        LAST="$LAST$1 $rs_v$NL"
    done 3< "$STATE"
    LAST=${LAST%"$NL"}
    if [ -z "$LAST" ]; then
        UNSAVED=1
        say "no valid line in $STATE: not a saved state"
    fi
}

# snapshot: SNAP=the state text now. A key that cannot be read keeps the value it had in LAST. A held key keeps its
# saved value while it reads what it read after the failed restore (the boot default, so it never overwrites the saved
# line); it is released when it reads the saved value (a late set) or any other value (a change the user made). With
# nothing read back after the set (SEEN -), the first value read stands for the boot default.
snapshot() {
    SNAP=
    for sn_k in $KEYS; do
        sn_s=$(lookup "$sn_k" "$LAST")
        sn_h=$(lookup "$sn_k" "$HELD")
        if read_key "$sn_k"; then
            sn_v=$CANON
            if [ -n "$sn_h" ]; then
                if [ "$sn_v" = "$sn_s" ]; then
                    held_drop "$sn_k"
                    say "restored $sn_k $sn_v (late)"
                elif [ "$sn_h" = - ]; then
                    held_drop "$sn_k"
                    HELD="$HELD$sn_k $sn_v$NL"
                    sn_v=$sn_s
                elif [ "$sn_v" = "$sn_h" ]; then
                    sn_v=$sn_s
                else
                    held_drop "$sn_k"
                    say "$sn_k changed to $sn_v after its failed restore"
                fi
            fi
        else
            sn_v=$sn_s
        fi
        [ -n "$sn_v" ] && SNAP="$SNAP$sn_k $sn_v$NL"
    done
    SNAP=${SNAP%"$NL"}
}

# tell VALUE: what the app reads, for the marker's VALUE; tried again at the next call when it was not taken.
tell() {
    [ "$TOLD" = "$1" ] && return 0
    tl_v=0
    if [ "$1" = 1 ]; then
        tl_v=$(settings get global boot_count 2>/dev/null </dev/null)
        case $tl_v in ''|0*|*[!0-9]*) return 0 ;; esac
    fi
    settings put global "$APP_MARK" "$tl_v" >/dev/null 2>&1 </dev/null && TOLD=$1
}

# mark VALUE: the marker, set only when it changes, and what the app reads of it.
mark() {
    tell "$1"
    [ "$MARK" = "$1" ] && return 0
    setprop "$MARKER" "$1"
    MARK=$1
}

# vhal_pid: prints the VHAL's process id, or nothing when it is down or the image does not say.
vhal_pid() {
    vp=$(dumpsys --pid "$VHAL" 2>/dev/null </dev/null)
    case $vp in ''|*[!0-9]*) return 0 ;; esac
    printf '%s' "$vp"
}

# vhal_state: 0 when the VHAL is the one the last restore wrote to, 1 when it is down, 2 when it has restarted, 3 when
# the image gave no process id, neither at the restore nor now.
vhal_state() {
    vs_now=$(vhal_pid)
    if [ -n "$vs_now" ]; then
        [ "$vs_now" = "$VPID" ] && return 0
        return 2
    fi
    [ -n "$VPID" ] && return 1
    return 3
}

# wait_car: until car_service answers a get.
wait_car() {
    until case $(get 0x1140050e) in *"Value: "*) true ;; *) false ;; esac; do
        sleep "$POLL_S"
    done
}

# restore_all: the restore, again when the VHAL restarted during it, then the marker.
restore_all() {
    while :; do
        VPID=$(vhal_pid)
        restore
        [ "$(vhal_pid)" = "$VPID" ] && break
        say "the VHAL restarted during the restore; restoring again"
        sleep "$POLL_S"
        wait_car
    done
    mark 1
}

# save: writes the state file anew (temp file, then rename) when the state changed. The VHAL is looked at after the
# reads, so no value of a restarted VHAL is written; a restart is followed by a restore.
save() {
    snapshot
    vhal_state
    case $? in
    1)
        mark 0
        return 0 ;;
    2)
        mark 0
        say "the VHAL restarted; restoring"
        wait_car
        restore_all
        return 0 ;;
    3)
        [ -n "$NOPID" ] || say "no process id of the VHAL: nothing is saved"
        NOPID=1
        return 0 ;;
    esac
    mark 1
    sv_now=$SNAP
    [ -n "$sv_now" ] || return 0
    if [ -n "$UNSAVED" ]; then
        UNSAVED=
        LAST=$sv_now
        return 0
    fi
    [ "$sv_now" = "$LAST" ] && return 0
    if printf '%s\n' "$sv_now" > "$STATE.tmp" && sync && mv -f "$STATE.tmp" "$STATE"; then
        sync
        LAST=$sv_now
        say "saved"
    else
        say "save failed"
    fi
}

until [ "$(getprop sys.boot_completed)" = 1 ]; do
    sleep "$POLL_S"
done
TOLD=
tell 0
wait_car
say "car_service answers; restoring"

mkdir -p "$STATE_DIR"
MARK=
NOPID=
restore_all
say "restore done; polling every ${POLL_S}s"

sv_round=0
while :; do
    save
    if [ -n "$ROUNDS" ]; then
        sv_round=$((sv_round + 1))
        [ "$sv_round" -ge "$ROUNDS" ] && break
    fi
    sleep "$POLL_S"
done
exit 0
