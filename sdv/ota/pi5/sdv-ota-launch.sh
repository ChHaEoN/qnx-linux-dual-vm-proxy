#!/system/bin/sh
# sdv-ota-launch: the Pi 5's one launcher of the OTA payload (sdv/ota/pi5).
# Installed as /vendor/bin/sdv-ota-launch.sh and started by init.sdv_ota_launch.rc on sys.boot_completed=1, as root,
# under permissive SELinux (a limit, not a policy). At each start:
#   0. first of all it sets vendor.sdv.units_restored to 0 and vendor.sdv.ota_slot to none,
#      before step 1 writes `trial`: so `trial` present, the marker 1 and a slot named can come only from a payload
#      this start exec'd (car_units_persist.sh sets the marker to 1 after its restore);
#   1. with `pending` and `trial` both in /data/vendor/sdv-ota, the last trial was never confirmed: `sdv-ota-verify
#      rollback` first (it moves `current` only when `current` names the pending slot); with `pending` alone, it
#      writes `trial` (this start is the pending slot's one trial). When the rollback fails, or `trial` cannot be written,
#      the slot `pending` names is not run at this start; with a `pending` that names no slot, the slot `current` names is
#      not. Without its mark a trial would be the first one again at every start, and never rolled back;
#   2. it runs the first of `current`, `previous` whose slot `sdv-ota-verify verify SLOT FINGERPRINT` passes (the
#      fingerprint read here with getprop), else the vendor copy /vendor/bin/car_units_persist.sh, and logs which one
#      under the tag sdv_ota_launch;
#   3. just before it execs a payload it sets vendor.sdv.ota_slot to the slot (a or b), or to `vendor` for the vendor
#      copy: the push confirms only the slot it pushed. The payload is exec'd: it runs as this service.
# This is the only launcher on the image: init.car_units_persist.rc is never installed beside it.
# The trial file is not synced: a power cut before the kernel writes it back costs one more trial start, never a skipped
# rollback. The files are verified, then run: a change between the two by root is not caught.
# SDV_OTA_ROOT, SDV_OTA_VERIFY, SDV_OTA_VENDOR_COPY and SDV_OTA_SH are for tests; init sets none of them.
# Plain POSIX sh (Android's mksh, toybox): no bash-only syntax.

TAG=sdv_ota_launch
MARKER=vendor.sdv.units_restored
SLOTPROP=vendor.sdv.ota_slot
ROOT=${SDV_OTA_ROOT:-/data/vendor/sdv-ota}
VERIFY=${SDV_OTA_VERIFY:-/vendor/bin/sdv-ota-verify}
VENDOR_COPY=${SDV_OTA_VENDOR_COPY:-/vendor/bin/car_units_persist.sh}
SH=${SDV_OTA_SH:-/system/bin/sh}

say() {
    log -t "$TAG" "$*" 2>/dev/null
}

FP=$(getprop ro.build.fingerprint)
setprop "$MARKER" 0
setprop "$SLOTPROP" none

# The unconfirmed slot, in SKIP: it is not run at this start.
skip_unconfirmed() {
    SKIP=$(cat "$ROOT/pending" 2> /dev/null)
    case $SKIP in
    a|b) ;;
    *) SKIP=$(readlink "$ROOT/current" 2> /dev/null) ;;
    esac
}

SKIP=
if [ -e "$ROOT/pending" ] && [ -e "$ROOT/trial" ]; then
    say "the last trial was never confirmed: rolling back"
    if ! "$VERIFY" rollback > /dev/null 2>&1; then
        skip_unconfirmed
        say "the rollback failed: slot $SKIP is not run"
    fi
elif [ -e "$ROOT/pending" ]; then
    # in a subshell: a redirection that fails on `:` ends mksh and dash, and this launcher with them
    if ( : > "$ROOT/trial" ) 2> /dev/null; then
        say "a pending slot: its one trial start"
    else
        skip_unconfirmed
        say "trial could not be written: slot $SKIP is not run"
    fi
fi

for LINK in current previous; do
    SLOT=$(readlink "$ROOT/$LINK" 2> /dev/null)
    case $SLOT in
    a|b) ;;
    *) continue ;;
    esac
    [ "$SLOT" = "$SKIP" ] && continue
    if "$VERIFY" verify "$SLOT" "$FP" > /dev/null 2>&1; then
        RUN=
        while read -r KEY VALUE; do
            [ "$KEY" = run ] && RUN=$VALUE
        done < "$ROOT/$SLOT/payload.lst"
        if [ -n "$RUN" ]; then
            say "running $LINK (slot $SLOT)"
            setprop "$SLOTPROP" "$SLOT"
            exec "$SH" "$ROOT/$SLOT/$RUN"
        fi
    fi
    say "$LINK (slot $SLOT) does not verify"
done

say "running the vendor copy"
setprop "$SLOTPROP" vendor
exec "$SH" "$VENDOR_COPY"
