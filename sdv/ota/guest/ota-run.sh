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
# The feeder of the cluster feed is the Orin, whose switch address this guest already holds as its time server
# (/data/chrony/sources/orin.sources, sdv/timesync): it goes to the app as the one address the feed is taken from. With no such
# file the feed is taken from any sender, as before. It is a filter, not authentication.
#
# --vss-gen names the signal file this guest serves: a signed statement names its sha256 (compat.vss_generation_digest). A manifest
# without an `ota` section does not read it.
#
# --key-word names what this guest was installed with (guest_push.py install): a manifest that pins another key, or none, is refused,
# so no push, the first one included, chooses the key or leaves the statement out. A guest installed for a bench says so there.
#
# With /data/sdv/hold (guest_push.py install --hold) the guest's side of sdv-hold runs beside the updater: it brings the word of the
# car's side into /run/sdv-local/vehicle.json and takes the updater's request there. It is started again when it ends; the word
# it left is taken away before that, and is too old for ota-lite within two seconds.
#
# Does not demonstrate: anything against the holder of the SSH key, who is root here and can write the key file too; any timing.
systemd-tmpfiles --create /data/sdv/tmpfiles.conf || exit 1
[ -s /data/sdv/manifest.json ] || exit 0
unset SDV_VSS_AUTH
if [ -e /data/sdv/vss-auth.env ]; then	# the databroker checks tokens (databroker-run.sh, TOKENS)
	. /data/sdv/vss-auth.env
	export SDV_VSS_AUTH="${SDV_VSS_AUTH-}"	# empty is refused by ota-lite, never taken for off
fi
if [ -x /data/sdv/hold/sdv-hold ] && [ -s /data/sdv/hold/key ] && [ -s /data/sdv/hold/vehicle ]; then
	while :; do
		rm -f /run/sdv-local/vehicle.json	# a word that an earlier start left
		/data/sdv/hold/sdv-hold guest --vehicle "$(cat /data/sdv/hold/vehicle)" --key /data/sdv/hold/key --file /run/sdv-local/vehicle.json \
			--requests /run/sdv-local/status/v1 </dev/null
		sleep 1
	done &
fi
peer=$(sed -n 's/^server  *\([0-9][0-9.]*\) .*/\1/p' /data/chrony/sources/orin.sources 2>/dev/null | head -n 1)
PYTHONPATH=/opt/sdv/py exec /usr/bin/python3 -B /data/sdv/repo/sdv/ota/ota_lite.py run --manifest /data/sdv/manifest.json --host-role pi4-linux --arch arm64 --state /data/sdv/state --key-word /data/sdv/keys/word --vss-gen /data/sdv/signals/appstate.vss.json ${peer:+--feed-peer "$peer"}
