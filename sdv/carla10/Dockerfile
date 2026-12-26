# Dockerfile -- CARLA 1.0's client image, sdv-carla10client (sdv/carla10; SDV Phase 9's CARLA 1.0 switch, C1a)
#
# Local branch only. Built by sdv/carla10/build_image.py, never from the repo root: it stages a context outside the repo
# (~/sdv-cache) holding this file, wheel.lock, aw-entrypoint.sh (sdv/aw's, copied in) and wheels/ with the one wheel the
# lock names (its sha256 checked; `build_image.py wheel` copies it out of the CARLA 1.0 server image, images.json's
# carla10), and builds with --provenance=false --sbom=false --pull=false --network=none. Run by image ID
# (sdv/stack/images.json's carla10client.amd64), never by tag.
#
# The base is Autoware's Jazzy 2.1.0 image by its amd64 manifest digest (images.json's autoware2.amd64.manifest_digest;
# the Autoware 2.x upgrade, U2a), kept in the image store and never pulled. It holds ROS 2 Jazzy, Autoware 0.53.0's
# packages and Python 3.12, for which the CARLA image carries a cp312 wheel. Its ENV puts its own venv, /opt/autoware-venv
# (made with the system's site packages, holding pip), first on PATH, so a bare python3 here would be that venv's.
#
# The image carries the wheel's venv and the project entrypoint only. Every project tool the 1.0 path runs in it is
# mounted read-only from the export, as the bridge's pubcheck.py, empty_cloud.py and clock_sampler.py are, so that a
# change to a tool rebuilds nothing. The wheel goes into a venv the system's Python, named by its path /usr/bin/python3,
# makes with --system-site-packages (that Python is externally managed; rclpy and the message packages come through the
# PYTHONPATH the setup files set), installed from the context alone and hash-checked, and the build imports it once and
# fails unless it is 1.0 from the venv. The context is mounted for that step only, so no layer holds the wheel itself.
#
# The image's own entrypoint never runs (2.12): this image's ENTRYPOINT is the project's, sdv/aw/aw-entrypoint.sh, which
# sources the two setup files and execs its command. The venv is put first on PATH by the command a run gives, as
# build_image.py's LAUNCH_ENV has it, never by the entrypoint. The image runs as the base's user aw (uid 1000).
# PYTHONUNBUFFERED: a client's lines reach `docker logs` as they are printed.
#
# Labels (from build arguments, so the image ID names them): the base digest, the digest of the staged project files
# (build_image.py's sources_sha256) and the wheel's sha256.
FROM ghcr.io/autowarefoundation/autoware@sha256:968047ad83fb84afb4d7e20c4f9a4fa750fadaf36effb47e5806c807076757b2

ARG SDV_BASE_DIGEST=unset
ARG SDV_SOURCES_SHA256=unset
ARG SDV_WHEEL_SHA256=unset

LABEL sdv.stack="1" \
      org.opencontainers.image.title="sdv-carla10client" \
      org.opencontainers.image.version="0.1.0" \
      sdv.carla10client.base_digest="${SDV_BASE_DIGEST}" \
      sdv.carla10client.sources_sha256="${SDV_SOURCES_SHA256}" \
      sdv.carla10client.wheel_sha256="${SDV_WHEEL_SHA256}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

COPY aw-entrypoint.sh /sdv-aw/aw-entrypoint.sh
RUN --mount=type=bind,target=/tmp/sdv-carla10-wheel \
    chmod 0755 /sdv-aw/aw-entrypoint.sh \
 && /usr/bin/python3 -m venv --system-site-packages /opt/sdv-carla10/venv \
 && /opt/sdv-carla10/venv/bin/pip install --no-index --no-deps --require-hashes --find-links /tmp/sdv-carla10-wheel/wheels -r /tmp/sdv-carla10-wheel/wheel.lock \
 && /opt/sdv-carla10/venv/bin/python -c "import carla, importlib.metadata as m; v = m.version('carla'); assert v == '1.0', v; assert carla.__file__.startswith('/opt/sdv-carla10/venv/'), carla.__file__"

USER aw
WORKDIR /home/aw
ENTRYPOINT ["/sdv-aw/aw-entrypoint.sh"]
