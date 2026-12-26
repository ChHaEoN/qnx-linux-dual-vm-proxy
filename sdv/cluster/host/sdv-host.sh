#!/bin/sh
# sdv-host.sh: the three things of the Pi 4's QNX host that a file on the card decides (sdv/cluster/README.md). In the image as
# /proc/boot/sdv-host.sh, called by the start script. Without its file on the card, each part leaves the image's way.
#
#   net     /sdv/etc/net.conf   host address, mask and peer; default /proc/boot/net.default
#   ends    are the two addresses there that `net` wrote, and are they good? Exit 0 or 1; the loader (sdv-set.sh) asks
#   sshd    /sdv/etc/sshd.on    start sshd, key only, on the host's address; default: not started
#   guest   /sdv/etc/guest.on   one line, the guest's conf under /guests; default: not started. By hand too, after a
#                               guest has ended: it makes the guest's network device anew first
#
# It prints words, never an address. POSIX shell only.

ETC=/sdv/etc
IMG=/proc/boot
NET=/tmp/sdv-net

say() { echo "sdv-host: $*"; }

ipv4() {
	case $1 in ""|*[!0-9.]*|.*|*.|*..*) return 1 ;; esac
	old=$IFS; IFS=.
	set -- $1
	IFS=$old
	[ $# -eq 4 ] || return 1
	for o; do [ ${#o} -le 3 ] && [ "$o" -le 255 ] || return 1; done
}

# Is the IPv4 address $1 in loopback or RFC 1918, with no leading zero? The cluster's own rule (cl_app.c): with another
# address in the file it would not start.
private() {
	ipv4 "$1" || return 1
	case .$1 in *.0[0-9]*) return 1 ;; esac
	case $1 in
	127.*|10.*|192.168.*|172.1[6-9].*|172.2[0-9].*|172.3[01].*) ;;
	*) return 1 ;;
	esac
}

# The three values of file $1, in H, M and P; all three or the file does not count.
values() {
	H= M= P=
	while IFS== read -r k v; do
		case $k in
		""|\#*) ;;
		HOST_ADDR) H=$v ;;
		HOST_MASK) M=$v ;;
		PEER_ADDR) P=$v ;;
		*) return 1 ;;
		esac
	done < "$1"
	private "$H" && ipv4 "$M" && private "$P" && [ "$H" != "$P" ] || return 1
	case $M in 255.*) ;; *) return 1 ;; esac
}

# Would the cluster take the file $NET (cl_ends.h and cl_app.c)? Its two lines, once each, and nothing else.
ends() {
	H= P=
	[ -f $NET ] || return 1
	while IFS== read -r k v; do
		case $k,$H in HOST_ADDR,) H=$v; continue ;; esac
		case $k,$P in PEER_ADDR,) P=$v; continue ;; esac
		return 1
	done < $NET
	private "$H" && private "$P" && [ "$H" != "$P" ]
}

# The network start has set the image's address already; this changes it when the card says so.
net() {
	from=image
	if [ -f $ETC/net.conf ]; then
		if values $ETC/net.conf; then
			from=card
			ifconfig bridge0 inet "$H" netmask "$M" || from=image
		fi
		[ $from = card ] || say "net.conf not used: three values, both addresses in loopback or RFC 1918"
	fi
	if [ $from = image ]; then
		values $IMG/net.default || { say "no default address"; return 1; }
		[ ! -f $ETC/net.conf ] || ifconfig bridge0 inet "$H" netmask "$M"
	fi
	printf 'HOST_ADDR=%s\nPEER_ADDR=%s\n' "$H" "$P" > $NET
	sed -e "s/@HOST_ADDR@/$H/g" -e "s/@ORIN_ADDR@/$P/g" $IMG/ntp.conf.in > /tmp/ntp.conf
	say "address from the $from"
}

start_sshd() {
	[ -f $ETC/sshd.on ] || { say "sshd not started"; return 0; }
	[ -s $ETC/authorized_keys ] && [ -f $NET ] || { say "sshd: no key or no address"; return 1; }
	. $NET
	key=$ETC/ssh_host_ed25519_key
	if [ ! -f $key ]; then
		rm -f $key.new $key.new.pub
		ssh-keygen -q -t ed25519 -N '' -C pi4-host -f $key.new && mv -f $key.new $key ||
			{ say "sshd: no host key"; return 1; }
	fi
	/usr/sbin/sshd -f $IMG/sshd_config -o "ListenAddress=$HOST_ADDR"
	say "sshd rc=$?"
}

# The host's end of the guest's network device, vp1, is made for one guest start. So it is made anew before a start, as the image's network start makes it, and put back into the bridge it
# was in; not before the first guest since power-on, whose vp1 is the image's own. /tmp is empty at power-on; $RAN is this
# script's mark, /tmp/qhg.sh the by-hand start's. In bridge1 (cs-route-f3.sh) the bridge must not take vp1's hardware address.
RAN=/tmp/sdv-guest-ran
HAND=/tmp/qhg.sh
new_vp1() {
	b=
	for x in bridge0 bridge1; do
		case "$(ifconfig $x 2> /dev/null)" in *"member: vp1 "*) b=$x ;; esac
	done
	m=$(sysctl -n net.link.bridge.inherit_mac)
	[ -z "$b" ] || ifconfig $b deletem vp1
	ifconfig vp1 destroy
	ifconfig vp1 create up && ifconfig vp1 -txcsum -txcsum6 -tso6 -tso4 &&
		vpctl vp1 peer=/dev/qvm/qnx-guest-2/guest_to_host bind=/dev/vdevpeers/vp1 || return 1
	[ -n "$b" ] || return 0
	[ $b = bridge0 ] || sysctl -w net.link.bridge.inherit_mac=0 > /dev/null
	ifconfig $b addm vp1
	r=$?
	[ -z "$m" ] || sysctl -w "net.link.bridge.inherit_mac=$m" > /dev/null
	return $r
}

# 20 s after the panel: time to remove the file on the console before the guest starts.
guest() {
	[ -f $ETC/guest.on ] || { say "guest not started"; return 0; }
	sleep 20
	[ -f $ETC/guest.on ] || { say "guest not started"; return 0; }
	c=
	read -r c < $ETC/guest.on
	case $c in *[!A-Za-z0-9./_-]*|*..*) c= ;; /guests/*.qvmconf) ;; *) c= ;; esac
	[ -n "$c" ] && [ -f "$c" ] || { say "guest.on names no conf under /guests"; return 1; }
	PATH=$PATH:/proc/boot:/sbin:/usr/sbin
	! pidin arg | grep '[q]vm @' > /dev/null || { say "a guest runs already"; return 1; }
	if [ -f $RAN ] || [ -f $HAND ]; then
		new_vp1 > /dev/null 2>&1 || { say "guest: vp1 not made, not started"; return 1; }
	fi
	: > $RAN || { say "guest: no mark, not started"; return 1; }
	dtach -n /qhg.dt qvm "@$c"
	say "guest rc=$?"
}

case $1 in
net) net ;;
ends) ends ;;
sshd) start_sshd ;;
guest) guest ;;
*) echo "usage: sdv-host.sh net | ends | sshd | guest"; exit 2 ;;
esac
