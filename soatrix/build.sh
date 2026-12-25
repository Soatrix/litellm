#!/usr/bin/env bash
# Usage: soatrix/build.sh IMAGE_TAG [BUILD_NAME]
set -euo pipefail
cd "$(dirname "$0")"
source ./base.env
docker build \
  --build-arg BASE_IMAGE="docker.io/litellm/litellm:${BASE_VERSION}@${BASE_DIGEST}" \
  --build-arg BASE_VERSION="${BASE_VERSION}" \
  --build-arg BUILD_NAME="${2:-dev}" \
  -t "$1" .
