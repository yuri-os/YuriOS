"""Command-line control plane for a local YuriOS installation."""
from __future__ import annotations

import argparse
import contextlib
import errno
import getpass
import io
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import httpx
from pydantic import ValidationError

from yurios import daemon, startup
from yurios.models import (DEFAULT_HUGGINGFACE_MODEL, NONE, PROVIDER_PREFIXES,
                            yuricore_choices,
                            download_gguf,
                            gguf_connection_defaults, huggingface_gguf_model,
                            is_configured, normalize_model, provider_connection,
                            provider_model, save_model_choice, update_env,
                            validate_model)
from yurios import envfile, launcher, macsetup, pairing, paths, private_state, qr
from yurios import proc as processes
from yurios.security import PAIRING_CODE_SECONDS, generate_owner_token, is_loopback
from yurios.world.config import Config

_SELFIE_BACKENDS = ("openrouter", "diffusers", "off")
# How long `yurios start` waits for her to answer. NOT a wall clock on the whole
# boot: a 27B model loading in LM Studio, an embedder pulling torch off a cold
# page cache, and four characters each bringing up their own tool server add up
# to minutes, and a start that gives up thirty seconds short kills a boot that
# was working — then the next attempt starts the same slow load from scratch.
# So the clock runs on SILENCE. While she is still writing to the log she is
# still waking, and we wait; when the log has said nothing for this long she is
# wedged, not slow. The ceiling is the backstop for the other failure — a
# supervisor restarting her in a loop talks forever without ever serving.
_START_QUIET_SECONDS = 300.0
_START_CEILING_SECONDS = 1800.0
# Longer than the supervisor's own grace period for the server (daemon.py), so
# `yurios stop` never gives up while she is still being put down properly.
_STOP_TIMEOUT_SECONDS = 25.0
_LOG_TAIL_LINES = 200
_POLL_INTERVAL_SECONDS = 0.25


def _root() -> Path:
    """The installation every command in this file addresses (daemon.install_root)."""
    return daemon.install_root()


def _env_path(root: Path) -> Path:
    return root / ".env"


def _pid_path(root: Path) -> Path:
    return daemon.pid_path(root)


def _read_pid(path: Path) -> int | None:
    """The pid of the daemon that *holds* this runtime, or None.

    Not "does this number name a live process": pids get recycled, and the last
    thing `yurios stop` should do is send SIGTERM to whatever inherited hers.
    """
    return daemon.running_pid(path)


class NotThisMachine(httpx.ConnectError):
    """`HOST` is not an address of this machine: no request goes there at all."""


def _shown(cfg: Config) -> str:
    """Her address as the person configured it, for printing only."""
    return launcher.origin(cfg.host, cfg.port)


def _base(cfg: Config) -> str:
    """Where this machine reaches her: a wildcard bind on loopback, an IPv6
    address in brackets (`http://::1:8768` is not a URL httpx will open), a
    name pinned to the address checked — and only ever this machine.

    Every request to her carries the owner token and some carry her data, so a
    `HOST` that has stopped being this machine's (DHCP moved the box; the
    address is somebody else's now) refuses the request before it is made,
    rather than sending it bare (SPEC §45.6). The refusal is an
    `httpx.ConnectError`, so each caller already treats it as her not
    answering."""
    base = launcher.local_origin(cfg.host, cfg.port)
    if base is None:
        raise NotThisMachine(f"HOST={cfg.host} is not an address of this machine; "
                             "nothing was sent to it")
    return base


def _owner_headers(cfg: Config) -> dict[str, str]:
    token = cfg.owner_token
    return {"Authorization": f"Bearer {token}"} if token else {}


def _ask(cfg: Config, method: str, path: str, *, timeout: float) -> httpx.Response:
    """Every request this CLI makes to her own server, and the only one.

    One check, one lookup: `_base` refuses an address that isn't this
    machine's and pins a name to the number it was checked as, and the request
    goes to that number. It carries the owner token — a house bound to a LAN
    address asks it of every caller, this CLI included, since the request
    arrives from that address rather than loopback — and so never goes through
    a proxy: httpx sends even 127.0.0.1 through `HTTP_PROXY` unless `NO_PROXY`
    names it, which would hand the bearer token over in plain HTTP (SPEC §11.1,
    §45.6). A refusal is an `httpx.ConnectError`, which every caller already
    reads as her not answering."""
    url = _base(cfg) + path
    send = httpx.post if method == "POST" else httpx.get
    return send(url, timeout=timeout, headers=_owner_headers(cfg), trust_env=False)


def _wait_for_ready(cfg: Config, *, proc: subprocess.Popen | None = None) -> str | None:
    """Return an error when the server fails to become healthy, or None once it
    does. Waits as long as she is visibly still waking (_quiet_allowance) and
    narrates the boot steps she reaches while we stand there."""
    waking = _BootWatch(daemon.log_path(_root()))
    allowance = _quiet_allowance(cfg)
    ceiling = time.monotonic() + _START_CEILING_SECONDS
    quiet_since = time.monotonic()
    while time.monotonic() < ceiling:
        gone = proc is not None and proc.poll() is not None
        try:
            response = _ask(cfg, "GET", "/api/health", timeout=1.0)
            response.raise_for_status()
            return None
        except httpx.HTTPStatusError as e:
            # An answer of any kind ends the wait: the port only opens after
            # every character has started or failed (world/host.py lifespan), so
            # what comes back is a verdict, not a stage. Standing here waiting
            # out the silence after a 503 would just delay the same bad news by
            # ten minutes — and this is the one it delays, a card too full for
            # her memory to load.
            return f"she answered {e.response.status_code}: {_refusal(e.response)}"
        except httpx.HTTPError:
            # A supervisor that exits because another one already holds the
            # runtime (two `yurios start`s racing) is not a failed start — but
            # only the health check can tell that from a daemon that died.
            if gone:
                return f"daemon exited with status {proc.returncode}"
            if waking.poll():
                quiet_since = time.monotonic()
            elif time.monotonic() - quiet_since > allowance:
                return (f"nothing written to the log for {allowance:.0f} "
                        f"seconds — she is stuck, not slow{waking.last_step}")
            time.sleep(_POLL_INTERVAL_SECONDS)
    return f"gave up after {_START_CEILING_SECONDS / 60:.0f} minutes"


def _refusal(response: httpx.Response) -> str:
    """The reason inside a refusal, in as few words as it came in."""
    try:
        detail = response.json().get("detail")
    except Exception:                       # noqa: BLE001 - html, empty, anything
        detail = None
    return str(detail or response.text or response.reason_phrase).strip()[:200]


def _quiet_allowance(cfg: Config) -> float:
    """How long she may say nothing before we call it a hang.

    Loading a model in LM Studio is one POST that returns when the weights are
    in — up to LMSTUDIO_LOAD_TIMEOUT_S of it, and 17 GB off a cold disk uses a
    good deal of that. It announces itself before it blocks (providers/lmstudio),
    so the silence that follows is work, not a wedge; a patience shorter than the
    load's own timeout would fail a start that was always going to succeed."""
    if (cfg.chat_model or "").startswith("lm_studio/") and cfg.lmstudio_preload:
        return max(_START_QUIET_SECONDS, cfg.lmstudio_load_timeout_s)
    return _START_QUIET_SECONDS


class _BootWatch:
    """The daemon log, read forward from where this start found it.

    Two jobs, one file handle. It answers "is she still doing something" — the
    only evidence there is before the server serves, since /api/boot lives behind
    the port that isn't open yet — and it echoes her boot narration (world/boot.py
    writes `boot:` lines) so a three-minute start says which model it is waiting
    on instead of nothing at all."""

    def __init__(self, path: Path, *, echo=print) -> None:
        self.path = path
        self._echo = echo
        self._offset = self._size()
        self.last_step = ""

    def _size(self) -> int:
        try:
            return self.path.stat().st_size
        except OSError:
            return 0

    def poll(self) -> bool:
        """True when the log has grown since the last look; prints any boot step
        that arrived in what it grew by."""
        size = self._size()
        if size == self._offset:
            return False
        if size < self._offset:       # truncated out from under us: start over
            self._offset = 0
        try:
            with self.path.open("r", encoding="utf-8", errors="replace") as fh:
                fh.seek(self._offset)
                fresh = fh.read()
                self._offset = fh.tell()
        except OSError:
            return False
        for line in fresh.splitlines():
            _, marker, step = line.partition("boot: ")
            if marker and step.strip():
                self.last_step = f" — last step: {step.strip()}"
                self._echo(f"  … {step.strip()}")
                # Only fixed labels go to the webview. Log lines may contain
                # provider errors, paths or a private character name.
                startup.stage("Preparing the chat model…" if "language model" in step
                              else "Loading your characters…")
        return True


def _wait_for_exit(path: Path) -> bool:
    """Wait for the runtime lock to come free — the daemon really being gone,
    rather than a pid that stopped answering."""
    deadline = time.monotonic() + _STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        if _gone(path):
            return True
        time.sleep(_POLL_INTERVAL_SECONDS)
    return _gone(path)


def _gone(path: Path) -> bool:
    return _read_pid(path) is None and daemon.unlocked_pid(path) is None


def _wait_for_shutdown(cfg: Config) -> bool:
    """Confirm that YuriOS no longer serves requests before removing its runtime."""
    deadline = time.monotonic() + _STOP_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        try:
            response = _ask(cfg, "GET", "/api/health", timeout=1.0)
            response.raise_for_status()
        except httpx.HTTPError:
            return True
        time.sleep(_POLL_INTERVAL_SECONDS)
    return False


def _configured_cfg(root: Path) -> Config:
    return Config(_env_file=str(_env_path(root)))


def _prompt(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    return input(f"{label}{suffix}: ").strip() or default




def _interactive_choice(choices: list[dict]) -> str:
    """The menu. YuriCore first — the model made for YuriOS — numbered from 1,
    the recommended quant first and the default; then every other way in."""
    print("Choose a language model connection:")
    for index, item in enumerate(choices, start=1):
        mark = "  ← recommended" if item["recommended"] else ""
        print(f"  {index}. {item['label']} — {item['size']} download, "
              f"{item['note']}{mark}")
        print(f"     {item['hardware']}")
    print("  h. Another Hugging Face GGUF model")
    print("  l. LM Studio")
    print("  o. Ollama")
    print("  g. Another OpenAI-compatible server or gateway")
    print("  r. OpenRouter")
    print("  c. Enter another LiteLLM model id")
    print("  n. NONE (leave YuriOS without an LLM)")
    return input("Selection [1]: ").strip().lower() or "1"


def _interactive_selfie_choice() -> str:
    print("Choose a selfie camera:")
    print("  1. OFF (no camera)")
    print("  2. OpenRouter")
    print("  3. Local Diffusers checkpoint")
    return input("Selection [1]: ").strip() or "1"


def command_configure_selfies(args, cfg: Config, root: Path) -> int:
    """Save a camera route without loading a renderer or making an image request."""
    backend = args.selfie_backend
    interactive = sys.stdin.isatty()
    selfie_model = getattr(args, "selfie_model", None)
    local_model = getattr(args, "selfie_local_model", None)
    if backend not in _SELFIE_BACKENDS:
        print(f"Unsupported selfie backend: {backend}", file=sys.stderr)
        return 2
    updates = {"SELFIE_BACKEND": backend}

    if backend == "openrouter":
        if local_model:
            print("--selfie-local-model is only valid with --selfie-backend diffusers.",
                  file=sys.stderr)
            return 2
        key = args.api_key
        if key is None and interactive:
            entered = getpass.getpass("OpenRouter API key (Enter to keep configured key): ")
            key = entered or cfg.openrouter_api_key
        key = key if key is not None else cfg.openrouter_api_key
        if not key:
            print("OPENROUTER_API_KEY is required for the openrouter selfie backend.",
                  file=sys.stderr)
            return 2
        updates["OPENROUTER_API_KEY"] = key
        updates["SELFIE_MODEL"] = selfie_model or cfg.selfie_model
    elif backend == "diffusers":
        if selfie_model:
            print("--selfie-model is only valid with --selfie-backend openrouter.",
                  file=sys.stderr)
            return 2
        checkpoint = local_model or cfg.selfie_local_model
        if not checkpoint:
            print("--selfie-local-model is required for the diffusers selfie backend.",
                  file=sys.stderr)
            return 2
        checkpoint_path = Path(checkpoint).expanduser()
        if checkpoint_path.suffix.lower() != ".safetensors" or not checkpoint_path.is_file():
            print(f"Diffusers checkpoint was not found: {checkpoint_path}", file=sys.stderr)
            return 2
        updates["SELFIE_LOCAL_MODEL"] = str(checkpoint_path)
    elif selfie_model or local_model:
        print("A selfie model can only be set for an active selfie backend.", file=sys.stderr)
        return 2

    update_env(_env_path(root), updates, section="# --- selfie settings selected by YuriOS ---")
    if backend == "openrouter":
        print(f"Saved OpenRouter selfies with model {updates['SELFIE_MODEL']}.")
    elif backend == "diffusers":
        print(f"Saved local Diffusers selfies with checkpoint {updates['SELFIE_LOCAL_MODEL']}.")
    else:
        print("Saved SELFIE_BACKEND=off.")
    return 0


def command_configure_selfies_interactively(args, cfg: Config, root: Path) -> int:
    """Collect the settings for the camera selected during interactive setup."""
    choice = _interactive_selfie_choice()
    args.selfie_model = None
    args.selfie_local_model = None
    if choice == "1":
        args.selfie_backend = "off"
    elif choice == "2":
        args.selfie_backend = "openrouter"
        args.selfie_model = _prompt("OpenRouter selfie model", cfg.selfie_model)
    elif choice == "3":
        args.selfie_backend = "diffusers"
        args.selfie_local_model = _prompt("Diffusers checkpoint (.safetensors)",
                                         cfg.selfie_local_model)
    else:
        print("Invalid selection.", file=sys.stderr)
        return 2
    return command_configure_selfies(args, cfg, root)


def command_configure(args) -> int:
    if getattr(args, "api_key_stdin", False):
        args.api_key = sys.stdin.readline().rstrip("\r\n")
    root = _root()
    cfg = _configured_cfg(root)
    selfie_backend = getattr(args, "selfie_backend", None)
    selfie_model = getattr(args, "selfie_model", None)
    selfie_local_model = getattr(args, "selfie_local_model", None)
    if selfie_backend or selfie_model or selfie_local_model:
        if not selfie_backend:
            print("--selfie-backend is required when configuring selfies.", file=sys.stderr)
            return 2
        if args.model or args.provider:
            print("Configure a language model and selfie backend in separate commands.",
                  file=sys.stderr)
            return 2
        return command_configure_selfies(args, cfg, root)
    model = args.model
    provider = args.provider
    interactive = sys.stdin.isatty()
    if getattr(args, "clear_character_models", False) and not model and not provider:
        # The flag on its own is "put everyone back on what `.env` already says",
        # which is worth having without re-choosing the model to say it.
        _clear_character_overrides(root, cfg, cfg.chat_model,
                                   interactive=interactive, always=True)
        return 0
    configure_selfies = interactive and not model and not provider
    if not model and not provider:
        if not interactive:
            print("No model selected. Use `yurios configure --model <model-id>`.", file=sys.stderr)
            return 2
        from yurios.app.providers import gguf_fit, llama_build
        card = gguf_fit.gpu()
        trouble = llama_build.trouble(card)
        if trouble == llama_build.CHECKING:      # a page asks again; this asks once
            print(f"Checking whether YuriOS can use your {card.name}…")
            trouble = llama_build.trouble(card, wait=llama_build.PROBE_TIMEOUT_S)
        choices = yuricore_choices(card, trouble=trouble)
        choice = _interactive_choice(choices)
        if choice.isdigit() and 1 <= int(choice) <= len(choices):
            model = choices[int(choice) - 1]["id"]
        elif choice == "h":
            model = huggingface_gguf_model(_prompt(
                "Hugging Face GGUF model id", DEFAULT_HUGGINGFACE_MODEL))
        elif choice == "n":
            model = NONE
        elif choice == "l":
            provider = "lmstudio"
        elif choice == "o":
            provider = "ollama"
        elif choice == "g":
            provider = "openai_compatible"
        elif choice == "r":
            provider = "openrouter"
        elif choice == "c":
            model = input("Model id (for example ollama/qwen3): ").strip()
        else:
            print("Invalid selection.", file=sys.stderr)
            return 2
    connection: dict[str, str] = {}
    if provider in PROVIDER_PREFIXES:
        if not model:
            label = {"lmstudio": "LM Studio model id", "ollama": "Ollama model name",
                     "openai_compatible": "Model id, as the server names it",
                     "openrouter": "OpenRouter model id"}[provider]
            if not interactive:
                print(f"--model is required with --provider {provider}", file=sys.stderr)
                return 2
            model = _prompt(label)
        if not model:
            print("A model id is required.", file=sys.stderr)
            return 2
        model = provider_model(provider, model)
        # Only what to ask; what the answers become in `.env` is
        # `models.provider_connection`'s, shared with the first-run panel.
        base, key = "", None
        if provider == "lmstudio":
            base = args.base_url or (interactive and _prompt(
                "LM Studio base URL", cfg.lmstudio_base_url)) or ""
            # Only a server with "Require API key" on wants one; Enter skips it.
            key = args.api_key
            if key is None and interactive:
                key = getpass.getpass(
                    "LM Studio API key, if its server requires one "
                    "(Enter to keep the configured one, or for none): ") or None
        elif provider == "ollama":
            base = args.base_url or (interactive and _prompt(
                "Ollama base URL", cfg.ollama_base_url)) or ""
        elif provider == "openai_compatible":
            base = args.base_url or (interactive and _prompt(
                "Server base URL (ending in /v1)", cfg.openai_compatible_base_url)) or ""
            if not (base or cfg.openai_compatible_base_url):
                print("--base-url is required with --provider openai_compatible",
                      file=sys.stderr)
                return 2
            key = args.api_key
            if key is None and interactive:
                key = getpass.getpass(
                    "Its API key (Enter to keep the configured one, or for none): ") or None
        else:
            key = args.api_key
            if key is None and interactive:
                key = getpass.getpass(
                    "OpenRouter API key (Enter to keep configured key): ") or None
        connection, cfg = provider_connection(cfg, provider, base_url=str(base or ""),
                                              api_key=key)
    model = normalize_model(model)
    if model.startswith("gguf/"):
        connection.update(gguf_connection_defaults())
    from yurios import activity
    if not activity.local(cfg, model):
        print("This connection check contacts the selected server. Replies can send prompts, "
              "history and attachments and may cost money.")
    check = validate_model(cfg, model)
    if not check.ok:
        print(f"Model was not saved: {check.detail}", file=sys.stderr)
        return 1
    if cfg.chat_model in ("NONE", ""):
        # A terminal install can precede the first registry entry. Mark it
        # fresh so the first launch cannot mistake it for a legacy upgrade.
        activity.Policy(root / cfg.data_dir).initialize({})
    save_model_choice(_env_path(root), model, connection=connection)
    print("Review Privacy and background activity in House settings before using "
          "a new online connection or enabling memory, voice or independent activity.")
    print(f"Saved CHAT_MODEL and UTILITY_MODEL as {model}.")
    if model.startswith("gguf/"):
        layers = connection.get("GGUF_N_GPU_LAYERS", "auto")
        print("Configured direct GGUF runtime: "
              f"{connection.get('GGUF_CONTEXT_LENGTH', '')} tokens, "
              + ("GPU offload sized to the card when it loads"
                 if layers == "auto" else f"{layers} GPU layers")
              + ", Flash Attention enabled.")
        print("Downloading the selected GGUF if it is not already cached…")
        try:
            selected = _configured_cfg(root)
            selected._explicit_transfer = True
            selected.data_dir = root / selected.data_dir
            path = download_gguf(selected, model)
        except Exception as exc:  # keep the chosen configuration for a later retry
            print(f"Model saved, but download failed: {exc}", file=sys.stderr)
            return 1
        print(f"GGUF ready: {path}")
    else:
        print(check.detail)
    _clear_character_overrides(root, _configured_cfg(root), model,
                               interactive=interactive,
                               always=bool(getattr(args, "clear_character_models", False)))
    if configure_selfies:
        return command_configure_selfies_interactively(args, cfg, root)
    return 0


def _registry_and_profiles(root: Path, cfg: Config):
    """Her house's registry and connection profiles, or (None, None).

    A direct single-companion install has no registry, and a fresh one has no
    registry *yet*; neither is a fault worth a message. A registry that exists
    and cannot be read is the daemon's error to report, in its own words — this
    is a report about models, and it does not get to fail the command.
    """
    from yurios.characters import CharacterRegistry, ConnectionProfiles

    try:
        registry = CharacterRegistry(root / cfg.data_dir)
        if not registry.list():
            return None, None
        return registry, ConnectionProfiles(registry.data_root)
    except (OSError, ValueError):
        return None, None


def _character_connections(root: Path, cfg: Config) -> list:
    """Which model each character will actually connect with (SPEC §31.2)."""
    from yurios.characters import overrides

    registry, profiles = _registry_and_profiles(root, cfg)
    if registry is None:
        return []
    return overrides.describe(cfg, registry.list(), profiles)


def _print_character_connections(rows: list, *, indent: str = "  ") -> None:
    """Print the per-character connection table `start` and `configure` share.

    The point of printing it at all: a character's record overrides the house
    `.env` (§31.2), so "YuriOS is dialling LM Studio even though CHAT_MODEL says
    gguf" is a *character* fact, not an `.env` fact, and nothing said so until
    somebody went reading JSON.
    """
    width = max(len(f"{row.name} [{row.id}]") for row in rows)
    print("Characters and the model each one connects with:")
    for row in rows:
        marker = "*" if row.autostart else " "
        print(f"{indent}{marker} {f'{row.name} [{row.id}]':<{width}}  {row.summary()}")
        if not row.overrides:
            continue
        keys = max(len(item.key) for item in row.overrides)
        print(f"{indent}    her own settings, not the house's:")
        for item in row.overrides:
            print(f"{indent}      {item.key:<{keys}} = {item.value}  ({item.note})")


def _report_character_connections(root: Path, cfg: Config) -> None:
    """Say who connects where before the daemon goes up."""
    rows = _character_connections(root, cfg)
    if not rows:
        return
    _print_character_connections(rows)
    if any(row.differs for row in rows):
        print("  Those are character settings, not .env — "
              "`yurios configure` can clear them.")


def _clear_character_overrides(root: Path, cfg: Config, model: str, *,
                               interactive: bool, always: bool) -> None:
    """Offer to put every character back on the model just configured.

    Choosing a house model is the moment a stale per-character one becomes
    invisible: `.env` says the new thing, her record says the old thing, and her
    record wins. So this asks here, where the two are both on screen, rather than
    leaving it to be discovered from a connection that should not have happened.
    """
    from yurios.characters import overrides

    rows = [row for row in _character_connections(root, cfg) if row.differs]
    if not rows:
        return
    print()
    print(f"Some characters do not use {model}:")
    _print_character_connections(rows)
    if not always:
        if not interactive:
            print("Run `yurios configure --clear-character-models` to put them "
                  "back on the configured model.")
            return
        answer = input(f"Clear these character settings so every character uses "
                       f"{model}? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Left the character settings alone.")
            return
    registry, _ = _registry_and_profiles(root, cfg)
    if registry is None:
        return
    cleared = overrides.clear(registry, [row.id for row in rows])
    for character_id, keys in cleared.items():
        print(f"Cleared {', '.join(keys)} for {character_id}.")
    if cleared:
        print("Restart YuriOS for the change to take effect.")


# --- the .env knobs, from the terminal (SPEC §11) ----------------------------
#
# The same table the settings panel renders (`yurios/envfile.py`), so a knob is
# spelled, typed and validated identically whichever surface you reach for. What
# differs is the listing: a browser can afford to show two hundred fields at
# once and a terminal cannot, so this prints the curated groups plus whatever
# else this installation has actually changed, and `--all` prints the rest.

def _settings_cfg(root: Path):
    return _configured_cfg(root)


def _current(field: dict, cfg) -> str:
    """One knob's value as a line of terminal output — never a secret's."""
    if field["type"] == "password":
        return "configured" if getattr(cfg, field["attr"], "") else "not configured"
    value = envfile.display(field, cfg)
    if field["type"] == "bool":
        return "true" if value else "false"
    text = str(value)
    return text if text else "(empty)"


def _is_default(field: dict, cfg) -> bool:
    model_field = getattr(type(cfg), "model_fields", {}).get(field["attr"])
    if model_field is None:
        return False
    return getattr(cfg, field["attr"], None) == model_field.default


def _print_settings(cfg, *, group: str | None, show_all: bool) -> None:
    wanted = (group or "").strip().lower()
    shown = 0
    for entry in envfile.groups_for(cfg):
        if wanted and wanted not in entry["group"].lower():
            continue
        curated = any(entry["group"] == g["group"] for g in envfile.CURATED)
        # Naming a group is asking to see it. Without `wanted` here, asking for
        # the one section you came to configure prints "nothing to show"
        # whenever every knob in it is still at its default — which is exactly
        # when you are configuring it.
        fields = [f for f in entry["fields"]
                  if show_all or wanted or curated or not _is_default(f, cfg)]
        if not fields:
            continue
        print(f"\n{entry['group']}")
        width = max(len(f["key"]) for f in fields)
        for field in fields:
            print(f"  {field['key']:<{width}}  {_current(field, cfg)}")
            if field.get("help") and (show_all or wanted):
                print(f"  {'':<{width}}  {field['help']}")
        shown += len(fields)
    if not shown:
        print("nothing to show" + (f" for {group!r}" if group else ""))
    elif not show_all and not wanted:
        print("\nOnly the common knobs and the ones this installation has changed. "
              "`yurios settings --all` lists every one.")


def _choices(field: dict) -> None:
    """The vocabulary a closed field is written in, printed under its value.

    Reading `MIND_TOOL_ALLOWLIST` and being told only that it is empty is the
    whole of the problem this answers: the value is a list of names, and the
    names appear nowhere you would think to look. So a field with options names
    them, with what each one does when the table says.
    """
    options = field.get("options") or []
    if not options:
        return
    detail = field.get("option_detail") or {}
    notes = field.get("option_groups") or {}
    print("  one of:" if field["type"] == "select" else
          "  any of these, comma-separated:")
    width = max(len(str(name)) for name in options)
    heading = None
    for name in options:
        about = detail.get(name, {})
        if about.get("group") != heading:
            heading = about.get("group")
            print(f"\n  {heading} — {notes[heading]}" if notes.get(heading)
                  else f"\n  {heading}")
        said = "  ".join(part for part in
                         (about.get("help", ""), about.get("note", "")) if part)
        print(f"    {name:<{width}}  {said}".rstrip())


def _show_one(cfg, key: str) -> int:
    field = envfile.fields_by_key(cfg).get(key.upper())
    if field is None:
        print(f"{key.upper()}: this build has no such setting", file=sys.stderr)
        return 1
    print(f"{field['key']}={_current(field, cfg)}")
    if field.get("help"):
        print(f"  {field['help']}")
    _choices(field)
    return 0


def command_settings(args) -> int:
    root = _root()
    cfg = _settings_cfg(root)
    assignments = [item for item in args.item if "=" in item]
    lookups = [item for item in args.item if "=" not in item]
    if lookups and (assignments or args.unset or args.reach_out):
        print("Read or write, not both: give KEY on its own, or KEY=VALUE to set it.",
              file=sys.stderr)
        return 1
    if lookups:
        return max(_show_one(cfg, key) for key in lookups)
    if not assignments and not args.unset and not args.reach_out:
        _print_settings(cfg, group=args.group, show_all=args.all)
        return 0

    table = envfile.fields_by_key(cfg)
    payload: dict[str, object] = {}
    if args.reach_out:                  # first, so a KEY=VALUE beside it wins
        payload.update(next(p["values"] for p in envfile.REACH_OUT_PRESETS
                            if p["id"] == args.reach_out))
    for item in assignments:
        key, _, raw = item.partition("=")
        key = key.strip().upper()
        field = table.get(key)
        if field is None:
            print(f"{key}: this build has no such setting", file=sys.stderr)
            return 1
        if field["type"] == "password" and not raw.strip():
            print(f"{key}: a blank secret means 'keep what is there'. "
                  f"Use `yurios settings --unset {key}` to clear it.", file=sys.stderr)
            return 1
        payload[key] = raw
    for key in args.unset:
        key = key.strip().upper()
        field = table.get(key)
        if field is None:
            print(f"{key}: this build has no such setting", file=sys.stderr)
            return 1
        payload[key] = None if field["type"] == "password" else ""

    try:
        written, _ = envfile.apply(cfg, payload, path=_env_path(root))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    for key in written:
        print(f"{key} saved to {_env_path(root)}")
    name = launcher.cli_name()          # as this terminal can run it (SPEC §45.6)
    if "OWNER_TOKEN" in written:
        print("The owner token changed: every open session is signed out. "
              f"`{name} pair` shows the new one as a QR code.")
    if ("REMOTE_HOST_COMMANDS" in written
            and envfile.format_value(table["REMOTE_HOST_COMMANDS"],
                                     payload["REMOTE_HOST_COMMANDS"]) == "true"):
        print(f"Warning: {envfile.REMOTE_COMMANDS_RISK}")
    print(f"Restart before she reads it: `{name} restart`.")
    return 0


# --- pairing a phone (SPEC §11.1) --------------------------------------------

def _pair_over_api(cfg, *, rotate: bool) -> dict | None:
    """Ask the running daemon, so a rotated token applies without a restart.

    Only the server can do that — it holds the boundary the token is checked
    against — so this is the preferred path whenever she is up, and the local
    one below is what happens when she is not.
    """
    # Not `cfg.host`: a wildcard bind is not an address, and it would travel as
    # the Host header and come back offered as somewhere to point a phone.
    try:
        response = (_ask(cfg, "POST", "/api/pairing/token", timeout=5.0) if rotate
                    else _ask(cfg, "GET", "/api/pairing", timeout=5.0))
        if response.status_code in (401, 403):
            return None            # .env has drifted from the running token
        response.raise_for_status()
        return dict(response.json())
    except httpx.HTTPError:
        return None


def _pair_locally(cfg, root: Path, *, rotate: bool) -> dict:
    token = str(cfg.owner_token or "")
    if rotate or not token:
        token = generate_owner_token()
        envfile.apply(cfg, {"OWNER_TOKEN": token}, path=_env_path(root))
    described = pairing.describe(cfg, token, live=False)
    described["token"] = token
    return described


def command_pair(args) -> int:
    root = _root()
    cfg = _configured_cfg(root)
    rotate = bool(args.new) or not str(cfg.owner_token or "")
    name = launcher.cli_name()          # as this terminal can run it (SPEC §45.6)
    described = _pair_over_api(cfg, rotate=rotate)
    if described is None:
        described = _pair_locally(cfg, root, rotate=rotate)
        if rotate:
            print("She is not answering, so the new token was written to .env only — "
                  "start or restart her before it works.")
    elif rotate:
        print("A new owner token is live: every open session is signed out.")

    # From the answer, not from `.env`: when she is up, the token that matters is
    # the one her boundary is honouring, and only it can mint the link's code.
    token = str(described.get("token") or "")
    code = str(described.get("code") or "")
    if not token:
        print(f"No owner token is configured. `{name} pair --new` makes one.",
              file=sys.stderr)
        return 1

    detected = [str(origin) for origin in described.get("origins") or []]
    host = str(described.get("host") or "")
    port = int(described.get("port") or cfg.port)
    walled_in = not described.get("reachable") and is_loopback(host)
    walled_in_why = (
        f"HOST={host} is loopback, so nothing off this machine can reach her. "
        "To reach her from a phone on your tailnet, publish her with "
        f"`tailscale serve --bg http://127.0.0.1:{port}`; for the LAN, set HOST=0.0.0.0 "
        f"and restart (`{name} settings HOST=0.0.0.0`).")

    def no_link(origin: str) -> str:
        # Only the running house can mint the code a link carries, and the token
        # does not go in one (SPEC §11.1): it is typed into her sign-in page.
        return (f"No sign-in link: she isn't running, or is running with another token. "
                f"Start or restart her and run `{name} pair` again, or open "
                f"{origin}/auth and enter the token.")

    if args.url and pairing.only_this_machine(args.url):
        # This machine's own browser, not a phone (SPEC §11.1): no code, and the
        # phone gets told where it should be pointed instead.
        origin = args.url.rstrip("/")
        print(f"\nOwner token: {token}")
        if code:
            print(f"Sign-in link: {pairing.link(origin, code)}\n")
            print(f"Open it in a browser on this machine. It opens {origin} signed in, "
                  f"once, within {PAIRING_CODE_SECONDS / 60:.0f} minutes. A phone cannot open "
                  "this address, so there is no code to scan.")
        else:
            print(no_link(origin))
        if detected:
            print(f"\nTo sign in a phone, run `{name} pair`: its code opens "
                  f"{detected[0]}.")
        elif walled_in:
            print(f"\n{walled_in_why} Then `{name} pair` draws a code for a phone.")
        else:
            print("\nNo address on this machine looks reachable from a phone. Name the "
                  f"one it uses: `{name} pair --url http://your-host:port`.")
        return 0

    origins = [args.url.rstrip("/")] if args.url else detected
    if walled_in and origins and pairing.straight_to_her(origins[0], port):
        # The restart this address needs voids every unspent code (SPEC §11.1), so
        # one drawn now would be dead by the time the phone could load it.
        print(f"{walled_in_why} Then run `{name} pair --url {origins[0]}` for a code "
              "to scan: one made before the restart would not work after it.")
        print(f"\nOwner token: {token}")
        return 0
    if walled_in and origins:
        print(f"HOST={host} is loopback, so {origins[0]} reaches her only if a proxy "
              f"on this machine forwards it to http://127.0.0.1:{port}.")
    elif walled_in:
        print(walled_in_why)
    if not origins:
        print("No address on this machine looks reachable from a phone. "
              f"Pass the one to use: `{name} pair --url http://your-host:port`.",
              file=sys.stderr)
        return 1

    chosen = origins[0]
    print(f"\nOwner token: {token}")
    if code:
        url = pairing.link(chosen, code)
        print(f"Pairing link: {url}\n")
        print(qr.terminal(qr.encode(url), color=not args.no_color))
        print(f"\nScan it with the phone's camera. It opens {chosen} already signed "
              f"in. It works once, within {PAIRING_CODE_SECONDS / 60:.0f} minutes; run "
              f"`{name} pair` again for another device.")
    else:
        print(no_link(chosen))
    if len(origins) > 1:
        print("\nOther addresses this machine has, if that one is not the right "
              "network:")
        for other in origins[1:]:
            print(f"  {other}   ({name} pair --url {other})")
    return 0


def command_download(args) -> int:
    root = _root()
    cfg = _configured_cfg(root)
    model = normalize_model(args.model or cfg.chat_model)
    if not is_configured(model):
        print("No GGUF model is selected. Run `yurios configure` first.", file=sys.stderr)
        return 2
    try:
        print(download_gguf(cfg, model))
    except Exception as exc:
        print(f"Download failed: {exc}", file=sys.stderr)
        return 1
    return 0


def _status_line(label: str, value: object, *, indent: str = "  ") -> str:
    return f"{indent}{label:<10} {value}"


def _status_row(label: str, value: object) -> None:
    print(_status_line(label, value))


def _voice_status(voice: object) -> str:
    """Make the health endpoint's voice details useful in a terminal."""
    if not isinstance(voice, dict):
        return str(voice or "unknown")
    if voice.get("state"):
        return str(voice["state"])
    state = "ready" if voice.get("ready") else (
        "loaded" if voice.get("loaded") else "unloaded")
    parts = [f"{voice.get('listeners', 0)} listeners",
             f"{voice.get('loads', 0)} loads"]
    for name in ("stt", "tts", "vad"):
        if voice.get(name):
            parts.append(f"{name.upper()} {voice[name]}")
    return f"{state} ({'; '.join(parts)})"


def _context_status(context: object) -> str:
    """Summarise the last prompt measurement without inventing a window size."""
    if not isinstance(context, dict):
        return "unavailable"
    used = context.get("used")
    if not isinstance(used, int):
        return "unavailable"
    reserve = context.get("reserve")
    reserve_text = f"; {reserve:,} reserved" if isinstance(reserve, int) else ""
    exact = "exact" if context.get("exact") else "estimated"
    limit = context.get("limit")
    if not isinstance(limit, int) or limit <= 0:
        return f"{used:,} tokens ({exact}; window unknown{reserve_text})"
    pct = context.get("pct")
    pct_text = f"; {pct:g}%" if isinstance(pct, (int, float)) else ""
    source = context.get("limit_source")
    source_text = f"; {source}" if source else ""
    return f"{used:,} / {limit:,} tokens ({exact}{pct_text}{source_text}{reserve_text})"


def _character_records(payload: object) -> tuple[object, list[dict]] | None:
    """Return the host registry, or None for a direct single-character server."""
    if not isinstance(payload, dict) or not isinstance(payload.get("characters"), list):
        return None
    return payload.get("primary"), [
        character for character in payload["characters"] if isinstance(character, dict)]


def _runtime_rows(status: dict, *, indent: str, configured_model: object = None) -> list[str]:
    """The per-character portion of `status`, shared by root and host output."""
    rows = []
    active_model = status.get("model") or "unknown"
    rows.append(_status_line("Model", active_model, indent=indent))
    device = status.get("model_device")
    if isinstance(device, dict) and device.get("detail"):
        # where a direct gguf/ model landed (§2.4) — a CPU beside an idle GPU
        # is the answer to "why is she so slow?", so it is never left to the log
        mark = "  ← slow" if device.get("warn") else ""
        rows.append(_status_line("Runs on", f"{device['detail']}{mark}", indent=indent))
    if configured_model and active_model != configured_model:
        rows.append(_status_line("Configured", f"{configured_model} (restart required)",
                                 indent=indent))
    if not status.get("model_configured", True):
        rows.append(_status_line(
            "Setup", "model selection required (`yurios configure` or dashboard)",
            indent=indent))
    rows.append(_status_line("Utility", status.get("utility_model") or "disabled",
                             indent=indent))
    rows.append(_status_line("Context", _context_status(status.get("context")), indent=indent))
    rows.append(_status_line("Voice", _voice_status(status.get("voice")), indent=indent))
    tools = status.get("tools") or "unknown"
    count = status.get("tool_count")
    tools_text = (f"{tools} ({count} discovered)"
                  if isinstance(count, int) and count else tools)
    rows.append(_status_line("Tools", tools_text, indent=indent))
    rows.append(_status_line("Web", status.get("web") or "off", indent=indent))
    rows.append(_status_line("Camera", status.get("selfies") or "off", indent=indent))
    mind = status.get("mind") or "unknown"
    activity = status.get("activity")
    rows.append(_status_line("Mind", f"{mind} ({activity})" if activity else mind,
                             indent=indent))
    rows.append(_status_line("Channels", status.get("channels") or "off", indent=indent))
    viewers = status.get("viewers")
    rows.append(_status_line("Viewers", viewers if isinstance(viewers, int) else "unknown",
                             indent=indent))
    return rows


#: The two uuids the AppIndicator extension ships under — Ubuntu forks it under
#: its own name, so removing it means trying both.
_TRAY_UUIDS = ("ubuntu-appindicators@ubuntu.com",
               "appindicatorsupport@rgcjonas.gmail.com")
_TRAY_PACKAGE = "gnome-shell-extension-appindicator"


def command_tray(args) -> int:
    """Turn her tray icon on or off, say what it is doing, or take the GNOME
    tray host back off the machine.

    `off` is the reversible one and only touches this project's .env. `remove`
    is the one that undoes what install.sh did to the desktop, so it asks first.
    """
    root = _root()
    action = getattr(args, "action", None) or "status"

    if action == "status":
        cfg = _configured_cfg(root)
        print("YuriOS tray")
        _status_row("Setting", f"TRAY_ENABLED={'true' if cfg.tray_enabled else 'false'}")
        try:
            response = _ask(cfg, "GET", "/api/tray", timeout=2.0)
            if response.status_code == 404:
                # A daemon older than this endpoint. Worth saying precisely:
                # "not answering" would send someone looking for a crash.
                _status_row("Daemon", "running, but predates the tray — restart it")
            else:
                payload = response.json()
                _status_row("Daemon",
                            f"{payload.get('state')} — {payload.get('detail')}")
        except Exception:                   # noqa: BLE001
            _status_row("Daemon", "not answering (is it running?)")
        host = _tray_host_present()
        _status_row("Tray host", "present" if host else
                    "none on this session — nothing can draw an icon")
        return 0

    if action in ("on", "off"):
        update_env(_env_path(root), {"TRAY_ENABLED": "true" if action == "on" else "false"},
                   section="# --- tray icon ---")
        print(f"TRAY_ENABLED={'true' if action == 'on' else 'false'}. "
              f"Run `yurios restart` for it to take effect.")
        return 0

    # remove: undo the desktop change, not just the setting.
    if not args.yes:
        if not sys.stdin.isatty():
            print("Refusing unattended removal; rerun with `yurios tray remove --yes`.",
                  file=sys.stderr)
            return 1
        print(f"This disables her tray icon and removes the system package "
              f"{_TRAY_PACKAGE}, which other programs may also be using for "
              f"their own tray icons.")
        if input("Remove it? [y/N]: ").strip().lower() not in ("y", "yes"):
            print("Left alone.")
            return 0

    update_env(_env_path(root), {"TRAY_ENABLED": "false"},
               section="# --- tray icon ---")
    for uuid in _TRAY_UUIDS:
        subprocess.run(["gnome-extensions", "disable", uuid],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    if shutil.which("apt-get"):
        removal = ["sudo", "apt-get", "remove", "-y", _TRAY_PACKAGE]
    elif shutil.which("dnf"):
        removal = ["sudo", "dnf", "remove", "-y", _TRAY_PACKAGE]
    elif shutil.which("zypper"):
        removal = ["sudo", "zypper", "--non-interactive", "remove", _TRAY_PACKAGE]
    else:
        print("TRAY_ENABLED=false. No package manager I know how to use here — "
              f"remove {_TRAY_PACKAGE} by hand if you want the extension gone.")
        return 0
    print(f"Running: {' '.join(removal)}")
    result = subprocess.run(removal, check=False)
    if result.returncode != 0:
        print("Package removal failed; her tray icon is off either way.",
              file=sys.stderr)
        return 1
    print("Removed. Log out and back in to clear it from the shell.")
    return 0


def _tray_host_present() -> bool:
    """Whether this session has somewhere to draw a tray icon right now: the
    taskbar on Windows, a tray host on the session bus on Linux."""
    if sys.platform == "win32":
        from yurios.world.tray_windows import area_present
        return area_present()
    if not shutil.which("busctl"):
        return False
    try:
        listing = subprocess.run(["busctl", "--user", "list"], capture_output=True,
                                 text=True, timeout=5, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return "StatusNotifierWatcher" in listing


def command_status(args) -> int:
    root = _root()
    cfg = _configured_cfg(root)
    pid = _read_pid(_pid_path(root))
    try:
        response = _ask(cfg, "GET", "/api/health", timeout=2.0)
        response.raise_for_status()
        status = response.json()
        if not isinstance(status, dict):
            raise ValueError("health endpoint did not return an object")
    except (httpx.HTTPError, ValueError) as exc:
        print("YuriOS status")
        _status_row("Daemon", "running (not answering)" if pid else "stopped")
        _status_row("Address", _shown(cfg))
        if isinstance(exc, NotThisMachine):
            _status_row("Problem", str(exc))
        _status_row("Model", f"configured: {cfg.chat_model}")
        # "She's not running" is only half an answer; the supervisor wrote the
        # other half when she went down.
        summary = daemon.exit_summary(daemon.last_exit(root))
        if summary:
            _status_row("Last exit", summary)
        return 1
    try:
        characters_response = _ask(cfg, "GET", "/api/characters", timeout=2.0)
        characters_response.raise_for_status()
        characters = _character_records(characters_response.json())
    except (httpx.HTTPError, ValueError):
        # A direct single-character server does not mount the character registry.
        characters = None
    print("YuriOS status")
    _status_row("Daemon", "running" + (f" (pid {pid})" if pid else ""))
    _status_row("Address", _shown(cfg))
    degraded = status.get("degraded")
    if isinstance(degraded, list) and degraded:
        # She answers, so the daemon is "running" — the endpoint is where the
        # difference between up and working lives (§3's honesty rule).
        _status_row("Health", "degraded: " + "; ".join(str(item) for item in degraded))
    crash = daemon.last_exit(root)
    if crash and not crash.get("requested"):
        _status_row("Restarted", f"after {daemon.exit_summary(crash)}")
    if characters is None:
        _status_row("Primary", status.get("character") or "unknown")
        for row in _runtime_rows(status, indent="  ", configured_model=cfg.chat_model):
            print(row)
        return 0

    primary, records = characters
    print("  Characters")
    for index, record in enumerate(records):
        character_id = str(record.get("id") or "unknown")
        name = str(record.get("name") or character_id)
        marker = "*" if character_id == primary else " "
        print(f"    {marker} {name} [{character_id}]")
        character_status = status if character_id == primary else None
        if character_status is None and record.get("runtime_state") == "ready":
            try:
                detail_response = _ask(
                    cfg, "GET", f"/api/characters/{character_id}/health", timeout=2.0)
                detail_response.raise_for_status()
                detail = detail_response.json()
                character_status = detail if isinstance(detail, dict) else None
            except (httpx.HTTPError, ValueError):
                character_status = None
        if character_status is not None:
            for row in _runtime_rows(character_status, indent="      ",
                                     configured_model=record.get("model")):
                print(row)
        else:
            runtime = str(record.get("runtime_state") or "unknown")
            state = str(record.get("state") or runtime)
            detail = runtime if runtime == state else f"{runtime}; {state}"
            if record.get("error"):
                detail += f"; {record['error']}"
            print(_status_line("Status", detail, indent="      "))
        if index < len(records) - 1:
            print()
    return 0


def command_log(args) -> int:
    """The end of the daemon log — it grows for the life of an installation, so
    the default reads the last screenful rather than loading all of it."""
    root = _root()
    log_path = daemon.log_path(root)
    lines = getattr(args, "lines", _LOG_TAIL_LINES)
    follow = getattr(args, "follow", False)
    try:
        sys.stdout.write(log_path.read_text(encoding="utf-8") if getattr(args, "all", False)
                         else daemon.tail(log_path, lines))
    except FileNotFoundError:
        print(f"No YuriOS log found at {log_path}.", file=sys.stderr)
        return 1
    if not follow:
        return 0
    sys.stdout.flush()
    return _follow_log(log_path)


def _follow_log(log_path: Path) -> int:
    """Print new lines as they land, until Ctrl+C. The supervisor appends to
    this same path across restarts, so a crash and its recovery both arrive
    here without reopening anything."""
    try:
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(0, os.SEEK_END)
            while True:
                chunk = fh.read()
                if chunk:
                    sys.stdout.write(chunk)
                    sys.stdout.flush()
                else:
                    time.sleep(_POLL_INTERVAL_SECONDS)
    except KeyboardInterrupt:
        return 0
    except OSError as exc:
        print(f"Stopped following {log_path}: {exc}", file=sys.stderr)
        return 1


def command_doctor(args) -> int:
    """Report configured backends and optionally check model connections, or
    write a redacted support bundle (SPEC §36.7)."""
    bundle = getattr(args, "bundle", None)
    if bundle is not None:
        from yurios.support import write_bundle

        path = write_bundle(_root(), None if bundle is True else bundle)
        print(f"Wrote {path}\n"
              "Nothing was sent anywhere. Open it and read log-tail.txt before you "
              "attach it to an issue: secrets are scrubbed, but a log can still name "
              "a page she read.")
        return 0
    from yurios.doctor import main

    return main(probe_models=True) if args.probe_model else main()


# Where install.sh also links the launcher when ~/.local/bin wasn't on the
# installing shell's PATH, so `yurios` works in that terminal at once. Keep in
# step with install_launcher's list.
_EXTRA_LAUNCHER_DIRS = ("/opt/homebrew/bin", "/usr/local/bin",
                        "/home/linuxbrew/.linuxbrew/bin")


def _extra_launchers(expected: Path) -> list[Path]:
    """The extra launcher links that point at this venv's yurios — only those."""
    found = []
    for d in [*map(Path, _EXTRA_LAUNCHER_DIRS), Path.home() / "bin"]:
        link = d / "yurios"
        if link.is_symlink() and link.resolve() == expected:
            found.append(link)
    return found


def _kept_data(root: Path) -> None:
    print(f"Settings and local data kept at {root}.")
    try:
        from yurios.app.providers import gguf
        from yurios.storage import retained

        cfg = _configured_cfg(root)
        print(f"Characters, memories and conversations: {root / cfg.data_dir}")
        print(f"Language model downloads: {root / gguf.cache_directory(cfg)}")
        print(retained(root))
    except Exception:  # A damaged install must still finish uninstalling.
        print("Storage estimate unavailable. Check your saved character and model folders.")
    print("Reinstall with this data folder to restore your setup. Back it up before removing "
          "anything. A model shared with another installation still takes up space there.")


def command_uninstall(args) -> int:
    """Remove the launcher and venv created by install.sh, but not project data."""
    root = _root().resolve()
    if paths.packaged():
        return _uninstall_packaged(args, root)
    venv_dir = Path(sys.prefix).resolve()
    expected_venv = (root / ".venv").resolve()
    link = Path.home() / ".local" / "bin" / "yurios"
    expected_launcher = (venv_dir / "bin" / "yurios").resolve()

    if venv_dir != expected_venv:
        print("Refusing to uninstall: yurios is not running from this project's .venv.",
              file=sys.stderr)
        return 1
    if link.is_symlink() and link.resolve() != expected_launcher:
        print(f"Refusing to remove {link}: it is not this YuriOS launcher's symlink.",
              file=sys.stderr)
        return 1
    if link.exists() and not link.is_symlink():
        print(f"Refusing to remove {link}: it is not this YuriOS launcher's symlink.",
              file=sys.stderr)
        return 1
    if not args.yes:
        if not sys.stdin.isatty():
            print(f"Refusing unattended uninstall; rerun with "
                  f"`{launcher.cli_name()} uninstall --yes`.",
                  file=sys.stderr)
            return 2
        answer = input(f"Remove {link} and {venv_dir}? [y/N] ").strip().lower()
        if answer not in {"y", "yes"}:
            print("Uninstall cancelled.")
            return 0
    if command_stop(args):
        return 1
    if not _wait_for_shutdown(_configured_cfg(root)):
        print("YuriOS is still serving requests; refusing to uninstall.", file=sys.stderr)
        return 1
    link.unlink(missing_ok=True)
    for extra in _extra_launchers(expected_launcher):
        extra.unlink(missing_ok=True)
    print("Removed the YuriOS launcher. Removing the virtual environment.")
    print("Project files, .env, .yurios, and downloaded models were preserved.")
    _kept_data(root)
    sys.stdout.flush()
    # Replacing this process avoids deleting files while this interpreter can still write them.
    try:
        os.execv("/bin/rm", ["rm", "-rf", str(venv_dir)])
    except OSError as exc:
        print(f"Could not remove {venv_dir}: {exc}", file=sys.stderr)
        return 1
    return 0


def _uninstall_packaged(args, root: Path) -> int:
    """A packaged program is one file (or folder) nothing else points into, so
    uninstalling it is: stop her, take our desktop entries back, and say what
    is left. Her data folder stays unless the person deletes it (SPEC §45.6)."""
    if sys.platform == "win32":
        # The installer's uninstaller asks, and says what it removes (SPEC §45.9).
        return _uninstall_windows(root)
    app = macsetup.app_bundle()
    if app is not None:
        return _uninstall_mac(args, root, app)
    if not args.yes:
        if not sys.stdin.isatty():
            print(f"Refusing unattended uninstall; rerun with "
                  f"`{launcher.cli_name()} uninstall --yes`.",
                  file=sys.stderr)
            return 2
        answer = input("Stop YuriOS and remove its menu and login entries and its "
                       "`yurios` command? [y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            print("Uninstall cancelled.")
            return 0
    if command_stop(args):
        return 1
    for kind in ("menu", "login"):
        launcher.remove_entry(kind)
    command = launcher.remove_command()
    launcher.remove_thumbnails()
    launcher.forget(root)               # a reinstall is a first launch (SPEC §45.6)
    image = launcher.appimage()
    print("Removed YuriOS's menu and login entries"
          + (f" and the `yurios` command ({launcher.command_path()})." if command else "."))
    if image is not None:
        print(f"Delete {image} to remove the program.")
    _kept_data(root)
    return 0


def _uninstall_mac(args, root: Path, app: Path) -> int:
    """macOS (SPEC §45.10): stop her, take back the login entry and the
    `yurios` command, and say what is left. The app is the person's to move to
    the Bin, which a running program can't do for itself."""
    if not args.yes:
        if not sys.stdin.isatty():
            print(f"Refusing unattended uninstall; rerun with "
                  f"`{launcher.cli_name()} uninstall --yes`.", file=sys.stderr)
            return 2
        answer = input("Stop YuriOS and remove its login item and its `yurios` command? "
                       "[y/N] ")
        if answer.strip().lower() not in {"y", "yes"}:
            print("Uninstall cancelled.")
            return 0
    if command_stop(args):
        return 1
    macsetup.login_off()
    command = launcher.remove_command()
    launcher.forget(root)               # a reinstall is a first launch (SPEC §45.6)
    print("Removed YuriOS's login item"
          + (f" and the `yurios` command ({launcher.command_path()})." if command else "."))
    print(f"Move {app} to the Bin to remove the program.")
    _kept_data(root)
    return 0


def _uninstall_windows(root: Path) -> int:
    """Windows: the installer's own uninstaller does it (SPEC §45.9) — it stops
    her, removes every version, the Start menu entry, the login entry and the
    `yurios` command, and asks before deleting her data. It can't remove the
    program this process runs from, so it is opened and this process ends."""
    from yurios import winsetup

    base = winsetup.install_dir()
    found = winsetup.start_uninstaller(base) if base is not None else None
    if found is None:
        print("This copy of YuriOS wasn't installed by the Windows installer: stop it "
              "with `yurios stop` and delete its folder.", file=sys.stderr)
        return 1
    print(f"The YuriOS uninstaller is open ({found}). It asks before deleting her data "
          f"in {root}.")
    return 0


def _launch_help(root: Path, exc: Exception) -> str:
    """A desktop notification can appear on a locked screen. Give a next
    step without echoing a configuration value, URL or exception payload."""
    if isinstance(exc, ValidationError):
        first = exc.errors(include_input=False)[0]["loc"]
        field = str(first[0]).lower() if first else ""
        what = field.upper() if field in Config.model_fields else "a setting"
        return (f"YuriOS couldn’t read {what}. Check the last change to your settings "
                f"in {_env_path(root)}, then open YuriOS again.")
    if isinstance(exc, OSError) and exc.errno == errno.ENOSPC:
        return f"The drive containing {root} is full. Free some space and open YuriOS again."
    if isinstance(exc, PermissionError) or (isinstance(exc, OSError) and exc.errno == errno.EROFS):
        return f"Check that your account can read and write files in {root}, then open YuriOS again."
    if isinstance(exc, NotThisMachine):
        return f"The saved HOST address isn’t on this computer. Check HOST in {_env_path(root)}."
    from yurios import seed

    # A missing executable never returns a git error code. subprocess raises
    # before ensure_repo has a chance to report a failed initialization.
    if isinstance(exc, seed.NoGit) or (
            isinstance(exc, FileNotFoundError) and exc.filename in ("git", "git.exe")):
        if paths.packaged():                 # it carries its own (SPEC §45.9)
            return ("YuriOS couldn’t run the copy of git it comes with. Download YuriOS again, "
                    "then open the new copy.")
        return "YuriOS keeps her history with git. Install git, then open YuriOS again."
    if isinstance(exc, seed.AlreadySeeded):
        return (f"Her folder in {root} has files in it but no character. Finish restoring it, "
                "or move it aside to start fresh, then open YuriOS again.")
    if isinstance(exc, seed.SeedError):
        return ("YuriOS couldn’t find the files a new character starts from. "
                "Download YuriOS again, then open the new copy.")
    return (f"YuriOS ran into a problem during startup ({type(exc).__name__}). "
            "Open it again.")


def _where_to_look(root: Path) -> str:
    """Where the whole error is. The log begins with the supervisor, so a launch
    that failed before it has none, and only a terminal shows what happened."""
    log = daemon.log_path(root)
    if log.is_file():
        return f"The log is at {log}."
    return f"For the full error, run `{launcher.cli_name()} start` in a terminal."


#: What uvicorn logs when another program holds her port, on each platform.
_PORT_TAKEN = ("address already in use", "only one usage of each socket address")


def _refused_start(root: Path, reason: str) -> str:
    """The next step after `command_start` printed `reason` and gave up."""
    message = next((line for line in reason.splitlines() if line.startswith("YuriOS ")), "")
    port_taken = ("Another program is using YuriOS’s network port. Close that program, or change "
                  f"PORT in {_env_path(root)}, then open YuriOS again.")
    if "nothing written to the log" in message or "gave up after" in message:
        return ("YuriOS took too long to start. Close other apps to free up memory, "
                "then open YuriOS again.")
    if "she answered 503: no active character" in message:
        return "YuriOS started, but none of your characters are running."
    if "owner authentication required" in message:
        return ("YuriOS is already running with a different owner token. Run "
                f"`{launcher.cli_name()} stop` in a terminal, then open YuriOS again.")
    if "she answered" in message:
        # Her own health check is a 200 or the 503 above. Anything else on her
        # port is a server that isn't her.
        return port_taken
    if "newer than this program" in reason:
        return ("This copy of YuriOS is too old to open your data. "
                "Open the newer version you used last.")
    if "starts in a row" in reason:
        tail = str((daemon.last_exit(root) or {}).get("log_tail") or "").lower()
        if any(words in tail for words in _PORT_TAKEN):
            return port_taken
        return ("YuriOS stopped after several failed starts. If you just changed a setting, "
                "change it back and try again.")
    if "can't write its lock file" in message:
        return f"Check for free space and permission to write in {root}, then try again."
    return "YuriOS didn’t finish starting. Open it again."


def command_open(args) -> int:  # noqa: ARG001 - argparse hands every command its args
    """Start her if she isn't running, then open the house in the browser, signed in.

    What a double-click runs. With no terminal to print to, a failure appears
    in the startup window or a desktop notification. This
    that covers an exception as much as a refusal: a `.env` that doesn't parse
    raises before anything can return a code."""
    root = _root()
    try:
        return _open(root)
    except Exception as exc:
        if startup.failed("YuriOS couldn't start", _launch_help(root, exc), _where_to_look(root)):
            return 1
        raise


def _browser_quit(root: Path):
    """Bind confirmation to this launch's held lock, never a port or a stale PID."""
    path = _pid_path(root)
    try:
        identity = path.lstat()
        pid = _read_pid(path)
        if not pid or pid <= 1 or pid == os.getpid() or path.is_symlink() or path.parent.is_symlink():
            return None
    except OSError:
        return None

    def stop() -> tuple[bool, str]:
        try:
            current = path.lstat()
            if (path.parent.is_symlink() or not os.path.samestat(identity, current)
                    or current.st_mtime_ns != identity.st_mtime_ns or _read_pid(path) != pid):
                return False, "This launch has changed. Open YuriOS again to check its status."
            processes.request_stop(pid)
        except OSError:
            return False, "Couldn’t confirm the running copy. Open YuriOS again to check its status."
        if not _wait_for_exit(path):
            return False, "YuriOS is taking longer to stop. Check again before reopening."
        return True, "The local service has stopped. You can close this window."

    return stop


def _open(root: Path) -> int:
    try:
        launcher.integrate(root)
        command = launcher.integrate_command(root)
    except OSError as exc:
        # The menu entry is a convenience; it is no reason not to open her.
        print(f"Could not update YuriOS's desktop entries: {exc}", file=sys.stderr)
        command = None
    startup.stage("Starting the local service…")
    failure = io.StringIO()
    with contextlib.redirect_stderr(_Tee(sys.stderr, failure)):
        code = command_start(argparse.Namespace(foreground=False))
    if code:
        startup.failed("YuriOS couldn't start", _refused_start(root, failure.getvalue()),
                       _where_to_look(root))
        return code
    if command is not None:
        # After she is up, so a first launch that fails says one thing — why.
        _announce_command(command)
    cfg = _configured_cfg(root)
    base = _base(cfg)
    startup.stage("Opening the switchboard…")
    quit_service = _browser_quit(root)
    if not launcher.open_url(launcher.signed_in_url(base, cfg.owner_token or "", "/")):
        print(f"No browser to open; she is at {base}/", file=sys.stderr)
        startup.failed("YuriOS is running", "Couldn’t open your browser. Check your default "
                       f"browser or open {base}/ yourself.", "The local service is still running.",
                       quit_service=quit_service)
        return 1
    return 0


def _announce_command(command: Path) -> None:
    """Say once, to a terminal if there is one, that `yurios` now works there —
    and, when this session's PATH doesn't reach it yet, that a terminal finds it
    only after the next login (Ubuntu's `~/.profile` adds `~/.local/bin` only if
    it existed at login). Not as a notification: a double-click that opens her
    has nothing to report about a terminal nobody has opened."""
    if launcher.cli_name() == "yurios":
        body = "Type `yurios` in a terminal for its commands: `yurios stop`, `yurios status`…"
    elif sys.platform == "darwin":
        # macOS puts no ~/.local/bin on anyone's PATH, at login or ever (§45.10).
        body = (f"For its commands in a terminal, run {launcher.cli_name()} — "
                f"`{launcher.cli_name()} stop`, `{launcher.cli_name()} status`… — or add "
                f"{command.parent} to your PATH to type just `yurios`.")
    else:
        body = (f"Terminals find `yurios` from your next login. Until then, run "
                f"{launcher.cli_name()} — `{launcher.cli_name()} stop`, "
                f"`{launcher.cli_name()} status`…")
    print(body)


class _Tee:
    """Write to two streams: the terminal, and what a notification will quote."""

    def __init__(self, *streams) -> None:
        self.streams = streams

    def write(self, text: str) -> int:
        for stream in self.streams:
            try:
                stream.write(text)
            except (OSError, ValueError):   # a closed stderr under a launcher
                pass
        return len(text)

    def flush(self) -> None:
        for stream in self.streams:
            try:
                stream.flush()
            except (OSError, ValueError):
                pass


def _entry_command(args, kind: str, noun: str) -> int:
    """`yurios desktop` (the menu entry) and `yurios autostart` (open at login)."""
    if sys.platform == "win32":
        return _windows_entry_command(args, kind, noun)
    if sys.platform == "darwin":
        return _mac_entry_command(args, kind, noun)
    if not sys.platform.startswith("linux"):
        print(f"The {noun} is a Linux desktop entry; this system has none.", file=sys.stderr)
        return 1
    path = launcher.menu_path() if kind == "menu" else launcher.login_path()
    action = args.action
    if action == "status":
        if launcher.ours(path) and launcher.switched_off(path, kind):
            # Switched off in the desktop's own settings, in place: that is the
            # person's answer, and `on` here is how to take it back.
            print(f"{noun}: off — turned off in your desktop's settings ({path}); "
                  f"`yurios {'desktop' if kind == 'menu' else 'autostart'} on` turns it back on")
        elif launcher.ours(path):
            print(f"{noun}: on ({path})")
        elif path.exists():
            print(f"{noun}: {path} exists but is not YuriOS's own entry")
        else:
            print(f"{noun}: off")
        return 0
    if action == "on":
        try:
            written = launcher.install_entry(kind, launcher.entry_command(kind))
        except OSError as exc:
            print(f"Could not write the {noun}: {exc}", file=sys.stderr)
            return 1
        if kind == "menu":
            launcher.remember(_root(), menu=True)
        print(f"{noun}: on ({written})")
        return 0
    removed = launcher.remove_entry(kind)
    if kind == "menu":
        launcher.remember(_root(), menu=False)
    print(f"{noun}: off" + ("" if removed else " (there was none of YuriOS's)"))
    return 0


def _windows_entry_command(args, kind: str, noun: str) -> int:
    """The same two switches on Windows (SPEC §45.9). The login entry is a
    value under the user's Run key; the menu entry is the installer's Start
    menu shortcut, which its uninstaller takes away."""
    from yurios import winsetup

    base = winsetup.install_dir()
    if base is None:
        print(f"The {noun} belongs to the Windows installer; this copy of YuriOS "
              "wasn't installed by it.", file=sys.stderr)
        return 1
    if kind == "menu":
        if args.action == "status":
            print(f"{noun}: the Start menu's YuriOS entry, from the installer")
            return 0
        print("The Start menu entry is the installer's: right-click YuriOS in Start to "
              "unpin it, or remove YuriOS in Settings → Apps to take it away.",
              file=sys.stderr)
        return 1
    action = args.action
    if action == "status":
        state = winsetup.login_state()
        if state == "switched-off":
            print(f"{noun}: off — turned off in Settings → Apps → Startup; turn it back "
                  "on there")
        elif state == "foreign":
            print(f"{noun}: HKCU\\{winsetup.RUN_KEY}\\{winsetup.VALUE} exists but is not "
                  "YuriOS's own entry")
        else:
            print(f"{noun}: {state}")
        return 0
    if action == "on":
        try:
            state = winsetup.login_on(base)
        except OSError as exc:
            print(f"Could not write the {noun}: {exc}", file=sys.stderr)
            return 1
        if state == "switched-off":
            print(f"{noun}: still off — it was turned off in Settings → Apps → Startup, "
                  "which is where to turn it back on")
        else:
            print(f"{noun}: on")
        return 0
    removed = winsetup.login_off()
    print(f"{noun}: off" + ("" if removed else " (there was none of YuriOS's)"))
    return 0


def _mac_entry_command(args, kind: str, noun: str) -> int:
    """The same two switches on macOS (SPEC §45.10). The login entry is a
    LaunchAgent; the menu entry is the app itself, in Applications."""
    app = macsetup.app_bundle()
    if app is None:
        print(f"The {noun} belongs to the YuriOS app; this copy of YuriOS isn't one.",
              file=sys.stderr)
        return 1
    if kind == "menu":
        if args.action == "status":
            print(f"{noun}: the YuriOS app ({app}), which Launchpad and Spotlight find")
            return 0
        print("The app is its own entry: Launchpad and Spotlight find it wherever it is. "
              "Remove it from the Dock with Options → Remove from Dock.", file=sys.stderr)
        return 1
    path = macsetup.agent_path()
    action = args.action
    if action == "status":
        state = macsetup.login_state()
        if state == "switched-off":
            print(f"{noun}: off — turned off in System Settings → General → Login Items; "
                  "turn it back on there")
        elif state == "foreign":
            print(f"{noun}: {path} exists but is not YuriOS's own login item")
        else:
            print(f"{noun}: {state}" + (f" ({path})" if state == "on" else ""))
        return 0
    if action == "on":
        try:
            state = macsetup.login_on(app)
        except OSError as exc:
            print(f"Could not write the {noun}: {exc}", file=sys.stderr)
            return 1
        if state == "switched-off":
            print(f"{noun}: still off — it was turned off in System Settings → General → "
                  "Login Items, which is where to turn it back on")
        else:
            print(f"{noun}: on ({path})")
        return 0
    removed = macsetup.login_off()
    print(f"{noun}: off" + ("" if removed else " (there was none of YuriOS's)"))
    return 0


def command_desktop(args) -> int:
    return _entry_command(args, "menu", "menu entry")


def command_autostart(args) -> int:
    return _entry_command(args, "login", "start at login")


def command_daemon(args) -> int:
    """The supervisor, run as a `yurios` subcommand: how an AppImage starts one
    that holds its own mount (yurios/launcher.py)."""
    return daemon.main(["--root", str(args.root or _root()), *args.server])


def _start_search_instance(root: Path) -> None:
    """Bring her SearXNG container up alongside her (SPEC §7.7).

    Her hands are all in-process except this one: `web_search` talks to a
    service, and a service that isn't running is the difference between a
    companion who can look things up and one who errors every time she tries.
    So starting her starts it — but *only* reports when it can't, because a
    search instance is not a reason she doesn't boot. Same rule as the voice
    stack: degrade loudly, keep talking.
    """
    from yurios import searxng

    cfg = _configured_cfg(root)
    if getattr(cfg, "search_backend", "off") != "searxng":
        return
    ok, why = searxng.ensure_running(cfg, root)
    if ok:
        # Only claim the container when it IS ours — an instance somebody runs
        # another way is a fine thing to use and a wrong thing to take credit
        # for, since `yurios stop` won't touch it either.
        if searxng.state() == "running":
            print(f"Her search instance is up ({searxng.CONTAINER}).")
    else:
        print(f"Web search is configured but not available: {why}", file=sys.stderr)


def command_start(args) -> int:
    root = _root()
    private_state.tighten(root)
    pid_path = _pid_path(root)
    running = _read_pid(pid_path)
    if running:
        failure = _wait_for_ready(_configured_cfg(root))
        if failure:
            print(f"YuriOS daemon (pid {running}) is not ready: {failure}.", file=sys.stderr)
            return 1
        print(f"YuriOS is already running and ready (pid {running}).")
        return 0
    cfg = _configured_cfg(root)
    # Before anything is launched, and in both paths: a character whose record
    # overrides the house model connects somewhere `.env` never named, and the
    # first sign of it used to be a request to a server nobody configured.
    _report_character_connections(root, cfg)
    # …before the daemon either way: the foreground path is the one people use
    # when something is already wrong, and it should not be the path that
    # quietly skips a dependency.
    _start_search_instance(root)
    # A gguf/ route pays its one-time llama.cpp preflight on the first model use
    # after start — minutes of what looks like a hang. Say so up front; the
    # record the preflight leaves behind makes every later start skip it.
    if (cfg.chat_model or "").startswith("gguf/"):
        from yurios.app.providers import gguf

        if gguf.preflight_pending(cfg.chat_model, cfg):
            print("YuriOS will check that your model loads before the first reply. "
                  "This can take a few minutes. You can follow progress on the switchboard.")
    if args.foreground:
        from yurios.world.__main__ import main

        # The attached run takes the same runtime lock as the daemon: one
        # installation is one server, however it was started.
        try:
            lock = daemon.acquire(root)
        except OSError as exc:
            print(daemon.lock_failure(root, exc), file=sys.stderr)
            return 1
        if lock is None:
            print(f"YuriOS is already running (pid {_read_pid(pid_path)}).", file=sys.stderr)
            return 1
        try:
            main([])
        finally:
            lock.release()
        return 0
    log_path = daemon.log_path(root)
    # Probe the lock before detaching: on a full or read-only disk the
    # supervisor's stderr is /dev/null and its log can't be written either, so
    # `yurios start` would otherwise lose the reason it failed.
    try:
        probe = daemon.acquire(root)
    except OSError as exc:
        print(daemon.lock_failure(root, exc), file=sys.stderr)
        return 1
    if probe is None:
        failure = _wait_for_ready(cfg)
        if failure:
            print(f"YuriOS daemon is not ready: {failure}.", file=sys.stderr)
            return 1
        pid = _read_pid(pid_path)
        print(f"YuriOS is already running and ready{f' (pid {pid})' if pid else ''}.")
        return 0
    probe.release()
    # What's launched is the supervisor (yurios/daemon.py), not the server: it
    # owns the pid file, puts her back up when she dies, and leaves the reason
    # on disk when she stays down.
    # Under an AppImage the supervisor is the AppImage run again, so it holds a
    # mount of its own rather than this process's, which ends when we do
    # (yurios/launcher.py, SPEC §45.6).
    proc = processes.spawn_detached(launcher.supervisor_command(root),
                                    cwd=root, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.STDOUT)
    failure = _wait_for_ready(cfg, proc=proc)
    if failure:
        if proc.poll() is None:
            # Signal a graceful stop so the supervisor shuts down its child
            # server too: raw Popen.terminate() on Windows is TerminateProcess,
            # which leaves python -m yurios.world orphaned on the port.
            try:
                processes.request_stop(proc.pid)
                proc.wait(timeout=10)
            except (OSError, subprocess.TimeoutExpired):
                if proc.poll() is None:
                    proc.terminate()
        print(f"YuriOS failed to start: {failure}. See {log_path}", file=sys.stderr)
        summary = daemon.exit_summary(daemon.last_exit(root))
        if summary:
            print(f"Last exit: {summary}", file=sys.stderr)
        return 1
    # The pid that matters is whoever ended up holding the runtime, which is not
    # this supervisor if another start won the race.
    print(f"YuriOS started and is ready (pid {_read_pid(pid_path) or proc.pid}).")
    _report_tray(cfg)
    if cfg.owner_token:
        # The command as this terminal can run it: under an AppImage, `yurios`
        # may not be on its PATH yet (SPEC §45.6).
        name = launcher.cli_name()
        # The Mac has no tray yet; the app itself opens her signed in (§45.10).
        where = ("Open YuriOS from Applications" if macsetup.app_bundle() is not None
                 else "Open the dashboard from the tray")
        print(f"{where}, or run in a private terminal: "
              f"{name} pair --url http://localhost:{cfg.port}")
        print(f"To sign in a phone, run `{name} pair` for a code to scan.")
    else:
        print(f"Open {_shown(cfg)}")
    return 0


def _report_tray(cfg) -> None:
    """Say what happened to the tray icon, once, at start.

    An absent tray icon looks the same whether it is switched off, has no
    session bus, has no dbus-fast, or is simply waiting for a GNOME shell
    extension that loads at your next login. Only the daemon can tell those
    apart, so it is asked rather than guessed at."""
    try:
        response = _ask(cfg, "GET", "/api/tray", timeout=2.0)
        payload = response.json()
    except Exception:                       # noqa: BLE001 — never fail a start over this
        return
    state, detail = payload.get("state"), payload.get("detail", "")
    if state == "on":
        print(f"Her tray icon is up ({detail}).")
    elif state == "waiting":
        print(f"Tray icon: {detail}.")


def command_stop(args) -> int:
    root = _root()
    path = _pid_path(root)
    pid = _read_pid(path)
    # A daemon started before the runtime lock existed (upgrade in place) holds
    # nothing; it is still hers to stop, once its command line proves it is.
    legacy = daemon.unlocked_pid(path) if not pid else None
    pid = pid or legacy
    if not pid:
        # Nothing holds the lock, so an abandoned pid file names nobody.
        path.unlink(missing_ok=True)
        print("YuriOS is not running.")
        return 0
    try:
        processes.request_stop(pid)
    except OSError as exc:
        print(f"Could not signal YuriOS (pid {pid}): {exc}", file=sys.stderr)
        return 1
    if not _wait_for_exit(path):
        print(f"YuriOS did not stop within {_STOP_TIMEOUT_SECONDS:.0f} seconds (pid {pid}).",
              file=sys.stderr)
        return 1
    if legacy:
        path.unlink(missing_ok=True)       # nobody was holding it to clean it up
    print(f"Stopped YuriOS (pid {pid}).")
    return 0


def command_restart(args) -> int:
    """Replace the daemon so changes saved in .env become active."""
    if command_stop(args):
        return 1
    return command_start(args)


def _finish_cut_off_update(root: Path) -> None:
    """An update cut off part-way (a reboot mid-install) is finished or undone by
    the next launch, unless an update is running now and holds the lock (SPEC §45.8)."""
    from yurios import update

    state = update.read_state(root)
    if not state or state.get("phase") in update.FINISHED:
        return
    with update.update_lock(root) as mine:
        if mine:
            said = update.recover(root, update.running_program())
            if said:
                print(said, file=sys.stderr)


def _is_staging_path(path: Path) -> bool:
    """Whether *path* is an update candidate being preflighted, not an installed program."""
    parts = [p.lower() for p in path.parts]
    if any(parts[i:i + 2] == ["updates", "downloads"] for i in range(len(parts) - 1)):
        return True
    return path.name.startswith(".YuriOS-")


def main(argv: list[str] | None = None) -> int:
    # Check before even --version can point the installed command or login
    # item at a volume that will disappear on eject (SPEC §45.10).
    app = macsetup.app_bundle()
    misplaced = macsetup.misplaced(app) if app is not None else ""
    launch = launcher.launch_path()
    allow_refresh = (not misplaced and os.environ.get("YURIOS_NO_REFRESH") != "1"
                     and launch is not None and not _is_staging_path(launch))
    if allow_refresh:
        # Every launch from an AppImage or the macOS app, whatever the command —
        # before parsing, since `--version` and `--help` exit inside it. The
        # login entry naming where the program used to be would start nothing
        # at the next login, and the person who moved it may only ever run
        # `status` from the new place (SPEC §45.6, §45.10). Only the program
        # changes: the rest is the desktop's.
        try:
            launcher.refresh_entries()
        except OSError:
            pass
    if allow_refresh and launcher.appimage() is not None:
        try:
            launcher.write_thumbnails()     # her icon in the file manager
        except (OSError, ValueError):
            pass
    parser = argparse.ArgumentParser(prog="yurios")
    parser.add_argument("--version", action="version", version=launcher.version_text())
    sub = parser.add_subparsers(dest="command")
    configure = sub.add_parser("configure", help="choose a language model or selfie backend")
    configure.add_argument("--model", help="model id, or NONE")
    configure.add_argument("--provider", choices=tuple(PROVIDER_PREFIXES),
                           help="connection to configure; interactive mode offers all providers")
    configure.add_argument("--base-url", help="LM Studio, Ollama or OpenAI-compatible "
                                              "endpoint URL")
    configure.add_argument("--api-key", help="OpenRouter API key, or the server's with "
                                             "--provider lmstudio / openai_compatible "
                                             "(saved in .env)")
    configure.add_argument("--api-key-stdin", action="store_true",
                           help="read the API key from stdin (keeps it out of argv)")
    configure.add_argument("--clear-character-models", action="store_true",
                           help="clear every character's own model settings so they "
                                "use the configured one")
    configure.add_argument("--selfie-backend", choices=_SELFIE_BACKENDS,
                           help="configure the selfie route")
    configure.add_argument("--selfie-model", help="OpenRouter image model")
    configure.add_argument("--selfie-local-model",
                           help="path to a local .safetensors checkpoint for Diffusers")
    configure.set_defaults(func=command_configure)
    settings = sub.add_parser("settings", help="read or change the .env configuration")
    settings.add_argument("item", nargs="*", metavar="KEY[=VALUE]",
                          help="nothing lists them; KEY shows one; KEY=VALUE sets it")
    settings.add_argument("--group", help="only this group (any part of its name)")
    settings.add_argument("--all", action="store_true",
                          help="list every knob, not just the common and changed ones")
    settings.add_argument("--unset", action="append", default=[], metavar="KEY",
                          help="clear a setting back to its default")
    settings.add_argument("--reach-out", choices=[p["id"] for p in envfile.REACH_OUT_PRESETS],
                          help="how often she writes to you first: sets the reach-out "
                               "knobs together")
    settings.set_defaults(func=command_settings)
    pair = sub.add_parser("pair", help="show a QR code that signs a phone in")
    pair.add_argument("--new", action="store_true",
                      help="generate a fresh owner token first (signs out every session)")
    pair.add_argument("--url", help="pair against this origin instead of a detected one")
    pair.add_argument("--no-color", action="store_true",
                      help="draw the code with blocks instead of ANSI colour")
    pair.set_defaults(func=command_pair)
    download = sub.add_parser("download", help="download the selected GGUF model")
    download.add_argument("model", nargs="?", help="gguf/<Hugging Face repo>; defaults to CHAT_MODEL")
    download.set_defaults(func=command_download)
    status = sub.add_parser("status", help="show daemon and model status")
    status.set_defaults(func=command_status)
    log = sub.add_parser("log", help="print the end of the daemon log")
    log.add_argument("-n", "--lines", type=int, default=_LOG_TAIL_LINES,
                     help=f"how many trailing lines to print (default {_LOG_TAIL_LINES})")
    log.add_argument("--all", action="store_true", help="print the whole log")
    log.add_argument("-f", "--follow", action="store_true",
                     help="keep printing new lines until Ctrl+C")
    log.set_defaults(func=command_log)
    doctor = sub.add_parser("doctor", help="check configured backends and dependencies")
    doctor.add_argument("--probe-model", action="store_true",
                        help="check selected model endpoints (3-second timeout per request)")
    from yurios.ctl.util import here
    doctor.add_argument("--bundle", nargs="?", const=True, default=None, type=here,
                        metavar="PATH",
                        help="write a redacted support bundle to PATH (a folder or .zip; "
                             "default .yurios/support/). Sends nothing")
    doctor.set_defaults(func=command_doctor)
    tray = sub.add_parser("tray", help="her tray icon: status, on, off, or remove")
    tray.add_argument("action", nargs="?", default="status",
                      choices=["status", "on", "off", "remove"],
                      help="status (default), on, off, or remove the GNOME tray host")
    tray.add_argument("--yes", action="store_true",
                      help="skip the confirmation for `remove`")
    tray.set_defaults(func=command_tray)
    uninstall = sub.add_parser("uninstall", help="remove the global launcher and virtual environment")
    uninstall.add_argument("--yes", action="store_true", help="remove without prompting")
    uninstall.set_defaults(func=command_uninstall)
    start = sub.add_parser("start", help="start YuriOS as a background daemon")
    start.add_argument("--foreground", action="store_true", help="run attached to this terminal")
    start.set_defaults(func=command_start)
    stop = sub.add_parser("stop", help="stop the YuriOS daemon")
    stop.set_defaults(func=command_stop)
    restart = sub.add_parser("restart", help="restart the YuriOS daemon")
    restart.set_defaults(func=command_restart, foreground=False)
    open_ = sub.add_parser("open", help="start YuriOS if needed and open it in the browser")
    open_.set_defaults(func=command_open)
    desktop = sub.add_parser("desktop", help="her entry in the applications menu: "
                                             "status, on or off")
    desktop.add_argument("action", nargs="?", default="status", choices=["status", "on", "off"])
    desktop.set_defaults(func=command_desktop)
    autostart = sub.add_parser("autostart", help="start her when you log in: status, on or off")
    autostart.add_argument("action", nargs="?", default="status",
                           choices=["status", "on", "off"])
    autostart.set_defaults(func=command_autostart)
    # How `yurios start` launches a supervisor from an AppImage; not for people.
    supervise = sub.add_parser("daemon", help=argparse.SUPPRESS)
    supervise.add_argument("--root", default=None)
    supervise.add_argument("server", nargs="*")
    supervise.set_defaults(func=command_daemon)
    from yurios.ctl import register as register_ctl
    register_ctl(sub)
    from yurios.update_cli import register as register_update
    register_update(sub)
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        args = parser.parse_args(["start"])
    if misplaced and (args.command in ("open", "start", "restart", "daemon")
                      or (args.command == "autostart" and args.action == "on")):
        # Before preparing a house or stopping an existing one for a restart.
        print(misplaced, file=sys.stderr)
        if args.command == "open":
            launcher.notify("YuriOS can't start from here", misplaced)
        return 1
    # Knowing the installation isn't enough to be standing in it, and several
    # things still read the working directory: a bare `Config()` looks for `.env`
    # beside it, the relative settings it holds (`VAULT_DIR=./vault`,
    # `DATA_DIR=./data`) resolve against it, and `start --foreground` runs the
    # whole server in this process. So enter the installation before dispatch.
    # Nothing the user typed changes meaning: a subcommand that takes a path
    # resolves it while parsing, above (`yurios.ctl.util.here`).
    root = _root()
    if args.command == "open":
        return startup.run(root, lambda: _dispatch(args, root))
    return _dispatch(args, root)


def _dispatch(args: argparse.Namespace, root: Path) -> int:
    if paths.packaged():
        # No installer ran: the first command makes her data folder (SPEC §45).
        from yurios.firstrun import environment, prepare
        from yurios.seed import SeedError
        # First: seeding her Vault runs the git the package carries (§45.9).
        environment(root)
        try:
            prepare(root)
        except (OSError, SeedError) as exc:
            print(f"Cannot prepare YuriOS's data folder at {root}: {exc}", file=sys.stderr)
            if args.command == "open":
                startup.failed("YuriOS couldn't prepare its data folder", _launch_help(root, exc),
                               _where_to_look(root))
            return 1
        _finish_cut_off_update(root)
    try:
        os.chdir(root)
    except OSError as exc:
        print(f"Cannot enter the YuriOS installation at {root}: {exc}", file=sys.stderr)
        if args.command == "open":
            startup.failed("YuriOS couldn't open its data folder", _launch_help(root, exc),
                           _where_to_look(root))
        return 1
    previous_mask = os.umask(0o077)
    try:
        return args.func(args)
    finally:
        os.umask(previous_mask)


if __name__ == "__main__":
    raise SystemExit(main())
