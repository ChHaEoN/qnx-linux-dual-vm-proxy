#!/bin/sh
# install-orin.sh -- put chrony and the time gate on the Orin, or take them off again. Run as root, on the Orin.
#
#   install-orin.sh install --debs DIR --sums FILE --switch-addr A --client A1 --client A2
#   install-orin.sh remove  --debs DIR --sums FILE [--timesyncd FILE]
#   install-orin.sh --check
#
# DIR holds .deb files and FILE their sha256 list (`sha256sum` format). Nothing is downloaded. Every file in DIR must be
# listed and match, and every listed file must be there; DIR must also hold systemd-timesyncd's .deb, the way back.
# install: installs chrony, and from DIR only what is not installed at all (an installed library is never replaced); dpkg
#   takes systemd-timesyncd off in the same run (chrony conflicts with it). Then renders orin/chrony.conf.in,
#   writes /etc/default/chrony, the gate, its unit, the clock floor's and the late look's units and /etc/default/sdv-time-gate (--server A1 A2),
#   enables the three units, restarts chrony. The gate then waits up to 90 s for a network source.
# remove: puts systemd-timesyncd from DIR back in chrony's place and takes the gate off. The file is the one that fits the
#   installed systemd, or the one named with --timesyncd FILE.
# Both check every dependency first and change nothing when one is not met, or when no systemd-timesyncd file in DIR fits
# the installed systemd. When install fails after that, it puts systemd-timesyncd back. Both can be run again after a power cut.
# Both refuse while the stack, an app, the AAOS sink or the updater runs: by its process, or by a running container with
# one of their labels. When Docker is there and does not answer, they refuse too.
# --check: read only; prints "ok" or "FAIL <what>" per item.
#
# Test hooks: SDV_TIME_ROOT (a prefix for every path written), SDV_TIME_DPKG, SDV_TIME_SYSTEMCTL, SDV_TIME_PS,
# SDV_TIME_DOCKER, SDV_TIME_BUSY (the ps patterns, one egrep expression).
here=$(cd "$(dirname "$0")" && pwd)
root=${SDV_TIME_ROOT:-}
dpkg=${SDV_TIME_DPKG:-dpkg}
sysctl=${SDV_TIME_SYSTEMCTL:-systemctl}
psx=${SDV_TIME_PS:-ps}
docker=${SDV_TIME_DOCKER:-docker}
native='sdv-(cockpit-orin|cockpit-push|ota-pi5|claim-bridge|car-state|cluster-backup|scene-send|app-status|overspeed|drive-state|hold|display-egress|stack-keeper|fault-log|fault-watch|platform-switch)|sdv_drive_node|sdv_scene_node|sdv_backup_node|cl-feed|cl-super|lc-super'
busy=${SDV_TIME_BUSY:-"stack\\.py|cluster/feed\\.py|ota_lite\\.py|ota_pi5\\.py|vhal_sink|vhal_orin|cockpit_agent|sdv-stack|$native"}
labels='sdv.stack.run sdv.ota.app sdv.aaos.tap sdv.aaos.motion sdv.aaos.adb'

die() { echo "refused: $*" >&2; exit 2; }
fail() { echo "failed: $*" >&2; exit 1; }

cmd=${1:-}
[ -n "$cmd" ] || die "usage: install|remove|--check"
shift
debs=
tsname=
sums=
saddr=
c1=
c2=
while [ $# -gt 0 ]; do
    case $1 in
        --debs) [ $# -ge 2 ] || die "--debs needs a folder"; debs=$2; shift 2 ;;
        --sums) [ $# -ge 2 ] || die "--sums needs a file"; sums=$2; shift 2 ;;
        --timesyncd) [ $# -ge 2 ] || die "--timesyncd needs a file name"; tsname=$2; shift 2 ;;
        --switch-addr) [ $# -ge 2 ] || die "--switch-addr needs a value"; saddr=$2; shift 2 ;;
        --client)
            [ $# -ge 2 ] || die "--client needs a value"
            if [ -z "$c1" ]; then c1=$2; elif [ -z "$c2" ]; then c2=$2; else die "two --client only"; fi
            shift 2
            ;;
        *) die "unknown argument $1" ;;
    esac
done

etc=$root/etc
sbin=$root/usr/local/sbin
unitdir=$root/etc/systemd/system

okaddr() {
    case $1 in *[!0-9.]*|'') return 1 ;; esac
    # four numbers up to 255: chronyd does not start on a bindaddress it cannot read
    echo "$1" | awk -F. 'NF != 4 { exit 1 } { for (i = 1; i <= 4; i++) if ($i !~ /^[0-9][0-9]?[0-9]?$/ || $i > 255) exit 1 }'
}

check_busy() {
    if "$psx" -eo args 2>/dev/null | grep -E "$busy" | grep -v grep >/dev/null 2>&1; then
        die "the stack, an app or the updater is running"
    fi
    # `stack.py up` ends and leaves only containers, whose command lines do not name it
    if command -v "$docker" >/dev/null 2>&1; then
        for l in $labels; do
            ids=$("$docker" ps -q --filter "label=$l" 2>/dev/null) || die "docker does not say what runs"
            [ -z "$ids" ] || die "a container with the label $l is running"
        done
    fi
    if "$sysctl" is-active ota-reconcile.service 'ota-reconcile-*' 2>/dev/null | grep -qx active; then   # each place's own
        die "ota-reconcile.service is active"
    fi
}

# every .deb in DIR is listed and matches; every listed file is there
check_files() {
    [ -n "$debs" ] && [ -d "$debs" ] || die "--debs needs a folder"
    [ -n "$sums" ] && [ -f "$sums" ] || die "--sums needs a file"
    n=0
    for f in "$debs"/*.deb; do
        [ -f "$f" ] || continue
        n=$((n + 1))
        b=$(basename "$f")
        want=$(awk -v b="$b" '{ n = $2; sub(/^\*/, "", n); if (n == b) print $1 }' "$sums")
        [ -n "$want" ] || die "$b is not in the sha256 list"
        got=$(sha256sum "$f" | cut -d' ' -f1)
        [ "$got" = "$want" ] || die "$b does not match its sha256"
    done
    [ "$n" -gt 0 ] || die "no .deb file in the folder"
    while read -r h name; do
        [ -n "$h" ] || continue
        name=${name#\*}
        [ -f "$debs/$name" ] || die "$name is listed but missing"
    done <"$sums"
    ls "$debs"/systemd-timesyncd_*.deb >/dev/null 2>&1 || die "no systemd-timesyncd .deb in the folder (the way back)"
}

# the version of an installed package; nothing when it is not installed (`dpkg -s` gives 0 for a removed one, too)
have() {
    "$dpkg" -s "$1" 2>/dev/null | awk '/^Status:/ { ok = ($0 ~ / ok installed$/) } /^Version:/ && ok { print $2; exit }'
}

# depsok FILE [FILE...]: every dependency of the first file is installed, or is one of the other files
depsok() {
    f=$1
    shift
    pre=$("$dpkg" -f "$f" Pre-Depends) && dep=$("$dpkg" -f "$f" Depends) || { echo "cannot read $f" >&2; return 1; }
    printf '%s\n%s\n' "$pre" "$dep" | tr ',' '\n' | {
        rc=0
        while read -r group; do
            [ -n "$group" ] || continue
            met=0
            while read -r name op ver; do
                name=${name%%:*}
                op=${op#\(}
                ver=${ver%\)}
                v=$(have "$name")
                for g in "$@"; do
                    case ${g##*/} in "$name"_*) v=$("$dpkg" -f "$g" Version) ;; esac
                done
                [ -n "$v" ] || continue
                if [ -z "$op" ] || "$dpkg" --compare-versions "$v" "$op" "$ver"; then met=1; fi
            done <<EOT
$(echo "$group" | tr '|' '\n')
EOT
            [ "$met" = 1 ] || { echo "$(basename "$f") needs $group" >&2; rc=1; }
        done
        exit $rc
    }
}

# the systemd-timesyncd file that fits the installed systemd: sets ts
pick_ts() {
    ts=
    if [ -n "$tsname" ]; then
        [ -f "$debs/$tsname" ] || die "$tsname is not in the folder"
        depsok "$debs/$tsname" || die "$tsname does not fit the installed systemd"
        ts=$debs/$tsname
        return
    fi
    for t in "$debs"/systemd-timesyncd_*.deb; do
        depsok "$t" 2>/dev/null || continue
        [ -z "$ts" ] || die "several systemd-timesyncd files: name the one of the release with --timesyncd"
        ts=$t
    done
    [ -n "$ts" ] || die "no systemd-timesyncd .deb in the folder fits the installed systemd (the way back)"
}

# swap OLD FILE...: install FILEs; dpkg takes OLD off in the same run, once it is marked so. Configuration files: no question
swap() {
    old=$1
    shift
    [ -z "$(have "$old")" ] || echo "$old deinstall" | "$dpkg" --set-selections
    DEBIAN_FRONTEND=noninteractive "$dpkg" --force-confdef --force-confold -i "$@" </dev/null
}

# systemd-timesyncd back in chrony's place, the gate off
way_back() {
    if ! swap chrony "$ts"; then
        "$dpkg" -r chrony
        "$dpkg" --force-confdef --force-confold -i "$ts" </dev/null || return 1
    fi
    echo "systemd-timesyncd install" | "$dpkg" --set-selections
    "$sysctl" disable --now sdv-time-late.service sdv-time-gate.service sdv-clock-floor.service 2>/dev/null
    rm -f "$unitdir/sdv-time-late.service" "$unitdir/sdv-time-gate.service" "$unitdir/sdv-clock-floor.service" "$sbin/sdv-time-gate.sh" "$etc/default/sdv-time-gate"
    rm -rf "$root/run/sdv-time"
    "$sysctl" daemon-reload
    "$sysctl" enable --now systemd-timesyncd.service
    sync
    [ "$("$sysctl" is-active systemd-timesyncd.service 2>/dev/null)" = active ]
}

undo() {
    echo "failed: $*; putting systemd-timesyncd back" >&2
    way_back || fail "no time service: run remove"
    exit 1
}

render() {
    sed -e "s|@SWITCH_ADDR@|$saddr|g" "$here/orin/chrony.conf.in"
}

case $cmd in
install)
    okaddr "$saddr" && okaddr "$c1" && okaddr "$c2" || die "--switch-addr and two --client addresses are needed"
    check_files
    check_busy
    pick_ts
    set --
    for f in "$debs"/*.deb; do
        p=${f##*/}
        p=${p%%_*}
        [ "$p" != systemd-timesyncd ] || continue
        if [ "$p" = chrony ] || [ -z "$(have "$p")" ]; then set -- "$@" "$f"; fi
    done
    case " $*" in */chrony_*) ;; *) die "no chrony .deb in the folder" ;; esac
    for f in "$@"; do
        depsok "$f" "$@" || die "a dependency is not met; nothing was changed"
    done
    [ -f "$here/orin/chronyd.default" ] && [ -f "$here/guest/sdv-time-gate.sh" ] &&
        [ -f "$here/orin/sdv-clock-floor.service" ] && [ -f "$here/orin/sdv-time-late.service" ] || die "package files missing"
    mkdir -p "$etc/chrony" "$etc/default" "$sbin" "$unitdir" || fail "mkdir"
    [ -f "$etc/chrony/chrony.conf" ] && [ ! -f "$etc/chrony/chrony.conf.pre-ts1" ] && cp -p "$etc/chrony/chrony.conf" "$etc/chrony/chrony.conf.pre-ts1"
    swap systemd-timesyncd "$@" || undo "dpkg -i"
    render >"$etc/chrony/chrony.conf" || undo "render"
    install -m 0644 "$here/orin/chronyd.default" "$etc/default/chrony" || undo "default"
    install -m 0755 "$here/guest/sdv-time-gate.sh" "$sbin/sdv-time-gate.sh" || undo "gate"
    install -m 0644 "$here/guest/sdv-time-gate.service" "$unitdir/sdv-time-gate.service" || undo "unit"
    install -m 0644 "$here/orin/sdv-clock-floor.service" "$unitdir/sdv-clock-floor.service" || undo "floor unit"
    install -m 0644 "$here/orin/sdv-time-late.service" "$unitdir/sdv-time-late.service" || undo "late unit"
    printf 'SDV_TIME_GATE_ARGS=--server %s %s\n' "$c1" "$c2" >"$etc/default/sdv-time-gate" || undo "gate args"
    "$sysctl" daemon-reload || undo "daemon-reload"
    "$sysctl" enable sdv-time-gate.service sdv-clock-floor.service sdv-time-late.service chrony.service || undo "enable"
    # a power cut from here on must not find an empty conf
    sync
    "$sysctl" restart chrony.service || undo "restart chrony"
    "$sysctl" restart sdv-time-gate.service || fail "gate"
    "$sysctl" restart sdv-time-late.service || fail "late look"
    echo installed
    ;;
remove)
    check_files
    check_busy
    pick_ts
    way_back || fail "systemd-timesyncd is not active"
    echo removed
    ;;
--check)
    rc=0
    item() { if [ "$2" = 0 ]; then echo "ok $1"; else echo "FAIL $1"; rc=1; fi; }
    [ -n "$(have chrony)" ]; item "chrony installed" $?
    [ -z "$(have systemd-timesyncd)" ]; item "timesyncd gone" $?
    [ -x "$sbin/sdv-time-gate.sh" ]; item "gate script" $?
    [ -f "$unitdir/sdv-time-gate.service" ]; item "gate unit" $?
    [ -L "$unitdir/chrony.service.wants/sdv-time-gate.service" ]; item "gate starts with chrony" $?
    [ -f "$unitdir/sdv-clock-floor.service" ] && [ -L "$unitdir/chrony.service.wants/sdv-clock-floor.service" ]; item "clock floor" $?
    [ -f "$unitdir/sdv-time-late.service" ] && [ -L "$unitdir/chrony.service.wants/sdv-time-late.service" ]; item "late look" $?
    grep -q '^SDV_TIME_GATE_ARGS=--server ' "$etc/default/sdv-time-gate" 2>/dev/null; item "gate args" $?
    c=$etc/chrony/chrony.conf
    grep -Eq '^[[:space:]]*(makestep|allow|local)([[:space:]]|$)' "$c" 2>/dev/null; r=$?; [ "$r" = 0 ] && r=1 || r=0
    [ -f "$c" ] || r=1
    item "conf has no makestep, allow or local" $r
    grep -q '^cmdport 0$' "$c" 2>/dev/null; item "cmdport 0" $?
    grep -q '^minsources 2$' "$c" 2>/dev/null; item "minsources 2" $?
    grep -q '^maxslewrate 200$' "$c" 2>/dev/null; item "maxslewrate 200" $?
    [ "$("$sysctl" is-active chrony.service 2>/dev/null)" = active ]; item "chrony active" $?
    [ -f "$root/run/sdv-time/state" ]; item "gate state" $?
    exit $rc
    ;;
*) die "usage: install|remove|--check" ;;
esac
