# Dockerfile -- the C++ claim bridge's runtime image, sdv-claim-bridge (sdv/cpp/bridge; the cpp-rewrite plan's CPP-B)
#
# Project-written. Built by sdv/cpp/bridge/build_bridge.py image, never from the repo root: it stages a context outside
# the repo (~/sdv-cache/bridgecpp-image) holding this file, the binary sdv-claim-bridge (built by sdv/cpp/build_image.py
# in the pinned sdv-cppbuild image, of this tree's sources digest) and gen/ -- the generated contract vss_contract.py,
# its JSON form vss_contract.json (sdv/cpp/bridge/contract_json.py) and the generation manifest -- and builds with
# --provenance=false --sbom=false --pull=false --network=none. The contract is baked in and labelled as the Python
# bridge's image labels it (catalog digest, contract and slice.dbc sha256), so the stack's label checks hold for either
# impl; the binary's sources digest and sha256 are labelled too. Run by image ID, never by tag.
#
# The base is the Python bridge's, pinned by the same index digest (sdv/stack/images.json, base.python), so the scenario
# lock's mount, the user and /run/lock are as that image's: the binary needs glibc only (libstdc++ and libgcc are
# linked statically), which the base carries. Nothing is installed.
#
# Running it: exactly as the Python bridge's image (sdv/bridge/Dockerfile's header): the host's lock file bind-mounted at
# /run/lock/sdv-scenario.lock, the container run as the host user; SDV_SCENARIO_LOCK_MUST_EXIST=1 makes the bridge take
# no lock but that mount point and refuse at start (exit 2) without it. The entrypoint is the binary, which takes the
# Python bridge's `run` arguments in broker mode, so the stack's argv is the same but for the image ID. can and replay
# modes are refused with exit 2 (CPP.O5 (a)).
FROM docker.io/library/python:3.12-slim@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f

ARG SDV_CATALOG_DIGEST=unset
ARG SDV_CONTRACT_SHA256=unset
ARG SDV_DBC_SHA256=unset
ARG SDV_SOURCES_SHA256=unset
ARG SDV_BINARY_SHA256=unset

LABEL sdv.stack="1" \
      org.opencontainers.image.title="sdv-claim-bridge" \
      org.opencontainers.image.version="0.1.0" \
      sdv.kind4.catalog_digest="${SDV_CATALOG_DIGEST}" \
      sdv.kind4.contract_sha256="${SDV_CONTRACT_SHA256}" \
      sdv.kind4.dbc_sha256="${SDV_DBC_SHA256}" \
      sdv.cpp.sources_sha256="${SDV_SOURCES_SHA256}" \
      sdv.cpp.binary_sha256="${SDV_BINARY_SHA256}"

ENV SDV_SCENARIO_LOCK_MUST_EXIST=1

RUN chmod 0755 /run/lock
COPY sdv-claim-bridge /app/bin/sdv-claim-bridge
COPY gen/ /app/sdv-out/gen/
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["/app/bin/sdv-claim-bridge"]
