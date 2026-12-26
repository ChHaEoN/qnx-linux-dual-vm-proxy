#!/bin/sh
# drive-state-start.sh -- sdv-drive-state's start line on the Orin (sdv/cpp/drivestate): the reading end of the pipe
# from sdv_drive_node, under taskset on the cpuset assigned to the stack.
#
#     <sdv_drive_node's docker run, by its image ID> | DRIVE_BIN=<the deployed binary> SDV_CONTAINER_CPUSET=<N[,N...]> \
#         [DRIVE_DATABROKER=127.0.0.1:PORT] sh drive-state-start.sh
#
# SDV_CONTAINER_CPUSET is refused as feeder-start.sh (sdv/cluster) refuses it: unset, set but empty, not a list N[,N...] of
# decimal integers (no space, range or leading zero), a CPU named twice, or core 0, 1, 2 or 4. A terminal on stdin is
# refused: the lines come from the node. A refusal names the variable, never a value, and starts nothing.
set -eu
fail() {
	echo "drive-state-start: $*" >&2
	exit 2
}
[ $# -eq 0 ] || fail "it takes no argument"
[ -n "${DRIVE_BIN:-}" ] || fail "DRIVE_BIN is unset: the deployed sdv-drive-state"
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
[ -f "$DRIVE_BIN" ] && [ -x "$DRIVE_BIN" ] || fail "DRIVE_BIN is not an executable file"
[ ! -t 0 ] || fail "stdin is a terminal: pipe sdv_drive_node's stdout into this"
command -v taskset >/dev/null || fail "taskset is missing"
if [ -n "${SDV_VSS_AUTH+x}" ]; then	# the databroker checks tokens (sdv/vssauth): this client's own
	[ -s "$SDV_VSS_AUTH/drive-state/token" ] || fail "SDV_VSS_AUTH is set and its deployment has no token for drive-state"
	export SDV_VSS_TOKEN_FILE="$SDV_VSS_AUTH/drive-state/token"
fi
exec taskset -c "$SDV_CONTAINER_CPUSET" "$DRIVE_BIN" live --databroker "${DRIVE_DATABROKER:-127.0.0.1:55555}"
