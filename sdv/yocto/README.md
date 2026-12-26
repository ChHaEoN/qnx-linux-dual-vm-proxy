# sdv/yocto -- a Yocto image of the Linux guest

The Raspberry Pi 4 runs the QNX Hypervisor with one Linux guest: containers, the updater ([sdv/ota](../ota/)) and the time
client ([sdv/timesync](../timesync/)). That guest is a Debian 12 image. This folder builds the same guest with the Yocto
Project, so that the two can take each other's place: the same kernel command line, disks, data disk, unit names and
console line.

| file | what it is |
|---|---|
| `layers.txt` | the five Yocto repositories, each at one commit: Yocto Project 6.0.5 (Wrynose, LTS), `meta-openembedded`, `meta-virtualization` |
| `local.conf` | the build's settings: jobs, caches, the free disk it keeps |
| `build.sh` | fetches the layers at their commits, builds, and puts the results in `WORK/out`; `--detach` outlives the login |
| `boot_test.py` | boots `WORK/out` under QEMU and checks it |
| `meta-sdv/` | our layer |

## The layer

| part | what it does |
|---|---|
| `conf/machine/sdv-pi4-guest.conf` | the virtual machine: Cortex-A72 without the crypto extension (the Pi 4 has none), GICv2, virtio-mmio, console on `hvc0`; a `squashfs` root |
| `conf/distro/sdv-linux.conf` | poky with systemd; no `networkd`, `resolved` or `timesyncd`: the address is on the kernel's command line and chrony keeps the time |
| `recipes-kernel` | linux-yocto 6.18: arm64's `defconfig` plus `sdv-guest.cfg`, with all the guest needs built in and no module in the image; an option that did not take stops the build |
| `recipes-sdv/sdv-ota` | the updater from `sdv/ota`, its two units, and `sdv-seed`, which puts the updater on a data disk that has none |
| `recipes-sdv/sdv-timesync` | the time gate from `sdv/timesync`, chrony's place on `/data`, and a small `fake-hwclock` (the guest has no clock chip) |
| `recipes-sdv/sdv-guest` | Docker's and containerd's data on `/data`, SSH by key only with its host key on `/data`, the root shell on the console, the `G1-READY` line |
| `recipes-support/chrony` | `chrony.conf` is `sdv/timesync/guest/chrony.conf.in`, byte for byte |
| `recipes-devtools/python` | `kuksa-client`, which no Yocto layer has; its messages are generated in the build from the pinned protocol files |
| `recipes-core/images/sdv-guest-image.bb` | the package list, and a check that stops the build when the root holds a private key, a host key, an `authorized_keys` file or an account with a password |

Our own programs are taken from this repository's tree (`SDV_SRC`), never from a copy in the layer.

## What is where at run time

`/` is the read-only root image. `/var` and `/tmp` are lost at power-off. `/data` (the disk labelled `sdvdata`) holds
everything that stays: Docker's and containerd's data, `ssh/authorized_keys` and the host key, `chrony/sources/orin.sources`,
the saved clock, and `/data/sdv`, the updater's own tree. The image holds no address, key or password.

`sdv-seed.service` copies the image's updater to `/data/sdv` only when `/data/sdv/ota/run` is missing. After that the data
disk's copy counts: `guest_push.py install` replaces it as before, and a new root image does not.

## Building

A Linux host, x86_64 or arm64, with Yocto's host packages and a large free disk. On Ubuntu 24.04 an AppArmor profile must
allow bitbake its user namespaces.

    sdv/yocto/build.sh --detach ~/yocto        # log ~/yocto/sdv-build.log, exit code ~/yocto/sdv-build.rc
    ls ~/yocto/out

`WORK/out`: `Image`, `root.squashfs`, `kernel.config`, `packages.txt`, `licences.txt` (package, version, licence, recipe),
`sbom.spdx.json` and, for the kernel, `sbom-kernel.spdx.json` (SPDX 3.0), `layers.txt`, `SHA256SUMS`. The downloads are Yocto's own mirrors and the upstream projects'
servers, every archive by sha256 and every git source by commit.

## Testing

    sdv/yocto/boot_test.py --out ~/yocto/out --work ~/yocto/boot --databroker DATABROKER.tar \
        --app 1.0.0=V100.tar --app 1.0.1=V101.tar --broken 1.0.2=V102.tar

The tars are `vehicle-view`'s images (`sdv/ota/README.md` says how they are built) and the databroker's, as `docker save`
writes them. The root disk is given first and the data disk second, so that the root is `/dev/vdb`, as on the board. The
test checks the read-only root, the data disk, every unit, SSH, chrony and the gate, the kernel's options, Docker,
an install, an update, a rollback from a broken image and a refusal, then a reboot, a power cut while
files are being written and that the root image did not change.

The updater gives a new app thirty seconds to show its heartbeats, and has no option for more. A guest whose processor QEMU emulates can miss that on a
busy host, and the updater then rolls back a good app. Give the app images where the guest runs on the host's processor (KVM,
or an Apple silicon Mac's hvf). A Mac cannot make the data disk, so make it on Linux, in a folder both can see:

    boot_test.py --work SHARED/boot --prepare                                   # Linux
    python3 boot_test.py --out SHARED/out --work SHARED/boot --prepared ...     # the Mac
    boot_test.py --work SHARED/boot --check-disk                                # Linux: the one check a Mac cannot make

hvf has no GICv2, so the Mac's machine has a GICv3. The emulated one has the board's GICv2; the whole test, the updater's part
too, has passed there on a host with little else to do. What does not run is printed as `NOT RUN`, and the test then ends with `BOOT TEST INCOMPLETE` and exit code 3, not with a pass.

`tests/test_sdv_yocto.py` reads the layer without a build: the pins, that every file a recipe names exists, that the
seeded files are the ones `guest_push.py` installs, and that no secret, address or password is in the folder.

## Trying it on the board

The present guest's files and its configuration are not touched. **The present guest's data disk is never given to this image.**

1. Put `Image` and `root.squashfs` beside the present guest's files under names of their own and check them against `SHA256SUMS`.
2. Make a new data disk under a name of its own: `ext4`, labelled `sdvdata`, with `ssh/authorized_keys` and
   `chrony/sources/orin.sources` (`server ADDRESS iburst minpoll 4 maxpoll 6`).
   `ssh/` and `authorized_keys` belong to root, 0700 and 0600: `sshd` takes no key otherwise.
3. Copy the guest's hypervisor configuration to a new name. In the copy, and only there, name these three files: the kernel,
   the root image and the data disk. Nothing else changes. Read the copy once more for the present disk's name.
4. Stop the present guest and start the copy. The console prints `G1-READY` and has a root shell. Then read `systemctl --failed`, `findmnt / /data`, `/proc/interrupts`,
   `cat /run/sdv-time/state` and `chronyc -n sources`.
5. Install the databroker with `guest_push.py install --bench` (or `--test-key`, which goes with statements), push the app twice and the broken one once, as the boot test does:
   `guest_push.py push --unsigned`, or with a statement for each push (`sdv/ota/README.md`, The Raspberry Pi 4's Linux guest).
   Give `ssh` and `guest_push.py` (`--known-hosts`) a new known-hosts file: this guest has the present one's address and
   another host key.
6. Cut the power once and look again.

The way back is to stop this guest and start the present configuration.

## Differences from the Debian guest

- systemd's units are in `/usr/lib/systemd/system` and SSH's unit is `sshd.service`. chrony's unit answers to both names,
  `chronyd.service` and `chrony.service`; its user is `chronyd`.
- No `apt` and no package database: the image is changed by building it again.
- Python is 3.14; `kuksa-client`, `grpcio` and `protobuf` are the system's, not in `/opt/sdv/py`.
- Docker and containerd are built from source by `meta-virtualization` and are not the versions the Debian image has. It
  starts with a new data disk, never with one Debian's Docker has written.
- S-CORE's Linux programs are not in this image, as they are not in Debian's.

## Does not demonstrate

A boot under the QNX Hypervisor on the board; the time from the real Orin; that two builds give the same bytes; a signed
root image or a verified boot; any timing. The update of the app is not signed (`sdv/ota/README.md`), and the root image is
changed by writing the card, not by the updater.
