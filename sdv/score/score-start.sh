#!/bin/sh
# score-start.sh -- the start line of the feed over S-CORE on the Orin (sdv/score): cl-super with cl-gw out and cl-feed as
# its children, under taskset on the cpuset assigned to the stack (the project's local design notes, not in this tree).
#
#     FEED_BIND=<the Orin's link address> FEED_TO=<the Pi's address> SDV_CONTAINER_CPUSET=<N[,N...]> \
#         [FEED_TO2=<a second receiver's address>] [SCORE_DRIVE_STATE=1] sh score-start.sh
#
# FEED_SUPER=lifecycle puts S-CORE's launch manager in cl-super's place (lc_super.cpp); unset, or cl-super, is cl-super. The
# launch manager sets its children's user and groups, which an ordinary user may do only in a user namespace with ranges of
# its own: that needs newuidmap (the package uidmap) and this user's lines in /etc/subuid and /etc/subgid.
#
# The programs, libcl_score.so and orin.json are taken from this file's directory, the deploy set. SDV_CONTAINER_CPUSET is
# refused as sdv/cluster/feeder-start.sh refuses it. The addresses come from the environment, so none is written here; a
# refusal names the variable, never an address, and starts nothing. SIGTERM to the supervisor, the process this becomes,
# ends all of it.
#
# SCORE_DRIVE_STATE=1 gives cl-feed --drive-state, for a databroker whose catalogue holds the two drive state paths, the
# engagement and the takeover level (sdv/cpp/drivestate). Without them every read would fail and nothing would be sent.
#
# FEED_TO2 is off by default: with it cl-gw sends the same feed to that address too, the Pi's Linux guest for its vehicle
# view, say, and neither receiver holds the other back (cl_gw.cpp).
#
# THE LOCK. One feeder sends at a time: this script and feeder-start.sh take the same lock, $HOME/.sdv-feeder.lock, and the
# second is refused. cl-super holds it as long as it runs and no child does; the kernel ends them when cl-super ends, killed
# too. Under the launch manager each process but the two programs holds it, and the two end with those. The file is never deleted.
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
drive_state=
case "${SCORE_DRIVE_STATE:-}" in
"") ;;
1) drive_state=--drive-state ;;
*) fail "SCORE_DRIVE_STATE is set to something else than 1" ;;
esac
here=$(cd "$(dirname "$0")" && pwd -P)
case "${FEED_SUPER-cl-super}" in
cl-super)
	super=cl-super
	set -- "$here/cl-super"
	;;
lifecycle)
	super=lc-super
	unshare --map-root-user --map-auto setpriv --clear-groups true 2>/dev/null ||	# the launch manager's own call
		fail "FEED_SUPER=lifecycle needs a user namespace that may set groups: newuidmap, /etc/subuid, /etc/subgid, AppArmor"
	set -- unshare --map-root-user --map-auto -- "$here/lc-super" up
	;;
*) fail "FEED_SUPER is neither cl-super nor lifecycle" ;;
esac
for f in "$super" cl-gw cl-feed libcl_score.so orin.json; do
	[ -f "$here/$f" ] || fail "$f is not beside this script: the deploy set is not whole"
done
unset SDV_VSS_TOKEN_FILE	# cl-gw reads no databroker: no child inherits a token, and cl-feed is told its own
token=
if [ -n "${SDV_VSS_AUTH+x}" ]; then	# the databroker checks tokens (sdv/vssauth)
	case "$SDV_VSS_AUTH" in
	/*) ;;
	*) fail "SDV_VSS_AUTH is no absolute path" ;;
	esac
	[ -s "$SDV_VSS_AUTH/cluster-feed/token" ] || fail "SDV_VSS_AUTH is set and its deployment has no token for cluster-feed"
	token=$SDV_VSS_AUTH/cluster-feed/token
fi
exec 9>>"$HOME/.sdv-feeder.lock"
flock -n 9 || fail "another feeder holds the lock"
exec taskset -c "$SDV_CONTAINER_CPUSET" "$@" \
	--child gw -- "$here/cl-gw" out --config "$here/orin.json" --instance sdv/cluster/orin --bind "$FEED_BIND" --to "$FEED_TO" \
		${FEED_TO2:+--to "$FEED_TO2"} ';' \
	--child feed -- "$here/cl-feed" --config "$here/orin.json" --instance sdv/cluster/orin $drive_state ${token:+--token-file "$token"} ';'
