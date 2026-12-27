# syntax=docker/dockerfile:1
# The Linux AppImage (SPEC §45.6). Build it with packaging/appimage/build.sh,
# not by hand: that script feeds this file `git archive HEAD` as its context, so
# only committed files reach the image (never .env, data/ or anyone's Vault), and
# it names the commit the build file records.
#
# Ubuntu 22.04 is the base on purpose: the image's own binaries (git) are linked
# against its glibc 2.35, which makes "Ubuntu 22.04, Debian 12 or newer" the
# floor. torch's manylinux_2_28 wheels and Node's official build sit below it.
#
# What goes in, and where (AppDir/):
#   usr/python/      a relocatable CPython 3.12 (python-build-standalone, via uv),
#                    with every dependency installed into it — no venv, no PyInstaller
#   opt/yurios/      the program: the committed tree, prebuilt web/dist and engine
#   usr/bin/node     Node 22 for her World (SPEC §40.13)
#   usr/lib/qt-host/ the X libraries Qt draws her desktop window with that a fresh
#                    desktop install lacks (SPEC §6.5), found by Qt's own RUNPATH
#   usr/libexec/git-core/git  git for her Vault, with its libraries beside it
#   AppRun           the `yurios` command (packaging/appimage/AppRun)

ARG NODE_IMAGE=node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.15@sha256:9e1afff0fa28872489c48436636abdb8b81f1a7cb4ad2052e73cb28b834f0027
ARG BASE_IMAGE=ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f

FROM ${UV_IMAGE} AS uv

# --- the 3D world engine + web frontends, exactly as the root Dockerfile builds them
FROM ${NODE_IMAGE} AS frontend
WORKDIR /src
COPY engine/ engine/
RUN cd engine && npm ci && npm run build && npm prune --omit=dev
COPY web/ web/
# web's build reads the engine's built view (engine/packages/view/dist).
RUN cd web && npm ci && npm run build
# The JavaScript the image carries, and Node's own license, for the license list.
COPY scripts/npm_licenses.mjs /tmp/npm_licenses.mjs
RUN mkdir -p /notices \
    && node /tmp/npm_licenses.mjs engine engine > /notices/npm-engine.json \
    && node /tmp/npm_licenses.mjs web web > /notices/npm-web.json \
    && cp /usr/local/LICENSE /notices/node-LICENSE \
    && node --version | tr -d v > /notices/node-version

# --- the AppDir ---------------------------------------------------------------
FROM ${BASE_IMAGE} AS appdir
# torch and torchaudio are pinned as a pair, and held through the main install by
# a constraint: constraints.txt leaves torch out on purpose (install.sh asks each
# machine which build it wants), so without one uv may swap this CPU build for
# PyPI's CUDA torch — 3.8 GB of nvidia-* — whenever a pin there conflicts with
# it (torch 2.11/2.12 want setuptools<82). torch 2.16 dropped torch.jit.script,
# which spaCy's curated-transformers (loaded by misaki) still calls. torchaudio's
# CPU builds stop at 2.11, which asks only torch>=2.11.
ARG TORCH_VERSION=2.15.0
ARG TORCHAUDIO_VERSION=2.11.0
ARG PYTHON_VERSION=3.12
ARG APPIMAGETOOL_URL=https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage
ARG APPIMAGETOOL_SHA256=ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
# Output of the pinned tool's --appimage-offset. Update alongside its SHA-256.
ARG APPIMAGETOOL_OFFSET=944632
# The static type-2 runtime: needs no libfuse2 on the machine that runs her.
ARG RUNTIME_URL=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
ARG RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
ARG LLAMA_CPU_WHEELS=https://abetlen.github.io/llama-cpp-python/whl/cpu
ARG LLAMA_VULKAN_WHEELS=https://abetlen.github.io/llama-cpp-python/whl/vulkan
# Kokoro's English phonemiser (misaki) loads this spaCy model and, when it is
# missing, pip-installs it at runtime — which a read-only image cannot do (SPEC
# §45.6). It is not on PyPI, so it is pinned here by hash; move it with spacy.
ARG SPACY_MODEL_URL=https://github.com/explosion/spacy-models/releases/download/en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl
ARG SPACY_MODEL_SHA256=1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85
ENV DEBIAN_FRONTEND=noninteractive \
    UV_NO_CACHE=1 \
    UV_PYTHON_INSTALL_DIR=/opt/uv-python \
    APPIMAGE_EXTRACT_AND_RUN=1

RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates curl git patchelf file desktop-file-utils squashfs-tools \
    && rm -rf /var/lib/apt/lists/*
COPY --from=uv /uv /usr/local/bin/uv

# Python: relocatable by construction, so the image can mount anywhere.
# `uv python find` answers through uv's minor-version link (cpython-3.12-… ->
# cpython-3.12.N-…), and `cp -a` would copy that link, not the interpreter:
# resolve it first. uv's own copy is then deleted, so nothing later in this
# stage — the smoke test included — can lean on a path the image won't have.
RUN uv python install "${PYTHON_VERSION}" \
    && mkdir -p /AppDir/usr \
    && cp -a "$(readlink -f "$(dirname "$(dirname "$(uv python find --managed-python "${PYTHON_VERSION}")")")")" /AppDir/usr/python \
    && rm -rf "${UV_PYTHON_INSTALL_DIR}" \
    && test ! -L /AppDir/usr/python && test -x /AppDir/usr/python/bin/python3 \
    && rm -f /AppDir/usr/python/lib/python3*/EXTERNALLY-MANAGED
ENV PY=/AppDir/usr/python/bin/python3

# Dependencies before the program, in install.sh's order: CPU torch (not PyPI's
# CUDA build), llama.cpp's prebuilt CPU wheel (PyPI has only its source), then
# everything else held to constraints.txt.
WORKDIR /src
COPY pyproject.toml constraints.txt install.sh ./
RUN printf 'torch==%s+cpu\ntorchaudio==%s+cpu\n' "${TORCH_VERSION}" "${TORCHAUDIO_VERSION}" > /tmp/torch-cpu.txt \
    && uv pip install --python "$PY" -r /tmp/torch-cpu.txt \
      --index-url https://download.pytorch.org/whl/cpu \
    && uv pip install --python "$PY" --no-deps --only-binary llama-cpp-python \
      --index-url "${LLAMA_CPU_WHEELS}" \
      "llama-cpp-python==$(sed -n 's/^llama-cpp-python==//p' constraints.txt)" \
    && uv pip install --python "$PY" -c constraints.txt -c /tmp/torch-cpu.txt -r pyproject.toml \
      --extra voice --extra llm --extra desktop \
    && "$PY" -c "import importlib.metadata as m, torch; assert torch.__version__ == '${TORCH_VERSION}+cpu' and torch.version.cuda is None, torch.__version__; gpu = sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].startswith(('nvidia-', 'cuda-', 'triton'))); assert not gpu, gpu" \
    && rm /tmp/torch-cpu.txt \
    && curl -fsSL "${SPACY_MODEL_URL}" -o "/tmp/${SPACY_MODEL_URL##*/}" \
    && echo "${SPACY_MODEL_SHA256}  /tmp/${SPACY_MODEL_URL##*/}" | sha256sum -c - \
    && uv pip install --python "$PY" --no-deps "/tmp/${SPACY_MODEL_URL##*/}" \
    && rm "/tmp/${SPACY_MODEL_URL##*/}"

# The GPU llama.cpp, in a folder of its own: the same version as the CPU wheel,
# the Vulkan build install.sh puts on an NVIDIA machine, checked against the
# SHA-256 install.sh carries (one reviewed hash, one place). It cannot replace
# the CPU wheel, since it fails to import without a Vulkan loader; the program
# chooses between them each start (yurios/app/providers/llama_build.py, SPEC
# §45.6). _build.json's `llama_gpu` names the folder.
RUN version="$(sed -n 's/^llama-cpp-python==//p' constraints.txt)" \
    && sha="$(bash -c 'eval "$(sed -n "/^llama_vulkan_sha256()/,/^}/p" install.sh)"; llama_vulkan_sha256 "$1"' _ "$version")" \
    && printf 'llama-cpp-python==%s --hash=sha256:%s\n' "$version" "$sha" > /tmp/llama-vulkan.txt \
    && uv pip install --python "$PY" --target /AppDir/usr/lib/llama-vulkan --no-deps \
      --only-binary llama-cpp-python --index-url "${LLAMA_VULKAN_WHEELS}" --require-hashes \
      -r /tmp/llama-vulkan.txt \
    && rm /tmp/llama-vulkan.txt \
    && test -f /AppDir/usr/lib/llama-vulkan/llama_cpp/lib/libggml-vulkan.so

# git, with the libraries it needs beside it (found by RPATH). glibc itself is
# the machine's. The templates keep `info/exclude`, which seeding appends to.
RUN mkdir -p /AppDir/usr/bin /AppDir/usr/libexec/git-core /AppDir/usr/lib/git \
    && cp /usr/bin/git /AppDir/usr/libexec/git-core/git \
    && ln -s ../libexec/git-core/git /AppDir/usr/bin/git \
    && for lib in $(ldd /usr/bin/git | awk '/=> \// {print $3}'); do \
         case "$(basename "$lib")" in \
           libc.so*|libm.so*|libpthread.so*|libdl.so*|librt.so*|ld-linux*) ;; \
           *) cp -L "$lib" /AppDir/usr/lib/git/ ;; \
         esac; \
       done \
    && patchelf --set-rpath '$ORIGIN/../../lib/git' /AppDir/usr/libexec/git-core/git \
    && mkdir -p /AppDir/usr/share/git-core \
    && cp -a /usr/share/git-core/templates /AppDir/usr/share/git-core/templates \
    && rm -rf /AppDir/usr/share/git-core/templates/hooks

# Her desktop window (SPEC §6.5) is pywebview over Qt's web engine, installed
# above with the [desktop] extra. Qt's X platform plugin and the web engine link
# a handful of X libraries that `install.sh --desktop` gets from apt and a fresh
# Ubuntu desktop doesn't have (26.04: xcb-cursor, xkbcommon-x11, the xcb utils).
# They go in usr/lib/qt-host, and every Qt library that names one gets that
# folder added to its RUNPATH — so they are found by the libraries that need
# them, for any way the window is started, and LD_LIBRARY_PATH never changes
# for the browser or anything else the house opens.
#
# libxkbcommon goes too, though every desktop has one: libxkbcommon-x11 reaches
# into its private structures, so the two must be the same release. 22.04's
# xkbcommon-x11 beside 26.04's libxkbcommon segfaulted the window on start.
ARG QT_HOST_PACKAGES="libxkbcommon0 libxcb-cursor0 libxkbcommon-x11-0 libxcb-icccm4 libxcb-util1 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-xkb1 libxkbfile1"
RUN apt-get update && apt-get install -y --no-install-recommends ${QT_HOST_PACKAGES} \
    && rm -rf /var/lib/apt/lists/* \
    && mkdir -p /AppDir/usr/lib/qt-host \
    && for pkg in ${QT_HOST_PACKAGES}; do \
         for lib in $(dpkg -L "$pkg" | grep -E '/lib[^/]+\.so\.[0-9]+$'); do \
           cp -L "$lib" /AppDir/usr/lib/qt-host/ \
           && patchelf --set-rpath '$ORIGIN' "/AppDir/usr/lib/qt-host/$(basename "$lib")"; \
         done; \
       done \
    && "$PY" - <<'PY'
import os, subprocess
from pathlib import Path

host = Path("/AppDir/usr/lib/qt-host")
bundled = {lib.name for lib in host.iterdir()}
# The pair that must match (above): never one without the other.
assert {"libxkbcommon.so.0", "libxkbcommon-x11.so.0"} <= bundled, bundled
qt = next(Path("/AppDir/usr/python/lib").glob("python3*/site-packages/PySide6/Qt"))
patched = []
for path in sorted(qt.rglob("*")):
    if path.is_symlink() or not path.is_file():
        continue
    with path.open("rb") as handle:
        if handle.read(4) != b"\x7fELF":
            continue
    needed = subprocess.run(["patchelf", "--print-needed", str(path)], capture_output=True,
                            text=True).stdout.split()
    if bundled & set(needed):
        subprocess.run(["patchelf", "--add-rpath", "$ORIGIN/" + os.path.relpath(host, path.parent),
                        str(path)], check=True)
        patched.append(str(path.relative_to(qt)))
assert any(name.endswith("libQt6XcbQpa.so.6") for name in patched), patched
assert any(name.endswith("libQt6Gui.so.6") for name in patched), patched
print("bundled:", sorted(bundled))
print("pointed at them:", patched)
PY

COPY --from=frontend /usr/local/bin/node /AppDir/usr/bin/node

# A new commit changes the program and its build record. Keep that metadata
# out of the dependency layers so a change to the UI can reuse them.
ARG COMMIT=unknown
ARG BUILT=unknown
# The program: the committed tree, then what the frontend stage built.
COPY . /AppDir/opt/yurios
COPY --from=frontend /src/engine /AppDir/opt/yurios/engine
COPY --from=frontend /src/web/dist /AppDir/opt/yurios/web/dist
RUN cd /AppDir/opt/yurios \
    && rm -rf tests packaging website .gitattributes .dockerignore Dockerfile compose.yaml \
    && echo "../../../../../opt/yurios" > "$(echo /AppDir/usr/python/lib/python3*/site-packages)/yurios.pth" \
    && "$PY" - <<'PY'
import json, os, tomllib
from pathlib import Path

program = Path("/AppDir/opt/yurios")
version = tomllib.loads((program / "pyproject.toml").read_text())["project"]["version"]
build = {"version": version, "commit": os.environ.get("COMMIT", "unknown"),
         "built": os.environ.get("BUILT", "unknown"), "target": "linux-x86_64-appimage",
         # the GPU llama.cpp, relative to this folder (llama_build.gpu_dir)
         "llama_gpu": "../../usr/lib/llama-vulkan"}
(program / "yurios" / "_build.json").write_text(json.dumps(build, indent=2) + "\n")
print(json.dumps(build))
PY
# What the image carries that YuriOS didn't write, and under which licenses
# (scripts/notices.py, SPEC §45.6): THIRD_PARTY_LICENSES.md beside the program,
# where /help/licenses shows it, and a copy beside the AppImage for the release.
COPY --from=frontend /notices /tmp/notices
RUN cd /AppDir/opt/yurios && "$PY" - <<'PY'
import glob, os, subprocess, sys
from pathlib import Path

sys.path.insert(0, "/AppDir/opt/yurios")
from scripts import notices

def deb(package, license_):
    version = subprocess.run(["dpkg-query", "-W", "-f=${Version}\t${source:Package}", package],
                             capture_output=True, text=True, check=True).stdout
    version, source = version.split("\t")
    return (f"{package}|{version}|{license_} (its copyright file below)|"
            f"https://launchpad.net/ubuntu/+source/{source or package}/{version}|"
            f"/usr/share/doc/{package}/copyright")

python = Path(glob.glob("/AppDir/usr/python/lib/python3.*/LICENSE.txt")[0])
qt_host = os.environ["QT_HOST_PACKAGES"].split()
components = [
    f"CPython|{sys.version.split()[0]}|PSF-2.0|https://www.python.org/downloads/source/|{python}",
    "Libraries built into CPython (python-build-standalone): OpenSSL, SQLite, libffi, zlib, "
    "bzip2, xz, ncurses, libedit, mpdecimal, expat, Tcl/Tk, libuuid||Apache-2.0, blessing "
    "(public domain), MIT, Zlib, bzip2-1.0.6, 0BSD, X11, BSD-3-Clause, BSD-2-Clause, TCL|"
    "https://gregoryszorc.com/docs/python-build-standalone/main/running.html#licensing|",
    deb("git", "GPL-2.0-only"),
    f"Node.js|{Path('/tmp/notices/node-version').read_text().strip()}|MIT (and the licenses "
    "of what it bundles, in its text)|https://nodejs.org/en/download|/tmp/notices/node-LICENSE",
    # xkbcommon is MIT; xcb and xkbfile are the X11 (MIT) license
    *[deb(package, "MIT" if package.startswith("libxkbcommon") else "X11")
      for package in qt_host],
    "AppImage type2-runtime|20251108|MIT|https://github.com/AppImage/type2-runtime|",
]
site = glob.glob("/AppDir/usr/python/lib/python3.*/site-packages")[0]
args = ["--site", site, "--site", "/AppDir/usr/lib/llama-vulkan",
        "--npm", "/tmp/notices/npm-engine.json", "--npm", "/tmp/notices/npm-web.json",
        "--notices", "THIRD_PARTY_NOTICES.md", "--title", "YuriOS AppImage",
        "--out", "THIRD_PARTY_LICENSES.md"]
for spec in components:
    args += ["--component", spec]
sys.exit(notices.main(args))
PY
# The entry point, the desktop entry and its icon (Yuri's portrait, written by
# the same code the house uses for its menu entry).
COPY packaging/appimage/AppRun /AppDir/AppRun
COPY packaging/appimage/yurios.desktop /AppDir/yurios.desktop
RUN chmod 755 /AppDir/AppRun \
    && cd / && HOME=/tmp/icon-home "$PY" -c "from pathlib import Path; from yurios.launcher import write_icon; write_icon(Path('/AppDir/yurios.png'))" \
    && ln -s yurios.png /AppDir/.DirIcon \
    && desktop-file-validate /AppDir/yurios.desktop

# Smoke-test the AppDir before sealing it: the CLI answers, git and Node run,
# the heavy imports resolve from inside the image, and Kokoro's English
# phonemiser builds without fetching anything (its spaCy model is installed and
# its espeak fallback is the wheel's own).
RUN /AppDir/AppRun --version \
    && /AppDir/usr/bin/git --version \
    && /AppDir/usr/bin/node --version \
    && "$PY" -c "import torch, llama_cpp, kokoro, faster_whisper, sentence_transformers, webview, yurios.world.main; print('imports ok')" \
    && "$PY" - <<'PY'
# The window's X platform plugin finds every bundled library inside the image,
# not on the builder (which has them installed too, and must not be what
# answers). The rest of what Qt links is the desktop's own: GL, X11, fontconfig.
# ldd prints a RUNPATH match as the path it tried, `../` and all, so each one is
# resolved before it is compared.
import os, subprocess
from pathlib import Path

qt = next(Path("/AppDir/usr/python/lib").glob("python3*/site-packages/PySide6/Qt"))
bundled = {lib.name for lib in Path("/AppDir/usr/lib/qt-host").iterdir()}
found = {}
for line in subprocess.run(["ldd", str(qt / "plugins/platforms/libqxcb.so")],
                           capture_output=True, text=True).stdout.splitlines():
    name, _, rest = line.strip().partition(" => ")
    if name in bundled:
        found[name] = rest.split(" (")[0]
found = {name: os.path.realpath(where) for name, where in found.items()}
assert found and all(where.startswith("/AppDir/usr/lib/qt-host/") for where in found.values()), found
assert "libxkbcommon.so.0" in found, found
print("xcb plugin resolves", len(found), "bundled libraries inside the image")
PY
# The GPU llama.cpp is wired in: the program finds its folder, and the builder,
# which has no Vulkan loader, is told exactly that rather than some other failure.
RUN cd / && "$PY" -c "from yurios.app.providers import llama_build as b; d = b.gpu_dir(); assert d is not None, 'no GPU folder'; why = b.probe(d); assert 'no Vulkan loader' in why, why; print('GPU llama.cpp at', d, '-', why)"
# (A heredoc ends its RUN, so the phonemiser's check is a RUN of its own.)
RUN cd / && "$PY" -c "import spacy; assert spacy.util.is_package('en_core_web_sm'); from yurios.desktop.voice.backends.tts_kokoro import ensure_espeak; ensure_espeak(); from misaki import en, espeak; g2p = en.G2P(trf=False, british=False, fallback=espeak.EspeakFallback(british=False)); print('phonemes', g2p('hello there')[0])"

RUN curl -fsSL "${APPIMAGETOOL_URL}" -o /usr/local/bin/appimagetool \
    && echo "${APPIMAGETOOL_SHA256}  /usr/local/bin/appimagetool" | sha256sum -c - \
    && curl -fsSL "${RUNTIME_URL}" -o /tmp/runtime-x86_64 \
    && echo "${RUNTIME_SHA256}  /tmp/runtime-x86_64" | sha256sum -c - \
    && chmod 755 /usr/local/bin/appimagetool
# Some QEMU registrations require zeroes where an AppImage writes its AI
# marker. On a non-x86 builder, unpack the verified tool and run its ordinary
# ELF binaries. Only /AppDir is shipped, with the same pinned x86-64 runtime.
ARG BUILDARCH
RUN if [ "$BUILDARCH" != amd64 ]; then \
      unsquashfs -no-progress -offset "$APPIMAGETOOL_OFFSET" -d /tmp/pack /usr/local/bin/appimagetool \
      && ln -sf /tmp/pack/AppRun /usr/local/bin/appimagetool; \
    fi
RUN version="$("$PY" -c "import json; print(json.load(open('/AppDir/opt/yurios/yurios/_build.json'))['version'])")" \
    && mkdir -p /out \
    && ARCH=x86_64 appimagetool --no-appstream --comp zstd --runtime-file /tmp/runtime-x86_64 \
         /AppDir "/out/YuriOS-${version}-x86_64.AppImage" \
    && cp /AppDir/opt/yurios/THIRD_PARTY_LICENSES.md "/out/YuriOS-${version}-x86_64.licenses.md" \
    && cp /AppDir/opt/yurios/CHANGELOG.md /out/CHANGELOG.md \
    && cd /out && sha256sum "YuriOS-${version}-x86_64.AppImage" > "YuriOS-${version}-x86_64.AppImage.sha256"

FROM scratch AS out
COPY --from=appdir /out/ /
