SUMMARY = "The Linux guest: a read-only root with a container engine, the updater and the time client"
LICENSE = "MIT"

inherit core-image

IMAGE_FEATURES += "read-only-rootfs"
IMAGE_LINGUAS = ""
IMAGE_INSTALL = "\
    packagegroup-core-boot \
    openssh-sshd openssh-sftp-server openssh-scp openssh-ssh \
    docker containerd \
    sdv-guest sdv-ota sdv-timesync \
    bash coreutils e2fsprogs-e2fsck findutils gawk grep procps sed tar tzdata-core util-linux \
    ethtool iproute2 iproute2-ss iproute2-tc iputils-arping iputils-ping netcat-openbsd strace tcpdump \
"
# The hypervisor loads the kernel from a file of its own, and the modules two packages ask for are not needed.
BAD_RECOMMENDATIONS += "kernel-image-* kernel-module-*"

# Stop the build when the root holds a secret or a way in that the data disk should decide.
python sdv_check_root() {
    import re
    root = d.getVar('IMAGE_ROOTFS')
    bad = []
    for line in open(os.path.join(root, 'etc/shadow')):
        name, field = line.split(':')[:2]
        if field[:1] not in ('*', '!'):
            bad.append('account %s can log in with a password' % name)
    key = re.compile(rb'-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----\s+[A-Za-z0-9+/=]{16}')
    for top, _, files in os.walk(root):
        for f in files:
            p = os.path.join(top, f)
            rel = p[len(root):]
            if os.path.islink(p) or not os.path.isfile(p):
                continue
            if f.startswith('ssh_host_') or f == 'authorized_keys':
                bad.append(rel)
            elif os.path.getsize(p) < 1 << 20 and key.search(open(p, 'rb').read()):
                bad.append('private key in ' + rel)
    if not os.path.isdir(os.path.join(root, 'data')):
        bad.append('no /data to mount on')
    if bad:
        bb.fatal('the root image is refused: ' + '; '.join(bad))
}
IMAGE_PREPROCESS_COMMAND += "sdv_check_root"
