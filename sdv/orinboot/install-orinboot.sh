#!/bin/sh
# install-orinboot.sh -- the Orin's network steps at boot: install them, take them off, look at them. Root, on the Orin.
#
#   install-orinboot.sh install --link FILE [--bridge-user NAME]
#   install-orinboot.sh remove
#   install-orinboot.sh check
#
# install: writes LINK_IF, ORIN_LINK_ADDR and LINK_PREFIX of FILE (KEY=VALUE; never sourced) to /etc/sdv-local/link.conf,
#   root only, puts the hook into NetworkManager's dispatcher.d, and enables sdv-link.service; with --bridge-user, sdv-bridge.service too (br0 and tap-qnx for NAME).
#   It starts nothing: the next boot does, or `systemctl start sdv-bridge sdv-link`. Can be run again.
# remove: stops and removes both units and their files. br0 and tap-qnx stay until the next boot.
# check: read only; "ok" or "FAIL <what>" per item. No address is printed.
#
# Test hooks: SDV_BOOT_ROOT (a prefix for every path written), SDV_BOOT_SYSTEMCTL.
here=$(cd "$(dirname "$0")" && pwd)
root=${SDV_BOOT_ROOT:-}
sysctl=${SDV_BOOT_SYSTEMCTL:-systemctl}
etc=$root/etc/sdv-local
sbin=$root/usr/local/sbin
units=$root/etc/systemd/system
hook=$root/etc/NetworkManager/dispatcher.d/50-sdv-link
bridge=$here/../../scripts/orin/setup-bridge-orin.sh

refuse() { echo "refused: $*" >&2; exit 2; }
fail() { echo "failed: $*" >&2; exit 1; }

# put MODE SRC DST: whole under another name first, so a power cut leaves the old file or the new one
put() { install -m "$1" "$2" "$3.new" && sync "$3.new" && mv -f "$3.new" "$3" || fail "$(basename "$3")"; }

cmd=${1:-}
[ -n "$cmd" ] || refuse "usage: install --link FILE [--bridge-user NAME] | remove | check"
shift
link=
user=
while [ $# -gt 0 ]; do
    case $1 in
    --link) [ $# -ge 2 ] || refuse "--link needs a file"; link=$2; shift 2 ;;
    --bridge-user) [ $# -ge 2 ] || refuse "--bridge-user needs a login"; user=$2; shift 2 ;;
    *) refuse "unknown argument $1" ;;
    esac
done

case $cmd in
install)
    [ -f "$link" ] || refuse "--link needs a file"
    if [ -n "$user" ]; then
        [ "$user" != root ] && id "$user" >/dev/null 2>&1 || refuse "--bridge-user is no login but root's"
        [ -f "$bridge" ] || refuse "scripts/orin/setup-bridge-orin.sh is not beside this package"
    fi
    umask 077
    tmp=$(mktemp) || fail "mktemp"
    trap 'rm -f "${tmp:?}"' EXIT
    for k in LINK_IF ORIN_LINK_ADDR LINK_PREFIX; do
        v=$(sed -n "s/^$k=//p" "$link" | tr -d '\r' | tail -n 1)
        [ -n "$v" ] || refuse "$k is not in the file"
        printf '%s=%s\n' "$k" "$v" >>"$tmp"
    done
    # the script's own reading of the file; a missing address is 1 here, a value or a subnet it refuses is 2
    said=$(SDV_LINK_CONF=$tmp sh "$here/sdv-link.sh" check 2>&1)
    [ $? -ne 2 ] || refuse "$said"
    (umask 022 && mkdir -p "$etc" "$sbin" "$units" "${hook%/*}") || fail "mkdir"
    put 0600 "$tmp" "$etc/link.conf"
    put 0755 "$here/sdv-link.sh" "$sbin/sdv-link.sh"
    put 0755 "$here/sdv-link.dispatcher" "$hook"
    put 0644 "$here/sdv-link.service" "$units/sdv-link.service"
    set -- sdv-link.service
    if [ -n "$user" ]; then
        printf 'SUDO_USER=%s\n' "$user" >"$tmp"
        put 0644 "$tmp" "$etc/bridge.env"
        put 0755 "$bridge" "$sbin/sdv-setup-bridge.sh"
        put 0644 "$here/sdv-bridge.service" "$units/sdv-bridge.service"
        set -- "$@" sdv-bridge.service
    fi
    "$sysctl" daemon-reload && "$sysctl" enable "$@" || fail "enable"
    sync
    echo "installed: $*"
    ;;
remove)
    for u in sdv-link.service sdv-bridge.service; do
        [ -f "$units/$u" ] || continue
        "$sysctl" disable --now "$u" || fail "$u is not stopped: nothing of it is removed"
        rm -f "${units:?}/${u:?}"
    done
    rm -f "${hook:?}" "${etc:?}/link.conf" "${etc:?}/bridge.env" "${sbin:?}/sdv-link.sh" "${sbin:?}/sdv-setup-bridge.sh"
    "$sysctl" daemon-reload
    sync
    echo removed
    ;;
check)
    rc=0
    item() { if [ "$2" = 0 ]; then echo "ok $1"; else echo "FAIL $1"; rc=1; fi; }
    for u in sdv-link sdv-bridge; do
        [ "$u" = sdv-link ] || [ -f "$units/$u.service" ] || continue
        [ "$("$sysctl" is-enabled $u.service 2>/dev/null)" = enabled ]; item "$u enabled" $?
        [ "$("$sysctl" is-active $u.service 2>/dev/null)" = active ]; item "$u active" $?
    done
    [ -x "$hook" ]; item "NetworkManager's hook" $?
    SDV_LINK_CONF=$etc/link.conf sh "$sbin/sdv-link.sh" check; item "link" $?
    exit $rc
    ;;
*) refuse "usage: install --link FILE [--bridge-user NAME] | remove | check" ;;
esac
