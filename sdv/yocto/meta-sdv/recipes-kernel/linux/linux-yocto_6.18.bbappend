FILESEXTRAPATHS:prepend := "${THISDIR}/${BPN}:"

# arm64's own defconfig plus sdv-guest.cfg, as the kernel of the Debian guest is made.
COMPATIBLE_MACHINE:sdv-pi4-guest = "^sdv-pi4-guest$"
KBUILD_DEFCONFIG:sdv-pi4-guest = "defconfig"
KCONFIG_MODE:sdv-pi4-guest = "--alldefconfig"
LINUX_VERSION_EXTENSION:sdv-pi4-guest = "-sdv"
SRC_URI:append:sdv-pi4-guest = " file://sdv-guest.cfg"
# It would turn options of the fragment into modules, and the image carries no module.
KERNEL_EXTRA_FEATURES:remove:sdv-pi4-guest = "features/netfilter/netfilter.scc"

# A line of the fragment that did not take stops the build.
python sdv_check_config() {
    want = os.path.join(d.getVar('UNPACKDIR'), 'sdv-guest.cfg')
    with open(os.path.join(d.getVar('B'), '.config')) as f:
        have = set(f.read().splitlines())
    lines = [x.strip() for x in open(want)]
    bad = [x for x in lines if (x.startswith('CONFIG_') or x.endswith(' is not set')) and x not in have
           and not (x.endswith(' is not set') and not any(h.startswith(x.split()[1] + '=') for h in have))]
    if bad:
        bb.fatal('kernel options of sdv-guest.cfg not in .config: %s' % ', '.join(bad))
}
SDV_CHECK_CONFIG = ""
SDV_CHECK_CONFIG:sdv-pi4-guest = "sdv_check_config"
do_configure[postfuncs] += "${SDV_CHECK_CONFIG}"
