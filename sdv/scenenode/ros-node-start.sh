#!/bin/sh
# ros-node-start.sh -- the start line on the Orin of one program that reads the driving stack's topics (sdv/scenenode, sdv/rosvss):
# its container beside the driving stack, on the cpuset assigned to the stack, in the DDS domain of sdv/aw/ros-env.json.
#
#     ROS_IMAGE=<the image's ID, sha256:...> SDV_CONTAINER_CPUSET=<N[,N...]> sh ros-node-start.sh backup|scene|drive|feeder [ARGS...]
#
#     backup   the cluster's backup source from the topics: FEED_BIND and FEED_TO, the two addresses
#     scene    the street and navigation feed: FEED_BIND, FEED_TO, SCENE_MAP and SCENE_PACK (files); ARGS holds --utc-offset-min N
#     drive    the drive state's lines on stdout, for drive-state-start.sh (sdv/cpp/drivestate)
#     feeder   the speed and the gear into the databroker on loopback; SDV_VSS_AUTH, when the databroker checks tokens
#
# backup refuses while sdv-cluster-backup runs: the cluster follows the sender that started first, whatever it carries.
#
# Each container also has a share of the CPUs, for the hazard application, its databroker and its feeder are on the same cpuset: a
# publisher that runs away keeps every reader busy. The three that only show something get a quarter of a core each; the feeder,
# which the hazard application lives on, one core. All four at their limits leave a part of a cpuset of two.
#
# The container runs in the foreground and is gone with it; a signal to this process ends it. It is never pulled. ROS_IMAGE is an
# ID, never a tag. A refusal names the variable, never a value, and starts nothing.
set -eu
fail() {
	echo "ros-node-start: $*" >&2
	exit 2
}
word=${1:-}
case "$word" in
backup | scene | drive | feeder) shift ;;
*) fail "the first argument is backup, scene, drive or feeder" ;;
esac
case "${ROS_IMAGE:-}" in
sha256:*[!0-9a-f]* | "") fail "ROS_IMAGE is not an image's ID, sha256: and 64 hex digits" ;;
sha256:*) [ "${#ROS_IMAGE}" -eq 71 ] || fail "ROS_IMAGE is not an image's ID, sha256: and 64 hex digits" ;;
*) fail "ROS_IMAGE is not an image's ID, sha256: and 64 hex digits" ;;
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
here=$(cd "$(dirname "$0")" && pwd -P)
env_file=$here/../aw/ros-env.json
[ -s "$env_file" ] || fail "sdv/aw/ros-env.json is missing beside this directory"
ros() { python3 -I -c 'import json, sys; print(json.load(open(sys.argv[1], encoding="utf-8"))[sys.argv[2]])' "$env_file" "$1"; }
domain=$(ros ros_domain_id) && rmw=$(ros rmw) && dds=$(ros cyclonedds_single_host) || fail "sdv/aw/ros-env.json cannot be read"
cpus=0.25
nodes=/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode
addresses() {
	[ -n "${FEED_BIND:-}" ] || fail "FEED_BIND is unset: the Orin's link address"
	[ -n "${FEED_TO:-}" ] || fail "FEED_TO is unset: the Pi's address"
}
flags() {	# the name, then docker's options and the command
	name=$1
	shift
	exec docker run --rm --name "$name" --pull never --cap-drop ALL --security-opt no-new-privileges --log-opt max-size=10m \
		--memory 512m --memory-swap 512m --pids-limit 512 --cpuset-cpus "$SDV_CONTAINER_CPUSET" --cpus "$cpus" --network host \
		--user aw --read-only --tmpfs /tmp:uid=1000 -e HOME=/tmp -e ROS_LOG_DIR=/tmp -e "ROS_DOMAIN_ID=$domain" -e "RMW_IMPLEMENTATION=$rmw" \
		-e "CYCLONEDDS_URI=$dds" "$@"
}
case "$word" in
backup)
	addresses
	looked=0
	pgrep -x sdv-cluster-bac >/dev/null 2>&1 || looked=$?	# the kernel keeps 15 characters of a name
	[ "$looked" -ne 0 ] || fail "sdv-cluster-backup runs, the bus's sender: the cluster follows one of the two"
	[ "$looked" -eq 1 ] || fail "the processes cannot be looked at (pgrep), and only one backup may send"
	flags sdv-backup-node "$ROS_IMAGE" "$nodes/sdv_backup_node" --bind "$FEED_BIND" --to "$FEED_TO" "$@"
	;;
scene)
	addresses
	[ -s "${SCENE_MAP:-}" ] || fail "SCENE_MAP is no file: the map the driving stack uses"
	[ -s "${SCENE_PACK:-}" ] || fail "SCENE_PACK is no file: the map pack the cluster has"
	flags sdv-scene-node -v "$(readlink -f "$SCENE_MAP"):/sdv-in/map:ro" -v "$(readlink -f "$SCENE_PACK"):/sdv-in/pack:ro" "$ROS_IMAGE" \
		"$nodes/sdv_scene_node" --map-file /sdv-in/map --pack /sdv-in/pack --bind "$FEED_BIND" --to "$FEED_TO" "$@"
	;;
drive)
	[ $# -eq 0 ] || fail "drive takes no more arguments"
	flags sdv-drive-node "$ROS_IMAGE" "$nodes/sdv_drive_node"
	;;
feeder)
	[ $# -eq 0 ] || fail "feeder takes no more arguments"
	cpus=1
	python=/opt/sdv-rosvss/venv/bin/python
	set -- "$ROS_IMAGE" "$python"
	if [ -n "${SDV_VSS_AUTH+x}" ]; then	# the databroker checks tokens (sdv/vssauth): this client's own
		[ -s "$SDV_VSS_AUTH/ros-vss-feeder/token" ] || fail "SDV_VSS_AUTH is set and its deployment has no token for ros-vss-feeder"
		[ -s "$SDV_VSS_AUTH/bin/token_run.py" ] || fail "SDV_VSS_AUTH is set and its deployment has no launcher"
		set -- --mount "type=bind,src=$SDV_VSS_AUTH/ros-vss-feeder,dst=/vss-auth/own,readonly" \
			--mount "type=bind,src=$SDV_VSS_AUTH/bin/token_run.py,dst=/vss-auth/token_run.py,readonly" \
			-e "SDV_VSS_TOKEN_FILE=/vss-auth/own/token" "$@" /vss-auth/token_run.py
	fi
	flags ros-vss-feeder "$@" /app/sdv/rosvss/feeder_node.py --run-type planning-sim --databroker 127.0.0.1:55555
	;;
esac
