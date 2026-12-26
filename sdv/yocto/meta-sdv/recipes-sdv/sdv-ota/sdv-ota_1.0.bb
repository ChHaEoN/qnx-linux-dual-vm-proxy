SUMMARY = "The updater (sdv/ota), its units and the copy a new data disk starts with"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

# From the source tree, never a copy in this layer. SEED_FILES is sdv/ota/guest/guest_push.py's INSTALL_FILES, as
# <path in the tree>:<path below /data/sdv>:<mode>; a test holds the two lists equal.
FILESEXTRAPATHS:prepend := "${THISDIR}/files:${SDV_SRC}:"
SEED_FILES = "\
    sdv/ota/ota_lite.py:repo/sdv/ota/ota_lite.py:0644 \
    sdv/ota/ota_docker.py:repo/sdv/ota/ota_docker.py:0644 \
    sdv/ota/ota_health.py:repo/sdv/ota/ota_health.py:0644 \
    sdv/ota/ota_kuksa.py:repo/sdv/ota/ota_kuksa.py:0644 \
    sdv/ota/ota_manifest.py:repo/sdv/ota/ota_manifest.py:0644 \
    sdv/ota/ota_update.py:repo/sdv/ota/ota_update.py:0644 \
    sdv/ota/release.py:repo/sdv/ota/release.py:0644 \
    sdv/ota/manifest.schema.json:repo/sdv/ota/manifest.schema.json:0644 \
    sdv/ota/release.schema.json:repo/sdv/ota/release.schema.json:0644 \
    sdv/connector/appstate.py:repo/sdv/connector/appstate.py:0644 \
    sdv/apps/hard-brake-hazard/appstate.schema.json:repo/sdv/apps/hard-brake-hazard/appstate.schema.json:0644 \
    sdv/ota/guest/ota-run.sh:ota/run:0755 \
    sdv/ota/guest/databroker-run.sh:databroker/run:0755 \
    sdv/ota/guest/tmpfiles.conf:tmpfiles.conf:0644 \
    sdv/apps/vehicle-view/appstate.vss.json:signals/appstate.vss.json:0644 \
"
SRC_URI = "${@' '.join('file://' + f.split(':')[0] for f in d.getVar('SEED_FILES').split())} \
    file://sdv-ota.service \
    file://sdv-databroker.service \
    file://sdv-seed.service \
    file://sdv-seed \
"
S = "${UNPACKDIR}"

inherit systemd allarch
SYSTEMD_SERVICE:${PN} = "sdv-ota.service sdv-databroker.service sdv-seed.service"

SEED_DIR = "${datadir}/sdv/seed"

do_configure[noexec] = "1"
do_compile[noexec] = "1"

do_install() {
    for f in ${SEED_FILES}; do
        src=${f%%:*}; rest=${f#*:}; dst=${rest%%:*}; mode=${rest#*:}
        install -D -m $mode ${S}/$src ${D}${SEED_DIR}/$dst
    done
    install -D -m 0755 ${S}/sdv-seed ${D}${sbindir}/sdv-seed
    for u in ${SYSTEMD_SERVICE:${PN}}; do
        install -D -m 0644 ${S}/$u ${D}${systemd_system_unitdir}/$u
    done
}

FILES:${PN} += "${datadir}/sdv"
RDEPENDS:${PN} = "coreutils docker openssl-bin python3-core python3-kuksa-client python3-modules"
