# files/fstab replaces the stock one.
FILESEXTRAPATHS:prepend := "${THISDIR}/files:"

do_install:append() {
    # the data disk's mount point: the root is read-only, so it has to be in the image
    install -d -m 0755 ${D}/data
}
