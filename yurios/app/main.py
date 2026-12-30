"""Build #1 — the FastAPI app (SPEC §2).

Wires the pieces together and serves the sanctuary. Run:

    python scripts/seed_vault.py               # once — Vault from ../yuri-soul
    python -m app                              # reads HOST/PORT from .env (§11)

`uvicorn app.main:app --factory` also works and takes its own --host/--port.

`create_app()` takes injected providers so the test suite can run the real
handlers against fakes — no API key, no model download (§13.3).
"""
from __future__ import annotations

from yurios import activity

import asyncio
import importlib.util
import logging
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

import httpx

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pathlib import Path

from yurios.app.config import Config
from yurios.app.core.soul import SoulLoader
from yurios.app.corpus import CorpusLogger, UtilityLogger
from yurios.app.memory.store import FileMemoryStore
from yurios.app.routes import chat, greeting, health, rate, session
from yurios.app.routes.chat import MemoryWrites
from yurios.app.sessions import SessionStore

WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"

log = logging.getLogger("mvw.main")


def _index_settled(store, current: str) -> bool:
    """Nothing to rebuild: the rows are this embedder's, or there are none and
    the index only has to be stamped with it."""
    if store.index.stored_embedder_id != current:
        if store.index.count():
            return False
        store.index.set_embedder_id(current)
        store.index.stored_embedder_id = current
    store.index.stale = False
    return True


def _put_off(store, why: Exception, current: str) -> None:
    store.index.stale = True
    log.warning("re-indexing put off (%s: %s). Memory search is off until %s answers. "
                "The old index and the .md files are untouched", type(why).__name__, why, current)


def rebuild_vectors(store, cfg: Config, stop: Callable[[], bool] = lambda: False
                    ) -> dict[str, list[float]] | None:
    """The slow half of a rebuild, for `refresh_memory` to swap in: every vector,
    made without touching a row. Blocking, and wants no lock held. Empty when
    there is nothing to rebuild, None when it had to be put off."""
    from yurios.app.memory.reindex import _embedder_id, make_vectors

    current = _embedder_id(cfg)
    if _index_settled(store, current):
        return {}
    log.warning(
        "re-indexing memory: embedding model changed (%s → %s) — rebuilding the "
        "recall cache from the Vault's .md files",
        store.index.stored_embedder_id or "unknown", current)
    try:
        return make_vectors(store.vault, store.embedder, stop)
    except Exception as e:  # noqa: BLE001 — she carries on without memory search
        _put_off(store, e, current)
        return None


def _ensure_index_matches_embedder(store, cfg: Config,
                                   stop: Callable[[], bool] = lambda: False, *,
                                   defer: bool = False,
                                   made: dict[str, list[float]] | None = None) -> None:
    """Keep the recall cache honest across an embedder change (§4.3).

    The index stores which embedder built its vectors. A same-dim model swap
    (e.g. ollama→lm_studio, both 768-d nomic) would not crash but would silently
    poison recall — the stored vectors and new query vectors live in different
    spaces. So on any mismatch we rebuild from the authoritative .md files instead
    of trusting stale vectors. A fresh/empty index is just stamped.

    An embedder that cannot do it now (a closed server, a paused house) costs her
    neither her start nor the old index: it is set aside as `stale`, and
    `refresh_memory` tries again when the embedder is back (§2.4)."""
    from yurios.app.memory.reindex import _embedder_id, swap_in

    current = _embedder_id(cfg)
    if _index_settled(store, current):
        return
    if defer:
        # A cold embedder and a full rebuild both belong behind house startup.
        # Exclude the old vectors from recall until the replacement is ready.
        store.index.stale = True
        return
    if made is None and (made := rebuild_vectors(store, cfg, stop)) is None:
        return
    try:
        n = swap_in(store.vault, store.index, made, current)
    except Exception as e:  # noqa: BLE001 — she starts without memory search
        _put_off(store, e, current)
        return
    log.warning("re-indexing done: %d chunks rebuilt with %s", n, current)


def refresh_memory(store, cfg: Config, stop: Callable[[], bool] = lambda: False,
                   made: dict[str, list[float]] | None = None) -> bool:
    """One step of bringing her index up to date with her files: the rebuild a
    start had to put off, then what was written while search was off or its
    server away (SPEC §44.6). Blocking. True while there is more to do.

    `made` is `rebuild_vectors`' answer, from a caller that holds a lock across
    this one and would not hold it across a model call for every line."""
    from yurios.app.memory.reindex import catch_up

    if getattr(store.embedder, "disabled", False):
        return False
    if store.index.stale:
        _ensure_index_matches_embedder(store, cfg, stop, made=made)
        if store.index.stale:
            return False
    return catch_up(store.vault, store.embedder, store.index)


@dataclass
class AppState:
    """Everything a handler needs, one attribute away (request.app.state.mvw)."""
    cfg: Config
    soul_loader: SoulLoader
    soul_name: str
    store: FileMemoryStore
    sessions: SessionStore
    corpus: CorpusLogger
    utility_log: UtilityLogger
    chat: object       # ChatModel (§3.1)
    utility: object    # UtilityModel
    embedder: object   # Embedder
    vault_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    pending_tasks: set = field(default_factory=set)  # keep post-turn tasks alive
    # memory work a turn gave way on, waiting for nobody to be waiting (§2.6)
    writes: MemoryWrites = field(default_factory=MemoryWrites)
    park_gate: object | None = None


def _default_embedder(cfg: Config, *, wait: bool = True):
    if cfg.embed_backend == "ollama":
        from yurios.app.providers.ollama import OllamaEmbedder
        return OllamaEmbedder(cfg.embed_model, cfg.embed_dim, cfg.ollama_base_url)
    if cfg.embed_backend == "lm_studio":
        # same local LM Studio server as the chat model — one process, no Ollama
        from yurios.app.providers.lmstudio import LMStudioEmbedder
        embedder = LMStudioEmbedder(cfg.embed_model, cfg.embed_dim, cfg.lmstudio_base_url,
                                    api_key=cfg.lmstudio_api_key)
        if getattr(cfg, "_activity", None):
            # A managed route has separate consent for each backend. Defer
            # contact to a checked call and never fetch fallback weights.
            return embedder
        try:
            # Construction only records the endpoint; verify it before opening the
            # index so a disconnected default server can use the local fallback.
            embedder.embed(["YuriOS embedding backend availability check."])
        except Exception as e:
            from yurios.app.providers.sentence_tf import (
                DEFAULT_DIM, DEFAULT_MODEL, SentenceTFEmbedder,
            )

            log.warning(
                "LM Studio embeddings unavailable at %s (%s); falling back to "
                "sentence-transformers",
                cfg.lmstudio_base_url, e)
            # The fallback's vectors occupy a different space and width. Store its
            # effective configuration so index creation and provenance stay correct.
            cfg.embed_backend = "sentence_tf"
            cfg.embed_model = DEFAULT_MODEL
            cfg.embed_dim = DEFAULT_DIM
            return SentenceTFEmbedder(cfg.embed_model, cfg.embed_dim, wait=wait)
        return embedder
    from yurios.app.providers.sentence_tf import SentenceTFEmbedder
    return SentenceTFEmbedder(cfg.embed_model, cfg.embed_dim, wait=wait)


def _lmstudio_ids(cfg: Config, *, chat: bool, embed: bool) -> list[str]:
    """Which of her models live on the LM Studio server, as LM Studio names them.

    Two seams can land on that one server: the reply voice (lm_studio/… ids — the
    prefix is LiteLLM routing, not part of the id) and the embedder
    (EMBED_BACKEND=lm_studio). Only counts the seams we are actually building —
    an injected fake never touches a server, so the test suite never reaches for
    localhost:1234 — and only the ones allowed to run (SPEC §44.6), wherever that
    server is: one on another computer is hers to pin once it is approved."""
    ids: list[str] = []
    if embed and cfg.embed_backend == "lm_studio" and activity.allowed(cfg, "recall"):
        ids.append(cfg.embed_model)
    if chat:
        models = [cfg.chat_model] if activity.allowed(cfg, "reply") else []
        if cfg.utility_enabled and activity.allowed(cfg, "summaries"):
            models.append(cfg.utility_model)
        ids += [m.split("/", 1)[1] for m in models
                if m.startswith("lm_studio/")]
    return ids


def _preload_lmstudio(cfg: Config, *, chat: bool, embed: bool) -> list[str]:
    """Pin those models in LM Studio before the first request; return what stuck.

    Left to JIT loading they evict each other on every turn — the story is in
    providers/lmstudio.ensure_resident. CONTEXT_LENGTH, if set, is the window
    the chat model is pinned with (§11) — the cure for a conversation that ends
    in "Context size has been exceeded"."""
    ids = _lmstudio_ids(cfg, chat=chat, embed=embed)
    if not ids:
        return []
    from yurios.app.providers.lmstudio import ensure_resident
    return ensure_resident(cfg.lmstudio_base_url, ids,
                           context_length=cfg.context_length,
                           timeout=cfg.lmstudio_load_timeout_s,
                           api_key=cfg.lmstudio_api_key)


def model_api_base(cfg: Config, model: str) -> str:
    """The server a model id is reached on, if it is a local one.

    Local ids carry no key; they need their server's base url instead — the
    LM Studio /v1 endpoint, or the Ollama root (so a non-default OLLAMA_BASE_URL
    follows through to chat routing, not just the settings-panel model list).
    A hosted route answers with "" and rides the api key. An
    openai_compatible/… gateway is the exception that is both: a base url of
    its own, and a key that belongs to that url alone."""
    if model.startswith("lm_studio/"):
        return cfg.lmstudio_base_url
    if model.startswith("ollama/"):
        return cfg.ollama_base_url
    if model.startswith("openai_compatible/"):
        return cfg.openai_compatible_base_url
    return ""


def model_api_key(cfg: Config, model: str) -> str:
    """Credential for this route, kept paired with the endpoint it authenticates.

    LM Studio's is its own field, because it pairs with LMSTUDIO_BASE_URL alone
    (SPEC §2.4, §31.2): the host has already swapped in a profile's key, or
    blanked the house one, wherever a profile re-points that url. The
    openai_compatible/ key is paired with its url the same way."""
    if model.startswith("lm_studio/"):
        return cfg.lmstudio_api_key
    if model.startswith("openai_compatible/"):
        return cfg.openai_compatible_api_key
    if model_api_base(cfg, model):
        return cfg.connection_api_key
    if model.startswith(("openai/", "anthropic/")):
        # Never forward OPENROUTER_API_KEY to direct OpenAI/Anthropic endpoints.
        return ""
    return cfg.openrouter_api_key


def _lmstudio_available(cfg: Config) -> bool:
    """Can the configured OpenAI-compatible LM Studio endpoint answer requests?

    This deliberately checks only the server, not whether a particular model is
    already loaded: LM Studio's normal JIT/preload flow owns model residency. A
    dead server is the case where the direct GGUF fallback is useful. A server
    that wants a key it was not given answers 401, and is very much alive — so
    the key goes on this check too, or a keyed LM Studio reads as down and her
    turns quietly move to llama.cpp.
    """
    from yurios.app.providers.lmstudio import auth_headers

    try:
        with httpx.Client(timeout=2.0, headers=auth_headers(cfg.lmstudio_api_key)) as client:
            response = client.get(f"{cfg.lmstudio_base_url.rstrip('/')}/models")
            response.raise_for_status()
        return True
    except httpx.HTTPError as e:
        log.warning("LM Studio unavailable at %s (%s); using direct GGUF fallback",
                    cfg.lmstudio_base_url, e)
        return False


def _use_gguf_fallback(cfg: Config, model: str) -> bool:
    # Keep a minimal `pip install -e .` usable with its existing LiteLLM route.
    # install.sh includes this optional runtime, while source/test installs need
    # not compile or download llama.cpp merely by constructing a provider.
    if not activity.contactable(cfg, model):
        return False
    if not (cfg.gguf_fallback and model.startswith("lm_studio/")
            and importlib.util.find_spec("llama_cpp") is not None):
        return False
    # A fallback with no repository to fetch can never answer (SPEC §2.4): the
    # LM Studio route at least answers again once its server is back. Asked
    # before the probe, so such a model never pays it.
    from yurios.app.providers.gguf import fallback_repo
    return bool(fallback_repo(model, cfg)) and not _lmstudio_available(cfg)


def _uses_direct_gguf(model: str) -> bool:
    return model.startswith("gguf/")


class UnconfiguredChatModel:
    """A deliberate offline seam until first-run model selection is complete."""

    def __init__(self, cfg, *, meter=None):
        # Match the normal provider's small inspection surface so live settings can
        # still be changed before a model is selected.
        self.model = "NONE"
        self.thinking = cfg.chat_thinking
        self.reasoning_effort = cfg.chat_reasoning_effort
        self.meter = meter

    async def stream(self, messages, **params):
        raise RuntimeError("No chat model is configured. Open YuriOS and choose a model first.")
        yield ""  # pragma: no cover - keeps this an async generator for the protocol


class UnconfiguredUtilityModel:
    def __init__(self, cfg):
        self.model = "NONE"
        self.thinking = cfg.utility_thinking
        self.max_tokens = cfg.utility_max_tokens

    async def complete(self, messages, **params):
        raise RuntimeError("No utility model is configured. Choose a model first.")


def build_chat_model(cfg: Config, *, meter=None):
    """Her reply voice, from config alone. One construction path, so a model
    swapped at runtime (world/rewire.py) is built exactly like the boot one."""
    if not cfg.chat_model or cfg.chat_model.upper() == "NONE":
        return UnconfiguredChatModel(cfg, meter=meter)
    if _uses_direct_gguf(cfg.chat_model) or _use_gguf_fallback(cfg, cfg.chat_model):
        from yurios.app.providers.gguf import GGUFChatModel
        return GGUFChatModel(cfg.chat_model, cfg, temperature=cfg.temperature, meter=meter)
    from yurios.app.providers.openrouter import LiteLLMChatModel
    result = LiteLLMChatModel(cfg.chat_model, model_api_key(cfg, cfg.chat_model), cfg.temperature,
                            api_base=model_api_base(cfg, cfg.chat_model),
                            thinking=cfg.chat_thinking,
                            reasoning_effort=cfg.chat_reasoning_effort,
                            meter=meter)
    result.activity_cfg = cfg
    result.activity_route = activity.scope(cfg, "chat")
    return result


def build_utility_model(cfg: Config):
    """The extraction/summary model, or None when utility work is off."""
    if not cfg.utility_enabled:
        return None
    if not cfg.utility_model or cfg.utility_model.upper() == "NONE":
        return UnconfiguredUtilityModel(cfg)
    if _uses_direct_gguf(cfg.utility_model) or _use_gguf_fallback(cfg, cfg.utility_model):
        from yurios.app.providers.gguf import GGUFUtilityModel
        return GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=cfg.utility_max_tokens,
                                thinking=cfg.utility_thinking)
    from yurios.app.providers.openrouter import LiteLLMUtilityModel
    result = LiteLLMUtilityModel(cfg.utility_model, model_api_key(cfg, cfg.utility_model),
                               max_tokens=cfg.utility_max_tokens,
                               thinking=cfg.utility_thinking,
                               api_base=model_api_base(cfg, cfg.utility_model))
    result.activity_cfg = cfg
    result.activity_route = activity.scope(cfg, "utility")
    return result


def create_app(cfg: Config | None = None, *, chat_model=None, utility_model=None,
               embedder=None) -> FastAPI:
    cfg = cfg or Config()

    if cfg.lmstudio_preload:
        _preload_lmstudio(cfg, chat=chat_model is None or utility_model is None,
                          embed=embedder is None)

    soul_dir = cfg.vault_dir / "soul"
    if not (soul_dir / "soul.yaml").exists():
        raise RuntimeError(
            f"No Vault at {cfg.vault_dir} — run `python scripts/seed_vault.py` "
            "first (§5.1: seed once from ../yuri-soul, then the mind lives in "
            "the Vault).")

    embedder = embedder or _default_embedder(cfg)
    chat_model = chat_model or build_chat_model(cfg)
    if cfg.utility_enabled and utility_model is None:
        utility_model = build_utility_model(cfg)

    loader = SoulLoader(soul_dir, user_name=cfg.user_name,
                        blocks=cfg.blocks_enabled,
                        inject_chars=cfg.blocks_inject_chars)
    soul_name = loader.load().name
    utility_log = UtilityLogger(cfg.corpus_dir)
    store = FileMemoryStore(
        cfg.vault_dir, embedder, utility_model,
        char_name=soul_name.lower(), user_name=cfg.user_name,
        embed_dim=cfg.embed_dim,
        retrieval_min_sim=cfg.retrieval_min_sim,
        half_life_days=cfg.half_life_days,
        utility_log=utility_log)
    store.blocks_enabled = cfg.blocks_enabled
    # rebuild the recall cache if the embedder changed since it was last built (§4.3)
    if not getattr(embedder, "needs_restart", False):
        _ensure_index_matches_embedder(store, cfg, defer=getattr(cfg, "_activity", None) is not None)
    if getattr(cfg, "_activity", None) is None and getattr(embedder, "ready", True):
        # The house does this behind her start, and again on every Resume
        # (`Runtime.catch_up_memory`). On its own this app has no later.
        try:
            while refresh_memory(store, cfg):
                pass
        except Exception as e:  # noqa: BLE001 — the next start tries again
            log.warning("memory search is still behind (%s: %s)", type(e).__name__, e)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            await chat.drop_owed(app.state.mvw)

    app = FastAPI(title="minimum-viable-waifu", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.mvw = AppState(
        cfg=cfg, soul_loader=loader, soul_name=soul_name, store=store,
        sessions=SessionStore(cfg.vault_dir), corpus=CorpusLogger(cfg.corpus_dir),
        utility_log=utility_log,
        chat=chat_model, utility=utility_model, embedder=embedder)
    from yurios.app.providers.admission import InferenceAdmission
    app.state.turn_admission = InferenceAdmission(active=1, queue=2)
    from yurios.security import install_http_boundaries, install_owner_security
    install_http_boundaries(app)
    install_owner_security(app, cfg)

    for r in (chat, greeting, session, rate, health):
        app.include_router(r.router)
    # the sanctuary: one static page, no build step (§9)
    app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
    return app


def app() -> FastAPI:
    """uvicorn factory: `uvicorn app.main:app --factory`. Kept as a factory so
    importing this module (tests, scripts) never boots providers or the Vault."""
    return create_app()
