# Dockerfile -- the vehicle-view app image (sdv/apps/vehicle-view)
#
# Project-written. The build context is the sdv/ directory, so the app can take the Display service and the cluster feed's
# decoder from where they live:
#
#     docker buildx build --platform linux/arm64 --provenance=false --sbom=false -f sdv/apps/vehicle-view/Dockerfile \
#         --build-arg APP_VERSION=1.0.1 --output type=docker,dest=vehicle-view-1.0.1.tar sdv
#
# The tar is a single image, which the updater needs (an image index is refused). With no network, give the wheels as a named
# build context; the lock stays the same and still checks every hash:
#
#     ... --build-context wheels=<folder holding the lock's wheel files> ...
#
# Without that option the stage "wheels" below is empty and pip downloads as before.
#
# The base is hard-brake-hazard's, by the same multi-arch index digest, and the packages are its arm64 lock, hash-checked,
# wheels only: the guest is an aarch64 machine. APP_VERSION (MAJOR.MINOR.PATCH) and APP_MODE (run, or broken for the
# updater's rollback test) go into /app/build.json, which app.py reads; nothing else differs between versions.
FROM scratch AS wheels

FROM docker.io/library/python:3.12-slim@sha256:f77ac9e44ae96ef2c90b8053ea08c31f8be030f824196b0ae4db6d462c84e51f

ARG APP_VERSION=1.0.0
ARG APP_MODE=run

LABEL sdv.stack="1" \
      org.opencontainers.image.title="vehicle-view" \
      org.opencontainers.image.version="${APP_VERSION}"

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

COPY apps/hard-brake-hazard/requirements.aarch64.lock /tmp/requirements.lock
RUN --mount=type=bind,from=wheels,target=/wheels \
    if [ -n "$(ls -A /wheels 2>/dev/null)" ]; then wheels="--no-index --find-links /wheels"; else wheels=""; fi \
 && pip install --require-hashes --no-deps --only-binary=:all: $wheels -r /tmp/requirements.lock \
 && rm /tmp/requirements.lock

COPY apps/vehicle-view/app.py cluster/clfeed.py /app/
COPY apps/vehicle-view/static /app/static
COPY display/server.py display/telemetry.py /app/display/
COPY display/static /app/display/static
COPY display/schema /app/display/schema
RUN python -c "import json, sys; json.dump({'version': sys.argv[1], 'mode': sys.argv[2]}, open('/app/build.json', 'w'))" \
    "$APP_VERSION" "$APP_MODE"

WORKDIR /app
USER 10001:10001
ENTRYPOINT ["python", "/app/app.py"]
