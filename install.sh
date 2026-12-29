#!/usr/bin/env bash
set -Eeuo pipefail
# The PATH of the shell that ran us, before install_uv adds ~/.local/bin to ours.
# That shell is where the user types `yurios` next, and it never sees our exports.
LAUNCH_PATH="$PATH"

PYTHON_VERSION="3.12"
NVM_VERSION="v0.40.3"
NVM_INSTALL_SHA256="2d8359a64a3cb07c02389ad88ceecd43f2fa469c06104f92f98df5b6f315275f"
UV_VERSION="0.13.15"
UV_INSTALL_SHA256="5a0906a450d34d1fe2a5436538ca85129d0bd906a358aad064e0a4936ea4c277"
BREW_INSTALL_REV="6096e4c85b4908be92dafd6e9a49633622a0003e"
BREW_INSTALL_SHA256="1a3e980f037257256f665a6dd3a67091d6f760e62459ea73c1bbd2e454c6530b"
NODE_VERSION="22"
INSTALL_DESKTOP=false
# Her desktop window (SPEC §6.5) is offered rather than assumed: --desktop/
# --no-desktop answer it up front, otherwise select_desktop asks once.
DESKTOP_EXPLICIT=false
SKIP_SYSTEM=false
# The default install includes the local embeddings, voice stack, and Diffusers camera.
# A fresh checkout deliberately starts with no LLM or camera selected; the first web
# load or `yurios configure` asks for them, so installation never makes an unchosen
# model connection or downloads a checkpoint.
# (faster_whisper ears, kokoro voice, silero turn-taking). torch's build is the one
# choice the script asks about when it can: the CPU-only wheel (~750 MB) keeps the
# install lean; embeddings and the default voice are CPU-friendly. The CUDA pair (~4.5 GB) is what
# makes local selfies (SELFIE_BACKEND=diffusers) and GPU voice fast.
# Unattended runs keep the CPU default. During an interactive install, a working
# NVIDIA driver makes CUDA the preselected choice. --thin omits voice and local-camera
# packages but retains the local sentence-transformer embedder.
INSTALL_VOICE=true
INSTALL_THIN=false
# On by default so fresh installs resolve against the tested constraints.txt pin
# set (MED-17); pass --latest to resolve unconstrained upstream versions instead.
# It constrains only the versions of packages that get installed anyway; the
# torch build stays wherever install_torch put it (constraints.txt says nothing about
# torch, on purpose — see scripts/pin_deps.sh).
USE_PINS=true
INSTALL_GPU_VOICE=false
INSTALL_FORGE_LOCAL=true
INSTALL_FORGE_KREA2=false
FORGE_LOCAL_EXPLICIT=false
# Which torch build to install: cpu (the historic default — cheap, and the
# default voice is CPU-only) or cuda (fast local selfies via SELFIE_BACKEND=
# diffusers, GPU voice). Empty = not chosen yet: the script asks when it can,
# and falls back to cpu when nobody is there to answer (pipes, CI, dry runs).
TORCH_CHOICE=""
TORCH_EXPLICIT=false
VOICE_EXPLICIT=false
PRINT_EXTRAS=false
# Web search (§7.7) is the one capability whose dependency is a *service* rather
# than a pip extra: she talks to a SearXNG instance you run, so nothing about it
# is settled by installing Python packages. Empty = not chosen yet; the script
# asks when a terminal is attached and otherwise leaves it off, because standing
# up a container is not something to do to somebody who isn't watching.
WEB_SEARCH=""
WEB_SEARCH_EXPLICIT=false
# The tray host is a change to the user's DESKTOP, not to this project, and it
# needs a logout to take effect. Off unless asked for, in both directions:
# --tray/--no-tray answer it up front, otherwise select_tray asks once.
INSTALL_TRAY=false
TRAY_EXPLICIT=false
# Declined is not the same as never-asked. On KDE/XFCE/Cinnamon there is
# already a tray host, so the question never comes up and her icon should
# stay on; only an actual "no" turns TRAY_ENABLED off in .env.
TRAY_DECLINED=false
WEB_SEARCH_READY=false
WEB_SEARCH_PROBLEM=""        # why it is off although it was asked for
WEB_SEARCH_URL=""            # the instance .env already names, on a rerun
INSTALL_COLIMA=false
SEARXNG_PORT=8080
# WSL only: bridge WSL to an LM Studio server on Windows. That can mean a UAC
# prompt and a Windows portproxy + firewall rule, so it is only done for an
# install that will use LM Studio. Empty = not chosen yet: if .env already
# routes a model to lm_studio/ that answers it, otherwise select_lmstudio_bridge
# asks when a terminal is attached. On a fresh install no model is chosen yet,
# and neither the first-run page nor `yurios configure` can save an LM Studio
# model it can't reach, so the question is the only way to learn about this
# setup in time.
LMSTUDIO_BRIDGE=""

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

usage() {
    cat <<'EOF'
Usage: ./install.sh [options]

Set up YuriOS on WSL, native Linux, or macOS.

With no options this installs YuriOS's body, local memory, MCP tools, and real
voice — faster-whisper ears, the kokoro voice, silero turn-taking — plus the
local Diffusers camera runtime. It starts as a background daemon with no LLM or
camera selected. Open the dashboard from the tray and the first page asks for her
model — YuriCore, the model made for YuriOS, is one click there, with the quant
this machine's GPU should run marked (or run `yurios configure`). A
detected working NVIDIA driver preselects CUDA; otherwise the CPU-only torch
wheel is used. Nothing needs a cloud key.

Options:
  --thin         Base runtime without the voice or local-camera stacks: body, brain,
                  local memory, tools, and text chat. Those seams fall back to fakes
                  and say so on startup; rerun without --thin to add them later
  --voice        The local voice stack — already the default, kept so a rerun
                 can name it explicitly
  --forge-local  The local camera (diffusers), already installed by default; kept so
                  a rerun can name it explicitly. Wants the GPU torch build to be fast
  --forge-krea2  The same camera for a Krea 2 checkpoint (INT4, via
                 comfy-kitchen). Also needs Hugging Face access to the
                 gated krea/Krea-2-Raw for its text encoder + VAE
  --gpu-voice    Also install qwen-tts, the designed voice — needs a CUDA GPU
                 (selects the GPU torch build, since that one really uses it)
  --cpu-torch    Install the CPU-only torch + torchaudio wheels (~750 MB):
                 voice and embeddings run fine on CPU, but local selfies crawl
  --cuda-torch   Install PyPI's matched CUDA torch + torchaudio pair (~4.5 GB):
                 fast local selfies and GPU voice. Needs an NVIDIA GPU
  --web-search   Give her the web: web_search / read_page / research, backed by
                 a SearXNG container this script pulls, configures and starts.
                 Needs Docker, which it offers to install on a Mac. Everything
                 she reads is shelved as knowledge
  --no-web-search  Turn web search off, or leave it off (what a first unattended
                 run does; a rerun keeps web search that is already on)
  --tray         Install the GNOME tray host (a shell extension, needs sudo
                 and a logout). Off unless asked for; on a desktop that
                 already hosts a tray this is unnecessary and never offered
  --no-tray      Never offer it, and turn her tray icon off in .env
  --lmstudio-bridge  WSL only: connect WSL to LM Studio running on Windows,
                 through a portproxy and firewall rule if it has to (one UAC
                 prompt). Asked when a terminal is attached, yes by default:
                 on Windows, LM Studio is the recommended way to run her model
  --no-lmstudio-bridge  Never offer it
  --desktop      The desktop window: her in a frameless, transparent window of
                 her own, opened from the tray or her switchboard tile
                 (pywebview + Qt, ~700 MB). Asked when a terminal is attached
                 on a machine with a screen, yes by default
  --no-desktop   Never offer it
  --pinned       Install against constraints.txt (the default) — the exact versions
                 this project was last known to work with. Your torch build stays
                 your choice either way; regenerate with ./scripts/pin_deps.sh
  --latest       Resolve unconstrained latest package versions instead of constraints.txt
  --print-extras Print the extras the other flags resolve to and exit — a dry run
                 that touches nothing (the test suite uses it)
  --skip-system  Do not install system packages (git, curl, and — unless --thin
                 — espeak-ng and libsndfile, which the voice needs; plus the
                 GNOME tray host, on a GNOME desktop that has none)
  -h, --help     Show this help

On Linux/WSL with a terminal attached, the installer asks which Torch build to
install because local embeddings always need it. A detected working NVIDIA driver
preselects CUDA; otherwise, piped or unattended runs keep the CPU default.

Everything is additive and re-runnable: install --thin now, rerun without it later.
`yurios doctor` reports what your .env selects vs what's installed.
EOF
}

log() {
    printf '\n==> %s\n' "$*"
}

fail() {
    printf 'Error: %s\n' "$*" >&2
    exit 1
}

fetch_verified_script() {
    # Download a remote installer script and verify its SHA-256 before executing it (MED-16).
    local url="$1" expected="$2" dest="$3" actual=""
    curl -fsSL "$url" -o "$dest" || fail "failed to download $url"
    if command -v sha256sum >/dev/null 2>&1; then
        actual="$(sha256sum "$dest" | awk '{print $1}')"
    elif command -v shasum >/dev/null 2>&1; then
        actual="$(shasum -a 256 "$dest" | awk '{print $1}')"
    else
        rm -f "$dest"
        fail "sha256sum or shasum is required to verify $url"
    fi
    if [ "$actual" != "$expected" ]; then
        rm -f "$dest"
        fail "SHA-256 mismatch for $url (expected $expected, got $actual)"
    fi
}

for arg in "$@"; do
    case "$arg" in
        --desktop) INSTALL_DESKTOP=true; DESKTOP_EXPLICIT=true ;;
        --no-desktop) INSTALL_DESKTOP=false; DESKTOP_EXPLICIT=true ;;
        --voice) INSTALL_VOICE=true; VOICE_EXPLICIT=true ;;
        --thin|--no-voice) INSTALL_THIN=true ;;
        --forge-local) INSTALL_FORGE_LOCAL=true; FORGE_LOCAL_EXPLICIT=true ;;
        --forge-krea2) INSTALL_FORGE_KREA2=true ;;
        --gpu-voice) INSTALL_GPU_VOICE=true; INSTALL_VOICE=true
                     TORCH_CHOICE="cuda"; TORCH_EXPLICIT=true ;;
        --web-search) WEB_SEARCH=true; WEB_SEARCH_EXPLICIT=true ;;
        --no-web-search) WEB_SEARCH=false; WEB_SEARCH_EXPLICIT=true ;;
        --tray) INSTALL_TRAY=true; TRAY_EXPLICIT=true ;;
        --no-tray) INSTALL_TRAY=false; TRAY_EXPLICIT=true; TRAY_DECLINED=true ;;
        --lmstudio-bridge) LMSTUDIO_BRIDGE=true ;;
        --no-lmstudio-bridge) LMSTUDIO_BRIDGE=false ;;
        --cpu-torch) TORCH_CHOICE="cpu"; TORCH_EXPLICIT=true ;;
        --cuda-torch) TORCH_CHOICE="cuda"; TORCH_EXPLICIT=true ;;
        --pinned) USE_PINS=true ;;
        --latest) USE_PINS=false ;;
        --print-extras) PRINT_EXTRAS=true ;;
        --skip-system) SKIP_SYSTEM=true ;;
        -h|--help) usage; exit 0 ;;
        *) fail "unknown option: $arg" ;;
    esac
done

# --thin is the opposite of the default, so asking for both is a contradiction worth
# saying out loud rather than resolving by argument order. --thin drops the default
# local camera too, while an explicit --forge-local/--forge-krea2 remains contradictory.
if [ "$INSTALL_THIN" = true ]; then
    if [ "$VOICE_EXPLICIT" = true ] || [ "$INSTALL_GPU_VOICE" = true ]; then
        fail "--thin cannot be combined with --voice or --gpu-voice; --thin is the no-voice install"
    fi
    if [ "$FORGE_LOCAL_EXPLICIT" = true ] || [ "$INSTALL_FORGE_KREA2" = true ]; then
        fail "--thin cannot be combined with --forge-local/--forge-krea2; --thin omits optional local backends"
    fi
    INSTALL_VOICE=false
    INSTALL_FORGE_LOCAL=false
fi

# One extra per backend (pyproject.toml), so the install cost tracks what the user
# actually asked for rather than the union of every backend that exists. Resolved here,
# up front, because it depends on nothing but the flags — which lets --print-extras be
# a real dry run (tests/test_doctor.py pins the default against .env.example with it).
EXTRAS="test,llm"
if [ "$INSTALL_VOICE" = true ]; then
    EXTRAS="$EXTRAS,voice"
fi
if [ "$INSTALL_GPU_VOICE" = true ]; then
    EXTRAS="$EXTRAS,tts-qwen"
fi
if [ "$INSTALL_FORGE_LOCAL" = true ]; then
    EXTRAS="$EXTRAS,forge-local"
fi
if [ "$INSTALL_FORGE_KREA2" = true ]; then
    EXTRAS="$EXTRAS,forge-krea2"
fi
if [ "$INSTALL_DESKTOP" = true ]; then
    EXTRAS="$EXTRAS,desktop"
fi

if [ "$PRINT_EXTRAS" = true ]; then
    printf '%s\n' "$EXTRAS"
    exit 0
fi

VENV_DIR="$ROOT_DIR/.venv"
case "$(uname -s)" in
    Darwin)
        PLATFORM="macos"
        ;;
    Linux)
        if [ -r /proc/sys/kernel/osrelease ] && grep -qi microsoft /proc/sys/kernel/osrelease; then
            PLATFORM="wsl"
        else
            PLATFORM="linux"
        fi
        ;;
    MINGW*|MSYS*|CYGWIN*)
        # Git Bash on Windows. Often Windows opened it for us (PowerShell's
        # `./install.sh` follows the .sh file association) in a window that
        # closes the moment we exit, so say it and then start the Windows
        # installer in a window of its own: install.bat checks for WSL, offers
        # to install it, and runs this script in there.
        printf '\nYuriOS runs on Linux. On Windows it installs into WSL, and install.bat\n' >&2
        printf 'sets that up: double-click install.bat, or run  .\\install.bat  in PowerShell.\n' >&2
        if command -v cmd.exe >/dev/null 2>&1 && [ -f "$ROOT_DIR/install.bat" ]; then
            printf '\nStarting install.bat in a new window...\n' >&2
            cmd.exe //c start "YuriOS installer" "$(cygpath -w "$ROOT_DIR/install.bat")" "$@"
            sleep 2
        fi
        exit 1
        ;;
    *) fail "unsupported operating system: $(uname -s)" ;;
esac

cd "$ROOT_DIR"
log "Detected $PLATFORM"

ENV_CREATED=false

prepare_local_state() {
    umask 077
    if [ ! -f .env ]; then
        ENV_CREATED=true
    fi
    "$PYTHON" -I -m yurios.private_state
    if [ "$ENV_CREATED" = true ]; then
        log "Created private .env from .env.example"
    else
        log "Keeping existing .env settings"
    fi
}

configure_voice() {
    # Keep .env and the install in agreement in both directions. .env.example selects
    # her real voice and the default install provides it, so the only gap to close is
    # --thin: left alone, those three seams would fall back to fakes and warn on every
    # boot. Same rule as configure_embeddings — only ever rewrite a .env this run
    # created, and keep each line's trailing comment ([^#]* stops at the hash).
    if [ "$INSTALL_VOICE" = true ]; then
        if [ "$ENV_CREATED" != true ] && grep -q '^STT_BACKEND=fake' .env 2>/dev/null; then
            log "Your .env still selects the voice fakes — set STT_BACKEND=faster_whisper, TTS_BACKEND=kokoro, VAD_BACKEND=silero to use the voice this run installed"
        fi
        return 0
    fi
    [ "$ENV_CREATED" = true ] || return 0
    log "Thin install: pointing .env at the voice fakes — rerun ./install.sh without --thin for her real ears and voice"
    sed -i.bak \
        -e 's|^STT_BACKEND=[^#]*|STT_BACKEND=fake                 |' \
        -e 's|^TTS_BACKEND=[^#]*|TTS_BACKEND=fake                 |' \
        -e 's|^VAD_BACKEND=[^#]*|VAD_BACKEND=fake                 |' .env
    rm -f .env.bak
}

configure_wsl_lmstudio() {
    [ "$PLATFORM" = "wsl" ] || return 0

    # Everything here serves one setup — an lm_studio/ model served by LM Studio
    # on the Windows side — and most installs are not that one: OpenRouter, Ollama
    # inside WSL, a gguf/ model, or (on a fresh install) no model chosen yet. So
    # nothing in this function may end the installer: every way it can go wrong
    # logs and returns. The UAC prompt only appears when the bridge was asked
    # for (--lmstudio-bridge, or yes to select_lmstudio_bridge) or .env already
    # routes a model to LM Studio.
    local default_url="http://localhost:1234/v1"
    local current_line current_url gateway="" interface="" subnet="" target_url
    local want_bridge="$LMSTUDIO_BRIDGE"
    # Advice for wherever the bridge can't be built. LM Studio's own network
    # serving needs no UAC, and a rerun finds it on the gateway. Editing .env by
    # hand is the other way out: `yurios configure` and the dashboard both refuse
    # an LM Studio address they can't reach.
    local fallback="turn on \"Serve on Local Network\" in LM Studio's server settings and rerun ./install.sh, or put an address WSL can reach in LMSTUDIO_BASE_URL in .env"
    # `|| true`: .env.example doesn't carry the key, and under `set -e` a grep
    # that finds nothing ends the installer here, silently, before the Vault is
    # seeded or the web app built. An absent key means the default.
    current_line="$(grep '^LMSTUDIO_BASE_URL=' .env 2>/dev/null || true)"
    current_line="${current_line%$'\r'}"     # an .env saved by a Windows editor
    current_url="$(printf '%s' "${current_line#*=}" | cut -d' ' -f1)"
    current_url="${current_url:-$default_url}"
    # An explicit --lmstudio-bridge rebuilds even over a URL without the marker.
    # `yurios configure` rewrites the line without it, and the gateway a bridge
    # listens on can change when Windows restarts.
    if [ "$current_url" != "$default_url" ] \
        && [[ "$current_line" != *"# managed by install.sh for WSL" ]] \
        && [ "$LMSTUDIO_BRIDGE" != true ]; then
        log "Keeping your LMSTUDIO_BASE_URL as-is"
        return 0
    fi
    if [ -z "$want_bridge" ]; then
        want_bridge=false
        grep -Eq '^(CHAT|UTILITY)_MODEL=lm_studio/' .env 2>/dev/null && want_bridge=true
    fi

    # Mirrored-network WSL can reach Windows localhost directly, so keep the
    # portable default when it already works.
    if curl -fsS --connect-timeout 1 "$default_url/models" >/dev/null 2>&1; then
        return 0
    fi

    # `|| true` for the same reason as the grep: `read` at end of input returns
    # non-zero, and mirrored networking can leave either route empty.
    read -r _ _ gateway _ interface _ < <(ip -4 route show default 2>/dev/null | sed -n '1p') || true
    read -r subnet _ < <(ip -4 route show dev "$interface" proto kernel scope link 2>/dev/null | sed -n '1p') || true
    if [[ ! "$gateway" =~ ^[0-9]+(\.[0-9]+){3}$ ]] \
        || [[ ! "$subnet" =~ ^[0-9]+(\.[0-9]+){3}/[0-9]+$ ]]; then
        [ "$want_bridge" = true ] \
            && log "Could not detect the Windows host address, so WSL can't be bridged to LM Studio; put an address WSL can reach in LMSTUDIO_BASE_URL in .env"
        return 0
    fi

    # LM Studio may already listen on the Windows-facing adapter. Prefer that
    # over changing the host when it is reachable.
    if curl -fsS --connect-timeout 1 "http://$gateway:1234/v1/models" >/dev/null 2>&1; then
        target_url="http://$gateway:1234/v1"
    elif [ "$want_bridge" != true ]; then
        # Nobody was asked (an unattended run with no lm_studio/ model). One
        # line, so a WSL user who picks LM Studio later knows where the bridge is.
        [ -z "$LMSTUDIO_BRIDGE" ] \
            && log "LM Studio on Windows isn't reachable from WSL; if she'll use it, rerun ./install.sh --lmstudio-bridge"
        return 0
    elif ! command -v powershell.exe >/dev/null 2>&1; then
        log "powershell.exe isn't reachable from WSL (is interop off?), so the LM Studio bridge can't be built; $fallback"
        return 0
    else
        log "Configuring the Windows LM Studio bridge (approve the UAC prompt)"
        # Windows 10 cannot route WSL back to a localhost-only server. A scoped
        # portproxy preserves LM Studio's safe loopback bind and exposes only its
        # API port to this WSL subnet. Both addresses are discovered, never fixed.
        if ! powershell.exe -NoProfile -NonInteractive -Command \
            "\$p = Start-Process powershell.exe -Verb RunAs -ArgumentList '-NoProfile -NonInteractive -Command \"netsh interface portproxy delete v4tov4 listenaddress=$gateway listenport=1235; netsh interface portproxy add v4tov4 listenaddress=$gateway listenport=1235 connectaddress=127.0.0.1 connectport=1234; Remove-NetFirewallRule -DisplayName YuriOS-LMStudio-WSL -ErrorAction SilentlyContinue; New-NetFirewallRule -DisplayName YuriOS-LMStudio-WSL -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $gateway -LocalPort 1235 -RemoteAddress $subnet -Profile Any\"' -Wait -PassThru; exit \$p.ExitCode"; then
            log "Windows declined the LM Studio bridge; rerun ./install.sh --lmstudio-bridge and approve its UAC prompt, or $fallback"
            return 0
        fi
        target_url="http://$gateway:1235/v1"
    fi

    log "Pointing WSL at LM Studio through $target_url"
    set_env_value LMSTUDIO_BASE_URL "$target_url # managed by install.sh for WSL"
}

select_torch_build() {
    # Ask which torch build to install — but only when all of these hold:
    # the always-installed local embedder or another torch consumer needs it, the
    # platform has two real builds to choose between (macOS wheels are CPU-only),
    # no flag settled it, and someone is actually there to answer. Anything less
    # and the CPU default stands — unattended runs must never block on a prompt.
    [ "$TORCH_EXPLICIT" = false ] || return 0
    { [ "$PLATFORM" = "linux" ] || [ "$PLATFORM" = "wsl" ]; } || return 0
    [ -t 0 ] || return 0

    local default_choice="cpu" gpu_note=""
    if command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1; then
        gpu_note=" (NVIDIA GPU detected: $(nvidia-smi -L | head -1 | cut -d: -f2- | sed 's/^ //'))"
        default_choice="cuda"
    fi
    printf '\n==> Which torch build?%s\n' "$gpu_note" >&2
    printf '    Torch runs her voice, memory embeddings and local selfies. Her language\n' >&2
    printf '    model is separate, and this choice does not change it: ' >&2
    if [ "$PLATFORM" = "wsl" ]; then
        printf 'on Windows, LM\n    Studio runs it on the GPU (asked next).\n' >&2
    elif [ -n "$gpu_note" ]; then
        printf 'a GPU build of\n    llama.cpp is installed for it either way.\n' >&2
    elif amd_gpu; then
        printf 'with an AMD GPU,\n    LM Studio runs it there (the closing lines say how).\n' >&2
    else
        printf 'it runs on the CPU.\n' >&2
    fi
    printf '    [1] CPU  (~750 MB)  — voice and embeddings run fine on CPU; local\n' >&2
    printf '        selfies (SELFIE_BACKEND=diffusers) will crawl\n' >&2
    printf '    [2] CUDA (~4.5 GB)  — fast local selfies and GPU voice, on your NVIDIA GPU\n' >&2
    local answer=""
    local default_number=1
    [ "$default_choice" = "cuda" ] && default_number=2
    read -r -p "    Choose [1/2] (default $default_number): " answer || true
    case "$answer" in
        2|cuda|gpu|CUDA|GPU) TORCH_CHOICE="cuda" ;;
        1|cpu|CPU) TORCH_CHOICE="cpu" ;;
        *) TORCH_CHOICE="$default_choice" ;;
    esac
    log "torch build: $TORCH_CHOICE"
}

has_container_runtime() {
    command -v docker >/dev/null 2>&1 || command -v podman >/dev/null 2>&1
}

can_install_docker() {
    # On a Mac, Homebrew has all of it and it needs no sudo and no account. On
    # Linux it is a root daemon and a group membership: the user's to set up.
    [ "$PLATFORM" = "macos" ] && [ "$SKIP_SYSTEM" = false ] && command -v brew >/dev/null 2>&1
}

select_docker() {
    # Web search was asked for, by the question or by --web-search, on a Mac with
    # no Docker. Offered here, up front, because the setup itself runs last: said
    # only there, "Docker is not usable" scrolls past in the middle of an install
    # that then ends by telling you to run the command you just ran.
    [ "$WEB_SEARCH" = true ] || return 0
    has_container_runtime && return 0
    can_install_docker && [ -t 0 ] || return 0
    printf '\n==> Install Docker for her search instance?\n' >&2
    printf '    Web search runs in a container, and this Mac has nothing to run one.\n' >&2
    printf '    Homebrew can install Colima and the docker command: free, no account,\n' >&2
    printf '    no window. It runs a small Linux VM that takes 2 GB of memory while\n' >&2
    printf '    it is on. If you would rather use Docker Desktop or OrbStack, say no,\n' >&2
    printf '    install and open it, then run ./install.sh --web-search\n' >&2
    local answer=""
    read -r -p "    Install Colima and docker? [Y/n]: " answer || true
    case "$answer" in
        n|N|no|NO|No) INSTALL_COLIMA=false ;;
        *) INSTALL_COLIMA=true ;;
    esac
    log "install Docker (Colima): $INSTALL_COLIMA"
}

select_web_search() {
    # Ask whether she should be able to search the web. Unlike the torch
    # question this one has a real cost on the other side of "yes" — a container
    # image to pull and a service that then runs on this machine — so it is
    # asked plainly, with what's needed said up front rather than discovered
    # halfway through. No terminal, no flag: it stays off. Standing up a service
    # for somebody who isn't there to see it is not a reasonable default.
    [ "$WEB_SEARCH_EXPLICIT" = false ] || return 0
    # A rerun over a house that already searches keeps it, and doesn't ask: the
    # answer is in .env, and Enter at a [y/N] would have switched it off.
    if grep -q '^SEARCH_BACKEND=searxng' .env 2>/dev/null; then
        WEB_SEARCH=keep
        WEB_SEARCH_URL="$(sed -n 's/^SEARXNG_URL=//p' .env | tail -1)"
        log "web search: already on, keeping it (--no-web-search turns it off)"
        return 0
    fi
    if [ ! -t 0 ]; then
        WEB_SEARCH=false
        return 0
    fi

    local docker_note="Docker is installed"
    if ! has_container_runtime; then
        docker_note="Docker is NOT installed — you'd need to install it first"
        can_install_docker && docker_note="Docker is not installed — say yes and this script offers to install it"
    elif ! docker info >/dev/null 2>&1 && ! podman info >/dev/null 2>&1; then
        docker_note="Docker is installed but not usable (daemon stopped, or you're not in the docker group)"
    fi

    printf '\n==> Should she be able to search the web?\n' >&2
    printf '    With it she gets three more hands: search the web, read a page you\n' >&2
    printf '    link her, and go research a topic in the background. Everything she\n' >&2
    printf '    reads is kept as knowledge she can cite later, not just for one reply.\n' >&2
    printf '\n' >&2
    printf '    What it needs:\n' >&2
    printf '      · Docker — %s\n' "$docker_note" >&2
    printf '      · a SearXNG container (~500 MB image), pulled and configured here\n' >&2
    printf '      · it then runs on port %s and starts with `yurios start`\n' "$SEARXNG_PORT" >&2
    printf '    Searches go to your own instance, so no account and no third party\n' >&2
    printf '    sees what she looked up. Say no and she simply has no web hands;\n' >&2
    printf '    rerun this script with --web-search whenever you change your mind.\n' >&2
    local answer=""
    read -r -p "    Set up web search? [y/N]: " answer || true
    case "$answer" in
        y|Y|yes|YES|Yes) WEB_SEARCH=true ;;
        *) WEB_SEARCH=false ;;
    esac
    log "web search: $WEB_SEARCH"
}

select_lmstudio_bridge() {
    # WSL only, and only when nothing has answered it yet: the flag, or an .env
    # that already routes a model to LM Studio. Asked up front with the other
    # questions. configure_wsl_lmstudio acts on the answer much later, and on a
    # fresh install it has no model choice to go on.
    [ "$PLATFORM" = "wsl" ] && [ -z "$LMSTUDIO_BRIDGE" ] || return 0
    grep -Eq '^(CHAT|UTILITY)_MODEL=lm_studio/' .env 2>/dev/null && return 0
    [ -t 0 ] || return 0            # unattended: configure_wsl_lmstudio says how

    # Recommended, so yes is the default: LM Studio runs on Windows itself and
    # uses the card, where a gguf/ model loaded inside WSL runs on the processor
    # (install_llama_cpp takes the CPU build here).
    printf '\n==> Run her model in LM Studio on Windows? (recommended)\n' >&2
    printf '    On Windows, LM Studio is the best way to run her model: it uses your\n' >&2
    printf '    GPU, while a model loaded inside WSL runs on the processor, slowly.\n' >&2
    printf '    WSL cannot always reach a server on the Windows side. If LM Studio\n' >&2
    printf '    only listens on localhost, the installer connects the two with a\n' >&2
    printf '    Windows port forward and firewall rule, which asks for one UAC\n' >&2
    printf '    approval. Say no for OpenRouter or Ollama; rerun with\n' >&2
    printf '    --lmstudio-bridge whenever you change your mind.\n' >&2
    local answer=""
    read -r -p "    Connect WSL to LM Studio on Windows? [Y/n]: " answer || true
    case "$answer" in
        n|N|no|NO|No) LMSTUDIO_BRIDGE=false ;;
        *) LMSTUDIO_BRIDGE=true ;;
    esac
    log "LM Studio bridge: $LMSTUDIO_BRIDGE"
}

install_docker() {
    # `colima start` in the foreground: the first one downloads its VM image, and
    # returns once `docker info` answers. Later starts are `yurios start`'s
    # (yurios/searxng.py `wake_runtime`), so nothing is added to login.
    log "Installing Docker (Colima) with Homebrew"
    brew install colima docker && colima start
}

web_search_off() {
    # Asked for and not set up. Not fatal — an install that dies here would cost
    # the user everything else that already worked, over an optional capability —
    # but the closing message repeats the reason, where it will be read.
    WEB_SEARCH_PROBLEM="$1"
    WEB_SEARCH=false
    printf '%s\nLeaving SEARCH_BACKEND=off for now — everything else is unaffected.\n' "$1" >&2
    set_env_value SEARCH_BACKEND off
}

setup_web_search() {
    # Runs after the venv exists, because the container arguments and the
    # settings template live in yurios/searxng.py — one source of truth, called
    # from here rather than copied into bash.
    [ "$WEB_SEARCH" != keep ] || return 0
    if [ "$WEB_SEARCH" != true ]; then
        set_env_value SEARCH_BACKEND off
        return 0
    fi

    log "Setting up her search instance (SearXNG)"
    if [ "$INSTALL_COLIMA" = true ] && ! install_docker; then
        web_search_off "Homebrew could not install or start Colima; its own message is above."
        return 0
    fi
    if ! "$PYTHON" -m yurios.searxng check; then
        if ! has_container_runtime; then
            web_search_off "Docker is not installed. Install it first (https://docs.docker.com/get-started/get-docker/)."
        else
            web_search_off "Docker is installed but not answering. Start it (open Docker Desktop, or start the docker service) and check that \`docker info\` works; on Linux you may also need to be in the docker group."
        fi
        return 0
    fi

    local url="http://localhost:$SEARXNG_PORT"
    if "$PYTHON" -m yurios.searxng setup --url "$url" --root "$ROOT_DIR"; then
        set_env_value SEARCH_BACKEND searxng
        set_env_value SEARXNG_URL "$url"
        WEB_SEARCH_READY=true
        log "Web search is on — her instance answers at $url"
    else
        web_search_off "Her search container was not set up or did not answer; the reason is above, and \`docker logs yurios-searxng\` may say more."
    fi
}

set_env_value() {
    # Set KEY=VALUE in .env, whether or not the key is already there. Comments
    # after the value are preserved for keys that carry them; a key that doesn't
    # exist yet is appended rather than silently dropped, because .env files
    # predating a new knob are the normal case on a rerun.
    local key="$1" value="$2"
    if grep -q "^$key=" .env 2>/dev/null; then
        sed -i.bak "s|^$key=.*|$key=$value|" .env
        rm -f .env.bak
    else
        printf '%s=%s\n' "$key" "$value" >> .env
    fi
}

install_torch() {
    # sentence-transformers needs torch. When voice is installed, torchaudio must
    # come from the same index: kokoro and silero-vad load its C++ extension, and a
    # mismatched pair dies with "libcudart.so.13: cannot open shared object file"
    # while pip and the doctor's find_spec both report a fine install. The CPU pair
    # comes from whl/cpu (747 MB vs 4.5 GB); the CUDA pair is PyPI's default Linux
    # build, which is already matched to itself. Switching builds on a rerun needs
    # --reinstall: an installed torch satisfies the requirement, so uv keeps it.
    [ "$PLATFORM" != "macos" ] || return 0     # macOS wheels are CPU-only anyway

    # The voice also caps torch (pyproject's [tts] and [vad] say why). Asked for here
    # too: left to the extras, uv would swap a too-new CPU build for PyPI's CUDA one.
    local packages=(torch) too_new=false
    if [ "$INSTALL_VOICE" = true ]; then
        packages=("torch<2.16")
        packages+=(torchaudio)
    fi
    local current="none"
    if [ -x "$PYTHON" ]; then
        current="$("$PYTHON" -c 'import torch; print("cuda" if torch.version.cuda else "cpu")' \
            2>/dev/null || printf 'none')"
    fi
    # No choice made (unattended run)? Keep whatever build is already there —
    # a piped rerun must never downgrade a GPU user's torch to CPU. Fresh
    # installs still land on the cheap CPU default.
    if [ -z "$TORCH_CHOICE" ]; then
        if [ "$current" != "none" ]; then
            TORCH_CHOICE="$current"
        else
            TORCH_CHOICE="cpu"
        fi
    fi
    if [ "$INSTALL_VOICE" = true ] && [ "$current" != "none" ] \
        && ! "$PYTHON" -c 'import torch; torch.jit.script; torch.jit.load' 2>/dev/null; then
        too_new=true
    fi
    if [ "$current" = "$TORCH_CHOICE" ] && [ "$too_new" = false ]; then
        log "torch ($TORCH_CHOICE build) is already installed"
        return 0
    fi

    local reinstall=()
    if [ "$current" != "none" ]; then
        if [ "$too_new" = true ]; then
            log "Replacing torch: the installed version is too new for her voice"
        else
            log "Switching torch from the $current build to $TORCH_CHOICE"
        fi
        reinstall=(--reinstall-package torch)
        if [ "$INSTALL_VOICE" = true ]; then
            reinstall+=(--reinstall-package torchaudio)
        fi
    fi
    if [ "$TORCH_CHOICE" = "cuda" ]; then
        log "Installing the CUDA ${packages[*]} build (~4.5 GB; fast local selfies and GPU voice)"
        uv pip install --python "$PYTHON" ${reinstall[@]+"${reinstall[@]}"} "${packages[@]}"
    else
        log "Installing the CPU-only ${packages[*]} wheels (skips ~3.8 GB of unused CUDA; --cuda-torch to opt out)"
        uv pip install --python "$PYTHON" ${reinstall[@]+"${reinstall[@]}"} "${packages[@]}" \
            --index-url https://download.pytorch.org/whl/cpu
    fi
}

run_root() {
    if [ "$(id -u)" -eq 0 ]; then
        "$@"
    elif command -v sudo >/dev/null 2>&1; then
        sudo "$@"
    else
        fail "sudo is required to install system packages"
    fi
}

sync_wsl_clock() {
    local windows_epoch linux_epoch drift

    if ! command -v powershell.exe >/dev/null 2>&1; then
        log "Cannot check the Windows clock because powershell.exe is unavailable; if apt reports 'not valid yet', run 'wsl --shutdown' in Windows and retry"
        return
    fi
    if ! windows_epoch="$(powershell.exe -NoProfile -NonInteractive \
        -Command '[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()')"; then
        log "Cannot read the Windows clock; if apt reports 'not valid yet', run 'wsl --shutdown' in Windows and retry"
        return
    fi
    windows_epoch="${windows_epoch//$'\r'/}"
    if [[ ! "$windows_epoch" =~ ^[0-9]+$ ]]; then
        log "Windows returned an invalid clock value; if apt reports 'not valid yet', run 'wsl --shutdown' in Windows and retry"
        return
    fi

    linux_epoch="$(date -u +%s)"
    drift=$((windows_epoch - linux_epoch))
    if (( drift < 0 )); then
        drift=$((-drift))
    fi
    if (( drift > 60 )); then
        log "Synchronizing the WSL clock with Windows (${drift}s drift)"
        run_root date -u --set="@$windows_epoch" >/dev/null
    fi
}

install_system_packages() {
    # espeak-ng (kokoro's phonemiser) and libsndfile (soundfile's decoder) are voice
    # deps — needed by the default install, but not by --thin, which gets away with
    # git and curl. Both stay empty when no voice extra was requested, and an empty
    # var word-splits to nothing, so the package simply drops off the command.
    local ESPEAK="" SNDFILE="" DESKTOP_APT="" VULKAN=false
    if [ "$INSTALL_VOICE" = true ] || [ "$INSTALL_GPU_VOICE" = true ]; then
        ESPEAK="espeak-ng"
        SNDFILE="libsndfile"
    fi
    # The Vulkan loader, for the GPU build of llama-cpp-python (install_llama_cpp).
    # The card's own Vulkan driver comes with its graphics driver; the loader is
    # a separate package, and without it that build falls back to the CPU wheel.
    case ",$EXTRAS," in *,llm,*) wants_gpu_llama && VULKAN=true ;; esac
    if [ "$INSTALL_DESKTOP" = true ] && [ "$PLATFORM" != "wsl" ]; then
        # PySide6's wheels contain Qt itself, but not Chromium's NSS runtime or the
        # libraries used by Qt's XCB platform plugin. Minimal Ubuntu images do not
        # carry these, so the Python packages install cleanly and --window then
        # dies while importing QtWebEngine. WSL is excluded on purpose: there
        # --window never touches Qt (world/window.py hands the window to a
        # Windows-side browser instead), so this would be a dozen packages and a
        # sudo prompt spent on a code path that cannot run.
        DESKTOP_APT="libnspr4 libnss3 libxkbfile1 libxkbcommon-x11-0 libxcb-cursor0 libxcb-icccm4 libxcb-util1 libxcb-image0 libxcb-keysyms1 libxcb-render-util0 libxcb-shape0 libxcb-xkb1"
    fi

    if [ "$PLATFORM" = "wsl" ]; then
        sync_wsl_clock
    fi

    if [ "$PLATFORM" = "macos" ]; then
        if [ -x /opt/homebrew/bin/brew ]; then
            eval "$(/opt/homebrew/bin/brew shellenv)"
        elif [ -x /usr/local/bin/brew ]; then
            eval "$(/usr/local/bin/brew shellenv)"
        fi
        if ! command -v brew >/dev/null 2>&1; then
            log "Installing Homebrew"
            local brew_script
            brew_script="$(mktemp)"
            fetch_verified_script \
                "https://raw.githubusercontent.com/Homebrew/install/$BREW_INSTALL_REV/install.sh" \
                "$BREW_INSTALL_SHA256" "$brew_script"
            NONINTERACTIVE=1 /bin/bash "$brew_script"
            rm -f "$brew_script"
            if [ -x /opt/homebrew/bin/brew ]; then
                eval "$(/opt/homebrew/bin/brew shellenv)"
            elif [ -x /usr/local/bin/brew ]; then
                eval "$(/usr/local/bin/brew shellenv)"
            fi
        fi
        log "Installing macOS system packages"
        # shellcheck disable=SC2086  # word-splitting is the point: empty = omit
        brew install git $ESPEAK $SNDFILE
        return
    fi

    if command -v apt-get >/dev/null 2>&1; then
        # A typical WSL distro already has these packages after the first run. Avoid
        # asking for the Windows user's sudo password again when there is no work to do.
        if [ "$PLATFORM" = "wsl" ]; then
            local pkg all_installed=true
            for pkg in git curl ca-certificates $ESPEAK ${SNDFILE:+libsndfile1} $DESKTOP_APT; do
                if ! dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null \
                    | grep -q '^install ok installed$'; then
                    all_installed=false
                    break
                fi
            done
            if [ "$all_installed" = true ]; then
                log "WSL system packages are already installed"
                return
            fi
        fi
        log "Installing Debian/Ubuntu system packages"
        run_root apt-get update
        # shellcheck disable=SC2086,SC2046
        run_root apt-get install -y git curl ca-certificates $ESPEAK ${SNDFILE:+libsndfile1} $DESKTOP_APT \
            $([ "$VULKAN" = true ] && echo libvulkan1)
    elif command -v dnf >/dev/null 2>&1; then
        log "Installing Fedora/RHEL system packages"
        # shellcheck disable=SC2086,SC2046
        run_root dnf install -y git curl ca-certificates $ESPEAK $SNDFILE \
            $([ "$VULKAN" = true ] && echo vulkan-loader)
    elif command -v pacman >/dev/null 2>&1; then
        log "Installing Arch system packages"
        # shellcheck disable=SC2086,SC2046
        run_root pacman -Sy --needed --noconfirm git curl ca-certificates $ESPEAK $SNDFILE \
            $([ "$VULKAN" = true ] && echo vulkan-icd-loader)
    elif command -v zypper >/dev/null 2>&1; then
        log "Installing openSUSE system packages"
        # shellcheck disable=SC2086,SC2046
        run_root zypper --non-interactive install git curl ca-certificates $ESPEAK ${SNDFILE:+libsndfile1} \
            $([ "$VULKAN" = true ] && echo libvulkan1)
    else
        fail "unsupported Linux package manager; install git, curl, espeak-ng, and libsndfile, then rerun with --skip-system"
    fi
}

# The one thing on a Linux desktop that a tray icon cannot supply for itself
# (SPEC §18.4): something to draw it in.
#
# GNOME removed the system tray. There is no StatusNotifierWatcher on the
# session bus unless an extension puts one there, and the failure mode is the
# worst kind — the icon is created successfully, every call returns fine, and
# nothing appears anywhere on screen. No amount of code in YuriOS fixes that,
# so the installer is the honest place to deal with it.
#
# Deliberately narrow. Every other desktop (KDE, XFCE, Cinnamon, MATE, Budgie)
# hosts a tray already, macOS has a native menu bar, and under WSL the tray
# belongs to Windows — installing a gnome-shell extension in any of those cases
# is a sudo prompt spent on something that will never be loaded.
tray_host_package() {
    case "${XDG_CURRENT_DESKTOP-}" in
        *GNOME*|*gnome*) ;;
        *) return 1 ;;
    esac
    if command -v apt-get >/dev/null 2>&1 || command -v zypper >/dev/null 2>&1 \
        || command -v dnf >/dev/null 2>&1; then
        printf 'gnome-shell-extension-appindicator'
        return 0
    fi
    return 1        # Arch keeps it in the AUR; say so rather than shell out to one
}

tray_host_needed() {
    # Whether installing a tray host is even a question here. It is not on a
    # desktop that already hosts one, not without a graphical session, and not
    # off Linux — and in all of those cases the right number of prompts is zero.
    [ "$PLATFORM" = "linux" ] || return 1
    [ -n "${DISPLAY-}${WAYLAND_DISPLAY-}" ] || return 1
    if command -v busctl >/dev/null 2>&1 \
        && busctl --user list 2>/dev/null | grep -q StatusNotifierWatcher; then
        return 1
    fi
    tray_host_package >/dev/null || return 1
    return 0
}

select_tray() {
    # Default NO. This installs a gnome-shell extension — it changes the user's
    # desktop, not just this project's directory — and it cannot take effect
    # without a logout. Neither of those is something to do to somebody who only
    # asked to install a chat program, so it is asked, and the answer sticks.
    [ "$TRAY_EXPLICIT" = false ] || return 0
    tray_host_needed || return 0
    if [ ! -t 0 ]; then
        INSTALL_TRAY=false          # piped or unattended: never change the desktop
        return 0
    fi

    printf '\n==> Install the GNOME tray host?\n' >&2
    printf '    She can publish a tray icon: one mark in the corner, a tooltip\n' >&2
    printf '    naming who is waiting, and a menu that opens her room. GNOME\n' >&2
    printf '    removed the system tray in 2017, so on this desktop that needs a\n' >&2
    printf '    shell extension before anything can be drawn.\n' >&2
    printf '\n' >&2
    printf '    What it needs:\n' >&2
    printf '      · the gnome-shell-extension-appindicator system package (sudo)\n' >&2
    printf '      · a log out and back in — gnome-shell only reads extensions at\n' >&2
    printf '        session start, and nothing can make a running one reconsider\n' >&2
    printf '    Say no and nothing touches your desktop: her reach-outs still\n' >&2
    printf '    arrive as notifications, still wait in her inbox, and still mark\n' >&2
    printf '    her tile on the switchboard. Rerun with --tray to change your\n' >&2
    printf '    mind, or `yurios tray on` if you install a tray host another way.\n' >&2
    local answer=""
    read -r -p "    Install the tray host? [y/N]: " answer || true
    case "$answer" in
        y|Y|yes|YES|Yes) INSTALL_TRAY=true ;;
        *) INSTALL_TRAY=false; TRAY_DECLINED=true ;;
    esac
    log "tray host: $INSTALL_TRAY"
}

configure_tray() {
    # Only a declined offer writes anything. A desktop that already hosts a tray
    # was never asked, and turning her icon off there would be answering a
    # question nobody put to the user.
    [ "$TRAY_DECLINED" = true ] || return 0
    set_env_value TRAY_ENABLED false
    log "Tray icon off (TRAY_ENABLED=false). Turn it on any time with \`yurios tray on\`"
}

install_tray_host() {
    [ "$INSTALL_TRAY" = true ] || return 0
    [ "$PLATFORM" = "linux" ] || return 0
    # A headless box has no tray to install into, and this must not fire on a
    # server install that happens to have the GNOME libraries pulled in.
    #
    # Every expansion here is `${VAR-}`, not `$VAR`: this script runs under
    # `set -u`, an X11 session leaves WAYLAND_DISPLAY unset (and a bare TTY
    # leaves all three unset), and an unbound variable does not skip the step —
    # it kills the installer, here, before the venv and the web build.
    [ -n "${DISPLAY-}${WAYLAND_DISPLAY-}" ] || return 0

    # The definitive test, and it is what the tray itself will look for: if
    # something already answers as the watcher, a host exists and there is
    # nothing to do — whether that is this extension, a third-party one, or
    # another desktop entirely.
    if command -v busctl >/dev/null 2>&1 \
        && busctl --user list 2>/dev/null | grep -q StatusNotifierWatcher; then
        return 0
    fi

    local package
    if ! package="$(tray_host_package)"; then
        case "${XDG_CURRENT_DESKTOP-}" in
            *GNOME*|*gnome*)
                log "No tray host on this session. On Arch, install gnome-shell-extension-appindicator from the AUR to see her tray icon" ;;
        esac
        return 0
    fi

    log "Installing the GNOME tray host ($package)"
    if command -v apt-get >/dev/null 2>&1; then
        run_root apt-get install -y "$package" || { log "Could not install $package; her tray icon will have nowhere to draw"; return 0; }
    elif command -v dnf >/dev/null 2>&1; then
        run_root dnf install -y "$package" || { log "Could not install $package; her tray icon will have nowhere to draw"; return 0; }
    else
        run_root zypper --non-interactive install "$package" || { log "Could not install $package; her tray icon will have nowhere to draw"; return 0; }
    fi

    # Installed is not enabled. Ubuntu ships its own fork of the extension under
    # a different uuid, so try both and take whichever answers.
    #
    # `|| true` because failing here is the NORMAL case, not an error: the
    # extension gnome-shell has never loaded usually cannot be enabled until it
    # has, so on a first install both attempts fail — and under `set -e` a for
    # loop whose last command returns non-zero takes the installer down with it.
    local uuid
    if command -v gnome-extensions >/dev/null 2>&1; then
        for uuid in ubuntu-appindicators@ubuntu.com appindicatorsupport@rgcjonas.gmail.com; do
            gnome-extensions enable "$uuid" 2>/dev/null && break || true
        done
    fi
    # gnome-shell loads extensions at session start and there is no way to ask a
    # running one to pick up a package that was not there when it booted. Saying
    # this plainly is the difference between "not working" and "not yet".
    log "Log out and back in to finish enabling the tray host — until then her reach-outs still arrive as notifications and wait in her inbox"
}

# Her on the desktop (SPEC §6.5): a window of her own, frameless and transparent,
# that the tray's menu and her switchboard tile open. It is the [desktop] extra
# — pywebview and Qt's web engine, about 800 MB — so it is offered, not assumed,
# and only where a window could open at all.
desktop_window_possible() {
    case "$PLATFORM" in
        macos) return 0 ;;
        # Every expansion is `${VAR-}`: this runs under `set -u`, and an X11
        # session leaves WAYLAND_DISPLAY unset.
        linux) [ -n "${DISPLAY-}${WAYLAND_DISPLAY-}" ] ;;
        # WSL floats her in a browser on the Windows side and never loads
        # pywebview, so the extra would be 800 MB spent on nothing.
        *) return 1 ;;
    esac
}

venv_has_webview() {
    [ -x "$VENV_DIR/bin/python" ] || return 1
    "$VENV_DIR/bin/python" -c \
        'import importlib.util, sys; sys.exit(importlib.util.find_spec("webview") is None)' \
        2>/dev/null
}

select_desktop() {
    # Asked before the system packages, because the answer decides two things:
    # the extra, and the libraries Qt draws with (install_system_packages).
    # Yes by default: on a machine with a screen and someone at it, her on the
    # desktop is much of the point, and the size is said before the answer.
    # Never asked where it cannot matter — a flag answered it, a --thin install,
    # no window possible here — and an unattended run leaves it out.
    [ "$DESKTOP_EXPLICIT" = false ] || return 0
    [ "$INSTALL_THIN" = false ] || return 0
    # A rerun on an install that already floats her keeps it, unasked — and
    # keeps it current with everything else being installed.
    if venv_has_webview; then
        INSTALL_DESKTOP=true
        EXTRAS="$EXTRAS,desktop"
        log "desktop window: already installed, kept"
        return 0
    fi
    desktop_window_possible || return 0
    [ -t 0 ] || return 0

    printf '\n==> Float her on your desktop?\n' >&2
    printf '    Besides her room in the browser, she can step out into a window of\n' >&2
    printf '    her own: no frame and no background, just her, over whatever you\n' >&2
    printf '    are doing. The tray menu and her switchboard tile put her there and\n' >&2
    printf '    take her back.\n' >&2
    printf '\n' >&2
    printf '    What it needs:\n' >&2
    printf '      · the [desktop] extra: pywebview and the Qt web engine (~700 MB)\n' >&2
    if [ "$SKIP_SYSTEM" = false ] && [ "$PLATFORM" = "linux" ] \
        && command -v apt-get >/dev/null 2>&1; then
        printf '      · the system libraries Qt draws with, installed with the rest\n' >&2
    fi
    printf '    Say no and she stays in the browser; rerun with --desktop whenever\n' >&2
    printf '    you change your mind.\n' >&2
    local answer=""
    read -r -p "    Install the desktop window? [Y/n]: " answer || true
    case "$answer" in
        n|N|no|NO|No) INSTALL_DESKTOP=false ;;
        *) INSTALL_DESKTOP=true; EXTRAS="$EXTRAS,desktop" ;;
    esac
    log "desktop window: $INSTALL_DESKTOP"
}

node_is_supported() {
    command -v node >/dev/null 2>&1 || return 1
    # SPEC §40.13: the 3D world engine runs TypeScript directly under Node >=22.18.
    node -e 'const [major, minor] = process.versions.node.split(".").map(Number); process.exit((major === 22 && minor >= 18) || major > 22 ? 0 : 1)'
}

install_node() {
    if node_is_supported && command -v npm >/dev/null 2>&1; then
        log "Using Node.js $(node --version)"
        NODE_BIN="$(command -v node)"
        return
    fi

    export NVM_DIR="${NVM_DIR:-$HOME/.nvm}"
    if [ ! -s "$NVM_DIR/nvm.sh" ]; then
        command -v curl >/dev/null 2>&1 || fail "curl is required to install Node.js"
        log "Installing nvm $NVM_VERSION"
        local nvm_script
        nvm_script="$(mktemp)"
        fetch_verified_script \
            "https://raw.githubusercontent.com/nvm-sh/nvm/$NVM_VERSION/install.sh" \
            "$NVM_INSTALL_SHA256" "$nvm_script"
        PROFILE=/dev/null bash "$nvm_script"
        rm -f "$nvm_script"
    fi
    # shellcheck source=/dev/null
    . "$NVM_DIR/nvm.sh"
    log "Installing Node.js $NODE_VERSION"
    nvm install "$NODE_VERSION"
    nvm use "$NODE_VERSION"
    NODE_BIN="$(command -v node)"
}

install_uv() {
    if command -v uv >/dev/null 2>&1; then
        return
    fi
    if [ -x "$HOME/.local/bin/uv" ]; then
        export PATH="$HOME/.local/bin:$PATH"
        return
    fi
    command -v curl >/dev/null 2>&1 || fail "curl is required to install uv"
    log "Installing uv $UV_VERSION"
    local uv_script
    uv_script="$(mktemp)"
    fetch_verified_script \
        "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-installer.sh" \
        "$UV_INSTALL_SHA256" "$uv_script"
    sh "$uv_script"
    rm -f "$uv_script"
    export PATH="$HOME/.local/bin:$HOME/.cargo/bin:$PATH"
    command -v uv >/dev/null 2>&1 || fail "uv installed but was not found on PATH"
}

prepare_venv() {
    local recreate=false
    if [ -x "$VENV_DIR/bin/python" ]; then
        if ! "$VENV_DIR/bin/python" -c 'import sys; raise SystemExit(sys.version_info[:2] != (3, 12))'; then
            recreate=true
        fi
    elif [ -e "$VENV_DIR" ]; then
        recreate=true
    fi

    if [ "$recreate" = true ]; then
        log "Recreating $(basename "$VENV_DIR") with Python $PYTHON_VERSION"
        rm -rf "$VENV_DIR"
    fi

    uv python install "$PYTHON_VERSION"
    if [ ! -x "$VENV_DIR/bin/python" ]; then
        uv venv --python "$PYTHON_VERSION" --seed "$VENV_DIR"
    fi
}

install_launcher() {
    # Keep the project dependencies isolated, but expose its console command from
    # any terminal. A symlink means upgrades keep using the same project venv and
    # never require `source .venv/bin/activate`.
    local user_bin="$HOME/.local/bin"
    local launcher="$user_bin/yurios"
    local target="$VENV_DIR/bin/yurios"
    mkdir -p "$user_bin"
    if [ -e "$launcher" ] && [ ! -L "$launcher" ]; then
        fail "$launcher already exists and is not a YuriOS launcher; move it aside, then rerun the installer"
    fi
    ln -sfn "$target" "$launcher"

    case "${SHELL##*/}" in
        bash) local profile="$HOME/.bashrc" ;;
        zsh) local profile="$HOME/.zshrc" ;;
        *) local profile="" ;;
    esac
    # Checked against LAUNCH_PATH, not PATH: install_uv has already put
    # ~/.local/bin on ours, which says nothing about the user's shell.
    if [[ ":$LAUNCH_PATH:" == *":$user_bin:"* ]]; then
        return
    fi
    if [ -n "$profile" ] && ! grep -Fq '.local/bin' "$profile" 2>/dev/null; then
        {
            printf '\n# YuriOS command launcher\n'
            printf 'export PATH="$HOME/.local/bin:$PATH"\n'
        } >> "$profile"
        log "Added $user_bin to PATH in $profile"
    fi

    # New terminals will find it; this one won't — its PATH was fixed when it
    # opened. So `yurios` works the moment the installer returns, link it into a
    # directory that terminal already searches, when one is ours to write:
    # Homebrew's bin on macOS and Linuxbrew, /usr/local/bin where it is
    # user-owned, ~/bin. `yurios uninstall` knows the same list.
    local dir
    for dir in /opt/homebrew/bin /usr/local/bin /home/linuxbrew/.linuxbrew/bin "$HOME/bin"; do
        [[ ":$LAUNCH_PATH:" == *":$dir:"* ]] || continue
        [ -d "$dir" ] && [ -w "$dir" ] || continue
        if [ -e "$dir/yurios" ] && [ ! -L "$dir/yurios" ]; then
            continue                    # someone else's yurios; not ours to replace
        fi
        ln -sfn "$target" "$dir/yurios"
        log "Linked yurios into $dir, so this terminal can run it now"
        return
    done
    log "Open a new terminal to use yurios (or run: export PATH=\"$user_bin:\$PATH\")"
}

# llama-cpp-python runs gguf/ models (the llm extra, always installed). PyPI has
# only its source, and building that needs a C++ compiler and CMake, which a
# fresh Ubuntu (WSL's included) does not have: the install died there. Its
# author publishes prebuilt wheels, so take one of those, alone (--no-deps,
# nothing else from that index), and build only if none fits.
LLAMA_CPU_WHEELS="https://abetlen.github.io/llama-cpp-python/whl/cpu"
# The GPU build nobody has to compile (SPEC §2.4). The same author's Vulkan wheel
# reaches the card through the driver's own Vulkan support: no CUDA toolkit, and
# only libvulkan1 from the system. His CUDA wheels stop at 0.3.37, which cannot
# read YuriCore. Before this, a GPU install got the CPU wheel and her 9B took
# minutes a reply beside an idle card.
LLAMA_VULKAN_WHEELS="https://abetlen.github.io/llama-cpp-python/whl/vulkan"

llama_vulkan_sha256() {
    # The reviewed manylinux x86_64 Vulkan wheel, by version. 0.3.38 measured on
    # 14 Dec 2026 on an RTX 5070 Ti: YuriCore-9B Q8_0 with every layer on the card,
    # ~5,000 tokens/s reading a prompt and 63 writing. A version with no line here
    # gets the CPU wheel, and says so, until its wheel is reviewed — add one when
    # constraints.txt moves llama-cpp-python.
    case "$1" in
        0.3.38) echo "0529ca02aa28116b417d54214c2c722405b8d416b8bed14348abe82e203ed899" ;;
        *) return 1 ;;
    esac
}

nvidia_card() {
    command -v nvidia-smi >/dev/null 2>&1 && nvidia-smi -L >/dev/null 2>&1
}

DRM_DIR="/sys/class/drm"

amd_gpu() {
    # A Radeon card, or the Radeon in a Ryzen APU (Strix Halo included), by its
    # PCI vendor id: Linux only, and the same test as gguf_fit.amd_gpu. There
    # the installer keeps the CPU llama.cpp (the Vulkan wheel is reviewed on
    # NVIDIA only) and recommends LM Studio, as on Windows (SPEC §2.4).
    [ "$PLATFORM" = "linux" ] || return 1
    local vendor
    for vendor in "$DRM_DIR"/card*/device/vendor; do
        [ -r "$vendor" ] && [ "$(cat "$vendor")" = "0x1002" ] && return 0
    done
    return 1
}

lm_studio_first() {
    # Why LM Studio is the recommended way to run her model here, or nothing:
    # the reason the closing paragraph gives (models.describe_yuricore).
    if [ "$PLATFORM" = "wsl" ]; then
        echo windows
    elif ! nvidia_card && amd_gpu; then
        echo amd
    fi
}

wants_gpu_llama() {
    # Native Linux with an NVIDIA card: her VRAM fit is measured through
    # nvidia-smi (providers/gguf_fit.py). WSL reaches the card through a D3D12
    # translation, and LM Studio on Windows is the road recommended there
    # (select_lmstudio_bridge); macOS builds Metal from source.
    [ "$PLATFORM" = "linux" ] && nvidia_card
}

llama_offloads() {
    # Imports at all (a Vulkan build without libvulkan.so.1 does not) and can
    # put layers on a GPU.
    "$PYTHON" -c 'import sys, llama_cpp; sys.exit(0 if llama_cpp.llama_supports_gpu_offload() else 1)' \
        >/dev/null 2>&1
}

install_llama_vulkan() {
    # $1: the exact version to install. Succeeds only when that build is in and offloads.
    local version="$1" sha req ok=false
    if [ -z "$version" ] || ! sha="$(llama_vulkan_sha256 "$version")"; then
        log "No reviewed GPU (Vulkan) wheel of llama-cpp-python ${version:-unpinned} yet; installing the CPU wheel"
        return 1
    fi
    log "Installing llama-cpp-python $version for your GPU (prebuilt Vulkan wheel, ~130 MB)"
    req="$(mktemp)"
    printf 'llama-cpp-python==%s --hash=sha256:%s\n' "$version" "$sha" > "$req"
    # --reinstall-package: the CPU build of the same version counts as installed
    if uv pip install --python "$PYTHON" --no-deps --only-binary llama-cpp-python \
        --index-url "$LLAMA_VULKAN_WHEELS" --require-hashes \
        --reinstall-package llama-cpp-python -r "$req" && llama_offloads; then
        ok=true
    fi
    rm -f "$req"
    [ "$ok" = true ] && return 0
    log "The GPU build of llama-cpp-python didn't load here; installing the CPU wheel instead"
    return 1
}

install_llama_cpp() {
    case ",$EXTRAS," in *,llm,*) ;; *) return 0 ;; esac
    # macOS builds from source with Metal, and Homebrew brought the compiler.
    [ "$PLATFORM" != "macos" ] || return 0
    local pin="" have="" want gpu=false
    local reinstall=()
    pin="$(sed -n 's/^llama-cpp-python==//p' "$ROOT_DIR/constraints.txt" 2>/dev/null | head -1)"
    have="$("$PYTHON" -c 'from importlib.metadata import version; print(version("llama-cpp-python"))' \
        2>/dev/null || true)"
    wants_gpu_llama && gpu=true
    # Whatever is installed stays when it is new enough — unless it is a CPU
    # build on a machine with a card, which is what a fresh install used to get.
    # A GPU build stays, including a CUDA one somebody compiled by hand, which a
    # rerun must never replace.
    if [ -n "$have" ]; then
        if [ "$USE_PINS" = true ] && [ -n "$pin" ] && [ "$have" != "$pin" ]; then
            :
        elif [ -z "$pin" ] || [ "$(printf '%s\n%s\n' "$pin" "$have" | sort -V | head -1)" = "$pin" ]; then
            if [ "$gpu" != true ] || llama_offloads; then
                return 0
            fi
        fi
    fi
    if [ "$gpu" = true ]; then
        install_llama_vulkan "$pin" && return 0
        # whatever it left behind is the pinned version, and must not count as installed
        reinstall=(--reinstall-package llama-cpp-python)
    fi
    # constraints.txt's version is a floor even unpinned: it is the one known
    # to load YuriCore, and an older wheel fails on her tensors.
    if [ -z "$pin" ]; then
        want="llama-cpp-python"
    elif [ "$USE_PINS" = true ]; then
        want="llama-cpp-python==$pin"
    else
        want="llama-cpp-python>=$pin"
    fi
    log "Installing llama-cpp-python (prebuilt CPU wheel)"
    if uv pip install --python "$PYTHON" --no-deps --only-binary llama-cpp-python \
        ${reinstall[@]+"${reinstall[@]}"} --index-url "$LLAMA_CPU_WHEELS" "$want"; then
        return 0
    fi
    log "No prebuilt llama-cpp-python wheel fits this machine; it will be built from source"
    install_build_tools
}

install_build_tools() {
    # What building llama-cpp-python from source needs, only when it must be.
    if command -v c++ >/dev/null 2>&1 && command -v cmake >/dev/null 2>&1; then
        return 0
    fi
    if [ "$SKIP_SYSTEM" = true ]; then
        log "Building llama-cpp-python needs a C++ compiler and CMake, and --skip-system installs neither; install them if the next step fails"
        return 0
    fi
    log "Installing a C++ compiler and CMake"
    if command -v apt-get >/dev/null 2>&1; then
        run_root apt-get install -y build-essential cmake
    elif command -v dnf >/dev/null 2>&1; then
        run_root dnf install -y gcc-c++ make cmake
    elif command -v pacman >/dev/null 2>&1; then
        run_root pacman -S --needed --noconfirm base-devel cmake
    elif command -v zypper >/dev/null 2>&1; then
        run_root zypper --non-interactive install gcc-c++ make cmake
    else
        log "Install a C++ compiler and CMake if the next step fails building llama-cpp-python"
    fi
}

gguf_gpu_note() {
    # Say it, rather than let a GPU owner find out from the speed: when the GPU
    # build could not go in (install_llama_cpp said why), gguf/ models (YuriCore
    # included) run on the processor even though the first page sized the quant
    # to the card. Linux only: on WSL the closing paragraph recommends LM Studio.
    [ "$PLATFORM" = "linux" ] || return 0
    case ",$EXTRAS," in *,llm,*) ;; *) return 0 ;; esac
    nvidia_card || return 0
    llama_offloads && return 0
    cat <<'EOF'

Your NVIDIA GPU is not used for gguf/ models: the GPU build of llama-cpp-python
didn't install or load here (the log above says why), so YuriCore and other
GGUFs run on the processor, slowly. A rerun of ./install.sh tries it again;
meanwhile LM Studio or Ollama can serve her model on the GPU.
EOF
}

select_desktop            # …before the system packages: it decides Qt's libraries
if [ "$SKIP_SYSTEM" = false ]; then
    install_system_packages
    select_tray
    install_tray_host
fi
install_node
install_uv
prepare_venv

PYTHON="$VENV_DIR/bin/python"

# Editable metadata can retain unusable Windows ACLs when a checkout is shared
# between Windows and WSL. It is generated, so make it writable before pip runs.
if [ -d yurios.egg-info ]; then
    chmod -R u+rwX yurios.egg-info 2>/dev/null || true
fi

log "Installing YuriOS with $($PYTHON --version 2>&1)"
# The interactive questions together, before the long downloads — so the user
# answers everything up front and can then walk away.
select_torch_build
select_web_search
select_docker
select_lmstudio_bridge
install_torch
install_llama_cpp
PIN_ARGS=()
if [ "$USE_PINS" = true ]; then
    [ -f "$ROOT_DIR/constraints.txt" ] \
        || fail "--pinned needs constraints.txt, which is not in this checkout; generate it with ./scripts/pin_deps.sh"
    log "Pinning to constraints.txt (torch is not pinned — that build stays your choice)"
    PIN_ARGS=(--constraints "$ROOT_DIR/constraints.txt")
fi
# `${a[@]+"${a[@]}"}`, not `"${a[@]}"`: macOS's bash 3.2 calls an empty array
# unbound under `set -u`, and PIN_ARGS is empty on every unpinned install.
uv pip install --python "$PYTHON" ${PIN_ARGS[@]+"${PIN_ARGS[@]}"} -e ".[$EXTRAS]"
# The desktop window moved from PyQt6 (GPL) to PySide6 (LGPL). An install made
# before that still holds PyQt6's ~800 MB, which nothing imports any more.
if "$PYTHON" -c "import importlib.util as u, sys; sys.exit(0 if u.find_spec('PyQt6') else 1)" 2>/dev/null; then
    log "Removing PyQt6, which the desktop window no longer uses (it runs on PySide6)"
    uv pip uninstall --python "$PYTHON" PyQt6 PyQt6-Qt6 PyQt6-sip PyQt6-WebEngine PyQt6-WebEngine-Qt6 \
        || log "Couldn't remove PyQt6; it is unused, and safe to leave"
fi
install_launcher

prepare_local_state
configure_voice
configure_wsl_lmstudio
configure_tray             # …after .env exists (prepare_local_state writes it)
setup_web_search           # …after .env exists, and after the package is installed
# seed_vault.py refuses to overwrite a seeded Vault (it is her mind, and re-seeding
# would reset the relationship to zero), so guard on the same file it checks — that
# keeps a re-run idempotent instead of erroring out under `set -e`.
if [ ! -f vault/soul/soul.yaml ]; then
    log "Seeding the Vault from ./soul-src"
    "$PYTHON" scripts/seed_vault.py
else
    log "Keeping existing Vault (already seeded)"
fi

if [ -n "${NODE_BIN:-}" ] && [ -f "$ROOT_DIR/.env" ] && ! grep -q '^YURIOS_NODE_BIN=' "$ROOT_DIR/.env" 2>/dev/null; then
    printf '\n# Resolved Node >=22.18 binary for non-interactive daemon world spawns (SPEC §40.13)\nYURIOS_NODE_BIN=%s\n' "$NODE_BIN" >> "$ROOT_DIR/.env"
fi

if [ -d "$ROOT_DIR/engine" ]; then
    log "Building the 3D world engine"
    (
        cd engine
        npm ci
        npm run build
    )
fi

log "Building the web application"
(
    cd web
    npm ci
    npm run build
)

log "Checking which backends your .env selects"
# Advisory: exits non-zero when a selected backend isn't installed, which is a
# legitimate state (thin install + fakes), so don't let it kill a `set -e` script.
"$PYTHON" -m yurios.doctor || true

log "Starting YuriOS daemon"
# The daemon command never needs installer input. Detach stdin explicitly so a
# terminal's pending input/read state cannot make the final install step appear to wait.
"$HOME/.local/bin/yurios" start </dev/null

printf '\nYuriOS setup is complete (extras: %s).\n' "$EXTRAS"
cat <<'EOF'

YuriOS is running as a background daemon. Open the dashboard from the tray.
For a browser sign-in link, run this in a private terminal:

  yurios pair --url http://localhost:8768

Keep the link, QR code and owner token private.

A fresh install selects no language model, so the first page asks which one
she should use, and starts her on it. Nothing more to run here. (`yurios
configure` asks the same in the terminal, if you would rather.)

EOF
# The easiest start, sized to this machine: both YuriCore quants, the one its
# GPU should run first (models.describe_yuricore — the same answer the first
# page and Settings give). Advisory, so a failure here never fails the install.
LM_STUDIO_FIRST="$(lm_studio_first)"
"$PYTHON" -c "from yurios.models import describe_yuricore; print(describe_yuricore(lm_studio='$LM_STUDIO_FIRST'))" \
    2>/dev/null || true
gguf_gpu_note
cat <<'EOF'

Or connect any other model there: a Hugging Face GGUF, LM Studio, Ollama,
OpenRouter or an OpenAI-compatible server.

Managing the daemon:
  yurios status
  yurios stop
  yurios start                 # starts it again after a stop
  yurios restart               # reload settings saved in .env
  yurios start --foreground    # keep logs in this terminal

Chat only saves conversations here. Choose a local GGUF to download or reuse.
Memory search needs its own model. Choose whether to download it during setup
or later in House settings under Privacy and background activity. Closing the
tab leaves YuriOS running. Pause background work or quit on the switchboard.
EOF

if [ "$INSTALL_VOICE" = true ]; then
    cat <<'EOF'

After you allow voice, the first use can download Kokoro, faster-whisper base.en
and Silero (a few hundred MB). Speaking also needs microphone permission.
EOF
else
    cat <<'EOF'

Installed --thin, so .env selects the voice fakes: she is silent and doesn't
transcribe. Add her real ears and voice whenever you like (and flip the three
*_BACKEND knobs back) — this script is re-runnable:
  ./install.sh
EOF
fi

if [ "$WEB_SEARCH_READY" = true ]; then
    cat <<EOF

She can search the web. Three more hands — web_search, read_page, research —
against your own SearXNG instance at http://localhost:$SEARXNG_PORT, so no account
and no third party sees what she looked up.

  docker ps | grep yurios-searxng     # it starts with \`yurios start\`
  data/searxng/settings.yml           # yours to edit (engines, safesearch)

Everything she reads is shelved in vault/knowledge/reference/ — chunked and
indexed, so she can cite a page next week instead of re-reading it.
EOF
elif [ "$WEB_SEARCH" = keep ]; then
    cat <<EOF

Web search stays on, through ${WEB_SEARCH_URL:-the instance in .env}. \`yurios doctor\`
says whether it is answering.
EOF
elif [ -n "$WEB_SEARCH_PROBLEM" ]; then
    cat <<EOF

You asked for web search, and it is still OFF:
  $WEB_SEARCH_PROBLEM
Once that is sorted out, this turns it on:
  ./install.sh --web-search
EOF
else
    cat <<'EOF'

Web search is off: she can't look things up, read a page you link her, or
research a topic. It needs Docker and a SearXNG container; turn it on with:
  ./install.sh --web-search
EOF
fi

if [ "$INSTALL_FORGE_LOCAL" = true ]; then
    cat <<'EOF'

Her local camera is installed. To use it, point .env at a checkpoint:
  SELFIE_BACKEND=diffusers
  SELFIE_LOCAL_MODEL=/path/to/your-model.safetensors
Any Illustrious-lineage SDXL base works (e.g. a Pie Model from Civitai — the
download instructions are in .env.example's SELFIE_LOCAL_* block). On the CUDA
torch build a selfie takes seconds; on the CPU build, minutes.
EOF
fi

if [ "$INSTALL_FORGE_KREA2" = true ]; then
    cat <<'EOF'

Her local camera is installed, Krea 2 flavour. Point .env at a checkpoint:
  SELFIE_BACKEND=diffusers
  SELFIE_LOCAL_MODEL=/path/to/your-krea2-model.safetensors
(diffusers is right — a Krea 2 file is recognised and loaded as one.) These
checkpoints carry no text encoder or VAE, so one more step, once:
  1. accept the licence at https://huggingface.co/krea/Krea-2-Raw (signed in)
  2. huggingface-cli login
Until then she falls back to placeholder cards and says so in the log.
EOF
fi

# The one piece a WSL install cannot finish from in here: --window has to be
# drawn by Windows, and Electron's binary is a Windows one, so Windows' own node
# must fetch it. Without it she still gets a window — an opaque browser one.
if [ "$PLATFORM" = "wsl" ] && [ "$INSTALL_DESKTOP" = true ]; then
    cat <<EOF

One more step for the transparent desktop window, run from WINDOWS (not in here —
it installs a Windows binary), in PowerShell:
  cd $(wslpath -w "$ROOT_DIR" 2>/dev/null || printf '%s' "$ROOT_DIR")\\desktop-shell
  npm install
Then \`python -m yurios.world --window\` finds it. Details: desktop-shell/README.md
EOF
fi

# Last, so it is what stays on screen: a checkout is also where her data lives
# (SPEC §45.1), and nothing else about a cloned folder says so.
cat <<EOF

IMPORTANT: she lives in this folder, not only the code:
  $ROOT_DIR
Her memories, your conversations, your settings and downloaded models are kept
here. Deleting this folder deletes her. \`git pull\` is safe; \`git clean -x\` is not.
To remove the program and keep her, run \`yurios uninstall\` and leave the folder.
To back everything up, run \`yurios stop\` and copy the whole folder.
EOF
