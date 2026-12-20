# adb.Dockerfile -- the adb tool image for the AAOS bridge's sink on the Orin (sdv/aaos)
#
# Rendered by sdv/aaos/adb_image.py from adb_image.json and sdv/stack/images.json's base (read only); `adb_image.py
# check` holds this file equal to the rendering: edit the pin file and render again, never this file by hand.
# The base is the stack's Python image by its arm64 manifest digest. One Debian package, adb, at a pinned version
# from a pinned snapshot of the Debian archive (apt brings its own dependencies). A non-root user; its home is a
# tmpfs at run time (vhal_orin.py), so adb's key lives for one session only. Built for linux/arm64 only, in a
# separate step; no command of adb_image.py builds it.
FROM docker.io/library/python:3.12-slim@sha256:950206c37262dd86c55659797f6ee418fee30535072f65a82ed470d985f5cda5

LABEL sdv.aaos.adb_image="1" \
      org.opencontainers.image.title="sdv-aaos-adb"

RUN rm -f /etc/apt/sources.list /etc/apt/sources.list.d/* \
 && echo 'deb [check-valid-until=no] https://snapshot.debian.org/archive/debian/20261201T000000Z/ trixie main' \
    > /etc/apt/sources.list.d/snapshot.list \
 && apt-get update \
 && apt-get install -y --no-install-recommends adb=1:34.0.5-12 \
 && rm -rf /var/lib/apt/lists/* \
 && groupadd --gid 10001 adb \
 && useradd --uid 10001 --gid 10001 --home-dir /home/adb --no-create-home --shell /usr/sbin/nologin adb

ENV HOME=/home/adb
USER 10001:10001
ENTRYPOINT []
