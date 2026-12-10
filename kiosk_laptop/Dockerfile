# syntax=docker/dockerfile:1
# ServerSherpa kiosk — laptop edition. One process: the edge API (FastAPI +
# SQLite) serving the kiosk bundle and standing between it and the cloud.
# Build context is the REPO ROOT (the kiosk imports portal/src via @portal;
# see kiosk/Dockerfile for why the bundle is built with `vite build` only).
#
#   docker build -f kiosk_laptop/Dockerfile -t serversherpa-kiosk-laptop .
#   docker compose -f kiosk_laptop/docker-compose.yml up -d

# The bundle is plain JS, so build it on the build machine's own platform: a
# multi-arch build then emulates (QEMU) only the Python stage's pip install.
FROM --platform=$BUILDPLATFORM node:20-alpine AS web
ARG KIOSK_VERSION=0.3.1
WORKDIR /app
COPY kiosk/package.json kiosk/package-lock.json ./kiosk/
RUN npm ci --prefix kiosk --ignore-scripts
COPY portal/src ./portal/src
COPY kiosk ./kiosk
ENV VITE_KIOSK_VERSION=$KIOSK_VERSION
RUN npm --prefix kiosk run build:bundle

FROM python:3.13-slim
LABEL org.opencontainers.image.source=https://github.com/encondata/BaseCampV3
ARG KIOSK_VERSION=0.3.1
ENV EDGE_VERSION=$KIOSK_VERSION
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 \
    EDGE_DATA_DIR=/data EDGE_WEB_DIR=/app/web
WORKDIR /app
COPY kiosk_laptop/edge/pyproject.toml ./edge/pyproject.toml
COPY kiosk_laptop/edge/src ./edge/src
RUN pip install --no-cache-dir ./edge
# The portal's own label code (serversherpa.labels: label values, render, pick),
# imported as is so a Label Station's labels match the portal's byte for byte.
# Only the package marker and labels/ come in; the API itself is not installed
# (labels/generate needs sqlalchemy, so the edge never imports it).
COPY api/src/serversherpa/__init__.py /app/shared/serversherpa/__init__.py
COPY api/src/serversherpa/labels /app/shared/serversherpa/labels
ENV PYTHONPATH=/app/shared
COPY --from=web /app/kiosk/dist /app/web
EXPOSE 8090 8091
# python's urllib, so the slim image needs no curl
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8090/edge/identity', timeout=4)"]
# The laptop installer's own files (never its tests): install.sh takes its
# companion files from here once the image is pulled, and the nightly
# update.sh refreshes the helper scripts from the running container's copy,
# so the scripts always match the app the laptop runs.
COPY --chmod=755 kiosk_laptop/installer/setup.sh kiosk_laptop/installer/install.sh \
     kiosk_laptop/installer/update.sh kiosk_laptop/installer/hostnet.sh \
     kiosk_laptop/installer/launch.sh /opt/kiosk-installer/
COPY --chmod=644 kiosk_laptop/installer/kiosk_session.py kiosk_laptop/installer/docker-compose.yml \
     /opt/kiosk-installer/
# The full commit this image was built from (CI passes github.sha). The
# nightly update.sh refreshes the helper scripts from it when the image has
# no /opt/kiosk-installer; an empty value (a local build) makes it fall back
# to main.
#   docker build --build-arg KIOSK_REVISION="$(git rev-parse HEAD)" ...
# Last, so a new commit never invalidates the cached layers above.
ARG KIOSK_REVISION=
LABEL org.opencontainers.image.revision="$KIOSK_REVISION"
CMD ["python", "-m", "edge", "serve"]
