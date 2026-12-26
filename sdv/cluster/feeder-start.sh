#!/bin/sh
# feeder-start.sh -- the feeder's start line on the Orin (sdv/cluster): feed.py broker in the feeder's own venv,
# under taskset on the cpuset assigned to the stack (the project's local design notes, not in this tree).
#
#     FEED_VENV=<venv> FEED_BIND=<the Orin's link address> FEED_TO=<the Pi's address> SDV_CONTAINER_CPUSET=<N[,N...]> \
#         [FEED_TO2=<a second receiver's address>] sh feeder-start.sh [feed.py broker's other options]
#
# SDV_CONTAINER_CPUSET is the stack's own variable, so the feeder runs on the stack's cpuset. It is refused as the stack
# refuses it (sdv/stack/README.md): unset, set but empty, not a list N[,N...] of decimal integers (no space, range or
# leading zero), a CPU named twice, or core 0, 1, 2 or 4 (on the board cores 0-2 are QEMU's and core 4 the probe's).
# The addresses come from the environment, so none is written here; a refusal names the variable, never an address, and
# starts nothing. FEED_TO2 is off by default: with it the same feed goes to that address too, the Pi's Linux guest for its
# vehicle view, say, and neither receiver holds the other back (feed.py). The feeder runs from this file's directory, the
# deploy set (deployset.py).
#
# THE LOCK. One feeder sends at a time: this script and sdv/score/score-start.sh take the same lock,
# $HOME/.sdv-feeder.lock, and the second is refused. feed.py holds it as long as it runs. The file is never deleted.
set -eu
fail() {
	echo "feeder-start: $*" >&2
	exit 2
}
[ -n "${HOME:-}" ] || fail "HOME is unset: the lock's directory"
[ -n "${FEED_VENV:-}" ] || fail "FEED_VENV is unset: the feeder's venv"
[ -n "${FEED_BIND:-}" ] || fail "FEED_BIND is unset: the Orin's link address"
[ -n "${FEED_TO:-}" ] || fail "FEED_TO is unset: the Pi's address"
[ -n "${SDV_CONTAINER_CPUSET+x}" ] || fail "SDV_CONTAINER_CPUSET is unset: the cpuset assigned to the stack"
[ -n "$SDV_CONTAINER_CPUSET" ] || fail "SDV_CONTAINER_CPUSET is set but empty: give a CPU list N[,N...]"
case "$SDV_CONTAINER_CPUSET" in
*[!0-9,]* | ,* | *, | *,,*) fail "SDV_CONTAINER_CPUSET is not a CPU list N[,N...] of decimal integers" ;;
esac
seen=,
for cpu in $(echo "$SDV_CONTAINER_CPUSET" | tr , ' '); do
	case "$cpu" in
	0?*) fail "SDV_CONTAINER_CPUSET is not a CPU list N[,N...] of decimal integers (no leading zero)" ;;
	esac
	case "$seen" in
	*",$cpu,"*) fail "SDV_CONTAINER_CPUSET names a CPU twice" ;;
	esac
	case "$cpu" in
	0 | 1 | 2 | 4) fail "SDV_CONTAINER_CPUSET holds CPU $cpu: on the Orin cores 0-2 are QEMU's and core 4 the probe's" ;;
	esac
	seen="$seen$cpu,"
done
here=$(cd "$(dirname "$0")" && pwd -P)
run=
if [ -n "${SDV_VSS_AUTH+x}" ]; then	# the databroker checks tokens (sdv/vssauth): this client's own
	[ -s "$SDV_VSS_AUTH/cluster-feed/token" ] || fail "SDV_VSS_AUTH is set and its deployment has no token for cluster-feed"
	export SDV_VSS_TOKEN_FILE="$SDV_VSS_AUTH/cluster-feed/token"
	[ -s "$SDV_VSS_AUTH/cluster-feed/broker.pem" ] || fail "SDV_VSS_AUTH is set and its deployment has no certificate of the databroker: make it again"
	[ -s "$SDV_VSS_AUTH/bin/token_run.py" ] || fail "SDV_VSS_AUTH is set and its deployment has no launcher"
	run=$SDV_VSS_AUTH/bin/token_run.py
fi
exec 9>>"$HOME/.sdv-feeder.lock"
flock -n 9 || fail "another feeder holds the lock"
exec taskset -c "$SDV_CONTAINER_CPUSET" "$FEED_VENV/bin/python" -I -B ${run:+"$run"} "$here/feed.py" broker --bind "$FEED_BIND" --to "$FEED_TO" \
	${FEED_TO2:+--to "$FEED_TO2"} "$@"
