#!/bin/sh
# databroker-run.sh -- installed as /data/sdv/databroker/run: what the guest's root image's sdv-databroker.service runs.
#
# The KUKSA databroker 0.7.1 on the guest's loopback, serving one signal file, appstate.vss.json: the eight AppState leaves of
# vehicle-view and nothing else, so the stack's own signal catalogue is not touched. ota-lite's health check reads those leaves
# from 127.0.0.1:55555 and the app publishes them there. A platform container: ota-lite never acts on it, and an app update
# never restarts it. The image is named in /data/sdv/databroker.env (DATABROKER_IMAGE=<store ID or reference by digest>), which
# `guest_push.py install --databroker-image` writes; with no such file this ends at once with status 0 and is not restarted.
# `--pull never`: the guest has no registry; the image was loaded. Read-only, no capabilities and a memory limit as the app
# containers have; no Docker bridge (the guest has none).
#
# Does not demonstrate: any timing.
systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1
[ -s /data/sdv/databroker.env ] || exit 0
. /data/sdv/databroker.env
docker rm -f sdv-databroker >/dev/null 2>&1
exec docker run --pull never --rm --name sdv-databroker --network host --read-only --cap-drop ALL --security-opt no-new-privileges --memory 256m --memory-swap 256m -v /data/sdv/signals:/signals:ro "$DATABROKER_IMAGE" --vss /signals/appstate.vss.json --address 127.0.0.1 --port 55555 --insecure
