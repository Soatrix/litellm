# syntax=docker/dockerfile:1.7
ARG BASE_IMAGE
FROM ${BASE_IMAGE} AS base

FROM alpine/git:v2.52.0 AS patcher
COPY --from=base /app/.venv/lib/python3.13/site-packages/litellm /src/litellm
COPY patches /patches
WORKDIR /src
RUN mkdir /changed && for p in $(ls /patches/*.patch 2>/dev/null | sort); do \
      echo "applying $p" && git apply --verbose "$p" && \
      git apply --numstat "$p" | cut -f3 >> /changed.txt || exit 1; \
    done; \
    if [ -f /changed.txt ]; then sort -u /changed.txt | while read -r f; do \
      if [ -f "$f" ]; then mkdir -p "/changed/$(dirname "$f")" && cp "$f" "/changed/$f"; fi; \
    done; fi

FROM base AS assembled
USER root
COPY --from=patcher /changed/ /app/.venv/lib/python3.13/site-packages/
# litellm-enterprise may not be redistributed without a BerriAI licence, so it never enters our image.
RUN cd /app/.venv/lib/python3.13/site-packages && \
    rm -rf litellm_enterprise litellm_enterprise-*.dist-info litellm/enterprise && \
    python -m compileall -q -j0 --invalidation-mode checked-hash litellm

# Copying into an empty image drops the removed files from the lower layers too.
# smoke/run.py fails the build if the settings below stop matching the base image.
FROM scratch
ARG BUILD_NAME=dev
COPY --from=assembled / /
ENV PATH=/app/.venv/bin:/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/sbin:/bin \
    SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt \
    PYTHONPATH=/app \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    HOME=/app \
    LITELLM_NON_ROOT=true \
    PRISMA_BINARY_CACHE_DIR=/opt/prisma/binaries \
    PRISMA_CLI_PATH=/opt/prisma/binaries/node_modules/.bin/prisma \
    PRISMA_CLI_QUERY_ENGINE_TYPE=binary \
    PRISMA_SKIP_POSTINSTALL_GENERATE=1 \
    PRISMA_HIDE_UPDATE_MESSAGE=1 \
    CHECKPOINT_DISABLE=1 \
    PRISMA_ENGINES_CHECKSUM_IGNORE_MISSING=1 \
    PRISMA_OFFLINE_MODE=true
ARG BASE_VERSION
ENV LITELLM_RELEASE_TAG=${BASE_VERSION} SENTRY_RELEASE=soatrix-litellm@${BUILD_NAME} LITELLM_QUEUE_PER_MINUTE=30
USER 65532:65532
WORKDIR /app
EXPOSE 3000 4000 4001
ENTRYPOINT ["/app/docker-entrypoint.sh"]
