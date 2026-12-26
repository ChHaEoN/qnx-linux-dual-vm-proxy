#!/bin/bash
# build.sh -- fetch the pinned layers and build the guest's image. Linux arm64 or x86_64 with Yocto's host packages.
#
#   build.sh [--detach] [WORK] [TARGET...]     WORK defaults to ~/yocto, TARGET to sdv-guest-image
#
# WORK holds the layers, downloads, sstate-cache and the build directory, and is reused. --detach runs the build in a session
# of its own, so it outlives the login that started it: WORK/sdv-build.log is its output and WORK/sdv-build.rc its exit code,
# written last. Priority 10, five processors for everything below it, the bitbake server included; refused, and later stopped,
# with less than 40 GB free.
# WORK/out gets Image, root.squashfs, kernel.config, the package list, the licence list, the SPDX bill of materials and
# SHA256SUMS over them.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
if [ "${1:-}" = --detach ]; then
    shift
    export W=${1:-$HOME/yocto}
    mkdir -p "$W"
    rm -f "$W/sdv-build.rc"
    setsid nohup bash -c '"$0" "$@"; echo $? >"$W/sdv-build.rc"' "$HERE/build.sh" "$@" >"$W/sdv-build.log" 2>&1 </dev/null &
    echo "started, log $W/sdv-build.log"
    exit 0
fi
W=${1:-$HOME/yocto}
[ $# -eq 0 ] || shift
mkdir -p "$W"
W=$(cd "$W" && pwd)

renice -n 10 -p $$ >/dev/null
n=$(nproc --all)
[ "$n" -le 5 ] || taskset -pc $((n - 5))-$((n - 1)) $$ >/dev/null
free=$(df --output=avail -k "$W" | tail -1)
[ "$free" -ge $((40 * 1024 * 1024)) ] || { echo "less than 40 GB free" >&2; exit 3; }

while read -r dir url commit; do
    case $dir in '' | '#'*) continue ;; esac
    [ -d "$W/$dir" ] || git clone -q --no-checkout "$url" "$W/$dir"
    git -C "$W/$dir" cat-file -e "$commit^{commit}" 2>/dev/null || git -C "$W/$dir" fetch -q origin
    git -C "$W/$dir" checkout -q --detach "$commit"
    [ -z "$(git -C "$W/$dir" status --porcelain)" ] || { echo "$dir has local changes or files of its own" >&2; exit 4; }
    echo "layer $dir $commit"
done <"$HERE/layers.txt"

export BB_NO_NETWORK_CHECK=1
set +u
. "$W/openembedded-core/oe-init-build-env" "$W/build-sdv" "$W/bitbake" >/dev/null
set -u
cp "$HERE/local.conf" conf/local.conf
{
    echo 'LCONF_VERSION = "7"'
    echo 'BBPATH = "${TOPDIR}"'
    echo 'BBFILES ?= ""'
    echo 'BBLAYERS = "\'
    for l in openembedded-core/meta meta-yocto/meta-poky meta-openembedded/meta-oe meta-openembedded/meta-python \
        meta-openembedded/meta-networking meta-openembedded/meta-filesystems meta-virtualization; do
        echo "    $W/$l \\"
    done
    echo "    $HERE/meta-sdv \\"
    echo '"'
} >conf/bblayers.conf

if [ $# -gt 0 ]; then
    exec bitbake "$@"
fi
bitbake sdv-guest-image

# --- what a card build takes ---------------------------------------------------------------------------------------------
D=$W/build-sdv/tmp/deploy
I=$D/images/sdv-pi4-guest
N=sdv-guest-image-sdv-pi4-guest.rootfs
O=$W/out
rm -rf "$O"
mkdir -p "$O"
cp -L "$I/Image" "$O/Image"
cp -L "$I/$N.squashfs-xz" "$O/root.squashfs"
cp -L "$I/$N.manifest" "$O/packages.txt"
cp -L "$I/$N.spdx.json" "$O/sbom.spdx.json"
# The kernel is a file beside the root, so the image's own three lists do not name it.
cp -L "$(find "$D/spdx" -name build-linux-yocto.spdx.json)" "$O/sbom-kernel.spdx.json"
K=$(find "$D/licenses" -path '*/linux-yocto/recipeinfo')
KV=$(sed -n 's/^PV: //p' "$K")
KL=$(sed -n 's/^LICENSE: //p' "$K")
[ -n "$KV" ] && [ -n "$KL" ] || { echo "no version or licence of the kernel in $K" >&2; exit 5; }
echo "linux-yocto sdv_pi4_guest $KV" >>"$O/packages.txt"
cp "$(find "$D/licenses" -path '*sdv-guest-image*' -name license.manifest | sort | tail -1)" "$O/licences.txt"
printf 'PACKAGE NAME: linux-yocto (the file Image)\nPACKAGE VERSION: %s\nRECIPE NAME: linux-yocto\nLICENSE: %s\n' "$KV" "$KL" >>"$O/licences.txt"
cp "$(find "$W/build-sdv/tmp/work/sdv_pi4_guest"*/linux-yocto -name .config | head -1)" "$O/kernel.config"
cp "$HERE/layers.txt" "$O/layers.txt"
(cd "$O" && sha256sum -- * >SHA256SUMS.new && mv SHA256SUMS.new SHA256SUMS)
echo "out $O"
