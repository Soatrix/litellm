#!/usr/bin/env bash
# Change LiteLLM's code as a small patch on the official release named in base.env.
#   soatrix/patch.sh open              puts the release, with our patches applied, in soatrix/.work
#   (edit soatrix/.work/litellm/... and commit there, one commit per change)
#   soatrix/patch.sh save              writes the commits back to soatrix/patches
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
work="$here/.work"
source "$here/base.env"
upstream="${LITELLM_SOURCE_URL:-https://github.com/BerriAI/litellm.git}"

# Keep gh on our repository. Without this it can open pull requests on the original project.
git -C "$here" config remote.origin.gh-resolved base

case "${1:-}" in
  open)
    if [ -e "$work" ]; then
      echo "$work already exists. Save or delete it first." >&2
      exit 1
    fi
    git init -q "$work"
    git -C "$work" fetch -q --depth 1 "$upstream" "refs/tags/$BASE_VERSION"
    git -C "$work" checkout -q -b soatrix FETCH_HEAD
    git -C "$work" tag base
    git -C "$work" config user.name Soatrix
    git -C "$work" config user.email soatrix@users.noreply.github.com
    for patch in "$here"/patches/*.patch; do
      [ -e "$patch" ] || continue
      if ! git -C "$work" am -q --3way "$patch"; then
        echo "$(basename "$patch") no longer fits $BASE_VERSION. Fix it in $work, then run: git am --continue" >&2
        exit 1
      fi
    done
    echo "Ready: $work"
    ;;
  save)
    if [ -n "$(git -C "$work" status --porcelain)" ]; then
      echo "Commit your changes in $work first." >&2
      exit 1
    fi
    rm -f "$here"/patches/*.patch
    git -C "$work" format-patch -q --zero-commit --no-signature -N -o "$here/patches" base
    python3 "$here/check.py"
    ;;
  *)
    sed -n '2,6p' "$0"
    exit 64
    ;;
esac
