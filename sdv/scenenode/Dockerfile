# Dockerfile -- the image sdv-scenenode (sdv/scenenode): the QM feed's live sender, the ROS half of the engagement and
# takeover producer and the cluster's backup source from the topics, three rclcpp nodes.
#
# Built by sdv/scenenode/build_image.py, never from the repo root: it stages a context outside the repo (~/sdv-cache)
# holding this file, aw-entrypoint.sh (sdv/aw's, copied in) and src/sdv_scenenode/ with the colcon package's files and,
# under cpp/, scene_core and the sdvcpp sources it needs, and builds with --provenance=false --sbom=false --pull=false
# --network=none. Run by image ID, never by tag.
#
# The base is Autoware's Jazzy 2.1.0 image by its amd64 manifest digest (images.json's autoware2.amd64.manifest_digest),
# kept in the image store and never pulled; build_image.py's --arch arm64 puts the arm64 member's in its place in the
# staged copy, and changes nothing else. Its compiler, CMake and colcon build the package into an install prefix of its
# own, /opt/sdv-scenenode/install; nothing is fetched. ROS 2 Jazzy's setup file and then Autoware's are sourced first: the
# Autoware messages the nodes read are under /opt/autoware. Each node is run under the project entrypoint, whose two setup
# files put their libraries on its path, as the base's user aw (uid 1000).
#
# Labels (from build arguments, so the image ID names them): the base digest, the digest of the staged project files
# (build_image.py's sources_sha256, also compiled into each node) and the compiler, CMake and colcon versions
# build_image.py reads in a container of the base before the build.
FROM ghcr.io/autowarefoundation/autoware@sha256:968047ad83fb84afb4d7e20c4f9a4fa750fadaf36effb47e5806c807076757b2

ARG SDV_BASE_DIGEST=unset
ARG SDV_SOURCES_SHA256=unset
ARG SDV_GXX=unset
ARG SDV_CMAKE=unset
ARG SDV_COLCON=unset

LABEL sdv.stack="1" \
      org.opencontainers.image.title="sdv-scenenode" \
      org.opencontainers.image.version="0.1.0" \
      sdv.scenenode.base_digest="${SDV_BASE_DIGEST}" \
      sdv.scenenode.sources_sha256="${SDV_SOURCES_SHA256}" \
      sdv.scenenode.gxx="${SDV_GXX}" \
      sdv.scenenode.cmake="${SDV_CMAKE}" \
      sdv.scenenode.colcon="${SDV_COLCON}"

SHELL ["/bin/bash", "-o", "pipefail", "-c"]

COPY aw-entrypoint.sh /sdv-aw/aw-entrypoint.sh
COPY src/ /tmp/sdv-scenenode/src/
RUN source /opt/ros/jazzy/setup.bash \
 && source /opt/autoware/setup.bash \
 && colcon --log-base /tmp/sdv-scenenode/log build --base-paths /tmp/sdv-scenenode/src --packages-select sdv_scenenode --build-base /tmp/sdv-scenenode/build --install-base /opt/sdv-scenenode/install --event-handlers console_direct+ --cmake-args -DBUILD_TESTING=OFF "-DSDV_SCENENODE_SOURCES=${SDV_SOURCES_SHA256}" \
 && test "$(/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode/sdv_scene_node --sources)" = "${SDV_SOURCES_SHA256}" \
 && test "$(/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode/sdv_drive_node --sources)" = "${SDV_SOURCES_SHA256}" \
 && test "$(/opt/sdv-scenenode/install/sdv_scenenode/lib/sdv_scenenode/sdv_backup_node --sources)" = "${SDV_SOURCES_SHA256}" \
 && rm -rf /tmp/sdv-scenenode \
 && chmod 0755 /sdv-aw/aw-entrypoint.sh

USER aw
WORKDIR /home/aw
ENTRYPOINT ["/sdv-aw/aw-entrypoint.sh"]
