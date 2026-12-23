#!/bin/sh
# The container's first-boot setup (Dockerfile), then whatever CMD says.
#
# A container binds every interface (HOST=0.0.0.0), and a non-loopback bind
# refuses to boot without an owner token (SPEC §11.1). Seed it privately.
# Docker retains stdout and stderr, so only an explicit exec should run pair.
set -eu
umask 077

ROOT="${YURIOS_ROOT:-/yurios}"
cd "$ROOT"

# Upsert KEY=value in the .env being built.
set_default() {
    if grep -q "^$1=" .env.new; then
        sed -i.bak "s#^$1=.*#$1=$2#" .env.new   # with a suffix, BSD sed takes it too
        rm .env.new.bak
    else
        printf '%s=%s\n' "$1" "$2" >> .env.new
    fi
}

if [ ! -f .env ]; then
    # Built aside and moved into place, so a boot that dies half way leaves no
    # .env at all and the next one starts over, rather than one that skips this.
    install -m 600 /opt/yurios/.env.example .env.new   # it is about to hold the token
    # localhost is this container, so the defaults would never find a model
    # server on the host. Point them at it instead (compose maps the name) —
    # before the first boot, which seeds the default connection profile from
    # these. Only on creation: after that the values are yours.
    set_default LMSTUDIO_BASE_URL http://host.docker.internal:1234/v1
    set_default OLLAMA_BASE_URL http://host.docker.internal:11434
    mv .env.new .env
    echo "Created $ROOT/.env from .env.example (LM Studio and Ollama: host.docker.internal)"
fi

if [ -z "${OWNER_TOKEN:-}" ]; then
    unset OWNER_TOKEN  # An empty override would mask the value in the volume.
    python -I - <<'PY'
from pathlib import Path
from dotenv import dotenv_values, set_key

# Match the case-insensitive settings reader, including older volumes.
settings = {key.upper(): value for key, value in dotenv_values(".env").items()}
if not settings.get("OWNER_TOKEN"):
    from yurios.security import generate_owner_token

    Path(".env").chmod(0o600)
    set_key(".env", "OWNER_TOKEN", generate_owner_token(), quote_mode="never")
    print("Owner token saved. To pair in a private terminal, run:")
    print("""  docker compose exec yurios sh -c 'yurios pair --url "${YURIOS_URL:-http://localhost:8768}"'""")
PY
fi

exec "$@"
