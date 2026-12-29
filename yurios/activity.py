"""Owner choices for the house and each companion (SPEC §44.6).

The Config holds a runtime-only binding, never a grant supplied by a card.
Provider instances retain their original route. A live change invalidates old
work even if the replacement has the same display name.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import math
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import uuid

from yurios.app.vaultgit import atomic_write, file_lock
from yurios.kernel.clock import Clock

MODES = ("chat", "remember", "independent")
#: Each permission and the parts of her setup it was given for. Changing a part
#: voids the permissions that rest on it and no others: a new speech model is no
#: reason to stop her replies. Pictures rest on the chat model too, because it
#: writes and reviews their prompts.
RESTS_ON = {"replies": ("chat",), "reply_tools": ("chat",), "tools": ("chat",), "notify": ("chat",),
            "summaries": ("utility",), "autonomy": ("chat", "utility"),
            "memory": ("memory",), "embeddings": ("memory",),
            "research": ("search",), "images": ("images", "chat"), "voice": ("voice",)}
OPTIONS = frozenset(RESTS_ON)
PARTS = ("chat", "utility", "memory", "search", "images", "voice")
# A utility call made by a tick must never spend a summaries-only grant.
autonomous = ContextVar("autonomous", default=False)
# The embedder loads on a thread shared by the house. Pass the initiating
# permission to that worker and check again after the offline cache miss.
loading_memory: ContextVar[Any] = ContextVar("loading_memory", default=None)


class Denied(RuntimeError):
    pass


def _digest(*parts: Any) -> str:
    return hashlib.sha256(json.dumps(parts, ensure_ascii=True).encode()).hexdigest()


def local(cfg: Any, model: str) -> bool:
    if model in ("", "NONE") or model.startswith("gguf/"):
        return True
    if model.startswith("lm_studio/"):
        url = cfg.lmstudio_base_url
    elif model.startswith("ollama/"):
        url = cfg.ollama_base_url
    else:
        # A custom gateway on loopback can itself be a paid proxy.
        return False
    try:
        u = urlsplit(url)
        return (u.scheme in ("http", "https") and not u.username
                and u.hostname in ("localhost", "127.0.0.1", "::1"))
    except ValueError:
        return False


def destination(cfg: Any, model: str) -> str:
    for prefix, field in (("lm_studio/", "lmstudio_base_url"), ("ollama/", "ollama_base_url"),
                          ("openai_compatible/", "openai_compatible_base_url")):
        if model.startswith(prefix):
            try:
                url = urlsplit(getattr(cfg, field))
                return (url.hostname or "unknown") + (f":{url.port}" if url.port else "")
            except ValueError:
                return "unknown"
    if local(cfg, model):
        return "This computer"
    return ("OpenAI" if model.startswith("openai/") else "Anthropic"
            if model.startswith("anthropic/") else "OpenRouter")


def label(cfg: Any, model: str) -> str:
    if model in ("", "NONE"):
        return "Off"
    name = model if re.fullmatch(r"[\w.\-/:]{1,140}", model) and "://" not in model else "Custom model"
    return f"{name} · {destination(cfg, model)}"


def uses_online(cfg: Any) -> bool:
    """Whether anything she runs on is somebody else's: worth a look after an upgrade."""
    return (not local(cfg, cfg.chat_model) or not local(cfg, cfg.utility_model)
            or optional_services(cfg)["embed_remote"]
            or getattr(cfg, "selfie_backend", "off") == "openrouter")


def optional_services(cfg: Any) -> dict:
    embed = f"{cfg.embed_backend}/{cfg.embed_model}"
    model = cfg.embed_model if re.fullmatch(r"[\w.\-/]{1,140}", cfg.embed_model) else "Custom model"
    return {"memory": (label(cfg, embed) if cfg.embed_backend != "sentence_tf"
                       else f"{model} · Hugging Face, runs here"),
            "embed_remote": cfg.embed_backend != "sentence_tf" and not local(cfg, embed),
            "images": cfg.selfie_backend, "research": cfg.search_backend}


def review_token(nonce: str, record: Any, cfg: Any) -> str:
    return _digest(nonce, key(record), scopes(cfg))


def _route(cfg: Any, model: str) -> list:
    """The server and credential a model id is reached with, if it has any."""
    for prefix, fields in (
            ("lm_studio/", ("lmstudio_base_url", "lmstudio_api_key")),
            ("ollama/", ("ollama_base_url", "connection_api_key")),
            ("openai_compatible/", ("openai_compatible_base_url", "openai_compatible_api_key"))):
        if model.startswith(prefix):
            return [getattr(cfg, field, "") for field in fields]
    if local(cfg, model):
        return []
    for prefix, name in (("openai/", "OPENAI_API_KEY"), ("anthropic/", "ANTHROPIC_API_KEY")):
        if model.startswith(prefix):
            return [os.environ.get(name, "")]
    return [getattr(cfg, "openrouter_api_key", "")]


def _part(cfg: Any, part: str) -> list:
    def values(*names: str) -> list:
        return [getattr(cfg, name, "") for name in names]

    if part in ("chat", "utility"):
        model = getattr(cfg, part + "_model")
        return [model, *_route(cfg, model)]
    if part == "memory":
        server = {"lm_studio": ("lmstudio_base_url", "lmstudio_api_key"),
                  "ollama": ("ollama_base_url",)}.get(cfg.embed_backend, ())
        return values("embed_backend", "embed_model", *server)
    if part == "search":
        return values("search_backend", *(
            ("searxng_url",) if getattr(cfg, "search_backend", "") == "searxng" else ()))
    if part == "images":
        backend = getattr(cfg, "selfie_backend", "")
        return values("selfie_backend", *(("selfie_model", "openrouter_api_key")
                                          if backend == "openrouter" else ("selfie_local_model",)))
    engine = {"qwen3_tts": ("qwen_model",), "gpt_sovits": ("sovits_base_url",)}
    return values("stt_backend", "stt_model", "tts_backend",
                  *engine.get(getattr(cfg, "tts_backend", ""), ()))


def scope(cfg: Any, part: str) -> str:
    """Opaque comparison only. Never serialize a URL or credential to the UI."""
    return f"{part}:{_digest(*_part(cfg, part))}"


def scopes(cfg: Any) -> dict[str, str]:
    return {part: scope(cfg, part) for part in PARTS}


def key(record: Any) -> str:
    return _digest(record.id, record.created_at)


def choice(mode: Any, allow: Any, cfg: Any) -> dict:
    if (mode not in MODES or not isinstance(allow, list)
            or not all(isinstance(p, str) and p in OPTIONS for p in allow)):
        raise ValueError("Choose a valid activity mode and permissions.")
    flags = set(allow)
    if local(cfg, cfg.chat_model):
        flags.discard("replies")
    if mode != "independent":
        flags.difference_update({"autonomy", "notify", "tools"})
    if mode == "chat":
        flags.difference_update({"memory", "embeddings", "summaries"})
    row = {"mode": mode, "allow": sorted(flags), "scopes": scopes(cfg)}
    if "memory" in flags and cfg.embed_backend == "sentence_tf":
        row["weights"] = uuid.uuid4().hex
    return row


def morning(now: float) -> float:
    current = dt.datetime.fromtimestamp(now)
    end = current.replace(hour=8, minute=0, second=0, microsecond=0)
    return (end if current < end else end + dt.timedelta(days=1)).timestamp()


class Policy:
    """One host owns the published snapshot. Disk commits run on a worker."""
    def __init__(self, root: Path, *, clock: Clock | None = None):
        self.path = root / "activity.json"
        self.marker = root / "activity.initialized"
        self.clock = clock or Clock()
        self.counts: Counter[tuple[str, str]] = Counter()
        self.problem = False
        try:
            # Backfill houses that saved choices before there was a marker.
            if self.path.exists() or self.path.is_symlink():
                self._mark_initialized()
            self.data = self._read()
        except (OSError, ValueError, TypeError, OverflowError):
            self.problem = True
            self.data = self._empty()
            self.data["paused"] = True

    @staticmethod
    def _empty() -> dict:
        return {"version": 1, "revision": "", "paused": False, "quiet_until": 0,
                "characters": {}}

    def _mark_initialized(self) -> None:
        if self.marker.is_symlink():
            raise ValueError("Linked activity marker")
        if not self.marker.exists():
            atomic_write(self.marker, "1\n")

    def _read(self) -> dict:
        if self.path.is_symlink() or self.marker.is_symlink():
            raise ValueError("Linked activity record or marker")
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            # A missing record after adoption is never a legacy upgrade.
            # Allow the owner to choose again without recovering a backup.
            return dict(self._empty(), paused=self.marker.exists())
        if (not isinstance(data, dict) or data.get("version") != 1
                or not isinstance(data.get("revision"), str) or not data["revision"]
                or not isinstance(data.get("paused"), bool)
                or not isinstance(data.get("quiet_until"), (int, float))
                or not math.isfinite(data["quiet_until"])
                or not isinstance(data.get("characters"), dict)):
            raise ValueError("Invalid activity record")
        for row in data["characters"].values():
            if (not isinstance(row, dict) or row.get("mode") not in MODES
                    or not isinstance(row.get("scopes"), dict)
                    or not isinstance(row.get("allow"), list)
                    or not all(p in OPTIONS for p in row["allow"])):
                raise ValueError("Invalid activity choice")
        return data

    @property
    def paused(self) -> bool:
        return self.data["paused"]

    def quiet_left(self) -> float:
        """Seconds of quiet still to go, 0 when there is none."""
        return max(0.0, self.data["quiet_until"] - self.clock.now())

    def quiet(self) -> bool:
        return self.quiet_left() > 0

    def memory_ticket(self, character: str) -> Path:
        return self.path.parent / ("memory-" + _digest(character) + ".pending")

    def initialize(self, rows: dict) -> None:
        """Freeze upgrade decisions once, before any character starts."""
        if self.problem or self.data["revision"]:
            return
        with file_lock(self.path):
            data = self._read()
            if not data["revision"]:
                if not data["paused"]:
                    data["characters"] = rows
                self._mark_initialized()
                data["revision"] = uuid.uuid4().hex
                atomic_write(self.path, json.dumps(data, sort_keys=True) + "\n")
            self.data = data

    def change(self, revision: str, *, character: str = "", row: dict | None = None,
               action: str = "") -> None:
        if self.problem:
            raise ValueError("Cannot read activity.json. Restore it before changing permissions.")
        with file_lock(self.path):
            data = self._read()
            if revision != data["revision"] or revision != self.data["revision"]:
                raise ValueError("Activity settings changed. Refresh and review them again.")
            if action in ("pause", "resume"):
                data["paused"] = action == "pause"
            elif action in ("quiet", "unquiet"):
                data["quiet_until"] = morning(self.clock.now()) if action == "quiet" else 0
            elif action == "forget" and character:
                data["characters"].pop(character, None)
                self.memory_ticket(character).unlink(missing_ok=True)
            elif not action and character and row:
                data["characters"][character] = row
            else:
                raise ValueError("Choose an activity control.")
            self._mark_initialized()
            if row and row.get("weights"):
                # A completed load consumes this one transfer. Losing the
                # cache later must not turn indexing consent into a new fetch.
                atomic_write(self.memory_ticket(character), row["weights"])
            data["revision"] = uuid.uuid4().hex
            atomic_write(self.path, json.dumps(data, sort_keys=True) + "\n")
            self.data = data


@dataclass(frozen=True)
class Binding:
    policy: Policy
    character: str
    legacy: bool = False

    def _row(self) -> dict | None:
        return self.policy.data["characters"].get(self.character)

    def mode(self, cfg: Any) -> str:
        if row := self._row():
            return row["mode"] if row["scopes"].get("chat") == scope(cfg, "chat") else "chat"
        # An upgrade keeps the switches she had. What an online model may do
        # unasked is held back in `grants`, not by changing her mode.
        return "independent" if self.legacy and not self.policy.problem else "chat"

    def grants(self, cfg: Any) -> set[str]:
        if row := self._row():
            return {flag for flag in row["allow"]
                    if all(row["scopes"].get(part) == scope(cfg, part) for part in RESTS_ON[flag])}
        if self.policy.problem or not self.legacy:
            return set()
        # Leave an established installation's switches alone. An existing API
        # key authorizes the replies its owner asks for, as it always has. It
        # is never an authorization to spend unattended, so "autonomy",
        # "summaries", "embeddings" and paid pictures wait for a review.
        flags = {"replies", "voice", "memory", "notify", "tools", "reply_tools", "research"}
        if getattr(cfg, "selfie_backend", "off") != "openrouter":
            flags.add("images")
        return flags

    def lapsed(self, cfg: Any) -> bool:
        """Whether something this companion's saved choices rest on has changed."""
        row = self._row()
        if not row:
            return False
        parts = {"chat"} if row["mode"] == "chat" else {"chat", "utility"}
        for flag in row["allow"]:
            parts.update(RESTS_ON[flag])
        return any(row["scopes"].get(part) != scope(cfg, part) for part in parts)

    def allows(self, cfg: Any, purpose: str, *, ignore_pause: bool = False) -> bool:
        if purpose == "reply":
            return local(cfg, cfg.chat_model) or "replies" in self.grants(cfg)
        mode = self.mode(cfg)
        flags = self.grants(cfg)
        # What the owner asks for goes on through a pause. A tick's own searches
        # and pictures need "autonomy" as well, which a pause does stop.
        if purpose in ("voice", "reply_tools", "research", "images"):
            return purpose in flags
        if self.policy.paused and not ignore_pause and purpose != "recall":
            return False
        if purpose in ("memory", "recall"):
            # Finding what is already indexed, for a reply, is "recall".
            return (mode != "chat" and "memory" in flags and (
                cfg.embed_backend == "sentence_tf" or "embeddings" in flags or
                local(cfg, f"{cfg.embed_backend}/embedding")))
        if purpose == "summaries":
            return mode != "chat" and (local(cfg, cfg.utility_model) or "summaries" in flags)
        if mode != "independent":
            return False
        if purpose == "notify":
            return "notify" in flags and not self.policy.quiet()
        if purpose == "tools":
            return "tools" in flags
        if purpose == "autonomy":
            return ("autonomy" in flags or
                    (local(cfg, cfg.chat_model) and local(cfg, cfg.utility_model)))
        return False


def allowed(cfg: Any, purpose: str) -> bool:
    binding = getattr(cfg, "_activity", None)
    return binding is None or binding.allows(cfg, purpose)


def contactable(cfg: Any, model: str) -> bool:
    """Whether a model's own server may be asked about itself: whether it is up,
    what it can do, how big a window it has. A server elsewhere waits for the
    approval of the work it does for her, like the work itself (SPEC §44.6)."""
    return (getattr(cfg, "_activity", None) is None or local(cfg, model)
            or (model == cfg.chat_model and allowed(cfg, "reply"))
            or (model == cfg.utility_model and allowed(cfg, "summaries")))


def held(cfg: Any, purpose: str) -> bool:
    """Approved, and waiting only for the owner to resume background work."""
    binding = getattr(cfg, "_activity", None)
    return (binding is not None and not binding.allows(cfg, purpose)
            and binding.allows(cfg, purpose, ignore_pause=True))


def quiet_left(cfg: Any) -> float:
    binding = getattr(cfg, "_activity", None)
    return binding.policy.quiet_left() if binding is not None else 0.0


def quiet(cfg: Any) -> bool:
    return quiet_left(cfg) > 0


def tool_allowed(cfg: Any, tool: str, *, background: bool = False) -> bool:
    if background and not (allowed(cfg, "autonomy") and allowed(cfg, "tools")):
        return False
    if tool in ("web_search", "read_page", "research"):
        return allowed(cfg, "research")
    if tool in ("take_selfie", "show_picture", "generate_image"):
        return allowed(cfg, "images")
    return background or allowed(cfg, "reply_tools")


def check(cfg: Any, purpose: str, expected: str = "") -> None:
    """Raise unless `purpose` is allowed now. `expected` is the `scope` a caller
    was built with, so one left over from an earlier connection is refused."""
    binding = getattr(cfg, "_activity", None)
    if binding is None:
        return
    if ((expected and scope(cfg, expected.partition(":")[0]) != expected) or not binding.allows(cfg, purpose)
            or (purpose == "autonomy" and not autonomous.get() and binding.policy.quiet())
            or (autonomous.get() and not binding.allows(cfg, "autonomy"))
            or (autonomous.get() and purpose in ("images", "research")
                and not binding.allows(cfg, "tools"))):
        raise Denied("Activity blocked. Review Privacy and background activity in House settings.")
    binding.policy.counts[binding.character, purpose] += 1


@contextmanager
def transfer(cfg: Any, record_key: str):
    """Explicit picker/CLI requests run on a house config. A runtime may
    continue only an interrupted transfer for that exact file and cache."""
    binding = getattr(cfg, "_activity", None)
    if not binding and not getattr(cfg, "_explicit_transfer", False):
        yield
        return
    root = binding.policy.path.parent if binding else Path(cfg.data_dir)
    marker = root / ("transfer-" + _digest(record_key, str(cfg.gguf_cache_dir)) + ".pending")
    if binding:
        if marker.is_symlink() or not marker.is_file() or marker.read_text() != "requested":
            raise Denied("This model isn't on this computer. Choose it in House settings "
                         "to download it.")
    else:
        atomic_write(marker, "requested")
    try:
        yield
    finally:
        marker.unlink(missing_ok=True)


def check_memory_download() -> None:
    cfg = loading_memory.get()
    if cfg is None:
        return
    binding = cfg._activity
    ticket = binding.policy.memory_ticket(binding.character)
    row = binding.policy.data["characters"].get(binding.character, {})
    if (not allowed(cfg, "memory") or not row.get("weights") or ticket.is_symlink()
            or not ticket.is_file() or ticket.read_text() != row["weights"]):
        raise Denied("Missing memory weights. Allow memory download again in House settings.")
    check(cfg, "memory")


class Memory:
    """Keep a disabled index intact, including through a model change.

    Enabling a cold backend requires a restart, so loading and reindexing
    follow the normal startup path on a worker. Revocation is immediate.
    """
    def __init__(self, cfg: Any, backend: Any = None):
        self.cfg = cfg
        self.backend = backend
        self.route = scope(cfg, "memory")
        #: The policy revision that refused to fetch her weights. Asking again
        #: is pointless until the owner changes something.
        self.refused: str | None = None
        #: Told, from the calling thread, when the memory server stops
        #: answering (False) and when it is first heard from again (True).
        self.on_answer: Callable[[bool], None] | None = None
        self._silent = False

    @property
    def needs_restart(self) -> bool:
        return self.backend is None or self.route != scope(self.cfg, "memory")

    def _open(self, purpose: str) -> bool:
        return (not self.needs_restart and allowed(self.cfg, purpose)
                and (self.refused is None or self.refused != self._revision()))

    def _revision(self) -> str:
        binding = getattr(self.cfg, "_activity", None)
        return binding.policy.data["revision"] if binding else ""

    @property
    def disabled(self) -> bool:
        """Nothing new may be indexed: off, on hold, or waiting for a restart."""
        return not self._open("memory")

    @property
    def ready(self) -> bool:
        """`embed_query` can answer now. A pause leaves that to her replies."""
        return self._open("recall") and getattr(self.backend, "ready", True)

    def ensure_ready(self) -> None:
        if not self._open("recall"):
            return
        token = loading_memory.set(self.cfg)
        try:
            getattr(self.backend, "ensure_ready", lambda: None)()
            binding = self.cfg._activity
            if binding and self.cfg.embed_backend == "sentence_tf":
                binding.policy.memory_ticket(binding.character).unlink(missing_ok=True)
        except Denied:
            self.refused = self._revision()
            raise
        finally:
            loading_memory.reset(token)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Vectors for something new in her memory."""
        return self._vectors(texts, "memory")

    def embed_query(self, text: str) -> list[float]:
        """The vector to search with, for a reply that was asked for."""
        return self._vectors([text], "recall")[0]

    def _vectors(self, texts: list[str], purpose: str) -> list[list[float]]:
        if not self._open(purpose):
            raise Denied("Memory search is off. Review Privacy and background activity.")
        if self.cfg.embed_backend == "sentence_tf" and not self.ready:
            self.ensure_ready()
        batches = [[text] for text in texts] if self.cfg.embed_backend == "ollama" else [texts]
        result = []
        for batch in batches:
            check(self.cfg, purpose)
            try:
                result.extend(self.backend.embed(batch))
            except Exception:
                self._heard(False)
                raise
        self._heard(True)
        return result

    def _heard(self, answered: bool) -> None:
        changed, self._silent = self._silent == answered, not answered
        if changed and self.on_answer is not None:
            self.on_answer(answered)

    def close(self) -> None:
        getattr(self.backend, "close", lambda: None)()
