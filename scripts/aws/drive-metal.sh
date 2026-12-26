#!/usr/bin/env bash
# drive-metal.sh -- drive ONE bare-metal AWS session for an A6 ladder, from the
# operator's machine (Git Bash on Windows, or Linux; GNU sed and Python 3 needed).
#
#   drive-metal.sh launch        run-instances, self-terminating; refused unless the security group's inbound is exactly
#                                one tcp 22 rule from one /32; root volume read back, its size too
#                                (METAL_VOLUME_SIZE, whole GiB from 16 to 64, default 16); the session's minutes
#                                (METAL_SESSION_MIN, 60 to 180, default 90), recorded in the session state;
#                                the availability zone when METAL_AZ names one, read back (A G5G SESSION, below)
#   drive-metal.sh wait          until provisioned; PROVES both self-termination nets are armed, for the state's minutes
#   drive-metal.sh upload        repo tarball, remote-ladder.sh, capture.py, image(s), gzipped disk, and
#                                the files METAL_FILES names (to ~/a1/in, each hashed into inputs.env);
#                                once per session, and a bundle.json among them must name the tarball's commit
#   drive-metal.sh run PHASE     remote-ladder.sh PHASE (setup|quiesce|launch|ladder|launch-live|liveness|launch-stamp|stamp|metal|someip|harness|wait-run|capture,
#                                and stop|gpu-facts|gpu-install|llama-build|launch-svc|vlm: A G5G SESSION, below)
#   drive-metal.sh fetch         pub.tgz back, hash-verified, then leak-scanned
#   drive-metal.sh terminate     terminate-instances, confirmed
#   drive-metal.sh verify        nothing running|pending, ours shutting-down|terminated, no
#                                available (orphaned) volume -- billing has stopped
#   drive-metal.sh verify-vol    our root volume is gone (once the instance is terminated)
#   drive-metal.sh clear         empty the session state -- only after verify-vol passed
#
# A LAUNCH THAT LOST ITS REPLY. When run-instances fails and a look-up by the launch's client token is not answered, an
# instance may run: the token stays in the state and `launch` exits 3. `terminate`, `verify` and `clear` then look the
# instance up by the token first, record what they find, and remove nothing while a look-up is not answered.
#
# An earlier form of this script drove an a1.metal session; see README.md for what changed.
#
# FAILURE POLICY. From the moment an instance id exists until the safety net is
# proven armed (launch, wait), ANY failure terminates the instance and confirms the
# termination; if the termination cannot be confirmed the script says so loudly. After
# `wait`, a failing step (upload, run, fetch) leaves the instance to the proven
# self-termination, or to `terminate`.
#
# CONFIGURATION, none of it in the repo: METAL_KEY_NAME, METAL_PEM, METAL_SG_NAME, and
# METAL_REPO_TAR / METAL_IFS / METAL_DISK_GZ (with METAL_IFS_EXTRA, METAL_FILES and
# METAL_VOLUME_SIZE when a session needs them) -- in the environment or in
# scripts/aws/.env.local, which .gitignore keeps out (see .env.example).
#
# A VSS SESSION carries sdv in its repository tarball.
# See README.md, "A vss session instead".
#
# A G5G SESSION (README.md, "A g5g session"). METAL_TYPE=g5g.metal launches as any type does: the type is
# not checked here. METAL_AZ (optional) is the availability zone to launch in, the region's name and one letter
# (eu-central-1b): refused before any aws call when it is not of that shape or not of this region; given, run-instances
# asks for that zone, and the zone EC2 reports is read back and must be it, else the launch terminates as for a wrong
# volume. Not given, run-instances gets the arguments it always got. Either way `launch` says the zone the instance
# landed in (a zone's name identifies no account, and is not masked), or that it could not be read. Its phases are
# gpu-facts, gpu-install (LADDER_ENV="MODE=plan", then "MODE=apply"), llama-build, launch-svc and vlm, and `run stop`
# between its two boots. A g5g.metal session has no vss host role: a vss harness is refused on it.
#
# A C7G-VM SESSION (README.md, "A c7g-vm session"). METAL_TYPE set to a non-metal c7g size (cloud_gate_type) launches
# the OTA cloud gate's host, role c7g-vm: no /dev/kvm. `launch` sends user-data with KVM=0 (no QEMU, no kvm group);
# it refuses METAL_QEMU_PKG. `upload` refuses METAL_IFS,
# METAL_DISK_GZ, METAL_IFS_EXTRA and a METAL_FILES name of an image's or the disk's form, and sends no image; `run` takes
# setup, quiesce, harness, wait-run, capture and stop, and of the harnesses run-gate-setup.sh and run-ota-drill.sh
# (CLOUD_GATE_HARNESS), with VSS_HOST=c7g-vm, the drill with GATE=1 and RECORDING=<name>; wait-run passes HARNESS= alone.
#
# SESSION STATE (instance id, volume id, address, known_hosts) lives in METAL_STATE, by
# default outside the repo, and the script refuses a state or fetch directory inside
# the repo. Everything printed, stderr included, goes through red().
#
# THE IMAGE. The default is Canonical's public Ubuntu 24.04 arm64 server image for
# eu-central-1, pinned by id: its archive gives the QEMU release the Orin runs since its upgrade
# to L4T R39. The image's own kernel is used, whatever its series: `run setup` prints and records
# the kernel release, CONFIG_HZ and the tick handler's name before it checks anything. One
# release is not one package build: user-data installs the day's qemu-system-arm, and the Orin
# keeps the build it has. METAL_QEMU_PKG (optional) is the package version a session expects, the
# other host's on the day: exported for the session, as a session's own METAL_REPO_TAR is, and not
# kept in .env.local, where the last session's value would be the next one's. `launch` refuses a
# value that is not a package version, while nothing is billed; `run setup` carries it to the
# instance, which refuses when dpkg has another, before it makes a record and before any harness.
set -euo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# METAL_NO_ENV_LOCAL: the tests must not pick up a developer's local configuration.
# The environment wins over the file: every METAL_* value already exported is put back
# after .env.local is read. Otherwise the file's METAL_REPO_TAR would replace
# the one given on the command line, and an older repository would be uploaded.
if [ -z "${METAL_NO_ENV_LOCAL:-}" ] && [ -r "$HERE/.env.local" ]; then
	declare -A _given=()
	for _v in $(env | sed -n 's/^\(METAL_[A-Z0-9_]*\)=.*/\1/p'); do _given[$_v]="${!_v}"; done
	. "$HERE/.env.local"
	for _v in "${!_given[@]}"; do printf -v "$_v" '%s' "${_given[$_v]}"; export "$_v"; done
	unset _given _v
fi
AWS="${AWS:-aws}"
REGION="${METAL_REGION:-eu-central-1}"
AMI="${METAL_AMI:-ami-0d9429f78b33241cd}"      # ubuntu-noble-24.04-arm64-server-20260923 (public)
TYPE="${METAL_TYPE:-c7g.metal}"                # c7g.metal by default; a1.metal by METAL_TYPE=a1.metal
# The root volume's size in GiB, 16 (the default) to 64; vss sessions use 32.
# Checked by launch before any aws call, and read back from EC2 after it.
VOLUME_SIZE="${METAL_VOLUME_SIZE:-16}"
# The session's minutes. The default is userdata.sh's MIN=90, the minutes of a
# session that does not choose (a test holds the two equal). `launch` alone reads METAL_SESSION_MIN, sends userdata.sh
# with that one line made MIN=N and records N in the state as session_min; every later step reads the state's
# (session_min_of), never the environment. The rendered copy's path, for launch's EXIT trap.
SESSION_MIN_DEFAULT=90
USERDATA_SENT=""
# Polling pace and patience; the tests shrink them.
POLL_S="${METAL_POLL_S:-5}"
IP_WAIT_S="${METAL_IP_WAIT_S:-300}"
PROV_WAIT_S="${METAL_PROV_WAIT_S:-900}"
CONFIRM_TRIES="${METAL_CONFIRM_TRIES:-6}"
READBACK_TRIES="${METAL_READBACK_TRIES:-30}"
PHASES="setup quiesce launch ladder launch-live liveness launch-stamp stamp metal someip harness wait-run capture stop gpu-facts gpu-install llama-build launch-svc vlm"

# Local paths in POSIX form: a pasted C:\... path would make scp and tar read "C:" as
# a host, and sha256sum escape the backslashes in its output.
posix_path() { if command -v cygpath >/dev/null 2>&1; then cygpath -u "$1"; else printf '%s' "$1"; fi; }
STATE="$(posix_path "${METAL_STATE:-$HOME/.cache/qnx-metal-session}")"

# Exact local values that must never reach a transcript, longest first.
red_literals() {
	local v forms=()
	for v in "${METAL_PEM:-}" "$HOME" "$STATE"; do
		[ -n "$v" ] || continue
		forms+=("$v")
		if command -v cygpath >/dev/null 2>&1; then
			forms+=("$(cygpath -u "$v" 2>/dev/null || true)" "$(cygpath -m "$v" 2>/dev/null || true)" "$(cygpath -w "$v" 2>/dev/null || true)")
		fi
	done
	[ -n "${METAL_PEM:-}" ] && forms+=("$(basename "$METAL_PEM")")
	forms+=("${METAL_KEY_NAME:-}" "${METAL_SG_NAME:-}" "${USER:-}" "${USERNAME:-}")
	printf '%s\n' "${forms[@]}" | awk 'length($0) >= 3' | awk '{ print length($0) "\t" $0 }' | sort -rn | cut -f2- | uniq
}
# The literals first, then every AWS shape. THE 12-DIGIT RULE (an account id) takes a run of exactly 12 digits that
# stands alone. A letter or a digit on either side makes the run part of a longer token, and a "." before it makes it
# a fraction: both stay. If a letter did not count, a sha256 that holds 12
# digits in a row would be printed, in the lines the inputs.txt upload shows, with that run masked. redact-aws.sh keeps
# the same runs; it also keeps one beside - or _, and the integer part of a decimal, which red() masks: its output is
# a transcript, never data, so masking more costs nothing here.
red() {
	local s lit
	s="$(cat; printf x)"; s="${s%x}"
	while IFS= read -r lit; do
		[ -n "$lit" ] && s="${s//"$lit"/<local>}"
	done < <(red_literals)
	printf '%s' "$s" | sed -E '
		s#[^ :]*[/\\]\.ssh[/\\][^ ]*#<key>#g
		s/ec2-[0-9]+-[0-9]+-[0-9]+-[0-9]+[.][a-z0-9.-]+/<host>/g
		s/ip-[0-9]+-[0-9]+-[0-9]+-[0-9]+([.][a-z0-9.-]+)?/<host>/g
		s/(^|[^A-Za-z0-9])(i|vol|sg|subnet|vpc|eni|r|snap)-[0-9a-f]{8,}/\1<\2-id>/g
		s/arn:aws[^ "]*/<arn>/g
		:a
		s/(^|[^0-9A-Za-z.])[0-9]{12}([^0-9A-Za-z]|$)/\1<account>\2/
		ta
		s/([0-9]{1,3}\.){3}[0-9]{1,3}/<ip>/g
		s/([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}/<mac>/g
		s/[0-9a-fA-F]{0,4}(:[0-9a-fA-F]{0,4})*::[0-9a-fA-F:]*/<ipv6>/g
		s/([0-9a-fA-F]{1,4}:){5,7}[0-9a-fA-F]{1,4}/<ipv6>/g'
}
say() { printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$*" | red; }
die() { say "FATAL: $*" >&2; exit 1; }

# Minutes until the scheduled poweroff, from the text of
# /run/systemd/shutdown/scheduled plus a NOW=<epoch> line; fails unless it is a
# poweroff. Pure, so the tests call it directly. Both numbers are read in base ten: a
# leading zero makes an octal number for bash, and its arithmetic stops on "08". A line
# that stands twice is no schedule to count with.
shutdown_left_min() {
	local t usec mode now
	t="$(printf '%s\n' "$1" | tr -d '\r')"     # a CRLF anywhere must not hide an armed poweroff
	usec="$(printf '%s\n' "$t" | sed -n 's/^USEC=\([0-9][0-9]*\)$/\1/p')"
	mode="$(printf '%s\n' "$t" | sed -n 's/^MODE=//p')"
	now="$(printf '%s\n' "$t" | sed -n 's/^NOW=\([0-9][0-9]*\)$/\1/p')"
	[ -n "$usec" ] && [ -n "$now" ] && [ "$mode" = poweroff ] || return 1
	case "$usec$now" in *[!0-9]*) return 1 ;; esac
	echo $(( (10#$usec / 1000000 - 10#$now) / 60 ))
}

# THE SESSION'S MINUTES. A whole number from 60 to 180 in plain decimal digits: no sign,
# no leading zero, no space. Pure.
session_min_ok() {
	case "$1" in [6-9][0-9]|1[0-7][0-9]|180) return 0 ;; *) return 1 ;; esac
}

# The user-data one session sends: $1 userdata.sh, $2 the session's minutes (session_min_ok's), $3 the file to write.
# The one line that is exactly MIN=<the default> becomes MIN=$2 and every other byte stays as it is, so the default
# sends $1's own bytes. Fails, and writes nothing, unless exactly one line of $1 is that line: the minutes go there.
# Binary mode, both: Git Bash's grep and sed drop the CR of a CRLF line unless told not to (-U, -b; no-ops on Linux).
# $4 no-kvm (the cloud gate's host, cloud_gate_type) also makes the one line that is exactly KVM=1 KVM=0, and fails,
# writing nothing, unless exactly one line of $1 is that line. Without $4 the KVM line stays as it is.
render_userdata() {
	local n
	n="$(grep -U -c "^MIN=$SESSION_MIN_DEFAULT\$" "$1" || true)"
	[ "$n" = 1 ] || return 1
	if [ "${4:-}" = no-kvm ]; then
		n="$(grep -U -c '^KVM=1$' "$1" || true)"
		[ "$n" = 1 ] || return 1
		sed -b -e "s/^MIN=$SESSION_MIN_DEFAULT\$/MIN=$2/" -e 's/^KVM=1$/KVM=0/' "$1" > "$3"
		return
	fi
	sed -b "s/^MIN=$SESSION_MIN_DEFAULT\$/MIN=$2/" "$1" > "$3"
}

# THE SECURITY GROUP'S INBOUND. $1 a Python; stdin the JSON answer of describe-security-groups for the group's name.
# Passes only when one group answers and its inbound is exactly one tcp 22 rule from one /32, the rule
# `twinctl exit-checks` holds the account to; a rule's IPv6 ranges, prefix lists and groups count as sources too.
# Anything else fails, an answer that cannot be read included, and says why with counts only: no address, no name. Pure.
sg_inbound_ok() {
	"$1" -c '
import json, sys
try:
    groups = json.load(sys.stdin)["SecurityGroups"]
    rules = [p for g in groups for p in g["IpPermissions"]]
    sources = [(p.get("IpProtocol"), p.get("FromPort"), p.get("ToPort"), str(s.get(name)))
               for p in rules for key, name in (("IpRanges", "CidrIp"), ("Ipv6Ranges", "CidrIpv6"), ("PrefixListIds", "PrefixListId"),
                                                ("UserIdGroupPairs", "GroupId")) for s in p.get(key) or []]
except Exception:
    sys.exit("its rules could not be read")
if len(groups) != 1:
    sys.exit("%d groups of that name were found, not 1" % len(groups))
world = sum(1 for s in sources if s[3] in ("0.0.0.0/0", "::/0"))
ssh = sum(1 for s in sources if s[:3] == ("tcp", 22, 22) and s[3].endswith("/32"))
if len(rules) != 1 or len(sources) != 1 or ssh != 1:
    sys.exit("its inbound has %d rule(s) with %d source(s), %d open to the world, %d of one address on tcp 22" % (len(rules), len(sources), world, ssh))
' 2>&1
}

# THE CLOUD GATE'S HOST (README.md, "A c7g-vm session"). A non-metal c7g size is the OTA cloud gate's host, role
# c7g-vm (sdv/stack/stack.py, HOST ROLE): no /dev/kvm, so no guest, no QEMU and no GPU. Its sizes are named one by one;
# c7g.metal is not one of them, and no other family is. Pure.
CLOUD_GATE_ROLE=c7g-vm
CLOUD_GATE_PHASES="setup quiesce harness wait-run capture stop"   # the drill's; every other phase needs a guest, KVM or a GPU
CLOUD_GATE_HARNESS="run-gate-setup.sh run-ota-drill.sh"           # the two harnesses it takes: the others boot a guest
# The line remote-ladder.sh holds, whole, once the instance side takes a c7g-vm session: its setup takes an inputs.env with
# GUEST=none, run-gate-setup.sh is its setup and run-ota-drill.sh takes VSS_HOST=c7g-vm with GATE=1. Without it `launch`
# refuses a cloud gate size, before the lock and any aws call: such a session could pass no run phase. The match is a whole
# line (grep -qxF): a comment holding it is no line.
CLOUD_GATE_READY="CLOUD_GATE_SESSION=$CLOUD_GATE_ROLE"
cloud_gate_type() {
	case "$1" in c7g.medium|c7g.large|c7g.xlarge|c7g.2xlarge|c7g.4xlarge|c7g.8xlarge|c7g.12xlarge|c7g.16xlarge) return 0 ;; esac
	return 1
}

# The session's minutes as `launch` recorded them in the state (session_min, one line, the number), for every later
# step. A state without the file, a session launched before there was one, is the default's. A file that holds
# anything else fails: no guess stands in for the minutes the instance was armed with. The file is read with the x
# trick red() uses: Git Bash's command substitution drops a trailing CRLF, and a CR is no part of a number. cat's own
# complaint about a file it cannot read (a directory, no permission) names the state's path, which red() holds back from
# the transcript, so its stderr is dropped: the caller's abort line says what was wrong.
session_min_of() {
	local v="$SESSION_MIN_DEFAULT"
	if [ -e "$STATE/session_min" ]; then v="$(cat "$STATE/session_min" 2>/dev/null; printf x)"; v="${v%x}"; v="${v%$'\n'}"; fi
	session_min_ok "$v" || return 1
	printf '%s' "$v"
}

# THE TWO NETS. userdata.sh arms a monotonic timer first, which no step of the
# instance's wall clock can move, and then the wall-clock poweroff above, which is an absolute
# time and so moves against "now" by the size of any step that comes after it. `wait` proves
# both, from ONE command on the instance, so that every number is of one moment and the
# operator's own clock is in none of them. The command is one line: a multi-line argument may
# not survive every ssh. The same command gives the record userdata.sh keeps of each arming
# (wall clock, uptime, synchronised or not) and the same three reads now; `wait` prints them
# before it decides, so a refusal says what the clock did. The two reads that ask systemd over
# a bus are held to some seconds by coreutils' timeout, so one that does not answer cannot
# hold `wait`; and of the record only its first kilobytes are read: user-data writes a few
# hundred bytes, and whatever else the file has become is not the transcript's to carry.
MONO_UNIT=qnx-metal-monotonic.timer
# shellcheck disable=SC2016  # expanded on the instance, not here
ARMING_READ='M=/var/lib/cloud/instance; test -e $M/SHUTDOWN_ARMED && echo ARMED_FILE=yes; test -x /var/lib/cloud/scripts/per-boot/qnx-metal-deadline.sh && echo PERBOOT=yes; cat /run/systemd/shutdown/scheduled; echo "NOW=$(date +%s)"; timeout 20 systemctl show -p ActiveState -p NextElapseUSecMonotonic '"$MONO_UNIT"'; read -r up _ < /proc/uptime; echo "UPTIME=${up%%.*}"; timeout 20 timedatectl show -p NTPSynchronized; echo "== arming facts"; head -c 4096 /var/lib/qnx-metal-arming'

# Whole seconds in a time span as `systemctl show` prints one ("1h 30min 41.279004s": systemd's
# format_timespan, parts from years down to microseconds, a fraction only on seconds and
# milliseconds). Fails on anything else, "0" and "infinity" included: those are no time; so is
# a span of two lines (the property said twice). Its words are split by read, not by an
# unquoted expansion, which would also match them against the operator's directory: a file
# called 89min there would have made a time of "??min".
timespan_s() {
	local tok toks n total=0 seen=0
	case "$1" in *$'\n'*) return 1 ;; esac
	read -ra toks <<< "$1"
	for tok in "${toks[@]}"; do
		if [[ "$tok" =~ ^([0-9]+)(y|month|w|d|h|min|us)$ ]] || [[ "$tok" =~ ^([0-9]+)(s|ms)$ ]] \
			|| [[ "$tok" =~ ^([0-9]+)\.[0-9]+(s|ms)$ ]]; then
			n=$((10#${BASH_REMATCH[1]}))
			case "${BASH_REMATCH[2]}" in
				y) total=$((total + n * 31557600)) ;;
				month) total=$((total + n * 2629800)) ;;
				w) total=$((total + n * 604800)) ;;
				d) total=$((total + n * 86400)) ;;
				h) total=$((total + n * 3600)) ;;
				min) total=$((total + n * 60)) ;;
				s) total=$((total + n)) ;;
				*) ;;                       # under a second
			esac
			seen=1
		else
			return 1
		fi
	done
	[ "$seen" = 1 ] || return 1
	echo "$total"
}

# Seconds until the monotonic net fires, from the text of the read above: the time since boot
# at which the timer elapses, less the uptime. Fails unless the unit is active and both are
# there. A timer that has elapsed gives a negative number, for the caller to refuse. Pure.
mono_left_s() {
	local t state next up s
	t="$(printf '%s\n' "$1" | tr -d '\r')"
	state="$(printf '%s\n' "$t" | sed -n 's/^ActiveState=//p')"
	next="$(printf '%s\n' "$t" | sed -n 's/^NextElapseUSecMonotonic=//p')"
	up="$(printf '%s\n' "$t" | sed -n 's/^UPTIME=\([0-9][0-9]*\)$/\1/p')"
	[ "$state" = active ] && [ -n "$up" ] || return 1
	case "$up" in *[!0-9]*) return 1 ;; esac
	s="$(timespan_s "$next")" || return 1
	echo $(( s - 10#$up ))
}

# One number of the text, by its key, in base ten; nothing unless the key stands there once
# with digits alone, fifteen at most. Base ten: a leading zero makes an octal number for bash,
# and its arithmetic stops on "08" -- which discards the whole command it is in, and for a
# caller on its way to an abort that command is the driver. What this prints, bash can count
# with.
arming_num() {   # $1 text  $2 key
	local v
	v="$(printf '%s\n' "$1" | sed -n "s/^$2=\([0-9][0-9]*\)\$/\1/p")"
	case "$v" in ''|*[!0-9]*) return 0 ;; esac
	[ "${#v}" -le 15 ] || return 0
	printf '%s' "$((10#$v))"
}

# The thirteen lines userdata.sh writes into its record, each with the only forms its value
# has: a number of at most eleven digits (epoch seconds have ten, and red() masks a run of
# exactly twelve), or one of a few words. A shape is not enough: key=my-key-name has the shape
# of a fact, and red() masks no such thing.
ARMING_FACT='^((minutes|sync_wait_s|sched_left_min|deadline)=[0-9]{1,11}|(arm|sched)_(wall|uptime)=([0-9]{1,11}|unread)|(arm|sched)_synced=(yes|no|unknown)|arm_net=(monotonic|wall-clock|none)|sched_net=(wall-clock|failed)|sync_wait=(synchronised|bound))$'

# The arming, for the transcript: what the instance recorded and what the same reads say now.
# Of the record only its own lines are shown (ARMING_FACT: numbers and a few words, so no
# identifier); the rest are counted. Wall clocks are epoch seconds, uptimes seconds.
# now_monotonic_elapse is the time since boot at which the timer fires, as systemd prints it,
# with "_" for its spaces: a form this script does not read shows there, and not only as
# "unread". The two step_ lines say how much further the wall clock moved than the uptime:
# from the first arming to the schedule, and from the schedule to now. It is called on the way
# to an abort, so it must never stop its caller: every number it counts with comes through
# arming_num, and `wait` runs it in a subshell all the same.
arming_say() {
	local t head facts line out=() hidden=0 v left mleft state next
	local aw au sw su nw nu s1=unread s2=unread
	t="${1//$'\r'/}"
	if [ -z "${t//[[:space:]]/}" ]; then
		say "the arming: nothing could be read from the instance"
		return 0
	fi
	t=$'\n'"$t"
	head="${t%%$'\n'== arming facts*}"
	facts=""
	case "$t" in *$'\n'"== arming facts"*) facts="${t#*$'\n'== arming facts}" ;; esac
	while IFS= read -r line; do
		[ -n "$line" ] || continue
		if [[ "$line" =~ $ARMING_FACT ]]; then out+=("  $line"); else hidden=$((hidden + 1)); fi
	done <<< "$facts"
	nw="$(arming_num "$head" NOW)"; nu="$(arming_num "$head" UPTIME)"
	v="$(printf '%s\n' "$head" | sed -n 's/^NTPSynchronized=\(yes\|no\)$/\1/p')"
	case "$v" in yes|no) ;; *) v=unknown ;; esac          # said once, or not known
	out+=("  now_wall=${nw:-unread}" "  now_uptime=${nu:-unread}" "  now_synced=$v")
	left="$(shutdown_left_min "$head" || true)"
	state="$(printf '%s\n' "$head" | sed -n 's/^ActiveState=\([a-z-]*\)$/\1/p')"
	# One of the states systemd gives a unit, or "other": a word of any kind is not shown.
	case "$state" in ''|active|reloading|inactive|failed|activating|deactivating|maintenance|refreshing) ;; *) state=other ;; esac
	next="$(printf '%s\n' "$head" | sed -n 's/^NextElapseUSecMonotonic=//p')"
	next="${next// /_}"
	if [ -n "$next" ] && { [[ ! "$next" =~ ^[0-9a-z._]+$ ]] || [ "${#next}" -gt 40 ]; }; then next=unshown; fi
	mleft="$(mono_left_s "$head" || true)"
	[ -z "$mleft" ] || mleft=$(( mleft / 60 ))
	out+=("  now_wallclock_left_min=${left:-none}" "  now_monotonic_state=${state:-absent}"
	      "  now_monotonic_elapse=${next:-absent}" "  now_monotonic_left_min=${mleft:-unread}")
	aw="$(arming_num "$facts" arm_wall)"; au="$(arming_num "$facts" arm_uptime)"
	sw="$(arming_num "$facts" sched_wall)"; su="$(arming_num "$facts" sched_uptime)"
	if [ -n "$aw" ] && [ -n "$au" ] && [ -n "$sw" ] && [ -n "$su" ]; then s1=$(( (sw - aw) - (su - au) )); fi
	if [ -n "$sw" ] && [ -n "$su" ] && [ -n "$nw" ] && [ -n "$nu" ]; then s2=$(( (nw - sw) - (nu - su) )); fi
	out+=("  step_arm_to_sched_s=$s1" "  step_sched_to_now_s=$s2")
	# One pass through red() for the whole block, avoiding repeated process starts.
	{
		printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "the arming, as the instance recorded it and as it reads now (wall clock in epoch seconds, uptime in seconds):"
		printf '%s\n' "${out[@]}"
		[ "$hidden" = 0 ] || printf '[%s] %s\n' "$(date -u +%H:%M:%S)" "$hidden line(s) of the record not shown (not a line userdata.sh writes, or cut by the read)"
	} | red
	return 0
}

# A Python that runs: on Windows `python3` is often the Microsoft Store placeholder,
# which exists as a command and exits 9009.
pick_python() {
	local c
	for c in "${PYTHON:-}" python3 python py; do
		[ -n "$c" ] && command -v "$c" >/dev/null 2>&1 && "$c" -c 'import sys; sys.exit(0)' >/dev/null 2>&1 \
			&& { printf '%s' "$c"; return 0; }
	done
	return 1
}

# A native Windows aws.exe cannot open a Git Bash path.
file_url() { if command -v cygpath >/dev/null 2>&1; then echo "file://$(cygpath -m "$1")"; else echo "file://$1"; fi; }

# Refuse a directory inside the repository: session state and fetched captures
# must never be one `git add` away from being published.
outside_repo() {   # $1 path  $2 what
	local top p
	top="$(git -C "$HERE" rev-parse --show-toplevel 2>/dev/null || true)"
	# git missing from PATH must not disarm the guard: a checkout still has .git,
	# and a bare copy of these scripts has no repository to leak into.
	if [ -z "$top" ] && [ -e "$HERE/../../.git" ]; then top="$(cd "$HERE/../.." && pwd)"; fi
	mkdir -p "$1"
	[ -n "$top" ] || return 0
	top="$(posix_path "$top")"
	p="$(cd "$1" && pwd)"
	# Windows opens C:/Work and /c/WORK as one directory, so compare the way that
	# filesystem does -- and only there, where the two are not different paths.
	if command -v cygpath >/dev/null 2>&1; then shopt -s nocasematch; fi
	case "$p/" in "$top"/*) die "$2 ($p) is inside the repository; point it elsewhere" ;; esac
	shopt -u nocasematch
}

sha256_hex() {   # sha256 of a file, from stdin so the name is never escaped into the output
	local h
	h="$(sha256sum < "$1" | cut -c1-64)"
	case "$h" in *[!0-9a-f]*|'') die "could not hash $1" ;; esac
	[ "${#h}" -eq 64 ] || die "could not hash $1"
	printf '%s' "$h"
}

main() {
	outside_repo "$STATE" "METAL_STATE"
	chmod 700 "$STATE" 2>/dev/null || true   # a no-op on Git Bash; the profile ACL is what protects it there
	aws_() { "$AWS" "$@" 2> >(red >&2) | tr -d '\r'; }
	iid() { [ -s "$STATE/id" ] || die "no instance recorded in the session state"; cat "$STATE/id"; }
	state_of() { aws_ ec2 describe-instances --region "$REGION" --instance-ids "$(iid)" \
		--query 'Reservations[0].Instances[0].State.Name' --output text 2>/dev/null || true; }
	# The instance that carries this launch's client token: FOUND is its id or empty, ANSWERED and UNANSWERED count the
	# look-ups that were answered and that failed. describe-instances is eventually consistent: one empty answer straight
	# after a create means nothing, so it polls.
	token_lookup() {
		local _ got
		FOUND=""; ANSWERED=0; UNANSWERED=0
		for _ in $(seq 1 "$CONFIRM_TRIES"); do
			if got="$(aws_ ec2 describe-instances --region "$REGION" --filters "Name=client-token,Values=$(cat "$STATE/token")" \
				--query 'Reservations[0].Instances[0].InstanceId' --output text 2>/dev/null)"; then
				ANSWERED=$((ANSWERED + 1))
				case "$got" in i-*) FOUND="$got"; return 0 ;; esac
			else
				UNANSWERED=$((UNANSWERED + 1))
			fi
			sleep "$POLL_S"
		done
	}
	# "No instance carries the token" is said only when every look-up was answered, and there was one.
	token_unsure() { [ "$UNANSWERED" != 0 ] || [ "$ANSWERED" = 0 ]; }
	# A state with a token and no id: record the instance that carries the token (status 0). Status 1: none does. A
	# look-up that was not answered ends the run with 3 and leaves the state as it is.
	adopt_by_token() {
		[ ! -s "$STATE/id" ] && [ -s "$STATE/token" ] || return 1
		token_lookup
		if [ -n "$FOUND" ]; then
			echo "$FOUND" > "$STATE/id"
			say "the instance that carries this launch's token is $FOUND: recorded"
			return 0
		fi
		if token_unsure; then
			say "the look-up by this launch's token was not answered: an instance may be running in $REGION. The token is kept; run this step again when the connection is back, or look in the region by hand."
			exit 3
		fi
		return 1
	}
	abort() {   # terminate, CONFIRM, and only then record it
		trap - ERR
		say "ABORT: $* -- terminating"
		local st=""
		if [ -s "$STATE/id" ]; then
			# The likely failure here is a throttled call and the loop already sleeps: ask
			# again, rather than only re-reading the state of an instance still running.
			for _ in $(seq 1 "$CONFIRM_TRIES"); do
				aws_ ec2 terminate-instances --region "$REGION" --instance-ids "$(iid)" \
					--query 'TerminatingInstances[0].CurrentState.Name' --output text >/dev/null 2>&1 || true
				st="$(state_of)"
				case "$st" in shutting-down|terminated) break ;; esac
				sleep "$POLL_S"
			done
		fi
		case "$st" in
			shutting-down|terminated)
				date -u +%Y-%m-%dT%H:%M:%SZ > "$STATE/terminated"
				die "$* (instance $st)" ;;
			*)
				say "TERMINATE FAILED -- the instance may still be running (state '${st:-unknown}')$([ -e "$STATE/armed" ] && echo ', self-termination was proven armed' || echo ' and its self-termination was NOT proven'). Terminate it by hand in $REGION now."
				exit 3 ;;
		esac
	}
	need() { local v; for v in "$@"; do [ -n "${!v:-}" ] || die "set $v (environment or scripts/aws/.env.local)"; done; }
	# METAL_QEMU_PKG, when set, is a Debian version string and nothing else. `launch`
	# asks, so a malformed one is refused before anything is billed, and `run setup` asks again
	# before the value crosses to the instance.
	qemu_pkg_shape() {
		[ -z "${METAL_QEMU_PKG:-}" ] || [[ "$METAL_QEMU_PKG" =~ ^[0-9][A-Za-z0-9.+:~-]*$ ]] \
			|| die "METAL_QEMU_PKG='$METAL_QEMU_PKG' is not a package version"
	}
	armed() { [ -e "$STATE/armed" ] && [ -s "$STATE/ip" ] || die "the safety net was not proven armed (run wait)"; }
	# A vss harness's VSS_HOST follows the type this session launched ($STATE/type), so that its
	# records name the host they ran on: without the word, the type's is added (a1.metal: a1-metal, c7g.metal: c7g-metal);
	# a word that is not the type's is refused, and so is a vss harness on a type with no host role. A state from before
	# the type was recorded passes the words as given. Prints the words to send.
	vss_host_words() {
		local words="$1" t role="" given="" w
		case " $words " in *" HARNESS=run-vss-setup.sh "*|*" HARNESS=run-vss-suite.sh "*) ;; *) printf '%s' "$words"; return 0 ;; esac
		t="$(cat "$STATE/type" 2>/dev/null || true)"
		[ -n "$t" ] || { printf '%s' "$words"; return 0; }
		case "$t" in a1.metal) role=a1-metal ;; c7g.metal) role=c7g-metal ;; esac
		for w in $words; do case "$w" in VSS_HOST=*) given="${w#VSS_HOST=}" ;; esac; done
		[ -n "$role" ] || die "this session launched $t, which has no vss host role (a1.metal: a1-metal, c7g.metal: c7g-metal)"
		if [ -z "$given" ]; then
			say "the vss harness gets VSS_HOST=$role, the host mode of $t, which this session launched" >&2
			printf '%s' "$words VSS_HOST=$role"
		elif [ "$given" != "$role" ]; then
			die "VSS_HOST=$given, but this session launched $t (VSS_HOST=$role): its records would name another host"
		else
			printf '%s' "$words"
		fi
	}
	# The harness's words on the cloud gate's host ($2, the type this session launched): one HARNESS word, one of
	# CLOUD_GATE_HARNESS's, and VSS_HOST=c7g-vm, added when no VSS_HOST word is given; the drill's GATE=1 and
	# RECORDING=<name>, each once and both required, and neither for run-gate-setup.sh. Any other word (a guest harness's
	# IMAGE= or PLAN=), a second VSS_HOST word, or one that is not c7g-vm (an empty one included) is refused, as
	# vss_host_words refuses one that is not the type's. Prints the words to send.
	cloud_gate_words() {
		local words="$1" given="" w n=0 h=0 g=0 rc=0 gate="" harness=""
		for w in $words; do
			case "$w" in
				HARNESS=*) n=$((n + 1)); harness="${w#HARNESS=}" ;;
				VSS_HOST=*) h=$((h + 1)); given="${w#VSS_HOST=}" ;;
				GATE=*) g=$((g + 1)); gate="${w#GATE=}" ;;
				RECORDING=*) rc=$((rc + 1)) ;;
				*) die "the cloud gate's host ($CLOUD_GATE_ROLE) takes HARNESS= (one of $CLOUD_GATE_HARNESS), VSS_HOST=$CLOUD_GATE_ROLE and the drill's GATE=1 and RECORDING= alone: '$w' is not one of them (a guest harness's word)" ;;
			esac
		done
		[ "$n" = 1 ] || die "the cloud gate's host ($CLOUD_GATE_ROLE) takes one HARNESS word, one of $CLOUD_GATE_HARNESS; these words hold $n"
		[ "$h" -le 1 ] || die "the cloud gate's host ($CLOUD_GATE_ROLE) takes one VSS_HOST word, VSS_HOST=$CLOUD_GATE_ROLE; these words hold $h"
		[ "$g" -le 1 ] || die "the cloud gate's host ($CLOUD_GATE_ROLE) takes one GATE word, GATE=1; these words hold $g"
		[ "$rc" -le 1 ] || die "the cloud gate's host ($CLOUD_GATE_ROLE) takes one RECORDING word; these words hold $rc"
		if [ "$harness" = run-ota-drill.sh ]; then
			[ "$g" = 1 ] && [ "$rc" = 1 ] || die "the drill on the cloud gate's host needs GATE=1 and RECORDING=<name> (the bundle's extra recording)"
			[ "$gate" = 1 ] || die "GATE=$gate: the gate's word is GATE=1"
		elif [ "$g" != 0 ] || [ "$rc" != 0 ]; then
			die "$harness takes no GATE or RECORDING word (only run-ota-drill.sh does)"
		fi
		if [ "$h" = 0 ]; then
			say "the drill gets VSS_HOST=$CLOUD_GATE_ROLE, the host mode of $2, which this session launched" >&2
			printf '%s' "$words VSS_HOST=$CLOUD_GATE_ROLE"
		elif [ "$given" != "$CLOUD_GATE_ROLE" ]; then
			die "VSS_HOST=$given, but this session launched $2, the cloud gate's host (VSS_HOST=$CLOUD_GATE_ROLE): its records would name another host"
		else
			printf '%s' "$words"
		fi
	}
	SSHO=(-o BatchMode=yes -o StrictHostKeyChecking=accept-new -o UserKnownHostsFile="$STATE/known_hosts"
	      -o ConnectTimeout=8 -o ServerAliveInterval=20 -o LogLevel=ERROR)
	[ -n "${METAL_PEM:-}" ] && SSHO=(-i "$(posix_path "$METAL_PEM")" "${SSHO[@]}")
	rsh() { ssh "${SSHO[@]}" "ubuntu@$(cat "$STATE/ip")" "$@" 2>&1 | red; return "${PIPESTATUS[0]}"; }

	case "${1:?step: launch|wait|upload|run|fetch|terminate|verify|verify-vol|clear}" in
	launch)
		# Whole GiB, 16 to 64, no leading zero: refused here, before any aws call or any state is written.
		case "$VOLUME_SIZE" in
			1[6-9]|[2-5][0-9]|6[0-4]) ;;
			*) die "METAL_VOLUME_SIZE='$VOLUME_SIZE' is not a whole number of GiB from 16 to 64" ;;
		esac
		# The session's minutes: unset or empty for the default, else a whole number from 60 to 180, refused here
		# as the size is.
		local smin="${METAL_SESSION_MIN:-$SESSION_MIN_DEFAULT}"
		session_min_ok "$smin" \
			|| die "METAL_SESSION_MIN='$smin' is not a whole number of minutes from 60 to 180 in plain digits (unset or empty: the default $SESSION_MIN_DEFAULT)"
		# The availability zone: unset or empty for EC2's choice, else this region's name and one letter,
		# refused here as the size and the minutes are.
		local az="${METAL_AZ:-}" place=()
		if [ -n "$az" ]; then
			case "$az" in "$REGION"[a-z]) ;; *) die "METAL_AZ='$az' is not an availability zone of $REGION (the region's name and one letter; unset or empty: EC2's choice)" ;; esac
			place=(--placement "AvailabilityZone=$az")
		fi
		need METAL_KEY_NAME METAL_SG_NAME
		qemu_pkg_shape
		# A cloud gate size (c7g-vm) gets user-data with KVM=0, and no QEMU package is expected of it; refused here,
		# before any aws call, as the size and the minutes are.
		local ud_kind=""
		if cloud_gate_type "$TYPE"; then
			[ -z "${METAL_QEMU_PKG:-}" ] \
				|| die "METAL_QEMU_PKG is set, but $TYPE is the cloud gate's host ($CLOUD_GATE_ROLE), which installs no QEMU: unset it"
			grep -qxF "$CLOUD_GATE_READY" "$HERE/remote-ladder.sh" 2>/dev/null \
				|| die "$TYPE is the cloud gate's host ($CLOUD_GATE_ROLE), and remote-ladder.sh holds no line $CLOUD_GATE_READY: the instance side does not take that session yet, so it could pass no run phase and is not launched; the OTA drill session on c7g.metal is the form that runs"
			ud_kind=no-kvm
		fi
		mkdir "$STATE/lock" 2>/dev/null || die "another launch holds $STATE/lock (or a stale one; remove it after checking)"
		trap '[ -z "$USERDATA_SENT" ] || rm -f "$USERDATA_SENT"; rmdir "$STATE/lock" 2>/dev/null || true' EXIT
		local f
		for f in id ip ip.pending vol armed terminated closed known_hosts inputs.txt token type session_min; do
			[ -e "$STATE/$f" ] && die "session state is not clean ($f exists): verify-vol if a root volume is recorded, else verify; then clear"
		done
		# The user-data this session sends: userdata.sh with its one line MIN=90 made MIN=<the minutes>, in a file
		# of the session state, which outside_repo holds outside the repository. It goes as soon as run-instances returns,
		# and with the lock on any earlier exit. A userdata.sh without exactly that one line is refused here.
		USERDATA_SENT="$(mktemp "$STATE/userdata.sh.XXXXXX")"
		render_userdata "$HERE/userdata.sh" "$smin" "$USERDATA_SENT" ${ud_kind:+"$ud_kind"} \
			|| die "userdata.sh must hold exactly one line MIN=$SESSION_MIN_DEFAULT, the line the session's minutes go into${ud_kind:+, and exactly one line KVM=1, the line a $CLOUD_GATE_ROLE session makes KVM=0}: not launching"
		local n m token sent=0
		n="$(aws_ ec2 describe-instances --region "$REGION" --filters Name=instance-state-name,Values=running,pending \
			--query 'length(Reservations[].Instances[])' --output text)"
		[ "$n" = 0 ] || die "$n instance(s) already running or pending in $REGION -- not launching beside them"
		# The group the instance is given, read before anything is launched: a group widened for another purpose and not
		# narrowed again would leave the instance's ports open for the session.
		local sg why py
		py="$(pick_python)" || die "no working Python to read the security group's rules with: not launching"
		sg="$(aws_ ec2 describe-security-groups --region "$REGION" --filters "Name=group-name,Values=$METAL_SG_NAME" --output json)" \
			|| die "the security group METAL_SG_NAME names could not be read: not launching"
		why="$(sg_inbound_ok "$py" <<<"$sg")" \
			|| die "the security group METAL_SG_NAME names must admit exactly one tcp 22 rule from one /32; $why: not launching"
		# The minutes are session state from here: every later step reads them there, never in the environment.
		printf '%s\n' "$smin" > "$STATE/session_min"
		if [ "$smin" = "$SESSION_MIN_DEFAULT" ]; then say "session minutes: $smin"; else say "session minutes: $smin (not the default $SESSION_MIN_DEFAULT)"; fi
		# A client token makes a retried or doubled launch return the SAME instance.
		token="qnx-a6-$(date -u +%Y%m%dT%H%M%S)-$$-${RANDOM}"
		echo "$token" > "$STATE/token"
		aws_ ec2 run-instances --region "$REGION" --image-id "$AMI" --instance-type "$TYPE" \
			--key-name "$METAL_KEY_NAME" --security-groups "$METAL_SG_NAME" ${place[@]+"${place[@]}"} \
			--client-token "$token" \
			--instance-initiated-shutdown-behavior terminate \
			--user-data "$(file_url "$USERDATA_SENT")" \
			--block-device-mappings '[{"DeviceName":"/dev/sda1","Ebs":{"DeleteOnTermination":true,"VolumeSize":'"$VOLUME_SIZE"',"VolumeType":"gp3"}}]' \
			--tag-specifications 'ResourceType=instance,Tags=[{Key=Name,Value=qnx-a6-ladder}]' 'ResourceType=volume,Tags=[{Key=Name,Value=qnx-a6-ladder}]' \
			--query 'Instances[0].InstanceId' --output text > "$STATE/id.tmp" || sent=$?
		rm -f "$USERDATA_SENT"   # sent or refused, the rendered copy goes as soon as run-instances returns
		if [ "$sent" != 0 ]; then
			# Did it start anyway? Ask by the token before giving up.
			rm -f "$STATE/id.tmp"
			token_lookup
			if [ -n "$FOUND" ]; then echo "$FOUND" > "$STATE/id"; abort "run-instances failed, but an instance exists"; fi
			# A look-up that failed says nothing: the request may have arrived and only the replies been lost. The token
			# stays, the one thing that can find that instance.
			if token_unsure; then
				say "run-instances failed and the look-up by this launch's client token was not answered: AN INSTANCE MAY BE RUNNING in $REGION, billed, its self-termination not proven. The token is kept. When the connection is back, run: drive-metal.sh terminate, then verify, then clear. If terminate finds no instance, look in the region by hand, then run verify and clear."
				exit 3
			fi
			# Nothing started, so nothing is owed -- and the token goes with the id:
			# left behind it refuses the next launch and names a recovery (verify-vol,
			# then clear) that cannot run, because no volume was ever recorded. So do
			# the minutes, for the same reason.
			rm -f "$STATE/id.tmp" "$STATE/token" "$STATE/session_min"; die "run-instances failed and no instance carries this launch's token"
		fi
		mv "$STATE/id.tmp" "$STATE/id"
		case "$(cat "$STATE/id")" in i-*) ;; *) abort "run-instances returned no instance id" ;; esac
		set -E; trap 'abort "unexpected failure at line $LINENO"' ERR
		date -u +%Y-%m-%dT%H:%M:%SZ > "$STATE/launched"
		echo "$TYPE" > "$STATE/type"   # what `run harness` gives a vss harness as its host mode (vss_host_words)
		say "launched $(iid) ($TYPE, $REGION) at $(cat "$STATE/launched")"
		# One mapping, and it is the root, deleted on termination -- read back, not assumed.
		# Right after a launch EC2 may not know the id yet: retry, do not die.
		set --
		for _ in $(seq 1 "$READBACK_TRIES"); do
			m="$(aws_ ec2 describe-instances --region "$REGION" --instance-ids "$(iid)" \
				--query 'Reservations[0].Instances[0].[RootDeviceName, length(BlockDeviceMappings), BlockDeviceMappings[0].DeviceName, BlockDeviceMappings[0].Ebs.DeleteOnTermination, BlockDeviceMappings[0].Ebs.VolumeId]' \
				--output text 2>/dev/null || true)"
			# shellcheck disable=SC2086  # five whitespace-separated fields
			set -- $m
			[ "$#" -eq 5 ] && [ "$5" != None ] && break
			set --
			sleep "$POLL_S"
		done
		[ "$#" -eq 5 ] && [ "$2" = 1 ] && [ "$1" = "$3" ] && [ "$4" = True ] \
			|| abort "block devices not as expected: root=${1:-?} mappings=${2:-?} first=${3:-?} delete_on_term=${4:-?}"
		echo "$5" > "$STATE/vol"
		# Its size, read back too: a volume other than the one asked for is a launch failure, and the
		# policy above terminates. The volume is recorded first, so verify-vol can see it go.
		local vsz=""
		for _ in $(seq 1 "$READBACK_TRIES"); do
			vsz="$(aws_ ec2 describe-volumes --region "$REGION" --volume-ids "$5" \
				--query 'Volumes[0].Size' --output text 2>/dev/null || true)"
			case "$vsz" in ''|*[!0-9]*) vsz=""; sleep "$POLL_S" ;; *) break ;; esac
		done
		[ "$vsz" = "$VOLUME_SIZE" ] || abort "the root volume reads back as ${vsz:-no size} GiB, not the $VOLUME_SIZE GiB asked for"
		say "root volume recorded ($1, $vsz GiB, delete on termination)"
		# The zone the instance landed in, said in both cases. When one was asked for, the answer must be
		# it: an instance in another zone, or one whose zone EC2 does not say, is a launch failure. When none was asked
		# for it is read once, and an answer that is not a zone of this region is said as unread.
		local zone="" tries=1
		[ -z "$az" ] || tries="$READBACK_TRIES"
		for _ in $(seq 1 "$tries"); do
			zone="$(aws_ ec2 describe-instances --region "$REGION" --instance-ids "$(iid)" \
				--query 'Reservations[0].Instances[0].Placement.AvailabilityZone' --output text 2>/dev/null || true)"
			case "$zone" in "$REGION"[a-z]) break ;; esac
			zone=""
			[ "$tries" = 1 ] || sleep "$POLL_S"
		done
		[ -z "$az" ] || [ "$zone" = "$az" ] || abort "the instance's availability zone reads back as ${zone:-unread}, not the $az asked for"
		say "availability zone: ${zone:-unread}"
		trap - ERR
		;;
	wait)
		# Past the proof a failure must NOT terminate (FAILURE POLICY, above), and the
		# budget legitimately shrinks as the session runs: re-running must not abort it.
		if [ -e "$STATE/armed" ] && [ -s "$STATE/ip" ]; then say "the safety net is already proven armed"; exit 0; fi
		set -E; trap 'abort "unexpected failure at line $LINENO"' ERR
		local t0 ip="" st="" proof="" said=0 head left mleft mmin SHUTDOWN_MIN_EXPECTED
		# The minutes both nets are held to are the state's, as launch recorded them (a state from before it did: the
		# default's), never the environment's: the instance was armed with the minutes launch sent.
		SHUTDOWN_MIN_EXPECTED="$(session_min_of)" \
			|| abort "the session state's session_min is not a whole number of minutes from 60 to 180, so the minutes the instance was armed with are not known"
		# The one read of the instance the proof is made on, printed once. Every refusal from the
		# moment an address is known comes through `refuse`, so each says first what the instance
		# recorded of its arming and what the same reads say now. abort itself is unchanged. The
		# printing runs in a subshell: it stands between a refusal and its abort, and whatever
		# goes wrong in it (bash discards the whole running command on an arithmetic error, and
		# `|| true` does not hold that) ends there and not in the driver.
		arming_once() {
			[ "$said" = 0 ] || return 0
			said=1
			proof="$(ssh "${SSHO[@]}" "ubuntu@$ip" "$ARMING_READ" 2>/dev/null || true)"
			( arming_say "$proof" ) || true
		}
		refuse() { arming_once; abort "$@"; }
		t0=$SECONDS
		while [ $((SECONDS - t0)) -lt "$IP_WAIT_S" ]; do
			ip="$(aws_ ec2 describe-instances --region "$REGION" --instance-ids "$(iid)" \
				--query 'Reservations[0].Instances[0].PublicIpAddress' --output text 2>/dev/null || true)"
			[ -n "$ip" ] && [ "$ip" != None ] && break
			sleep "$POLL_S"
		done
		[ -n "$ip" ] && [ "$ip" != None ] || abort "no public address after ${IP_WAIT_S}s"
		# The address is only promoted to $STATE/ip once the safety net is proven.
		echo "$ip" > "$STATE/ip.pending"
		t0=$SECONDS
		while [ $((SECONDS - t0)) -lt "$PROV_WAIT_S" ]; do
			st="$(ssh "${SSHO[@]}" "ubuntu@$ip" 'M=/var/lib/cloud/instance; [ -e $M/PROVISION_FAILED ] && echo FAILED; [ -e $M/PROVISIONED ] && echo OK' 2>/dev/null || true)"
			case "$st" in *FAILED*|*OK*) break ;; esac
			sleep "$POLL_S"
		done
		case "$st" in
			*FAILED*) refuse "user-data failed (PROVISION_FAILED)" ;;
			*OK*) say "provisioned after $((SECONDS - t0))s of polling" ;;
			*) refuse "not provisioned after ${PROV_WAIT_S}s" ;;
		esac
		# The proof: one read, printed, then judged. It is printed whether `wait` goes on or
		# not, so a session that passes also says what its clock did.
		arming_once
		head=$'\n'"${proof//$'\r'/}"
		head="${head%%$'\n'== arming facts*}"$'\n'
		# The wall-clock net, as before: the two marks user-data leaves, and a poweroff scheduled.
		case "$head" in *$'\nARMED_FILE=yes\n'*) ;; *) refuse "the self-termination shutdown is NOT armed (or its per-boot re-arm is missing)" ;; esac
		case "$head" in *$'\nPERBOOT=yes\n'*) ;; *) refuse "the self-termination shutdown is NOT armed (or its per-boot re-arm is missing)" ;; esac
		left="$(shutdown_left_min "$head" || true)"
		[ -n "$left" ] || refuse "the self-termination shutdown is NOT armed (or its per-boot re-arm is missing)"
		# The monotonic net: the timer unit active, with no more than the session's minutes left on
		# it, to the second. Its lower end is the wall-clock window's: too little left is no session.
		mleft="$(mono_left_s "$head" || true)"
		[ -n "$mleft" ] || refuse "the monotonic timer is NOT armed ($MONO_UNIT is not active, or its time could not be read)"
		mmin=$(( mleft / 60 ))
		[ "$mmin" -gt $((SHUTDOWN_MIN_EXPECTED - 30)) ] && [ "$mleft" -le $((SHUTDOWN_MIN_EXPECTED * 60)) ] \
			|| refuse "monotonic timer armed for $mmin min ahead, expected $((SHUTDOWN_MIN_EXPECTED - 29))..$SHUTDOWN_MIN_EXPECTED and not a second more"
		[ "$left" -gt $((SHUTDOWN_MIN_EXPECTED - 30)) ] && [ "$left" -le $((SHUTDOWN_MIN_EXPECTED + 1)) ] \
			|| refuse "shutdown armed for $left min ahead, expected $((SHUTDOWN_MIN_EXPECTED - 29))..$((SHUTDOWN_MIN_EXPECTED + 1))"
		mv "$STATE/ip.pending" "$STATE/ip"
		touch "$STATE/armed"
		trap - ERR
		say "self-termination armed: poweroff in $left min by the wall clock and in $mmin min by the monotonic timer, both re-armed on any reboot"
		# Said, not refused: the wall-clock poweroff is right by the clock as it stands, and the
		# monotonic timer holds whatever the clock does next.
		case "$head" in *$'\nNTPSynchronized=yes\n'*) ;; *) say "NOTE: the instance does not call its clock synchronised. A step forward from here brings the wall-clock poweroff, and the session's end, nearer by its size; a step backward cannot move it past the monotonic timer, which holds until a reboot." ;; esac
		;;
	upload)
		armed
		# One upload per session. setup verifies the first and does not run again, so a second
		# would leave the first tarball's repo on the instance beside the second's inputs.env. An upload that failed
		# part-way never wrote `uploaded`, and may be run again.
		[ ! -e "$STATE/uploaded" ] \
			|| die "this session already uploaded (its state holds uploaded): setup verified that upload and does not run again, so a changed input needs a new session"
		# The cloud gate's host (c7g-vm) boots no guest, so no image and no disk go to it: each of the three is refused
		# while it is set, before anything is sent, and the tarball is all it needs besides METAL_FILES.
		local gate=0 v
		if cloud_gate_type "$(cat "$STATE/type" 2>/dev/null || true)"; then
			gate=1
			for v in METAL_IFS METAL_DISK_GZ METAL_IFS_EXTRA; do
				[ -z "${!v:-}" ] || die "$v is set, but this session's host is the cloud gate's ($CLOUD_GATE_ROLE), which boots no guest: no image goes to it, so unset $v"
			done
			need METAL_REPO_TAR
		else
			need METAL_REPO_TAR METAL_IFS METAL_DISK_GZ
		fi
		local ip tar ifs="" disk="" ifs_name="" ifs_sha="" disk_sha="" rl_sha cap_sha
		ip="$(cat "$STATE/ip")"
		tar="$(posix_path "$METAL_REPO_TAR")"
		if [ "$gate" = 0 ]; then
			ifs="$(posix_path "$METAL_IFS")"; disk="$(posix_path "$METAL_DISK_GZ")"
			case "$(basename "$disk")" in disk-qemu.gz) ;; *) die "METAL_DISK_GZ must be named disk-qemu.gz" ;; esac
			ifs_name="$(basename "$ifs")"
			case "$ifs_name" in ''|*[!A-Za-z0-9._-]*) die "image name '$ifs_name' has characters this script will not pass on" ;; esac
			ifs_sha="$(sha256_hex "$ifs")"
			disk_sha="$(gunzip -c "$disk" | sha256sum | cut -c1-64)"
			case "$disk_sha" in *[!0-9a-f]*|'') die "could not hash the disk" ;; esac
		fi
		# METAL_IFS_EXTRA, more images for a harness session, space-separated paths.
		local x xn extra="" extra_paths=()
		for x in ${METAL_IFS_EXTRA:-}; do
			x="$(posix_path "$x")"
			xn="$(basename "$x")"
			case "$xn" in ''|*[!A-Za-z0-9._-]*) die "image name '$xn' has characters this script will not pass on" ;; esac
			[ "$xn" != "$ifs_name" ] || die "METAL_IFS_EXTRA repeats $xn"
			[ -r "$x" ] || die "METAL_IFS_EXTRA: no $x"
			extra="${extra:+$extra }$xn:$(sha256_hex "$x")"
			extra_paths+=("$x")
		done
		# plan Phase 3: METAL_FILES, the files a session carries besides its images (a vss
		# session's upload bundle), space-separated paths, to ~/a1/in. Each name once, never an image's or
		# the disk's, so in/ and img/ never name one file twice; each hashed into inputs.txt and inputs.env,
		# and setup checks every one.
		local fp fn files="" file_paths=()
		for fp in ${METAL_FILES:-}; do
			fp="$(posix_path "$fp")"
			fn="$(basename "$fp")"
			case "$fn" in ''|.|..|*[!A-Za-z0-9._-]*) die "file name '$fn' has characters this script will not pass on" ;; esac
			# The cloud gate's session has no image of its own to compare with, so a QNX image's or the disk's name
			# is refused by its form (by name only: check by hand, before the launch, that no file is a QNX image or disk).
			if [ "$gate" = 1 ]; then
				case "$fn" in ifs-*|*.ifs|disk-qemu.gz|disk-qemu)
					die "METAL_FILES names $fn, a QNX image's or the disk's name, but this session's host is the cloud gate's ($CLOUD_GATE_ROLE), which boots no guest: no image goes to it" ;;
				esac
			fi
			case "$fn" in "$ifs_name"|disk-qemu.gz|disk-qemu) die "METAL_FILES names $fn, which is an image or the disk" ;; esac
			for x in $extra; do [ "$fn" != "${x%%:*}" ] || die "METAL_FILES names $fn, which is an image or the disk"; done
			for x in $files; do [ "$fn" != "${x%%:*}" ] || die "METAL_FILES names $fn twice"; done
			[ -f "$fp" ] && [ -r "$fp" ] || die "METAL_FILES: no readable file $fp"
			files="${files:+$files }$fn:$(sha256_hex "$fp")"
			file_paths+=("$fp")
		done
		local commit; commit="$(git get-tar-commit-id < "$tar" 2>/dev/null || true)"
		case "$commit" in *[!0-9a-f]*) commit="" ;; esac
		[ "${#commit}" -eq 40 ] || commit=unknown
		# The bundle's commit is the tarball's. bundle.json names the commit it was built from,
		# and the setup harness's preflight would compare the two only on the instance, after a launch: so here,
		# before anything is sent.
		local bc py
		for fp in ${file_paths[@]+"${file_paths[@]}"}; do
			[ "$(basename "$fp")" = bundle.json ] || continue
			[ "$commit" != unknown ] \
				|| die "METAL_FILES names bundle.json, but the repo tarball carries no commit to compare it with (git get-tar-commit-id): make it with git archive <commit>"
			py="$(pick_python)" || die "no working Python to read bundle.json's commit"
			bc="$("$py" -c 'import json, sys; c = json.loads(sys.stdin.buffer.read().decode("utf-8")).get("commit"); print(c if isinstance(c, str) else "")' \
				< "$fp" 2>/dev/null | tr -d '\r' || true)"
			[ "$bc" = "$commit" ] || die "bundle.json names commit '${bc:-none}' and the repo tarball $commit: build both from one commit"
		done
		rl_sha="$(sha256_hex "$HERE/remote-ladder.sh")"; cap_sha="$(sha256_hex "$HERE/capture.py")"
		{ echo "commit $(git get-tar-commit-id < "$tar" 2>/dev/null || echo unknown)"
		  echo "repo.tar $(sha256_hex "$tar")"
		  echo "remote-ladder.sh $rl_sha"
		  echo "capture.py $cap_sha"
		  [ "$gate" = 1 ] || echo "ifs $ifs_name $ifs_sha"
		  for x in $extra; do echo "ifs ${x%%:*} ${x#*:}"; done
		  [ "$gate" = 1 ] || echo "disk $disk_sha"
		  for x in $files; do echo "file ${x%%:*} ${x#*:}"; done; } > "$STATE/inputs.txt"
		if [ "$gate" = 1 ]; then rsh 'mkdir -p ~/a1/in'; else rsh 'mkdir -p ~/a1/img ~/a1/in'; fi
		scp "${SSHO[@]}" "$tar" "ubuntu@$ip:a1/repo.tar" 2>&1 | red
		scp "${SSHO[@]}" "$HERE/remote-ladder.sh" "$HERE/capture.py" "ubuntu@$ip:a1/" 2>&1 | red
		if [ "$gate" = 0 ]; then
			scp "${SSHO[@]}" "$ifs" "$disk" "${extra_paths[@]}" "ubuntu@$ip:a1/img/" 2>&1 | red
		fi
		if [ "${#file_paths[@]}" -gt 0 ]; then
			scp "${SSHO[@]}" "${file_paths[@]}" "ubuntu@$ip:a1/in/" 2>&1 | red
		fi
		# The instance checks everything against these before using it, and copies
		# them into the record, so the record names what actually ran. The cloud gate's host gets GUEST=none in
		# place of the image's and the disk's three lines.
		if [ "$gate" = 1 ]; then
			rsh "printf 'GUEST=none\nREMOTE_LADDER_SHA256=%s\nCAPTURE_SHA256=%s\nREPO_COMMIT=%s\n' '$rl_sha' '$cap_sha' '$commit' > ~/a1/inputs.env"
		else
			rsh "printf 'IFS_NAME=%s\nIFS_SHA256=%s\nDISK_SHA256=%s\nREMOTE_LADDER_SHA256=%s\nCAPTURE_SHA256=%s\nREPO_COMMIT=%s\n' '$ifs_name' '$ifs_sha' '$disk_sha' '$rl_sha' '$cap_sha' '$commit' > ~/a1/inputs.env"
		fi
		[ -z "$extra" ] || rsh "printf 'IFS_EXTRA=%s\n' '$extra' >> ~/a1/inputs.env"
		[ -z "$files" ] || rsh "printf 'FILES=%s\n' '$files' >> ~/a1/inputs.env"
		red < "$STATE/inputs.txt"
		# From here the instance holds this session's data: terminate wants a fetch first.
		touch "$STATE/uploaded"
		;;
	run)
		armed
		local phase="${2:?phase: $PHASES}" envs=() w
		case " $PHASES " in *" $phase "*) ;; *) die "unknown phase '$phase' (one of: $PHASES)" ;; esac
		# On the cloud gate's host (the type this session launched, cloud_gate_type) only the drill's phases, and
		# of the harnesses its two alone; a QEMU package is never expected there. Each refused before anything is sent.
		local st_type gate=0
		st_type="$(cat "$STATE/type" 2>/dev/null || true)"
		if cloud_gate_type "$st_type"; then
			gate=1
			case " $CLOUD_GATE_PHASES " in *" $phase "*) ;;
				*) die "phase '$phase' needs a guest, KVM or a GPU, and this session launched $st_type, the cloud gate's host ($CLOUD_GATE_ROLE): it takes $CLOUD_GATE_PHASES" ;;
			esac
			if [ "$phase" = harness ]; then   # at least one word naming one of its harnesses (cloud_gate_words counts them)
				local ok=0 hw
				for hw in $CLOUD_GATE_HARNESS; do
					case " ${LADDER_ENV:-} " in *" HARNESS=$hw "*) ok=1 ;; esac
				done
				[ "$ok" = 1 ] || die "this session launched $st_type, the cloud gate's host ($CLOUD_GATE_ROLE): its harnesses are HARNESS=run-gate-setup.sh and HARNESS=run-ota-drill.sh (every other boots a guest)"
			fi
			if [ "$phase" = wait-run ]; then   # one word, HARNESS= one of its harnesses, and nothing else crosses
				local wok=0 ww
				for ww in $CLOUD_GATE_HARNESS; do
					case "${LADDER_ENV:-}" in "HARNESS=$ww") wok=1 ;; esac
				done
				[ "$wok" = 1 ] \
					|| die "wait-run on the cloud gate's host takes one word, HARNESS= one of $CLOUD_GATE_HARNESS: LADDER_ENV='${LADDER_ENV:-}'"
			fi
			[ "$phase" != setup ] || [ -z "${METAL_QEMU_PKG:-}" ] \
				|| die "METAL_QEMU_PKG is set, but this session launched $st_type, the cloud gate's host ($CLOUD_GATE_ROLE), which installs no QEMU: unset it"
		fi
		# Only validated NAME=value words cross to the instance, quoted.
		if [ -n "${K:-}" ]; then case "$K" in *[!0-9]*|0*) die "K='$K' is not a round count (digits, no leading zero)" ;; esac; envs+=("K=$K"); fi
		if [ -n "${LADDER_ENV:-}" ]; then
			for w in $LADDER_ENV; do
				[[ "$w" =~ ^[A-Z_][A-Z0-9_]*=[A-Za-z0-9._/-]*$ ]] || die "LADDER_ENV word '$w' is not NAME=value"
			done
			if [ "$phase" = harness ] && [ "$gate" = 1 ]; then LADDER_ENV="$(cloud_gate_words "$LADDER_ENV" "$st_type")" || exit 1; fi
			if [ "$phase" = harness ]; then LADDER_ENV="$(vss_host_words "$LADDER_ENV")" || exit 1; fi
			envs+=("LADDER_ENV=$LADDER_ENV")
		fi
		# The qemu-system-arm version this session expects, for setup alone, which
		# refuses when dpkg has another. A Debian version string, and nothing else, crosses.
		if [ "$phase" = setup ] && [ -n "${METAL_QEMU_PKG:-}" ]; then
			qemu_pkg_shape
			envs+=("METAL_QEMU_PKG=$METAL_QEMU_PKG")
		fi
		# An earlier capture and fetch do not cover what this phase makes: `uncaptured` stands from here until a capture
		# passes, and terminate wants that and a fetch after it. The instance keeps its last pub.tgz, so a fetch alone
		# proves nothing. A capture that is refused leaves the mark. `stop` only ends QEMU.
		[ "$phase" = stop ] || { touch "$STATE/uncaptured"; rm -f "$STATE/fetched-ok"; }
		rsh "$(printf '%q ' env "${envs[@]}" bash a1/remote-ladder.sh "$phase")"
		[ "$phase" != capture ] || rm -f "$STATE/uncaptured"   # reached only when the capture passed (set -e)
		;;
	fetch)
		armed
		rm -f "$STATE/fetched-ok"   # only this fetch, passed whole, sets it again
		local ip out
		ip="$(cat "$STATE/ip")"; out="$(posix_path "${METAL_FETCH_DIR:-$STATE/fetched}")"
		outside_repo "$out" "the fetch directory"
		scp "${SSHO[@]}" "ubuntu@$ip:a1/pub.tgz" "ubuntu@$ip:a1/pub.sha256" "$out/" 2>&1 | red
		rm -rf "$out/pub"; mkdir -p "$out/pub"
		( cd "$out" && tar -xzf pub.tgz -C pub )
		( cd "$out/pub" && sha256sum -c --quiet ../pub.sha256 ) || die "fetched files do not match the instance's hashes"
		say "fetched and verified $(wc -l < "$out/pub.sha256") files"
		# Integrity is not cleanliness: scan for anything identifying before it can be published.
		local lits=()
		mapfile -t lits < <(red_literals)
		local py; py="$(pick_python)" || die "no working Python for the leak scan"
		"$py" "$HERE/leakscan.py" "$out/pub" "${lits[@]}" 2>&1 | red \
			|| die "the capture is NOT publishable -- it is still in $out (pub.tgz and pub/): inspect it, then delete it by hand"
		touch "$STATE/fetched-ok"
		say "capture is in $out/pub"
		;;
	terminate)
		local st
		# A terminate run straight after a fetch that failed would lose a billed
		# session's data. Once something was uploaded, terminate wants a fetch that passed,
		# or METAL_DISCARD=1. The instance's own self-termination stays armed either way,
		# and every failure path before the upload still terminates on its own.
		if [ -e "$STATE/uncaptured" ] && [ "${METAL_DISCARD:-0}" != 1 ]; then
			die "a phase ran and no capture has passed since, so no fetch holds what it made: run capture, then fetch, or set METAL_DISCARD=1 to terminate and lose the instance's data (its self-termination is armed either way)"
		fi
		if [ -e "$STATE/uploaded" ] && [ ! -e "$STATE/fetched-ok" ] && [ "${METAL_DISCARD:-0}" != 1 ]; then
			die "nothing was fetched from this session since its last phase or fetch attempt: run fetch first, or set METAL_DISCARD=1 to terminate and lose the instance's data (its self-termination is armed either way)"
		fi
		adopt_by_token || true
		[ -s "$STATE/id" ] || die "no instance is recorded and none carries a launch's token: no terminate call was made. Run verify, then clear"
		aws_ ec2 terminate-instances --region "$REGION" --instance-ids "$(iid)" \
			--query 'TerminatingInstances[0].CurrentState.Name' --output text >/dev/null
		# describe-instances lags the terminate it has just accepted; poll as abort does,
		# so a termination that worked is not reported as one to check by hand.
		for _ in $(seq 1 "$CONFIRM_TRIES"); do
			st="$(state_of)"
			case "$st" in shutting-down|terminated) break ;; esac
			sleep "$POLL_S"
		done
		case "$st" in shutting-down|terminated) ;; *) die "terminate requested but the instance is '$st' -- check it by hand" ;; esac
		date -u +%Y-%m-%dT%H:%M:%SZ > "$STATE/terminated"
		say "terminate confirmed ($st) at $(cat "$STATE/terminated") (launched $(cat "$STATE/launched" 2>/dev/null || echo ?))"
		;;
	verify)
		local run vol st none=0
		if [ ! -s "$STATE/id" ] && [ -s "$STATE/token" ]; then adopt_by_token || none=1; fi
		run="$(aws_ ec2 describe-instances --region "$REGION" --filters Name=instance-state-name,Values=running,pending \
			--query 'length(Reservations[].Instances[])' --output text)"
		vol="$(aws_ ec2 describe-volumes --region "$REGION" --filters Name=status,Values=available \
			--query 'length(Volumes)' --output text)"
		if [ "$none" = 1 ]; then st="none carries the token"; else st="$(state_of)"; fi
		say "ours: $st | running or pending in region: $run | available volumes: $vol"
		[ "$run" = 0 ] && [ "$vol" = 0 ] && case "$st" in shutting-down|terminated|"none carries the token") true ;; *) false ;; esac \
			|| die "teardown NOT verified"
		say "billing stopped (instance $st); run verify-vol once it is terminated"
		;;
	verify-vol)
		local st v
		[ -s "$STATE/vol" ] || die "no root volume recorded"
		st="$(state_of)"
		v="$("$AWS" ec2 describe-volumes --region "$REGION" --volume-ids "$(cat "$STATE/vol")" \
			--query 'Volumes[0].State' --output text 2>&1 | tr -d '\r' | red || true)"
		say "instance: $st | root volume: $v"
		case "$v" in
			*InvalidVolume.NotFound*|deleting|deleted) touch "$STATE/closed"; say "root volume gone -- teardown complete" ;;
			*) die "root volume still present ($v)" ;;
		esac
		;;
	clear)
		# `closed` is the full path: verify-vol passed. A launch that failed before the
		# read-back records no volume for verify-vol to clear, so a confirmed termination
		# -- or no instance at all -- also clears; otherwise the state wedges here.
		if [ ! -e "$STATE/closed" ]; then
			[ -s "$STATE/vol" ] && die "a root volume is recorded and not verified gone; run verify-vol, then clear"
			[ -s "$STATE/id" ] && [ ! -e "$STATE/terminated" ] \
				&& die "an instance is recorded with no confirmed termination; terminate and verify, then clear"
			# A token and no id: a launch whose reply was lost. The token goes only once every look-up says no instance has it.
			if adopt_by_token; then die "an instance carries this launch's token (recorded now); terminate and verify, then clear"; fi
			# An instance and no volume: a launch that ended before the root volume was read back, so whether it is deleted
			# with the instance was never read. The instance must be gone for good and no volume left available.
			if [ -s "$STATE/id" ] && [ ! -s "$STATE/vol" ]; then
				local ist left
				ist="$(aws_ ec2 describe-instances --region "$REGION" --instance-ids "$(iid)" \
					--query 'Reservations[0].Instances[0].State.Name' --output text 2>&1 || true)"
				case "$ist" in
					terminated|None|*InvalidInstanceID.NotFound*) ;;
					*) die "no root volume was recorded, and the instance is not read as terminated: wait until it is, then clear" ;;
				esac
				left="$(aws_ ec2 describe-volumes --region "$REGION" --filters Name=status,Values=available \
					--query 'length(Volumes)' --output text)"
				[ "$left" = 0 ] || die "no root volume was recorded, and $left volume(s) stand available in $REGION: check them and delete a left one, then clear"
			fi
		fi
		# The fetched capture defaults to $STATE/fetched and is the billed session's
		# only artifact: clear the state around it, never through it.
		local f t
		t="$(cat "$STATE/type" 2>/dev/null || true)"   # a record is named for the type it ran on
		for f in "${STATE:?}/"*; do
			case "$(basename "$f")" in fetched) ;; *) rm -rf "$f" ;; esac
		done
		if [ -e "$STATE/fetched" ]; then
			say "session state cleared; the capture stays in $STATE/fetched -- move it into the record before another session fetches over it${t:+ (this session launched $t: name the record for it)}"
		else
			say "session state cleared"
		fi
		;;
	*) die "unknown step $1" ;;
	esac
}

# Sourced by the tests for red(), shutdown_left_min() and friends; run otherwise.
if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
