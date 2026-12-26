SUMMARY = "What makes the image the guest: the data disk's users, the SSH host key, the console and the ready line"
LICENSE = "MIT"
LIC_FILES_CHKSUM = "file://${COMMON_LICENSE_DIR}/MIT;md5=0835ade698e0bcf8506ecda2f7b4f302"

SRC_URI = "\
    file://daemon.json \
    file://containerd.toml \
    file://sshd.conf \
    file://data.conf \
    file://sshd-hostkey.conf \
    file://console-login.conf \
    file://sdv-hostkey \
    file://sdv-hostkey.service \
    file://sdv-ready \
    file://sdv-ready.service \
"
S = "${UNPACKDIR}"

inherit systemd allarch
SYSTEMD_SERVICE:${PN} = "sdv-hostkey.service sdv-ready.service"

do_configure[noexec] = "1"
do_compile[noexec] = "1"

do_install() {
    install -D -m 0644 ${S}/daemon.json ${D}${sysconfdir}/docker/daemon.json
    install -D -m 0644 ${S}/containerd.toml ${D}${sysconfdir}/containerd/config.toml
    install -D -m 0644 ${S}/sshd.conf ${D}${sysconfdir}/ssh/sshd_config.d/00-sdv.conf
    install -d ${D}${sysconfdir}/systemd/system
    # the package's own key maker would put a second key beside ours
    ln -s /dev/null ${D}${sysconfdir}/systemd/system/sshdgenkeys.service
    : > ${D}${sysconfdir}/resolv.conf
    for u in docker containerd sshd; do
        install -D -m 0644 ${S}/data.conf ${D}${systemd_system_unitdir}/$u.service.d/sdv-data.conf
    done
    install -D -m 0644 ${S}/sshd-hostkey.conf ${D}${systemd_system_unitdir}/sshd.service.d/sdv-hostkey.conf
    install -D -m 0644 ${S}/console-login.conf ${D}${systemd_system_unitdir}/serial-getty@hvc0.service.d/sdv-login.conf
    for f in sdv-hostkey sdv-ready; do
        install -D -m 0755 ${S}/$f ${D}${sbindir}/$f
    done
    for u in ${SYSTEMD_SERVICE:${PN}}; do
        install -D -m 0644 ${S}/$u ${D}${systemd_system_unitdir}/$u
    done
}

FILES:${PN} += "${systemd_system_unitdir}"
RDEPENDS:${PN} = "coreutils docker openssh-keygen openssh-sshd util-linux-agetty util-linux-mountpoint"
