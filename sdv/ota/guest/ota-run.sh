#!/bin/sh
# ota-run.sh -- installed as /data/sdv/ota/run: what the guest's root image's sdv-ota.service runs (sdv/ota/guest).
#
# The image's unit starts this file when it exists on /data (its ConditionPathExists) and is the unit's whole ExecStart, so a
# change here never rebuilds the root image. It makes the directories ota-lite needs, then becomes `ota_lite.py run`: at its
# start it repairs what a power cut left (it starts the recorded app container, or the rollback target) and then polls the spool
# every second. Not `unit start`'s transient unit, which is for a board day with an end; this runs at every boot.
#
# With no manifest yet (guest_push.py push writes the first) it ends at once with status 0, which the unit does not restart; the
# push restarts the unit after it writes a manifest, because the manifest is read when the updater starts.
#
# Does not demonstrate: that an update is signed (it is not: the manifest's writer is whoever holds the SSH key), or any timing.
systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1
[ -s /data/sdv/manifest.json ] || exit 0
PYTHONPATH=/opt/sdv/py exec /usr/bin/python3 -B /data/sdv/repo/sdv/ota/ota_lite.py run --manifest /data/sdv/manifest.json --host-role pi4-linux --arch arm64 --state /data/sdv/state
