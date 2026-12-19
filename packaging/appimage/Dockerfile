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
ARG COMMIT=unknown
ARG BUILT=unknown
ARG APPIMAGETOOL_URL=https://github.com/AppImage/appimagetool/releases/download/1.9.1/appimagetool-x86_64.AppImage
ARG APPIMAGETOOL_SHA256=ed4ce84f0d9caff66f50bcca6ff6f35aae54ce8135408b3fa33abfc3cb384eb0
# The static type-2 runtime: needs no libfuse2 on the machine that runs her.
ARG RUNTIME_URL=https://github.com/AppImage/type2-runtime/releases/download/20251108/runtime-x86_64
ARG RUNTIME_SHA256=2fca8b443c92510f1483a883f60061ad09b46b978b2631c807cd873a47ec260d
ARG LLAMA_CPU_WHEELS=https://abetlen.github.io/llama-cpp-python/whl/cpu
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
      ca-certificates curl git patchelf file desktop-file-utils \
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
# everything else held to constraints.txt. The GPU (Vulkan) llama.cpp is not in
# the image: it fails to import on a machine without a Vulkan loader.
WORKDIR /src
COPY pyproject.toml constraints.txt ./
RUN printf 'torch==%s+cpu\ntorchaudio==%s+cpu\n' "${TORCH_VERSION}" "${TORCHAUDIO_VERSION}" > /tmp/torch-cpu.txt \
    && uv pip install --python "$PY" -r /tmp/torch-cpu.txt \
      --index-url https://download.pytorch.org/whl/cpu \
    && uv pip install --python "$PY" --no-deps --only-binary llama-cpp-python \
      --index-url "${LLAMA_CPU_WHEELS}" \
      "llama-cpp-python==$(sed -n 's/^llama-cpp-python==//p' constraints.txt)" \
    && uv pip install --python "$PY" -c constraints.txt -c /tmp/torch-cpu.txt -r pyproject.toml \
      --extra voice --extra llm \
    && "$PY" -c "import importlib.metadata as m, torch; assert torch.__version__ == '${TORCH_VERSION}+cpu' and torch.version.cuda is None, torch.__version__; gpu = sorted(d.metadata['Name'] for d in m.distributions() if d.metadata['Name'].startswith(('nvidia-', 'cuda-', 'triton'))); assert not gpu, gpu" \
    && rm /tmp/torch-cpu.txt \
    && curl -fsSL "${SPACY_MODEL_URL}" -o "/tmp/${SPACY_MODEL_URL##*/}" \
    && echo "${SPACY_MODEL_SHA256}  /tmp/${SPACY_MODEL_URL##*/}" | sha256sum -c - \
    && uv pip install --python "$PY" --no-deps "/tmp/${SPACY_MODEL_URL##*/}" \
    && rm "/tmp/${SPACY_MODEL_URL##*/}"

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

COPY --from=frontend /usr/local/bin/node /AppDir/usr/bin/node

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
         "built": os.environ.get("BUILT", "unknown"), "target": "linux-x86_64-appimage"}
(program / "yurios" / "_build.json").write_text(json.dumps(build, indent=2) + "\n")
print(json.dumps(build))
PY
# The entry point, the desktop entry and her icon (the tray's ◇, drawn by the
# same code the house uses for its menu entry).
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
    && "$PY" -c "import torch, llama_cpp, kokoro, faster_whisper, sentence_transformers, yurios.world.main; print('imports ok')" \
    && cd / && "$PY" -c "import spacy; assert spacy.util.is_package('en_core_web_sm'); from yurios.desktop.voice.backends.tts_kokoro import ensure_espeak; ensure_espeak(); from misaki import en, espeak; g2p = en.G2P(trf=False, british=False, fallback=espeak.EspeakFallback(british=False)); print('phonemes', g2p('hello there')[0])"

RUN curl -fsSL "${APPIMAGETOOL_URL}" -o /usr/local/bin/appimagetool \
    && echo "${APPIMAGETOOL_SHA256}  /usr/local/bin/appimagetool" | sha256sum -c - \
    && curl -fsSL "${RUNTIME_URL}" -o /tmp/runtime-x86_64 \
    && echo "${RUNTIME_SHA256}  /tmp/runtime-x86_64" | sha256sum -c - \
    && chmod 755 /usr/local/bin/appimagetool
RUN version="$("$PY" -c "import json; print(json.load(open('/AppDir/opt/yurios/yurios/_build.json'))['version'])")" \
    && mkdir -p /out \
    && ARCH=x86_64 appimagetool --no-appstream --comp zstd --runtime-file /tmp/runtime-x86_64 \
         /AppDir "/out/YuriOS-${version}-x86_64.AppImage" \
    && cd /out && sha256sum "YuriOS-${version}-x86_64.AppImage" > "YuriOS-${version}-x86_64.AppImage.sha256"

FROM scratch AS out
COPY --from=appdir /out/ /
