# Dockerfile -- the overspeed-warning app's image (README.md, "The image").
#
# The build context holds three files: this one, the binary sdv-overspeed-warning (built by sdv/cpp/build_image.py, its
# digests pinned in sdv/stack/images.json) and config.json, the version's own. The base is the C++ claim bridge's, by the
# same digest: the binary needs glibc only. Nothing is installed. Run by image ID, never by tag.
FROM docker.io/library/python:3.12-slim@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f

ARG SDV_APP_VERSION=unset
ARG SDV_SOURCES_SHA256=unset

LABEL sdv.stack="1" \
      org.opencontainers.image.title="overspeed-warning" \
      org.opencontainers.image.version="${SDV_APP_VERSION}" \
      sdv.cpp.sources_sha256="${SDV_SOURCES_SHA256}"

COPY sdv-overspeed-warning /app/bin/sdv-overspeed-warning
COPY config.json /app/config.json
WORKDIR /app
USER 10001:10001
ENTRYPOINT ["/app/bin/sdv-overspeed-warning"]
