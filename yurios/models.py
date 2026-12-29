"""First-run model selection, validation, and local GGUF recommendations."""
from __future__ import annotations

import os
import platform
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx
from yurios.private_state import write_settings

NONE = "NONE"

# ---- YuriCore: the model made for YuriOS (SPEC §11.3.4) ----------------------
#
# YuriCore-9B is fine-tuned on YuriOS's own prompts, tools and background loops
# (huggingface.co/Yuri-OS/YuriCore-9B), so it is the one model every first-run
# surface — the browser's first page, `yurios configure`, the Settings card —
# offers first, as a single click. Two quants are published; which one to
# recommend is worked out from the card, by the same arithmetic that sizes the
# offload at load time (providers/gguf_fit.py), never a table of card sizes.

YURICORE_REPO = "Yuri-OS/YuriCore-9B-GGUF"
DEFAULT_HUGGINGFACE_MODEL = YURICORE_REPO
#: The window a one-click YuriCore runs in: her prompts are typically 7–14k
#: tokens and pass 16k in a long conversation (traces/context.jsonl, Nov 2026),
#: and at 32k its whole context cache is 1 GiB (only 8 of its 32 layers attend).
YURICORE_CONTEXT = 32768
#: Both published files, as the hub lists them and their headers read
#: (1 Dec 2026, by range request: `gguf_audit.shape_of` over HfFileSystem).
#: Exact byte counts, kept here so the recommendation needs no network:
#: `size` is the file, `host` its token embeddings, which stay in host memory.
@dataclass(frozen=True)
class YuriCoreQuant:
    quant: str
    file: str
    size: int
    host: int
    note: str


YURICORE_QUANTS = (
    YuriCoreQuant("Q8_0", "YuriCore-9B-Q8_0.gguf", 9_786_058_272, 1_080_688_640,
                  "near-lossless — her best tool use and honesty"),
    YuriCoreQuant("Q4_K_M", "YuriCore-9B-Q4_K_M.gguf", 5_831_992_864, 572_129_280,
                  "4-bit — under two thirds the memory, a little less precise"),
)
#: What the rest of the house keeps on the card beside her: the desktop, her
#: embedder and voice. A recommendation that fits with nothing to spare isn't one.
_HOUSE_ON_CARD = 1 << 30


def yuricore_shape(quant: str) -> Any:
    """YuriCore's header as the fit reads it. One architecture, so only the
    embeddings differ by quant; llama.cpp reports the same on load — KV
    1024 MiB at 32k, recurrent state 50.25 MiB, 545.6 MiB "CPU_Mapped"."""
    from yurios.app.providers.gguf_audit import Shape
    host = next(q.host for q in YURICORE_QUANTS if q.quant == quant)
    return Shape(layers=32, kv_bytes_per_token=32_768, state_bytes=52_690_944,
                 vocab=248_320, host_bytes=host)


def yuricore_model(quant: str) -> str:
    return f"gguf/{YURICORE_REPO}:{quant}"


def on_apple_silicon() -> bool:
    return sys.platform == "darwin" and platform.machine() == "arm64"


def yuricore_choices(card: Any = ..., *, apple: bool | None = None,
                     trouble: str = "") -> list[dict[str, Any]]:
    """Both YuriCore quants for this machine, the recommended one first.

    Q8_0 is recommended when it fits wholly on the card with the house beside
    it; otherwise Q4_K_M, which still runs (partly offloaded, or on the CPU)
    where Q8_0 would not fit. *card* is a `gguf_fit.GPU`, None for no GPU;
    left out, the machine is asked. *apple* is whether this is an Apple
    silicon Mac, where llama.cpp runs on the GPU through Metal; left out, the
    machine is asked. *trouble* is `llama_build.trouble(card)`: with a reason in
    it the card is there but she can't run on it, so nothing is promised of it."""
    from yurios.app.providers import gguf_fit, llama_build
    if card is ...:
        card = gguf_fit.gpu()
    if apple is None:
        apple = on_apple_silicon()
    need = {q.quant: gguf_fit.need(yuricore_shape(q.quant), q.size, YURICORE_CONTEXT)
            for q in YURICORE_QUANTS}
    room = (card.total - _HOUSE_ON_CARD) if card and not trouble else 0
    pick = "Q8_0" if need["Q8_0"] <= room else "Q4_K_M"
    where = f"{card.name} ({card.total / (1 << 30):.0f} GB)" if card else ""

    def why(quant: str) -> str:
        if not card and apple:
            # Metal, on memory the GPU shares with the whole Mac (SPEC §45.10).
            return ("Uses your Mac's GPU and leaves more memory for other apps."
                    if quant == "Q4_K_M" else
                    "Uses more of the memory shared by your Mac's GPU and other apps.")
        if not card:
            return ("No NVIDIA graphics card detected. This smaller model is faster on the processor."
                    if quant == "Q4_K_M" else
                    "No NVIDIA graphics card detected. Replies may be slow on the processor.")
        if trouble == llama_build.CHECKING:
            return (f"YuriOS is still checking whether it can use your {card.name}. "
                    + ("This smaller model runs well either way." if quant == "Q4_K_M" else
                       "Replies may be slow if it can't."))
        if trouble:
            return ((f"YuriOS started without your {card.name}. Restart YuriOS to use it. "
                     if trouble == llama_build.RESTART else
                     f"YuriOS can't use your {card.name} yet. Updating its driver may fix that. ")
                    + ("Until then, this smaller model is faster on the processor."
                       if quant == "Q4_K_M" else
                       "Until then, replies may be slow on the processor."))
        if need[quant] <= room:
            return f"Fits in the memory of your {where} graphics card."
        if quant == pick:
            return (f"Best fit for your {where}. Your processor will help the graphics card, "
                    "so replies may take longer.")
        return f"Too large for your {where} alone. Using the processor as well may slow replies."

    choices = [{
        "id": yuricore_model(q.quant),
        "label": f"YuriCore 9B · {q.quant}",
        "quant": q.quant,
        "size": f"{q.size / 1e9:.1f} GB",
        "needs": f"{need[q.quant] / (1 << 30):.1f} GiB of GPU memory at "
                 f"{YURICORE_CONTEXT // 1024}k context",
        "note": q.note,
        "recommended": q.quant == pick,
        "hardware": why(q.quant),
    } for q in YURICORE_QUANTS]
    return sorted(choices, key=lambda c: not c["recommended"])


#: Why LM Studio is the recommendation, where the installer makes it (SPEC §2.4).
_LM_STUDIO_FIRST = {
    "windows": ["On Windows, LM Studio is the best way to run her model. It runs on Windows",
                "itself and uses your GPU; a model YuriOS loads inside WSL runs on the",
                "processor, slowly."],
    "amd": ["With an AMD GPU, LM Studio is the best way to run her model: it runs on the",
            "GPU through its Vulkan or ROCm runtime, while the llama.cpp YuriOS installs",
            "here runs on the processor, slowly."],
}


def describe_yuricore(card: Any = ..., *, lm_studio: str = "") -> str:
    """The installer's closing paragraph: YuriCore, sized to this machine.

    *lm_studio* names why LM Studio comes first instead — `windows` (a gguf/
    model inside WSL runs on the processor, LM Studio on Windows has the card)
    or `amd` (YuriOS installs a GPU llama.cpp only for NVIDIA) — and then
    YuriCore is what to load in it."""
    from yurios.app.providers import gguf_fit
    if card is ...:
        card = gguf_fit.gpu()
    choices = yuricore_choices(card)
    rows = []
    for c in choices:
        mark = "recommended — " if c["recommended"] else ""
        rows.append(f"{c['label']}  ({c['size']})  {mark}{c['hardware']}")
    if lm_studio not in _LM_STUDIO_FIRST:
        return "\n".join(["The easiest start is YuriCore, the model made for YuriOS",
                          "(huggingface.co/Yuri-OS/YuriCore-9B) — one click on that first page:",
                          ""] + [f"  {r}" for r in rows])
    which: list[str] = []
    if card is None:
        # Nothing here measures a card LM Studio will use (an AMD one, from WSL
        # or Linux), so say what each quant needs rather than guess for the CPU.
        rows = [f"{c['label']}  ({c['size']})  needs {c['needs']}"
                for c in sorted(choices, key=lambda c: c["quant"] != "Q8_0")]
        which = ["     Q8_0 when the GPU has that much memory to give (a Ryzen AI Max,",
                 "     Strix Halo, does), Q4_K_M otherwise."]
    return "\n".join([
        *_LM_STUDIO_FIRST[lm_studio],
        "",
        "  1. Install LM Studio (lmstudio.ai) and start its local server.",
        "  2. Download YuriCore there, the model made for YuriOS: search for",
        f"     {YURICORE_REPO} and take",
        *[f"       {r}" for r in rows],
        *which,
        "  3. On the first page, choose LM Studio and pick YuriCore.",
    ])


def gpu_summary(card: Any = ...) -> dict[str, Any] | None:
    from yurios.app.providers import gguf_fit
    if card is ...:
        card = gguf_fit.gpu()
    if not card:
        return None
    return {"name": card.name, "total_gb": round(card.total / (1 << 30), 1)}


@dataclass(frozen=True)
class ModelCheck:
    ok: bool
    detail: str


#: Routes that run on this machine. A bare id is OpenRouter
#: (`providers/openrouter._route`); `openai/` and `anthropic/` are hosted too.
#: `doctor._LOCAL_PREFIXES` is the same tuple, kept there so the doctor does
#: not import this module.
LOCAL_MODEL_PREFIXES = ("ollama/", "lm_studio/", "gguf/")
#: Routes LiteLLM reaches directly rather than through OpenRouter. An
#: `openai_compatible/` gateway counts here whether it is hosted or not: it is
#: nothing this machine loads, pins or parks.
#: `doctor._OTHER_HOSTS` is the same tuple, for the same reason.
OTHER_HOSTED_PREFIXES = ("openai/", "anthropic/", "openai_compatible/")


def model_is_local(model: str) -> bool:
    """True when this id runs on this machine (Ollama, LM Studio, or GGUF).

    Unset (`NONE`) is not local: there is no model on this machine to contend
    with. A bare id is OpenRouter.
    """
    return (model or "").strip().startswith(LOCAL_MODEL_PREFIXES)


def hosted_on_openrouter(model: str) -> bool:
    """True when this id is routed to OpenRouter: a bare id, or `openrouter/…`."""
    model = (model or "").strip()
    return bool(model and model.upper() != NONE
                and not model.startswith(LOCAL_MODEL_PREFIXES + OTHER_HOSTED_PREFIXES))


def is_configured(model: str) -> bool:
    return bool(model and model.strip() and model.strip().upper() != NONE)


def normalize_model(model: str) -> str:
    model = (model or "").strip()
    return NONE if not model or model.upper() == NONE else model


def huggingface_gguf_model(model: str) -> str:
    """Turn a Hugging Face repository ID — or its page's address, with or
    without a `:quant` — into YuriOS's direct-GGUF route (SPEC §2.4)."""
    from yurios.app.providers.gguf import join_model, split_model

    repo, quant = split_model(model)
    return join_model(repo, quant) if repo else ""


#: The model servers a first-run choice can connect through ⇄ the LiteLLM
#: route prefix the chosen id gets. `yurios configure --provider` and the
#: browser's first-run panel both read this, so the two cannot disagree about
#: which servers exist or what a model on one is called.
PROVIDER_PREFIXES = {
    "lmstudio": "lm_studio/",
    "ollama": "ollama/",
    "openai_compatible": "openai_compatible/",
    "openrouter": "openrouter/",
}

#: What each provider's connection is made of, as (`.env` key, Config field)
#: pairs: its address, then its key. An empty pair is a setting it does not take.
PROVIDER_SETTINGS: dict[str, tuple[tuple[str, str], tuple[str, str]]] = {
    "lmstudio": (("LMSTUDIO_BASE_URL", "lmstudio_base_url"),
                 ("LMSTUDIO_API_KEY", "lmstudio_api_key")),
    "ollama": (("OLLAMA_BASE_URL", "ollama_base_url"), ("", "")),
    "openai_compatible": (("OPENAI_COMPATIBLE_BASE_URL", "openai_compatible_base_url"),
                          ("OPENAI_COMPATIBLE_API_KEY", "openai_compatible_api_key")),
    "openrouter": (("", ""), ("OPENROUTER_API_KEY", "openrouter_api_key")),
}


def provider_model(provider: str, model: str) -> str:
    """*model* as a route on *provider*: the prefix added unless it is there."""
    prefix = PROVIDER_PREFIXES[provider]
    model = (model or "").strip()
    return model if model.startswith(prefix) else prefix + model.removeprefix("/")


def validate_provider_url(raw: str, *, label: str = "base_url") -> str:
    """Validate an HTTP(S) provider endpoint URL (no credentials, query, or whitespace)."""
    text = (raw or "").strip()
    if not text:
        raise ValueError(f"{label} is required: the server's address, ending in /v1")
    if any(ch.isspace() or ord(ch) < 32 for ch in text):
        raise ValueError(f"{label} must not contain whitespace or control characters")
    parts = urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError(f"{label} must use http:// or https://")
    if not parts.hostname:
        raise ValueError(f"{label} must include a host name")
    if parts.username is not None or parts.password is not None:
        raise ValueError(f"{label} must not embed username or password credentials")
    if parts.query or parts.fragment:
        raise ValueError(f"{label} must not contain a query string or fragment")
    try:
        _ = parts.port
    except ValueError as exc:
        raise ValueError(f"{label} has an invalid port") from exc
    return text


def url_origin_of(raw: str) -> tuple[str, str, int] | None:
    """Normalized `(scheme, hostname, port)` for an HTTP(S) URL, or None."""
    parts = urlsplit((raw or "").strip())
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    if scheme not in ("http", "https") or not host:
        return None
    try:
        port = parts.port or (443 if scheme == "https" else 80)
    except ValueError:
        return None
    return (scheme, host, port)


def same_provider_origin(a: str, b: str) -> bool:
    """Whether two HTTP(S) provider URLs share the exact same scheme, host, and port."""
    oa = url_origin_of(a)
    ob = url_origin_of(b)
    return oa is not None and oa == ob


def provider_connection(cfg, provider: str, *, base_url: str = "",
                        api_key: str | None = None) -> tuple[dict[str, str], Any]:
    """The `.env` lines *provider*'s connection needs, and *cfg* reading them.

    A blank *base_url* keeps the address *cfg* already has; `None` for
    *api_key* keeps its key only when the endpoint origin is unchanged (an empty
    string or a changed origin clears it so a saved key is never sent to a
    different server — HIGH-09). Raises `ValueError` for an invalid address or a
    provider that needs an address and has none."""
    (url_env, url_attr), (key_env, key_attr) = PROVIDER_SETTINGS[provider]
    connection: dict[str, str] = {}
    update: dict[str, str] = {}
    origin_changed = False
    if url_env:
        existing_url = str(getattr(cfg, url_attr, "") or "").strip()
        supplied = (base_url or "").strip()
        base = validate_provider_url(supplied or existing_url, label=url_env)
        if supplied and (not existing_url or not same_provider_origin(base, existing_url)):
            origin_changed = True
        connection[url_env] = update[url_attr] = base
    if key_env:
        if api_key is not None:
            key = api_key
            connection[key_env] = key
        elif origin_changed:
            key = ""
            connection[key_env] = ""
        else:
            key = str(getattr(cfg, key_attr, "") or "")
            if key:
                connection[key_env] = key
        update[key_attr] = key
    return connection, cfg.model_copy(update=update)


def gguf_connection_defaults() -> dict[str, str]:
    """The direct-GGUF profile a model choice writes.

    The offload is `auto`: sized when the file loads, from its header and the
    card's free memory (providers/gguf_fit.py), and proven by the preflight.
    It used to be a table of card sizes — 16 GB → 20 layers, written for a 14B
    — which put 13 of YuriCore's 32 layers on the CPU of a 16 GB card. The
    values stay ordinary `.env` settings for anyone tuning an unusual setup.
    """
    return {
        "GGUF_CONTEXT_LENGTH": str(YURICORE_CONTEXT),
        "GGUF_N_GPU_LAYERS": "auto",
        "GGUF_FLASH_ATTN": "true",
    }


_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _format_env_value(key: str, value: object) -> str:
    if not _ENV_KEY_RE.match(key):
        raise ValueError(f"invalid .env key: {key!r}")
    text = str(value)
    if any(ch in text for ch in ("\r", "\n", "\x00")):
        raise ValueError(f"{key} must be a single line without control characters")
    if text and (text != text.strip() or any(c in text for c in ' #="\'\\')):
        escaped = text.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return text


def update_env(path: Path, updates: dict[str, str], *, section: str = "# --- model selected by YuriOS ---") -> list[str]:
    """Upsert values while leaving comments and unrelated user configuration alone."""
    formatted = {key: _format_env_value(key, val) for key, val in updates.items()}
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    remaining = dict(formatted)

    def matches(line: str, key: str, *, commented: bool) -> bool:
        stripped = line.lstrip()
        if stripped.startswith("#") != commented:
            return False
        body = stripped[1:].lstrip() if commented else stripped
        return "=" in body and body.split("=", 1)[0].strip() == key

    # A live line first, and a commented example only when there is none: dotenv
    # reads the last value, so filling in `# KEY=` above a live `KEY=old` would
    # leave the old value in force and the choice silently ignored.
    for commented in (False, True):
        for index, line in enumerate(lines):
            for key in list(remaining):
                if matches(line, key, commented=commented):
                    lines[index] = f"{key}={remaining.pop(key)}"
                    break
    if remaining:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append(section)
        lines.extend(f"{key}={value}" for key, value in remaining.items())
    write_settings(path, "\n".join(lines) + "\n")
    return list(updates)


def save_model_choice(path: Path, model: str, *, connection: dict[str, str] | None = None) -> str:
    model = normalize_model(model)
    updates = {"CHAT_MODEL": model, "UTILITY_MODEL": model}
    updates.update(connection or {})
    update_env(path, updates)
    return model


@dataclass(frozen=True)
class ModelProbe:
    ok: bool | None                 # None means there is no HTTP endpoint to test
    detail: str


def _ollama_tagged(name: str) -> str:
    """Ollama's own spelling of a model name: an untagged `qwen3` is `qwen3:latest`.

    `/api/tags` always lists the tag, while chat accepts either. Only the last
    path segment can carry one — a registry host's `:port` is not a tag."""
    return name if ":" in name.rsplit("/", 1)[-1] else f"{name}:latest"


#: The Windows port install.sh's WSL bridge forwards to LM Studio's 1234.
_WSL_BRIDGE_PORT = 1235


def _wsl_lmstudio_hint(url: str) -> str:
    """What to do when WSL can't reach LM Studio on Windows.

    WSL's NAT network can't reach a Windows server that listens on localhost
    only. The installer builds the bridge only when asked for it, since most
    WSL installs never use LM Studio. A fresh install has no model chosen yet,
    so the installer doesn't know this one will. A bridge that used to work goes
    stale when the gateway changes after Windows restarts. In both cases the
    probe refuses the choice, and without this hint nothing says what to do next."""
    if not os.environ.get("WSL_DISTRO_NAME"):
        return ""
    parts = urlsplit(url)
    if parts.hostname not in ("localhost", "127.0.0.1", "::1") \
            and parts.port != _WSL_BRIDGE_PORT:
        return ""
    return ("; on WSL, LM Studio on Windows needs the installer's bridge: "
            "rerun ./install.sh --lmstudio-bridge, then choose the model again")


def probe_model(cfg, model: str, *, timeout: float = 3.0) -> ModelProbe:
    """Check a model's configured HTTP endpoint without generating a billable turn.

    SPEC §2.4. The model-list routes prove that a local server is answering and
    serving the selected id; OpenRouter's authenticated key route proves the
    configured key works (its public model list cannot do that). Never include
    a response body or exception text in the result: either may contain a key.
    """
    model = normalize_model(model)
    if model == NONE:
        return ModelProbe(None, "no model selected")
    if model.startswith("gguf/"):
        return ModelProbe(None, "in-process GGUF has no HTTP endpoint")

    key = ""
    wanted = ""
    listing = ""
    id_field = ""
    if model.startswith("lm_studio/"):
        url = f"{cfg.lmstudio_base_url.rstrip('/')}/models"
        key = cfg.lmstudio_api_key
        wanted = model.removeprefix("lm_studio/")
        listing, id_field = "data", "id"
    elif model.startswith("ollama/"):
        url = f"{cfg.ollama_base_url.rstrip('/')}/api/tags"
        key = cfg.connection_api_key
        wanted = model.removeprefix("ollama/")
        listing, id_field = "models", "name"
    elif model.startswith("openai_compatible/"):
        if not cfg.openai_compatible_base_url:
            return ModelProbe(False, "OPENAI_COMPATIBLE_BASE_URL is not configured")
        url = f"{cfg.openai_compatible_base_url.rstrip('/')}/models"
        key = cfg.openai_compatible_api_key
        wanted = model.removeprefix("openai_compatible/")
        listing, id_field = "data", "id"
    elif hosted_on_openrouter(model):
        if not cfg.openrouter_api_key:
            return ModelProbe(False, "OPENROUTER_API_KEY is not configured")
        url = "https://openrouter.ai/api/v1/auth/key"
        key = cfg.openrouter_api_key
    else:
        return ModelProbe(None, "this model route has no connection check")

    headers = {"Authorization": f"Bearer {key}"} if key else {}
    try:
        with httpx.Client(timeout=timeout, follow_redirects=False) as client:
            response = client.get(url, headers=headers)
        if response.status_code in (401, 403):
            # LM Studio answers this when "Require API key" is on, and an empty
            # key is the usual reason — so name the setting that fixes it.
            hint = (" — LM Studio requires an API key: set LMSTUDIO_API_KEY"
                    if model.startswith("lm_studio/") else "")
            return ModelProbe(False, f"HTTP {response.status_code}: authentication rejected{hint}")
        if response.status_code != 200:
            return ModelProbe(False, f"HTTP {response.status_code} from model endpoint")
        if not listing:
            return ModelProbe(True, "reachable; API key authenticated")
        rows = response.json()[listing]
        if not isinstance(rows, list):
            raise ValueError("invalid model listing")
        ids = {row.get(id_field) for row in rows if isinstance(row, dict)}
        if id_field == "name":
            ids = {_ollama_tagged(name) for name in ids if isinstance(name, str)}
            wanted = _ollama_tagged(wanted)
        if wanted not in ids:
            return ModelProbe(False, f"reachable, but selected model {wanted} is absent")
        return ModelProbe(True, "reachable; selected model is listed"
                          + ("; request with configured key succeeded" if key else ""))
    except httpx.TimeoutException:
        hint = _wsl_lmstudio_hint(url) if model.startswith("lm_studio/") else ""
        return ModelProbe(False, f"timed out after {timeout:g}s{hint}")
    except httpx.RequestError:
        hint = _wsl_lmstudio_hint(url) if model.startswith("lm_studio/") else ""
        return ModelProbe(False, f"could not connect to model endpoint{hint}")
    except httpx.InvalidURL:
        return ModelProbe(False, "configured model endpoint URL is invalid")
    except (ValueError, KeyError, TypeError):
        return ModelProbe(False, "model endpoint returned an invalid listing")


def validate_model(cfg, model: str) -> ModelCheck:
    """Check a selected connection without loading an LLM into memory.

    The same probe `yurios doctor --probe-model` runs; a route with nothing to
    probe is accepted rather than refused."""
    model = normalize_model(model)
    if model == NONE:
        return ModelCheck(True, "no language model selected")
    if model.startswith("gguf/"):
        return ModelCheck(True, "GGUF will download into the configured model cache")
    probe = probe_model(cfg, model)
    return ModelCheck(probe.ok is not False, probe.detail)


def download_gguf(cfg, model: str) -> Path:
    """Ensure a selected GGUF is cached, returning its local path."""
    model = normalize_model(model)
    if not model.startswith("gguf/"):
        raise ValueError("download needs a gguf/<Hugging Face repo> model")
    from yurios.app.providers.gguf import resolve_model_file

    return resolve_model_file(model, cfg)
