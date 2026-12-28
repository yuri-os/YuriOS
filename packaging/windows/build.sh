#!/usr/bin/env bash
# Build YuriOS for Windows on a Windows machine over SSH, from this checkout
# (SPEC §45.9; packaging/windows/build.ps1 does the work there).
#
#   YURIOS_WINDOWS_BUILDER=user@host packaging/windows/build.sh [--dirty] [--no-installer]
#
# The build machine needs OpenSSH Server with PowerShell or cmd as its shell, and
# the network. What it builds is `git archive HEAD`: committed files only — .env,
# data/, vault/ and models/ never leave this machine. The results land in dist/.
# YURIOS_WINDOWS_KEY names an SSH key to use (default: ssh's own choice).
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
OUT_DIR="$ROOT_DIR/dist"
BUILDER="${YURIOS_WINDOWS_BUILDER:-}"
ALLOW_DIRTY=false
EXTRA=()

for arg in "$@"; do
    case "$arg" in
        --dirty) ALLOW_DIRTY=true ;;
        --no-installer) EXTRA+=(-NoInstaller) ;;
        -h|--help) sed -n '2,11p' "$0"; exit 0 ;;
        *) echo "unknown option: $arg" >&2; exit 2 ;;
    esac
done
if [ -z "$BUILDER" ]; then
    echo "Set YURIOS_WINDOWS_BUILDER=user@host (a Windows machine with OpenSSH Server)." >&2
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
if [ -n "${YURIOS_WINDOWS_KEY:-}" ]; then
    SSH+=(-i "$YURIOS_WINDOWS_KEY"); SCP+=(-i "$YURIOS_WINDOWS_KEY")
fi

commit="$(git rev-parse HEAD)"
built="$(git show -s --format=%cI HEAD)"
version="$(git show HEAD:pyproject.toml | sed -n 's/^version = "\(.*\)"$/\1/p' | head -n 1)"
remote="yurios-build-${commit:0:12}"
scratch="$(mktemp -d)"          # a folder: macOS's mktemp has no --suffix
trap 'rm -rf "$scratch"' EXIT
tarball="$scratch/source.tar"
git archive --format=tar --prefix="$remote/" HEAD -o "$tarball"

# Into the builder's profile folder (where an SSH session starts), one folder
# per commit. Windows' own tar, and paths relative to the profile, read the
# same whether the SSH shell is PowerShell or cmd.
"${SCP[@]}" "$tarball" "$BUILDER:$remote.tar"
"${SSH[@]}" "$BUILDER" "tar -xf $remote.tar"
"${SSH[@]}" "$BUILDER" "powershell -NoProfile -ExecutionPolicy Bypass -File $remote/packaging/windows/build.ps1 -Commit $commit -Built $built ${EXTRA[*]:-}"

if [ ${#EXTRA[@]} -eq 0 ]; then
    mkdir -p "$OUT_DIR"
    stem="YuriOS-$version-windows-x64"
    for name in "$stem-setup.exe" "$stem-setup.exe.sha256" "$stem.zip" "$stem.zip.sha256" \
                "$stem.licenses.md" CHANGELOG.md; do
        "${SCP[@]}" "$BUILDER:$remote/dist/$name" "$OUT_DIR/$name"
    done
    echo
    echo "Built from $commit:"
    ls -l "$OUT_DIR/$stem"*
fi
