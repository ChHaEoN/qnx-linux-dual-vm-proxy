SUMMARY = "The guest's one step of the clock and chrony's place on the data disk (sdv/timesync)"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

FILESEXTRAPATHS:prepend := "${THISDIR}/files:${SDV_SRC}:"
SRC_URI = "\
    file://sdv/timesync/guest/sdv-time-gate.sh \
    file://sdv/timesync/guest/sdv-time-gate.service \
    file://sdv/timesync/orin/sdv-time-late.service \
    file://chronyd.default \
    file://chronyd-data.conf \
    file://sdv-time-gate.default \
    file://fake-hwclock \
    file://fake-hwclock.default \
    file://fake-hwclock.service \
"
S = "${UNPACKDIR}"

inherit systemd allarch
SYSTEMD_SERVICE:${PN} = "sdv-time-gate.service sdv-time-late.service fake-hwclock.service"

do_configure[noexec] = "1"
do_compile[noexec] = "1"

do_install() {
    # the unit names this path
    install -D -m 0755 ${S}/sdv/timesync/guest/sdv-time-gate.sh ${D}/usr/local/sbin/sdv-time-gate.sh
    install -D -m 0644 ${S}/sdv/timesync/guest/sdv-time-gate.service ${D}${systemd_system_unitdir}/sdv-time-gate.service
    install -D -m 0644 ${S}/sdv/timesync/orin/sdv-time-late.service ${D}${systemd_system_unitdir}/sdv-time-late.service
    install -D -m 0644 ${S}/sdv-time-gate.default ${D}${sysconfdir}/default/sdv-time-gate
    install -D -m 0644 ${S}/chronyd.default ${D}${sysconfdir}/default/chronyd
    install -D -m 0644 ${S}/chronyd-data.conf ${D}${systemd_system_unitdir}/chronyd.service.d/sdv-data.conf
    # the gate's unit says chrony.service, Debian's name for it
    ln -s chronyd.service ${D}${systemd_system_unitdir}/chrony.service
    install -D -m 0755 ${S}/fake-hwclock ${D}${sbindir}/fake-hwclock
    install -D -m 0644 ${S}/fake-hwclock.default ${D}${sysconfdir}/default/fake-hwclock
    install -D -m 0644 ${S}/fake-hwclock.service ${D}${systemd_system_unitdir}/fake-hwclock.service
}

FILES:${PN} += "/usr/local/sbin ${systemd_system_unitdir}"
RDEPENDS:${PN} = "chrony chronyc coreutils"
