#!/bin/sh
# car-state-start.sh -- sdv-car-state's start line on the Orin (sdv/cpp/carstate): the binary under taskset on the
# cpuset assigned to the stack. It starts after the stack and before the feeder; a missing value is only absent, so the
# order is not critical.
#
#     CARSTATE_BIN=<the deployed binary> CARSTATE_STATE_DIR=<an absolute directory on the Orin's disk> \
#         SDV_CONTAINER_CPUSET=<N[,N...]> [CARSTATE_DATABROKER=127.0.0.1:PORT] [CARSTATE_SIMULATE=range,temp] \
#         sh car-state-start.sh [sdv-car-state run's other options]
#
# SDV_CONTAINER_CPUSET is refused as feeder-start.sh (sdv/cluster) refuses it: unset, set but empty, not a list N[,N...] of
# decimal integers (no space, range or leading zero), a CPU named twice, or core 0, 1, 2 or 4. CARSTATE_STATE_DIR is
# refused unset, empty, relative, or on a RAM-backed file system (tmpfs, ramfs): the store must survive a reboot. The
# databroker is a loopback address only. A refusal names the variable, never a value, and starts nothing. A second instance
# is refused by the binary through the state directory's lock.
set -eu
fail() {
	echo "car-state-start: $*" >&2
	exit 2
}
[ -n "${CARSTATE_BIN:-}" ] || fail "CARSTATE_BIN is unset: the deployed sdv-car-state"
[ -n "${CARSTATE_STATE_DIR:-}" ] || fail "CARSTATE_STATE_DIR is unset: the directory of the odometer's store"
case "$CARSTATE_STATE_DIR" in
/*) ;;
*) fail "CARSTATE_STATE_DIR is not an absolute path" ;;
esac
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
[ -f "$CARSTATE_BIN" ] && [ -x "$CARSTATE_BIN" ] || fail "CARSTATE_BIN is not an executable file"
command -v taskset >/dev/null || fail "taskset is missing"
# the nearest existing directory decides the file system
probe=$CARSTATE_STATE_DIR
while [ ! -d "$probe" ] && [ "$probe" != / ]; do
	probe=$(dirname "$probe")
done
case "$(stat -f -c %T "$probe" 2>/dev/null || echo unknown)" in
tmpfs | ramfs) fail "CARSTATE_STATE_DIR is on a RAM-backed file system: the store must survive a reboot" ;;
unknown) fail "the file system of CARSTATE_STATE_DIR cannot be read" ;;
esac
databroker=${CARSTATE_DATABROKER:-127.0.0.1:55555}
case "$databroker" in
127.*:[0-9]*) ;;
*) fail "CARSTATE_DATABROKER is not a loopback HOST:PORT" ;;
esac
if [ -n "${SDV_VSS_AUTH+x}" ]; then	# the databroker checks tokens (sdv/vssauth): this client's own
	[ -s "$SDV_VSS_AUTH/car-state/token" ] || fail "SDV_VSS_AUTH is set and its deployment has no token for car-state"
	export SDV_VSS_TOKEN_FILE="$SDV_VSS_AUTH/car-state/token"
fi
if [ -n "${CARSTATE_SIMULATE:-}" ]; then
	exec taskset -c "$SDV_CONTAINER_CPUSET" "$CARSTATE_BIN" run --state-dir "$CARSTATE_STATE_DIR" --databroker "$databroker" \
		--simulate "$CARSTATE_SIMULATE" "$@"
fi
exec taskset -c "$SDV_CONTAINER_CPUSET" "$CARSTATE_BIN" run --state-dir "$CARSTATE_STATE_DIR" --databroker "$databroker" "$@"
