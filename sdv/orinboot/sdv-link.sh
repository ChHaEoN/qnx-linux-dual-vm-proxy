#!/bin/sh
# sdv-link.sh -- the Orin's address on the boards' switch, at boot (sdv-link.service) or by hand. Run as root.
#
#   sdv-link.sh up      the address on the interface; a second run finds nothing to do
#   sdv-link.sh down    this script's address, route and hold taken away again
#   sdv-link.sh check   read only: ok (0), absent (0: no such interface), what is missing (1), or refused (2)
#   sdv-link.sh yield   as `down`, but only when the subnet now overlaps another interface's or the interface carries the
#                       default route; NetworkManager's dispatcher calls it when an address changes (sdv-link.dispatcher)
#
# Reads /etc/sdv-local/link.conf (LINK_IF, ORIN_LINK_ADDR, LINK_PREFIX; other lines are ignored; never sourced). No
# address is printed. No setting of the Wi-Fi is changed. A wireless interface, a bridge's port, the default route's
# interface and a subnet that overlaps another interface's are refused before anything changes; the last two are read
# again at the end of `up`, by `check` and by `yield`, since the Wi-Fi's address can come later. With no such interface,
# `up` waits for it up to SDV_LINK_WAIT seconds, then ends with 0 and nothing changed.
#
# up: NetworkManager, when it runs, is told to leave the interface alone (until the next boot), then link up, address,
#   and an `unreachable` route for the link's subnet behind the interface's own, so that with the interface down
#   nothing meant for the boards leaves by the default route.
# Exit: 0 done or nothing to do; 1 a step or its read-back failed (what was done is undone); 2 refused.
#
# Test hooks: SDV_LINK_CONF, SDV_LINK_SYS, SDV_LINK_RUN; ip and nmcli are found by PATH.
conf=${SDV_LINK_CONF:-/etc/sdv-local/link.conf}
sys=${SDV_LINK_SYS:-/sys/class/net}
run=${SDV_LINK_RUN:-/run/sdv-link}
wait=${SDV_LINK_WAIT:-30}
metric=4000000000

say() { echo "sdv-link: $*"; }
refuse() { say "refused: $*"; exit 2; }
val() { sed -n "s/^$1=//p" "$conf" | tr -d '\r' | tail -n 1; }

# net ADDR PREFIX: the subnet's own address; fails when ADDR is not an IPv4 address with a host part of its own
net() {
    echo "$1.$2" | awk -F. '
        NF != 5 { exit 1 }
        { for (i = 1; i <= 5; i++) if ($i !~ /^[0-9][0-9]?[0-9]?$/) exit 1
          for (i = 1; i <= 4; i++) { if ($i > 255) exit 1; a = a * 256 + $i }
          if ($5 < 8 || $5 > 30) exit 1
          size = 2 ^ (32 - $5); n = a - a % size
          if (a == n || a == n + size - 1) exit 1
          printf "%d.%d.%d.%d\n", int(n / 16777216), int(n / 65536) % 256, int(n / 256) % 256, n % 256 }'
}

# overlaps: does another interface hold an address in the link's subnet, or hold a subnet around it?
overlaps() {
    ip -4 -o addr show | awk -v dev="$dev" -v link="$addr/$prefix" '
        function num(s,  p) { split(s, p, "."); return ((p[1] * 256 + p[2]) * 256 + p[3]) * 256 + p[4] }
        BEGIN { split(link, l, "/") }
        { n = $2; sub(/@.*/, "", n); if (n == dev) next
          for (i = 3; i < NF; i++) if ($i == "inet") {
              if (split($(i + 1), o, "/") < 2) o[2] = 32
              m = o[2] + 0 < l[2] + 0 ? o[2] : l[2]; s = 2 ^ (32 - m)
              if (int(num(o[1]) / s) == int(num(l[1]) / s)) hit = 1 } }
        END { exit !hit }'
}

others() { ip -4 -o addr show dev "$dev" scope global | awk -v a="$addr/$prefix" '{ for (i = 3; i < NF; i++) if ($i == "inet" && $(i + 1) != a) print $(i + 1) }'; }
held() { ip -4 -o addr show dev "$dev" | awk -v a="$addr/$prefix" '{ for (i = 3; i < NF; i++) if ($i == "inet" && $(i + 1) == a) f = 1 } END { exit !f }'; }
isup() { ip -o link show dev "$dev" | grep -Eq '<([^>]*,)?UP(,[^>]*)?>'; }
guarded() { ip -4 route show type unreachable | grep -q "^unreachable $subnet/$prefix .*metric $metric"; }
defdev() { ip -4 route show default | sed -n 's/.* dev \([^ ]*\).*/\1/p'; }
nm() { command -v nmcli >/dev/null 2>&1 && [ "$(nmcli -t -f RUNNING general 2>/dev/null)" = running ]; }
nmstate() { nmcli -t -f DEVICE,STATE device status 2>/dev/null | awk -F: -v d="$dev" '$1 == d { print $2; exit }'; }

down() {
    rc=0
    ! guarded || ip -4 route del unreachable "$subnet/$prefix" metric $metric || rc=1
    if [ -e "$sys/$dev" ]; then
        ! held || ip addr del "$addr/$prefix" dev "$dev" || rc=1
        if [ -f "$run/held" ]; then
            ! nm || nmcli device set "$dev" managed yes >/dev/null 2>&1 || rc=1
        fi
    fi
    rm -f "${run:?}/held"
    return $rc
}
# conflict: sets why when the link must not be up: the two refusals that another interface's later address can cause
conflict() {
    why=
    if defdev | grep -qxF "$dev"; then
        why="$dev carries the default route"
    elif overlaps; then
        why="the link's subnet overlaps another interface's"
    fi
    [ -n "$why" ]
}
undo() { say "failed: $*"; down || say "failed: not everything was undone"; exit 1; }

case ${1:-} in up | down | check | yield) ;; *) echo "usage: $0 up | down | check | yield" >&2; exit 2 ;; esac
[ $# -eq 1 ] || { echo "usage: $0 up | down | check | yield" >&2; exit 2; }
[ -r "$conf" ] || refuse "link.conf cannot be read"
dev=$(val LINK_IF)
addr=$(val ORIN_LINK_ADDR)
prefix=$(val LINK_PREFIX)
case $dev in "" | . | .. | lo | *[!A-Za-z0-9_.-]*) refuse "LINK_IF is no interface name" ;; esac
[ ${#dev} -le 15 ] || refuse "LINK_IF is no interface name"
subnet=$(net "$addr" "$prefix") || refuse "ORIN_LINK_ADDR and LINK_PREFIX are no host's address"

if [ "$1" = down ]; then
    down || { say "failed: not everything was taken away"; exit 1; }
    say "taken away"
    exit 0
fi

if [ "$1" = yield ]; then
    held || guarded || exit 0
    conflict || exit 0
    down || { say "failed: $why, and not everything was taken away"; exit 1; }
    say "taken away: $why"
    exit 0
fi

if [ "$1" = check ]; then
    [ -e "$sys/$dev" ] || { say "absent"; exit 0; }
    ! conflict || refuse "$why"
    bad=
    held || bad="$bad address"
    isup || bad="$bad link"
    guarded || bad="$bad guard"
    [ -z "$bad" ] || { say "missing:$bad"; exit 1; }
    say "ok"
    exit 0
fi

n=0
while [ ! -e "$sys/$dev" ]; do
    [ $n -lt "$wait" ] || { say "no interface $dev: nothing done"; exit 0; }
    sleep 1
    n=$((n + 1))
done
[ ! -e "$sys/$dev/wireless" ] && [ ! -e "$sys/$dev/phy80211" ] || refuse "$dev is wireless"
[ ! -e "$sys/$dev/master" ] || refuse "$dev is a bridge's port"
! conflict || refuse "$why"

if nm; then
    # at boot NetworkManager may answer before it has looked at the interface
    n=0
    while s=$(nmstate); [ -z "$s" ] && [ $n -lt "$wait" ]; do
        sleep 1
        n=$((n + 1))
    done
    case $s in
    "") refuse "NetworkManager does not know $dev" ;;
    unmanaged) ;;
    *)
        mkdir -p "$run" && : >"$run/held" || undo "the state folder"
        nmcli device set "$dev" managed no >/dev/null 2>&1 || undo "NetworkManager's hold"
        n=0
        while [ "$(nmstate)" != unmanaged ]; do
            [ $n -lt 5 ] || undo "NetworkManager's hold"
            sleep 1
            n=$((n + 1))
        done
        ;;
    esac
fi
[ -z "$(others)" ] || { down; refuse "$dev holds another address"; }
ip link set dev "$dev" up || undo "link up"
held || ip addr add "$addr/$prefix" dev "$dev" || undo "address"
guarded || ip -4 route add unreachable "$subnet/$prefix" metric $metric || undo "guard route"
held && isup && guarded || undo "read-back"
! conflict || { down || say "failed: not everything was undone"; refuse "$why"; }
say "ok on $dev"
