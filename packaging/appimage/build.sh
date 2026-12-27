#!/usr/bin/env bash
# Build the Linux AppImage into dist/ (SPEC §45.6; packaging/appimage/Dockerfile).
#
#   packaging/appimage/build.sh            build HEAD
#   packaging/appimage/build.sh --dirty    build HEAD even though the tree has
#                                          uncommitted changes (they are NOT in it)
#
# The context is `git archive HEAD`: committed files only. That is the point —
# .env, data/, vault/ and models/ sit in this folder, and none of them may ever
# reach an image. Needs Docker with buildx, and the network (base images, Python,
# wheels, npm). Expect a ~2 GB download and ~10 GB of Docker build cache.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_DIR="$ROOT_DIR/dist"
ALLOW_DIRTY=false

for arg in "$@"; do
    case "$arg" in
        --dirty) ALLOW_DIRTY=true ;;
        -h|--help) sed -n '2,12p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done

cd "$ROOT_DIR"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    if [ "$ALLOW_DIRTY" != true ]; then
        echo "The tree has uncommitted changes, and the AppImage is built from HEAD" >&2
        echo "without them. Commit first, or pass --dirty to build HEAD anyway." >&2
        exit 1
    fi
    echo "Building HEAD; uncommitted changes are not included." >&2
fi

commit="$(git rev-parse HEAD)"
built="$(git show -s --format=%cI HEAD)"
mkdir -p "$OUT_DIR"

git archive --format=tar HEAD | docker buildx build \
    --platform linux/amd64 \
    --file packaging/appimage/Dockerfile \
    --build-arg "COMMIT=$commit" \
    --build-arg "BUILT=$built" \
    --target out \
    --output "type=local,dest=$OUT_DIR" \
    -

echo
echo "Built from $commit:"
ls -l "$OUT_DIR"/YuriOS-*-x86_64.AppImage*
