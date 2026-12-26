#!/bin/sh
# databroker-run.sh -- installed as /data/sdv/databroker/run: what the guest's root image's sdv-databroker.service runs.
#
# The KUKSA databroker 0.7.1 on the guest's loopback, serving one signal file, appstate.vss.json: the eight AppState leaves of
# vehicle-view and nothing else, so the stack's own signal catalogue is not touched. ota-lite's health check reads those leaves
# from 127.0.0.1:55555 and the app publishes them there. A platform container: ota-lite never acts on it, and an app update
# never restarts it. The image is named in /data/sdv/databroker.env (DATABROKER_IMAGE=<store ID or reference by digest>), which
# `guest_push.py install --databroker-image` writes; with no such file this ends at once with status 0 and is not restarted.
# TOKENS. The switch has a file of its own, /data/sdv/vss-auth.env, which no install writes or removes: one line
# SDV_VSS_AUTH=<dir>, a deployment sdv/vssauth/vss_auth.py made for the guest feed. The databroker then takes a call only with a
# token that deployment signed, over TLS with that deployment's certificate, and ota-run.sh starts ota-lite with the same one. With the
# file there but no plain absolute path in it, or no public key or certificate at that path, this ends with status 1 and starts nothing. Without the file, nothing is checked, as before; unless there is a file
# /data/sdv/vss-auth-required: then this ends with status 1 too.
# `--pull never`: the guest has no registry; the image was loaded. Read-only, no capabilities, a memory limit and a process limit as the app
# containers have; no Docker bridge (the guest has none).
#
# Does not demonstrate: any timing.
systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1
[ -s /data/sdv/databroker.env ] || exit 0
. /data/sdv/databroker.env
set -- --insecure
mounts=
unset SDV_VSS_AUTH
if [ -e /data/sdv/vss-auth.env ]; then
	. /data/sdv/vss-auth.env
	case "${SDV_VSS_AUTH-}" in
	*[!A-Za-z0-9_./@-]*) SDV_VSS_AUTH= ;;
	esac
	case "${SDV_VSS_AUTH-}" in
	/*) ;;
	*) echo "databroker-run: /data/sdv/vss-auth.env names no plain absolute path in SDV_VSS_AUTH" >&2; exit 1 ;;
	esac
	[ -s "$SDV_VSS_AUTH/broker/jwt.pub.pem" ] || { echo "databroker-run: SDV_VSS_AUTH is set and the deployment's public key is missing" >&2; exit 1; }
	[ -s "$SDV_VSS_AUTH/broker/tls.pem" ] && [ -s "$SDV_VSS_AUTH/broker/tls.key" ] || { echo "databroker-run: SDV_VSS_AUTH is set and the databroker's certificate or its key is missing" >&2; exit 1; }
	set -- --jwt-public-key /vss-auth/broker/jwt.pub.pem --tls-cert /vss-auth/broker/tls.pem --tls-private-key /vss-auth/broker/tls.key
	mounts="-v $SDV_VSS_AUTH/broker:/vss-auth/broker:ro"
elif [ -e /data/sdv/vss-auth-required ]; then
	echo "databroker-run: the token checks are required (/data/sdv/vss-auth-required) and /data/sdv/vss-auth.env names no deployment" >&2; exit 1
fi
docker rm -f sdv-databroker >/dev/null 2>&1
exec docker run --pull never --rm --name sdv-databroker --network host --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --memory-swap 256m --pids-limit 512 -v /data/sdv/signals:/signals:ro $mounts "$DATABROKER_IMAGE" --vss /signals/appstate.vss.json --address 127.0.0.1 --port 55555 "$@"
