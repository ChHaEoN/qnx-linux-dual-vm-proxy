#!/bin/bash
{   # the whole script is one group: bash reads it to the closing brace, the last line, before it runs any of it
# pf-cloud-day.sh -- the cloud-on board-day preflight: read-only checks on the Orin before a day whose board talks
# to the cloud over its Wi-Fi (sdv/boardday).
#
#   orin "bash -s -- --shape out|link [--eth IF] [--connector-env F] [--registry-file F]" < sdv/boardday/pf-cloud-day.sh
#
# It is fed over the session's stdin from the day's tree and leaves nothing on the board. --shape is the day's
# declared shape, never guessed: `out` (the Ethernet has no cable) or `link` (the Ethernet on the boards' switch, which
# has no uplink). --eth names the Ethernet (default enP8p1s0). --connector-env names the board's connector.env (default
# $HOME/sdv-device/connector.env), whose SDV_TWIN_ENDPOINT is the IoT endpoint. --registry-file, on an OTA day only,
# names ota-lite's root-only registry file: its `registry` host and the ECR API and S3 hosts of that host's region are
# routed too. W is the one interface with /sys/class/net/<if>/wireless.
#
#   PF-1  the Wi-Fi is the uplink: W up, with carrier and an IPv4 address; every IPv4 and IPv6 default route names W
#         and no other device (at least one IPv4 default; unreachable, blackhole, prohibit and throw entries carry
#         nothing and are passed over)
#   PF-2  the cloud's endpoints route through the Wi-Fi: every address `getent ahosts` gives for each host,
#         `ip route get` names W; a host that does not resolve, or an address with no route, is NOT
#   PF-3  the Ethernet as declared (and not W). out: no carrier (or down), no IPv4 address, no global IPv6 address.
#         link: carrier, exactly one IPv4 address, inside an RFC 1918 /24, no global IPv6 address, no route on it with
#         a `via` and none a default
#   PF-4  no forwarding between the links: IPv4 forwards when net.ipv4.ip_forward or W's or E's own
#         net.ipv4.conf.<if>.forwarding is 1, IPv6 when net.ipv6.conf.all.forwarding is 1. For each family that
#         forwards, `iptables -S` (or `ip6tables -S`) has policy FORWARD DROP and no ACCEPT rule in FORWARD,
#         DOCKER-USER, DOCKER-FORWARD or any chain a jump or goto from them reaches (a reached chain's rules are judged
#         on their own, not narrowed by the jump) that names W and E as -i/-o in either order, or whose sides could
#         carry W and E (a side left out or negated counts as any; a docker0 or br- side carries neither) unless it
#         accepts replies only (conntrack RELATED,ESTABLISHED); a quoted value (a comment) is one word, never read as
#         options, and a quote left open is NOT. Then `nft list ruleset` has no forward hook in an inet, ip or ip6
#         table that is not one of iptables-nft's
#   PF-5  E in no bridge: no /sys/class/net/E/master, and, when br0 exists, `ip -br link show master br0` lacks E
#   PF-6  nothing listening on the Wi-Fi side: every listener of `ss -Hltunp` is bound to loopback, br0's or docker0's
#         address or interface, or (link) E's; a wildcard or W listener passes only as sshd tcp 22 or the DHCP client
#         udp 68 on W; anything else is NOT, naming process name and port only
#   PF-7  the Ethernet rule restated; in the link shape E's carrier_down_count is read as zero or not (observed,
#         no verdict)
#   PF-8  the record line: links: wifi W uplink; ethernet E out|link (no uplink)
#
# Each check prints one line, `PF-n PASS <check>` or `PF-n NOT <check>: <why>`; the last line is `pf: ALL PASS` (exit
# 0) or `pf: NOT <n> of 8` (exit 2); a usage error exits 3 before anything is read. Root reads (iptables, ip6tables,
# nft, ss, the registry file) go through `sudo -n` only: a refusal, or a read that fails, is NOT, never read as empty.
# Nothing printed holds an address, a host name, an SSID, a MAC or the board's hostname: only interface names, process
# names and port numbers. It changes no setting: no ip write, no sysctl write, no iptables or nft write, no nmcli.
# PF_SYSFS names a stand-in for /sys: the tests' only seam. The script is one brace group, read whole before it
# runs, and its stdin is closed first: a feed cut short runs nothing, and no child reads the rest of the feed.
#
# Does not demonstrate: isolation (a route and a ruleset read at one moment; Docker may add rules after the
# preflight); that the endpoints answer or that TLS works; that the cable went in with the Orin off; anything about the
# Wi-Fi's load; the Pis' state.
set -u
export LC_ALL=C
exec 0< /dev/null   # fed on stdin: no child may read the rest of the feed

SYS=${PF_SYSFS:-/sys}
NET=$SYS/class/net
SHAPE=
ETH=enP8p1s0
CENV=${HOME:-}/sdv-device/connector.env
REGF=
NAME_RE='^[A-Za-z0-9_.:-]{1,15}$'
HOST_RE='^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$'
ECR_RE='^[0-9]{12}\.dkr\.ecr\.([a-z0-9-]+)\.amazonaws\.com$'
TABLE_RE='^table[[:space:]]+([a-z0-9]+)[[:space:]]+([^[:space:]]+)[[:space:]]*\{'
FWD_RE='hook[[:space:]]+forward([[:space:];]|$)'
PROC_RE='\(\("([^"]*)"|\),\("([^"]*)"'
QSTR_RE='"([^"\\]|\\.)*"'
ADDR_RE='^[0-9.]*\.[0-9.]*$'

usage() {
	echo "pf: usage error: $1" >&2
	echo "usage: bash -s -- --shape out|link [--eth IF] [--connector-env F] [--registry-file F] < pf-cloud-day.sh" >&2
	exit 3
}

seen=
while [ $# -gt 0 ]; do
	case $1 in
	--shape|--eth|--connector-env|--registry-file)
		[ $# -ge 2 ] || usage "$1 needs a value"
		case " $seen " in *" $1 "*) usage "$1 given twice" ;; esac
		seen="$seen $1"
		[ -n "$2" ] || usage "$1 is empty"
		case $1 in
		--shape) SHAPE=$2 ;;
		--eth) ETH=$2 ;;
		--connector-env) CENV=$2 ;;
		--registry-file) REGF=$2 ;;
		esac
		shift 2 ;;
	*) usage "unknown argument" ;;
	esac
done
case $SHAPE in
out|link) ;;
'') usage "no --shape (out or link)" ;;
*) usage "unknown shape (out or link)" ;;
esac
[[ $ETH =~ $NAME_RE ]] && [ "${ETH:0:1}" != - ] || usage "--eth is not an interface name"

NOTS=0
R=

verdict() {   # verdict N TITLE RC
	if [ "$3" = 0 ]; then
		echo "PF-$1 PASS $2"
	else
		echo "PF-$1 NOT $2: $R"
		NOTS=$((NOTS + 1))
	fi
}

rd() {   # rd FILE VAR: the file's first line into VAR; 1 when unreadable
	local v
	IFS= read -r v 2> /dev/null < "$1" || [ -n "${v:-}" ] || return 1
	printf -v "$2" '%s' "$v"
}

safe() {   # an interface or process name (or a port) as printed, or ? (also for a name in an address's form)
	if [[ $1 =~ $NAME_RE ]] && [[ $1 != *:* ]] && ! [[ $1 =~ $ADDR_RE ]]; then printf '%s' "$1"; else printf '?'; fi
}

addrs() {   # addrs DEV FAM: the addresses (no prefix) of FAM (inet|inet6) on DEV, one a line, into OUT; 1 when unread
	local o line t i
	o=$(ip -o addr show dev "$1" 2> /dev/null) || return 1
	OUT=
	while IFS= read -r line; do
		read -ra t <<< "$line"
		for ((i = 0; i < ${#t[@]} - 1; i++)); do
			if [ "${t[i]}" = "$2" ]; then OUT+="${t[i+1]%%/*}"$'\n'; break; fi
		done
	done <<< "$o"
	return 0
}

global6() {   # global6 DEV: 0 when DEV holds a global IPv6 address, 1 when not, 2 when unread
	local o line
	o=$(ip -o addr show dev "$1" 2> /dev/null) || return 2
	while IFS= read -r line; do
		[[ $line == *" inet6 "* && $line == *" scope global"* ]] && return 0
	done <<< "$o"
	return 1
}

# --- the Wi-Fi interface ---------------------------------------------------------------------------------------------
W=
WREASON=
wn=0
for d in "$NET"/*; do
	[ -d "$d/wireless" ] || continue
	wn=$((wn + 1))
	W=${d##*/}
done
if [ "$wn" = 0 ]; then
	W=; WREASON="no wireless interface"
elif [ "$wn" -gt 1 ]; then
	W=; WREASON="more than one wireless interface"
elif ! [[ $W =~ $NAME_RE ]]; then
	W=; WREASON="the wireless interface's name is not an interface name"
fi

# --- PF-1 ------------------------------------------------------------------------------------------------------------
defaults_on_w() {   # defaults_on_w 4|6: every default entry names W and no other device; 4 needs one at least
	local o line t i first n=0 devs=
	if ! o=$(ip -"$1" route show table all default 2> /dev/null); then R="the IPv$1 default routes unread"; return 1; fi
	o+=$'\n'
	check_entry() {
		[ -n "$first" ] || return 0
		case $first in unreachable|blackhole|prohibit|throw) return 0 ;; esac
		n=$((n + 1))
		if [ -z "$devs" ]; then R="an IPv$1 default route names no device"; return 1; fi
		local dv dva
		read -ra dva <<< "$devs"
		for dv in "${dva[@]}"; do
			if [ "$dv" != "$W" ]; then R="an IPv$1 default route names $(safe "$dv")"; return 1; fi
		done
	}
	first=
	while IFS= read -r line; do
		[ -n "${line//[[:space:]]/}" ] || continue
		if [[ $line != [[:space:]]* ]]; then
			check_entry "$1" || return 1
			read -ra t <<< "$line"
			first=${t[0]}
			devs=
		else
			read -ra t <<< "$line"
		fi
		for ((i = 0; i < ${#t[@]} - 1; i++)); do
			[ "${t[i]}" = dev ] && devs+=" ${t[i+1]}"
		done
	done <<< "$o"
	check_entry "$1" || return 1
	if [ "$1" = 4 ] && [ "$n" = 0 ]; then R="no IPv4 default route"; return 1; fi
	return 0
}

pf1() {
	local st c
	[ -n "$W" ] || { R=$WREASON; return 1; }
	rd "$NET/$W/operstate" st || st=
	[ "$st" = up ] || { R="$W is not up"; return 1; }
	rd "$NET/$W/carrier" c || c=
	[ "$c" = 1 ] || { R="$W has no carrier"; return 1; }
	addrs "$W" inet || { R="$W's addresses unread"; return 1; }
	[ -n "$OUT" ] || { R="$W holds no IPv4 address"; return 1; }
	defaults_on_w 4 || return 1
	defaults_on_w 6 || return 1
	return 0
}

# --- PF-2 ------------------------------------------------------------------------------------------------------------
routes_via_w() {   # routes_via_w HOST ROLE
	local o o2 line t i a dev seen=" "
	if ! o=$(getent ahosts "$1" 2> /dev/null) || [ -z "${o//[[:space:]]/}" ]; then R="$2 does not resolve"; return 1; fi
	while IFS= read -r line; do
		read -ra t <<< "$line"
		a=${t[0]:-}
		[ -n "$a" ] || continue
		case $seen in *" $a "*) continue ;; esac
		seen+="$a "
		if ! [[ $a =~ ^[0-9A-Fa-f:.]+$ ]]; then R="an address of $2 is not an address's form"; return 1; fi
		if ! o2=$(ip route get "$a" 2> /dev/null); then R="an address of $2 has no route"; return 1; fi
		dev=
		read -ra t <<< "${o2%%$'\n'*}"
		for ((i = 0; i < ${#t[@]} - 1; i++)); do
			[ "${t[i]}" = dev ] && { dev=${t[i+1]}; break; }
		done
		[ -n "$dev" ] || { R="an address of $2 routes via no device"; return 1; }
		if [ "$dev" != "$W" ]; then R="an address of $2 routes via $(safe "$dev")"; return 1; fi
	done <<< "$o"
	return 0
}

pf2() {
	local ep n reg region
	[ -n "$W" ] || { R="no Wi-Fi interface to route through ($WREASON)"; return 1; }
	[ -r "$CENV" ] && [ -f "$CENV" ] || { R="connector.env unread"; return 1; }
	n=$(grep -c '^SDV_TWIN_ENDPOINT=' "$CENV" 2> /dev/null)
	[ "$n" = 1 ] || { R="connector.env holds no SDV_TWIN_ENDPOINT, or more than one"; return 1; }
	ep=$(grep '^SDV_TWIN_ENDPOINT=' "$CENV")
	ep=${ep#SDV_TWIN_ENDPOINT=}
	[[ $ep =~ $HOST_RE ]] || { R="connector.env's SDV_TWIN_ENDPOINT is not a host name's form"; return 1; }
	routes_via_w "$ep" "the IoT endpoint" || return 1
	[ -n "$REGF" ] || return 0
	if ! reg=$(sudo -n cat -- "$REGF" 2> /dev/null); then R="the registry file unread (sudo -n refused or the read failed)"; return 1; fi
	if ! [[ $reg =~ \"registry\"[[:space:]]*:[[:space:]]*\"([^\"]*)\" ]]; then R="the registry file holds no registry"; return 1; fi
	reg=${BASH_REMATCH[1]}
	[[ $reg =~ $ECR_RE ]] || { R="the registry file's registry is not an ECR registry host"; return 1; }
	region=${BASH_REMATCH[1]}
	routes_via_w "$reg" "the registry host" || return 1
	routes_via_w "api.ecr.$region.amazonaws.com" "the ECR API host" || return 1
	routes_via_w "s3.$region.amazonaws.com" "the S3 host" || return 1
	return 0
}

# --- PF-3 ------------------------------------------------------------------------------------------------------------
rfc1918_24() {   # rfc1918_24 A.B.C.D/P
	local a=${1%/*} p=${1#*/} o1 o2 o3 o4
	[ "$p" = 24 ] || return 1
	[[ $a =~ ^([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})\.([0-9]{1,3})$ ]] || return 1
	o1=${BASH_REMATCH[1]} o2=${BASH_REMATCH[2]} o3=${BASH_REMATCH[3]} o4=${BASH_REMATCH[4]}
	((10#$o1 <= 255 && 10#$o2 <= 255 && 10#$o3 <= 255 && 10#$o4 <= 255)) || return 1
	((10#$o1 == 10)) && return 0
	((10#$o1 == 172 && 10#$o2 >= 16 && 10#$o2 <= 31)) && return 0
	((10#$o1 == 192 && 10#$o2 == 168)) && return 0
	return 1
}

pf3() {
	local st c o line t i n=0 cidr fam g
	[ "$ETH" != "$W" ] || { R="--eth names the Wi-Fi interface"; return 1; }
	[ -d "$NET/$ETH" ] || { R="$ETH is not present"; return 1; }
	rd "$NET/$ETH/operstate" st || st=
	rd "$NET/$ETH/carrier" c || c=
	if [ "$SHAPE" = out ]; then
		if [ "$st" != down ]; then
			[ "$c" = 1 ] && { R="$ETH has carrier"; return 1; }
			[ "$c" = 0 ] || { R="$ETH's carrier unread"; return 1; }
		fi
		addrs "$ETH" inet || { R="$ETH's addresses unread"; return 1; }
		[ -z "$OUT" ] || { R="$ETH holds an IPv4 address"; return 1; }
		global6 "$ETH"; g=$?
		[ "$g" = 1 ] || { [ "$g" = 0 ] && R="$ETH holds a global IPv6 address" || R="$ETH's addresses unread"; return 1; }
		return 0
	fi
	[ "$c" = 1 ] || { R="$ETH has no carrier"; return 1; }
	o=$(ip -o addr show dev "$ETH" 2> /dev/null) || { R="$ETH's addresses unread"; return 1; }
	cidr=
	while IFS= read -r line; do
		read -ra t <<< "$line"
		for ((i = 0; i < ${#t[@]} - 1; i++)); do
			if [ "${t[i]}" = inet ]; then n=$((n + 1)); cidr=${t[i+1]}; break; fi
		done
	done <<< "$o"
	[ "$n" -ge 1 ] || { R="$ETH holds no IPv4 address"; return 1; }
	[ "$n" = 1 ] || { R="$ETH holds more than one IPv4 address"; return 1; }
	rfc1918_24 "$cidr" || { R="$ETH's address is not inside an RFC 1918 /24"; return 1; }
	global6 "$ETH"; g=$?
	[ "$g" = 1 ] || { [ "$g" = 0 ] && R="$ETH holds a global IPv6 address" || R="$ETH's addresses unread"; return 1; }
	for fam in 4 6; do
		o=$(ip -"$fam" route show table all dev "$ETH" 2> /dev/null) || { R="the IPv$fam routes on $ETH unread"; return 1; }
		while IFS= read -r line; do
			read -ra t <<< "$line"
			[ "${t[0]:-}" = default ] && { R="a default route on $ETH"; return 1; }
			for ((i = 0; i < ${#t[@]}; i++)); do
				[ "${t[i]}" = via ] && { R="a route on $ETH has a gateway"; return 1; }
			done
		done <<< "$o"
	done
	return 0
}

# --- PF-4 ------------------------------------------------------------------------------------------------------------
ifmatch() {   # ifmatch SPEC NAME: an -i/-o value matches NAME (a trailing + is iptables' prefix wildcard)
	if [[ $1 == *+ ]]; then [[ $2 == "${1%+}"* ]]; else [ "$1" = "$2" ]; fi
}

side() {   # side VALUE NEGATED NAME: the rule's side can carry NAME (no value or a negated one counts as any)
	[ -z "$1" ] || [ "$2" = 1 ] || ifmatch "$1" "$3"
}

rules_ok() {   # rules_ok iptables|ip6tables
	local tool=$1 o line t i u v c neg iv ineg ov oneg qual rules=() chains=" " reach=" FORWARD DOCKER-USER DOCKER-FORWARD " grew=1
	if ! o=$(sudo -n "$tool" -S 2> /dev/null); then R="$tool: the rules unread (sudo -n refused or the read failed)"; return 1; fi
	if ! grep -qx -- '-P FORWARD DROP' <<< "$o"; then R="$tool: the FORWARD policy is not DROP"; return 1; fi
	# a quoted value becomes the one word Q, and a string option's value is dropped: a comment's words are never options
	while IFS= read -r line; do
		while [[ $line =~ $QSTR_RE ]]; do line=${line/"${BASH_REMATCH[0]}"/Q}; done
		if [[ $line == *\"* ]]; then R="$tool: a rule's quoting unread"; return 1; fi
		read -ra t <<< "$line"
		u=()
		for ((i = 0; i < ${#t[@]}; i++)); do
			case ${t[i]} in --comment|--log-prefix|--nflog-prefix|--string|--hex-string) i=$((i + 1)); continue ;; esac
			u+=("${t[i]}")
		done
		[ "${u[0]:-}" = -N ] && chains+="${u[1]:-} "
		[ "${u[0]:-}" = -A ] && rules+=("${u[*]}")
	done <<< "$o"
	# every chain a jump or goto reaches from the three is read as they are
	while [ "$grew" = 1 ]; do
		grew=0
		for line in "${rules[@]}"; do
			read -ra t <<< "$line"
			case $reach in *" ${t[1]:-} "*) ;; *) continue ;; esac
			for ((i = 2; i < ${#t[@]} - 1; i++)); do
				case ${t[i]} in -j|--jump|-g|--goto) c=${t[i+1]} ;; *) continue ;; esac
				case $chains in *" $c "*) ;; *) continue ;; esac
				case $reach in *" $c "*) ;; *) reach+="$c "; grew=1 ;; esac
			done
		done
	done
	for line in "${rules[@]}"; do
		read -ra t <<< "$line"
		case $reach in *" ${t[1]:-} "*) ;; *) continue ;; esac
		iv= ineg=0 ov= oneg=0 neg=0 qual=0 v=
		for ((i = 2; i < ${#t[@]}; i++)); do
			case ${t[i]} in
			!) neg=1; continue ;;
			-i|--in-interface) iv=${t[i+1]:-}; ineg=$neg ;;
			-o|--out-interface) ov=${t[i+1]:-}; oneg=$neg ;;
			-j|--jump) v=${t[i+1]:-} ;;
			--ctstate|--state)   # replies only: RELATED and ESTABLISHED, not negated
				[ "$neg" = 0 ] && [[ ,${t[i+1]:-NEW}, =~ ^(,(RELATED|ESTABLISHED))+,$ ]] && qual=1 ;;
			esac
			neg=0
		done
		[ "$v" = ACCEPT ] || continue
		if { [ -n "$iv" ] && [ "$ineg" = 0 ] && [ -n "$ov" ] && [ "$oneg" = 0 ]; } &&
			{ { ifmatch "$iv" "$W" && ifmatch "$ov" "$ETH"; } || { ifmatch "$iv" "$ETH" && ifmatch "$ov" "$W"; }; }; then
			R="$tool: an ACCEPT rule forwards between the links"; return 1
		fi
		[ "$qual" = 0 ] || continue
		if { side "$iv" "$ineg" "$W" && side "$ov" "$oneg" "$ETH"; } || { side "$iv" "$ineg" "$ETH" && side "$ov" "$oneg" "$W"; }; then
			R="$tool: an ACCEPT rule forwards between the links"; return 1
		fi
	done
	return 0
}

nft_ok() {
	local o line fam name=
	if ! o=$(sudo -n nft list ruleset 2> /dev/null); then R="unread ruleset (sudo -n refused or nft failed)"; return 1; fi
	fam=
	while IFS= read -r line; do
		if [[ $line =~ $TABLE_RE ]]; then
			fam=${BASH_REMATCH[1]} name=${BASH_REMATCH[2]}
			continue
		fi
		[[ $line =~ $FWD_RE ]] || continue
		case $fam in
		ip|ip6) case $name in filter|mangle|security|raw|nat) continue ;; esac ;;
		inet) ;;
		*) continue ;;
		esac
		R="unread ruleset (a native forward hook outside iptables-nft's tables)"; return 1
	done <<< "$o"
	return 0
}

fwd_switch() {   # fwd_switch KEY: the forwarding switch's value, 0 or 1, into FV; 1 when unread or neither
	FV=$(sysctl -n "$1" 2> /dev/null) || return 1
	[ "$FV" = 0 ] || [ "$FV" = 1 ]
}

pf4() {   # IPv4 forwards by the receiving interface's own switch, which may be 1 while ip_forward reads 0
	local f4=0 f6 k
	for k in net.ipv4.ip_forward "net.ipv4.conf.${ETH//./\/}.forwarding" ${W:+"net.ipv4.conf.${W//./\/}.forwarding"}; do
		fwd_switch "$k" || { R="forwarding unread"; return 1; }
		[ "$FV" = 0 ] || f4=1
	done
	fwd_switch net.ipv6.conf.all.forwarding || { R="forwarding unread"; return 1; }
	f6=$FV
	[ "$f4$f6" != 00 ] || return 0
	[ -n "$W" ] || { R="no Wi-Fi interface to read the rules against ($WREASON)"; return 1; }
	if [ "$f4" = 1 ]; then rules_ok iptables || return 1; fi
	if [ "$f6" = 1 ]; then rules_ok ip6tables || return 1; fi
	nft_ok || return 1
	return 0
}

# --- PF-5 ------------------------------------------------------------------------------------------------------------
pf5() {
	local o line t f
	if [ -e "$NET/$ETH/master" ] || [ -L "$NET/$ETH/master" ]; then R="$ETH has a master (a bridge or a bond)"; return 1; fi
	[ -e "$NET/br0" ] || return 0
	o=$(ip -br link show master br0 2> /dev/null) || { R="br0's ports unread"; return 1; }
	while IFS= read -r line; do
		read -ra t <<< "$line"
		f=${t[0]:-}
		[ "${f%%@*}" = "$ETH" ] && { R="$ETH is in br0"; return 1; }
	done <<< "$o"
	return 0
}

# --- PF-6 ------------------------------------------------------------------------------------------------------------
pf6() {
	local o line t proto loc port a ifc names nm rest ok_ifs ok_addrs w_addrs bad= dev dhcp
	if ! o=$(sudo -n ss -Hltunp 2> /dev/null); then R="the listeners unread (sudo -n refused or ss failed)"; return 1; fi
	[ -n "$W" ] || { R="no Wi-Fi interface to read the listeners against ($WREASON)"; return 1; }
	ok_ifs=" lo br0 docker0 "
	ok_addrs=" "
	for dev in br0 docker0; do
		[ -e "$NET/$dev" ] || continue
		addrs "$dev" inet || { R="$dev's addresses unread"; return 1; }
		ok_addrs+=$(tr '\n' ' ' <<< "$OUT")
		addrs "$dev" inet6 || { R="$dev's addresses unread"; return 1; }
		ok_addrs+=$(tr '\n' ' ' <<< "$OUT")
	done
	if [ "$SHAPE" = link ]; then
		ok_ifs+="$ETH "
		addrs "$ETH" inet || { R="$ETH's addresses unread"; return 1; }
		ok_addrs+=$(tr '\n' ' ' <<< "$OUT")
		addrs "$ETH" inet6 || { R="$ETH's addresses unread"; return 1; }
		ok_addrs+=$(tr '\n' ' ' <<< "$OUT")
	fi
	ok_addrs+=" "
	addrs "$W" inet || { R="$W's addresses unread"; return 1; }
	w_addrs=" $(tr '\n' ' ' <<< "$OUT")"
	addrs "$W" inet6 || { R="$W's addresses unread"; return 1; }
	w_addrs+="$(tr '\n' ' ' <<< "$OUT") "
	while IFS= read -r line; do
		read -ra t <<< "$line"
		[ "${#t[@]}" -ge 5 ] || continue
		proto=${t[0]}
		loc=${t[4]}
		port=${loc##*:}
		a=${loc%:*}
		ifc=
		if [[ $a == *%* ]]; then ifc=${a#*%}; a=${a%%%*}; fi
		a=${a#[}
		a=${a%]}
		names=
		rest=$line
		while [[ $rest =~ $PROC_RE ]]; do
			nm=${BASH_REMATCH[1]}${BASH_REMATCH[2]}
			names+="$(safe "$nm"),"
			rest=${rest#*"${BASH_REMATCH[0]}"}
		done
		names=${names%,}
		[ -n "$names" ] || names="?"
		# loopback, or bound to an allowed interface or address
		if [ "$ifc" = lo ] || [[ $a == 127.* ]] || [ "$a" = ::1 ]; then continue; fi
		if [ -n "$ifc" ] && [ "$ifc" != "$W" ]; then
			case $ok_ifs in *" $ifc "*) continue ;; esac
			bad+="; $names $(safe "$proto") $(safe "$port")"
			continue
		fi
		if [ -n "$a" ] && [ -z "$ifc" ]; then case $ok_addrs in *" $a "*) continue ;; esac; fi
		case $a in
		0.0.0.0|::|'*') ;;
		*) case $w_addrs in *" $a "*) ;; *) bad+="; $names $(safe "$proto") $(safe "$port")"; continue ;; esac ;;
		esac
		# the Wi-Fi side: the allowlist
		if [ "$proto" = tcp ] && [ "$port" = 22 ] && [[ ,$names, == *,sshd,* ]] &&
			[ -z "$(tr ',' '\n' <<< "$names" | grep -vx -e sshd -e systemd)" ]; then
			continue
		fi
		dhcp=0
		if [ "$proto" = udp ] && [ "$port" = 68 ] && { [ "$ifc" = "$W" ] || case $w_addrs in *" $a "*) true ;; *) false ;; esac; }; then
			[ -z "$(tr ',' '\n' <<< "$names" | grep -vx -e NetworkManager -e dhclient -e dhcpcd -e systemd-network -e udhcpc)" ] && dhcp=1
		fi
		[ "$dhcp" = 1 ] && continue
		bad+="; $names $(safe "$proto") $(safe "$port")"
	done <<< "$o"
	[ -z "$bad" ] || { R="a listener outside the allowlist: ${bad#; }"; return 1; }
	return 0
}

# --- the checks --------------------------------------------------------------------------------------------------------
R=; pf1; verdict 1 "the Wi-Fi is the uplink" $?
R=; pf2; verdict 2 "the cloud's endpoints route through the Wi-Fi" $?
R=; pf3; verdict 3 "the Ethernet as declared ($SHAPE)" $?
R=; pf4; verdict 4 "no forwarding between the links" $?
R=; pf5; verdict 5 "the Ethernet in no bridge" $?
R=; pf6; verdict 6 "nothing listening on the Wi-Fi side" $?

TBO4="the Ethernet goes in only on the owner's word, with the Orin off; this script cannot see when it went in"
if [ "$SHAPE" = link ]; then
	if rd "$NET/$ETH/carrier_down_count" cdc && [[ $cdc =~ ^[0-9]+$ ]]; then
		if [ "$((10#$cdc))" = 0 ]; then cdc=zero; else cdc="not zero"; fi
	else
		cdc=unread
	fi
	TBO4+="; carrier_down_count of $ETH: $cdc (observed, no verdict)"
fi
R=; verdict 7 "$TBO4" 0

if [ -n "$W" ] && [ "$ETH" = "$W" ]; then
	R="--eth names the Wi-Fi interface"; verdict 8 "links: wifi $W uplink; ethernet $ETH $SHAPE (no uplink)" 1
elif [ -n "$W" ]; then
	R=; verdict 8 "links: wifi $W uplink; ethernet $ETH $SHAPE (no uplink)" 0
else
	R="no Wi-Fi interface to name ($WREASON)"; verdict 8 "links: wifi ? uplink; ethernet $ETH $SHAPE (no uplink)" 1
fi

if [ "$NOTS" = 0 ]; then
	echo "pf: ALL PASS"
	exit 0
fi
echo "pf: NOT $NOTS of 8"
exit 2
}
