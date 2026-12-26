FILESEXTRAPATHS:prepend := "${SDV_SRC}:"
SRC_URI:append = " file://sdv/timesync/guest/chrony.conf.in"

do_install:append() {
    # sdv/timesync's file byte for byte, in place of the package's own: no public time server stays in the image.
    # The user is given on the command line (sdv-timesync's /etc/default/chronyd), not by a line added here.
    install -m 0644 ${UNPACKDIR}/sdv/timesync/guest/chrony.conf.in ${D}${sysconfdir}/chrony.conf
}

# The recipe makes the group and then a user of the same name without naming the group, which useradd refuses.
USERADD_PARAM:${PN} = "--system -d / -M --shell /sbin/nologin -g chronyd chronyd"
