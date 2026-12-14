# YuriOS in a container — an optional install method beside ./install.sh.
#
#   docker compose up -d                   # builds this, then starts her (compose.yaml)
#   docker compose exec yurios yurios pair --url http://localhost:8768
#
# The code lives in /opt/yurios; the installation — .env, data/ (every character's
# Vault, traces and photos), .yurios/ and the model caches — is the /yurios volume.
# Moving her is copying that volume, the same promise a folder makes natively.
# docs/installation.md has the whole story: the owner token, reaching a model on
# the host, and what does not come along (the native window, the tray, a GPU).
#
# Build args:
#   EXTRAS=voice   the default, as install.sh: ears, voice and turn-taking on CPU.
#                  Pass EXTRAS= for a text-only image (~2 GB smaller), or add more
#                  extras comma-separated (EXTRAS=voice,llm).

# --- the 3D world engine + web frontends (Node >=22.18, SPEC §40.13) ----------
FROM node:22-bookworm-slim@sha256:bb1bfa8eeb0ecbb463fc52f1b689d147b73f53cc57ab6cf0d22eb27504e27070 AS frontend
WORKDIR /src
COPY engine/package.json engine/package-lock.json engine/
COPY engine/packages engine/packages
COPY engine/apps engine/apps
COPY engine/tools engine/tools
COPY engine/tsconfig.json engine/
RUN cd engine && npm ci && npm run build
COPY web/package.json web/package-lock.json web/
RUN cd web && npm ci
COPY web/ web/
RUN cd web && npm run build

# --- the house -----------------------------------------------------------------
# 3.12 is the installer target; requires-python is >=3.11,<3.14.
FROM python:3.12-slim-bookworm@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64
ARG EXTRAS=voice
ARG TORCH_VERSION=2.11.0
ENV DEBIAN_FRONTEND=noninteractive \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PYTHONUNBUFFERED=1

# Node >=22.18 runtime for supervised world-host children (SPEC §40.4, §40.13)
COPY --from=frontend /usr/local/bin/node /usr/local/bin/node
COPY --from=frontend /usr/local/lib/node_modules /usr/local/lib/node_modules
RUN ln -sf /usr/local/lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm \
    && ln -sf /usr/local/lib/node_modules/npm/bin/npx-cli.js /usr/local/bin/npx

# git is her Vault's history; espeak-ng (kokoro's phonemiser) and libsndfile are
# the voice's, the same two install.sh adds.
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates git espeak-ng libsndfile1 \
    && rm -rf /var/lib/apt/lists/*

# Dependencies before the source, so an edit to her code reuses this layer. CPU
# torch first (747 MB, not PyPI's 4.5 GB CUDA build), then the project's
# dependency set held to constraints.txt — the order install.sh uses. A stub
# package stands in for the source so pip can resolve without it.
WORKDIR /opt/yurios
COPY pyproject.toml constraints.txt ./
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install "torch==${TORCH_VERSION}+cpu" "torchaudio==${TORCH_VERSION}+cpu" --index-url https://download.pytorch.org/whl/cpu \
    && mkdir yurios && touch yurios/__init__.py \
    && /opt/venv/bin/pip install -c constraints.txt -e ".${EXTRAS:+[$EXTRAS]}" \
    && rm -rf yurios
ENV PATH=/opt/venv/bin:$PATH

# Editable, as install.sh installs it: the package finds soul-src/, engine/, and
# web/dist/ beside itself.
COPY . .
COPY --from=frontend /src/engine/node_modules engine/node_modules
COPY --from=frontend /src/engine/apps/preview/dist engine/apps/preview/dist
COPY --from=frontend /src/web/dist web/dist
# sed: a checkout made on Windows before .gitattributes pinned LF can still
# carry CRLF, and `exec` then reports the entrypoint as "no such file".
RUN pip install --no-deps -e . \
    && sed -i 's/\r$//' scripts/docker-entrypoint.sh && chmod +x scripts/docker-entrypoint.sh

# The installation. HOST must be every interface inside a container — which port
# that reaches is `docker run -p`'s decision — and a non-loopback bind needs an
# owner token, which the entrypoint makes on first boot. HF_HOME keeps the
# embedder's and the voice's downloaded weights in the volume across rebuilds.
ENV YURIOS_ROOT=/yurios \
    HOST=0.0.0.0 \
    SOUL_SRC=/opt/yurios/soul-src \
    HF_HOME=/yurios/models/huggingface
# web/live2d/vendor/ is the one folder under the code the house writes: a Live2D
# room's first open fetches her runtime and default rig into it (SPEC §6.6).
RUN useradd --create-home --uid 1000 yurios \
    && mkdir /yurios && chown yurios:yurios /yurios \
    && mkdir -p /opt/yurios/web/live2d/vendor \
    && chown yurios:yurios /opt/yurios/web/live2d/vendor
USER yurios
WORKDIR /yurios
VOLUME /yurios
EXPOSE 8768

# Healthy means the server answers. Every route is behind the owner token from
# in here too (HOST=0.0.0.0 puts the boundary on loopback as well), so the 401 a
# tokenless probe gets back is that answer — a dead server raises URLError.
HEALTHCHECK --interval=30s --timeout=5s --start-period=120s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u, urllib.error as e\ntry: u.urlopen('http://127.0.0.1:8768/api/health', timeout=4)\nexcept e.HTTPError: pass"]
ENTRYPOINT ["/opt/yurios/scripts/docker-entrypoint.sh"]
CMD ["yurios", "start", "--foreground"]
