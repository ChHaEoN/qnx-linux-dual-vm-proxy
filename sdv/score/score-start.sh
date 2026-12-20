#!/bin/sh
# score-start.sh -- the start line of the feed over S-CORE on the Orin (sdv/score): cl-super with cl-gw out and cl-feed as
# its children, under taskset on the cpuset assigned to the stack (the project's local design notes, not in this tree).
#
#     FEED_BIND=<the Orin's link address> FEED_TO=<the Pi's address> SDV_CONTAINER_CPUSET=<N[,N...]> sh score-start.sh
#
# The programs, libcl_score.so and orin.json are taken from this file's directory, the deploy set. SDV_CONTAINER_CPUSET is
# refused as sdv/cluster/feeder-start.sh refuses it. The addresses come from the environment, so none is written here; a
# refusal names the variable, never an address, and starts nothing. SIGTERM to cl-super, the process this becomes, ends
# all three.
#
# THE LOCK. One feeder sends at a time: this script and feeder-start.sh take the same lock, $HOME/.sdv-feeder.lock, and the
# second is refused. cl-super holds it as long as it runs and no child does, so children that outlive a killed cl-super are
# not covered by it. The file is never deleted.
set -eu
fail() {
	echo "score-start: $*" >&2
	exit 2
}
[ $# -eq 0 ] || fail "it takes no argument"
[ -n "${HOME:-}" ] || fail "HOME is unset: the lock's directory"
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
exec 9>>"$HOME/.sdv-feeder.lock"
flock -n 9 || fail "another feeder holds the lock"
exec taskset -c "$SDV_CONTAINER_CPUSET" "$here/cl-super" \
	--child gw -- "$here/cl-gw" out --config "$here/orin.json" --instance sdv/cluster/orin --bind "$FEED_BIND" --to "$FEED_TO" ';' \
	--child feed -- "$here/cl-feed" --config "$here/orin.json" --instance sdv/cluster/orin ';'
