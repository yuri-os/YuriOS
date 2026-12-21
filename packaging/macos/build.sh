#!/usr/bin/env bash
# Build YuriOS for macOS (SPEC §45.10): the app, its disk image and its update
# archive, in dist/.
#
#   packaging/macos/build.sh [--dirty] [--no-dmg]
#
# On an Apple Silicon Mac with Xcode's command line tools, it builds here. From
# any other machine it builds over SSH on the Mac YURIOS_MACOS_BUILDER names
# (user@host; YURIOS_MACOS_KEY names an SSH key) and copies the results back.
# Either way what it builds is `git archive HEAD`: committed files only — .env,
# data/, vault/ and models/ never reach the build. It fetches uv and a CPython
# 3.12 for the build, pinned by SHA-256, as everything else it downloads is.
# Needs the network and about 15 GB free. No administrator rights.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_DIR="$ROOT_DIR/dist"
BUILDER="${YURIOS_MACOS_BUILDER:-}"
UV_VERSION=0.13.15
UV_SHA256=fd5de59c5e2bb987ee79ecfc4176973a0ad0befa8a8833e2dbf09a17678a6c21
ALLOW_DIRTY=false
EXTRA=()
COMMIT=""
BUILT=""

while [ $# -gt 0 ]; do
    case "$1" in
        --dirty) ALLOW_DIRTY=true ;;
        --no-dmg) EXTRA+=(--no-dmg) ;;
        --commit) COMMIT="$2"; shift ;;      # set by the SSH half
        --built) BUILT="$2"; shift ;;
        -h|--help) sed -n '2,14p' "$0"; exit 0 ;;
        *) echo "unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

# --- on the Mac: build this tree ------------------------------------------------
build_here() {
    local cache="$HOME/Library/Caches/yurios-build"
    mkdir -p "$cache"
    local tarball="$cache/uv-$UV_VERSION-aarch64-apple-darwin.tar.gz"
    if [ ! -f "$tarball" ] || ! echo "$UV_SHA256  $tarball" | shasum -a 256 -c -s; then
        echo "==> downloading uv $UV_VERSION"
        curl -fsSL -o "$tarball.part" \
            "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-apple-darwin.tar.gz"
        echo "$UV_SHA256  $tarball.part" | shasum -a 256 -c -s || { echo "uv: SHA-256 mismatch" >&2; exit 1; }
        mv "$tarball.part" "$tarball"
    fi
    local uv_dir="$cache/uv-$UV_VERSION"
    if [ ! -x "$uv_dir/uv" ]; then
        mkdir -p "$uv_dir"
        tar -xzf "$tarball" -C "$uv_dir" --strip-components 1
    fi
    export UV="$uv_dir/uv"
    export UV_PYTHON_INSTALL_DIR="$cache/python"
    export UV_CACHE_DIR="$cache/uv-cache"
    # --no-bin: the build's interpreter is uv's to keep, not a command on anyone's PATH.
    "$UV" python install --no-bin 3.12
    local python
    python="$("$UV" python find --managed-python 3.12)"
    exec "$python" "$ROOT_DIR/packaging/macos/build.py" \
        --commit "${COMMIT:-unknown}" --built "${BUILT:-unknown}" ${EXTRA[@]+"${EXTRA[@]}"}
}

if [ "$(uname -s)" = Darwin ] && [ -z "$BUILDER" ]; then
    if [ "$(uname -m)" != arm64 ]; then
        echo "The macOS build is for Apple Silicon and runs on an Apple Silicon Mac." >&2
        exit 1
    fi
    if [ -z "$COMMIT" ] && [ -d "$ROOT_DIR/.git" ]; then
        # A checkout on the Mac itself: build HEAD from an archive, like the SSH half.
        cd "$ROOT_DIR"
        if [ -n "$(git status --porcelain --untracked-files=no)" ] && [ "$ALLOW_DIRTY" != true ]; then
            echo "The tree has uncommitted changes, and the build is of HEAD without them." >&2
            echo "Commit first, or pass --dirty to build HEAD anyway." >&2
            exit 1
        fi
        commit="$(git rev-parse HEAD)"
        work="$HOME/yurios-build-${commit:0:12}"
        rm -rf "$work"
        mkdir -p "$work"
        git archive --format=tar HEAD | tar -xf - -C "$work"
        mkdir -p "$OUT_DIR"
        "$work/packaging/macos/build.sh" --commit "$commit" \
            --built "$(git show -s --format=%cI HEAD)" ${EXTRA[@]+"${EXTRA[@]}"}
        cp "$work"/dist/YuriOS-* "$work/dist/CHANGELOG.md" "$OUT_DIR"/ 2>/dev/null || true
        exit 0
    fi
    build_here
fi

# --- anywhere else: over SSH ------------------------------------------------------
if [ -z "$BUILDER" ]; then
    echo "Set YURIOS_MACOS_BUILDER=user@host (an Apple Silicon Mac with Remote Login on)." >&2
    exit 2
fi
cd "$ROOT_DIR"
if [ -n "$(git status --porcelain --untracked-files=no)" ]; then
    if [ "$ALLOW_DIRTY" != true ]; then
        echo "The tree has uncommitted changes, and the build is of HEAD without them." >&2
        echo "Commit first, or pass --dirty to build HEAD anyway." >&2
        exit 1
    fi
    echo "Building HEAD; uncommitted changes are not included." >&2
fi

SSH=(ssh -o BatchMode=yes)
SCP=(scp -q -o BatchMode=yes)
if [ -n "${YURIOS_MACOS_KEY:-}" ]; then
    SSH+=(-i "$YURIOS_MACOS_KEY"); SCP+=(-i "$YURIOS_MACOS_KEY")
fi

commit="$(git rev-parse HEAD)"
built="$(git show -s --format=%cI HEAD)"
version="$(git show HEAD:pyproject.toml | sed -n 's/^version = "\(.*\)"$/\1/p' | head -n 1)"
remote="yurios-build-${commit:0:12}"
# Into the builder's home folder, one folder per commit.
git archive --format=tar --prefix="$remote/" HEAD | "${SSH[@]}" "$BUILDER" "rm -rf $remote && tar -xf -"
"${SSH[@]}" "$BUILDER" "$remote/packaging/macos/build.sh --commit $commit --built $built ${EXTRA[*]:-}"

if [ ${#EXTRA[@]} -eq 0 ]; then
    mkdir -p "$OUT_DIR"
    stem="YuriOS-$version-macos-arm64"
    for name in "$stem.dmg" "$stem.dmg.sha256" "$stem.tar.gz" "$stem.tar.gz.sha256" \
                "$stem.licenses.md" CHANGELOG.md; do
        "${SCP[@]}" "$BUILDER:$remote/dist/$name" "$OUT_DIR/$name"
    done
    echo
    echo "Built from $commit:"
    ls -l "$OUT_DIR/$stem"*
fi
