"""Local Embedder via LM Studio (SPEC §2.4 — the `EMBED_BACKEND=lm_studio` option).

LM Studio serves embeddings on the same OpenAI-compatible server as its chat
models (POST {base}/embeddings), so a single local process can back BOTH the mind
(CHAT_MODEL=lm_studio/…) and its memory — no Ollama needed. Load an embedding
model in LM Studio (e.g. `text-embedding-nomic-embed-text-v1.5`, 768-d) and set
EMBED_MODEL + EMBED_DIM to match. A local chat model routes through LiteLLM
(`CHAT_MODEL=lm_studio/<name>`), so only the Embedder seam lives here (§3.1).

`ensure_resident()` is the other half: it pins both models in memory at boot so
they stop evicting each other every turn (see its docstring).

Every call here takes `api_key` — LMSTUDIO_API_KEY, for a server with "Require
API key" on. Without it each of them is a 401, which looks exactly like a server
that is not there: no pinning, no context probe, and an embedder that falls back.
"""
from __future__ import annotations

import logging
from collections.abc import Sequence

import httpx

from yurios.app.providers.http import PooledClient

log = logging.getLogger("mvw.lmstudio")


class LMStudioEmbedder:
    def __init__(self, model_name: str = "text-embedding-nomic-embed-text-v1.5",
                 dim: int = 768, base_url: str = "http://localhost:1234/v1", *,
                 api_key: str = "",
                 transport: httpx.BaseTransport | None = None):
        self.model_name = model_name
        self.dim = dim
        self.base_url = base_url.rstrip("/")
        self._headers = auth_headers(api_key)
        self._http = PooledClient(timeout=60, transport=transport)

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Blocking — an HTTP round trip that a busy or cold server can hold
        for the full timeout. Callers on the event loop reach it through
        `asyncio.to_thread` (SPEC §2.4)."""
        if not texts:
            return []
        r = self._http.client().post(f"{self.base_url}/embeddings",
                                     json={"model": self.model_name, "input": texts},
                                     headers=self._headers)
        r.raise_for_status()
        # OpenAI shape: {"data": [{"index": i, "embedding": [...]}, ...]}.
        # Sort by index — the server does not guarantee input order.
        rows = sorted(r.json()["data"], key=lambda d: d["index"])
        out = [row["embedding"] for row in rows]
        for vec in out:
            if len(vec) != self.dim:
                raise ValueError(
                    f"EMBED_DIM={self.dim} but {self.model_name} returned "
                    f"{len(vec)}-d — fix .env (§3)")
        return out

    def close(self) -> None:
        self._http.close()


# --- keeping both models resident (§3.1) -------------------------------------
#
# LM Studio JIT-loads a model when a request names one that isn't loaded, and by
# default ("Only Keep Last JIT Loaded Model", on in Developer settings) it unloads
# the previously JIT-loaded model to make room. YuriOS talks to TWO models on that
# one server every single turn — the chat model streams the reply, the embedder
# recalls and then remembers — so under that default each turn evicts the other's
# model and pays a full reload. Measured on a 6.3 GB chat model + the 84 MB nomic
# embedder: 5.7 s to reload the chat model and 1.9 s to reload the embedder, on
# every turn, forever.
#
# The fix is to load them EXPLICITLY through LM Studio's developer REST API
# (POST /api/v1/models/load, LM Studio 0.4+) instead of letting requests JIT them
# in. An explicit load is not a JIT load, so the JIT eviction rule never touches
# it, and omitting `ttl_seconds` means no idle timeout — both stay resident for as
# long as LM Studio runs. This writes NOTHING to the user's LM Studio settings: it
# is the same operation as pressing Load in the UI, so it works as-is on someone
# else's machine whatever their JIT/TTL preferences are.

_LOAD_TIMEOUT_S = 600.0   # a cold 20 GB model off a slow disk is legitimately slow
_QUERY_TIMEOUT_S = 10.0


def auth_headers(api_key: str) -> dict[str, str]:
    """The bearer header LM Studio wants when its server requires a key; none
    when it doesn't (an unrequired key is ignored by the server, but there is no
    reason to send one)."""
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def _api_root(base_url: str) -> str:
    """The server root, given the OpenAI-compatible endpoint from config.

    LMSTUDIO_BASE_URL points at `…/v1` (that is what LiteLLM and /embeddings want);
    the developer API lives beside it at `…/api/v1`, off the same root."""
    root = base_url.rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


def _resolve_key(catalog: list[dict], model_id: str) -> str | None:
    """Configured model id → the catalog `key` that /models/load demands.

    The two are not the same alphabet. /v1/chat/completions happily takes the
    id as it appears in CHAT_MODEL (`HauhauCS/Gemma-4-E4B-Uncensored-…`), but
    /api/v1/models/load only knows canonical keys (`gemma-4-e4b-uncensored-…`)
    and 404s on anything else — so match on the publisher-stripped tail too."""
    want = model_id.strip().lower()
    tail = want.rsplit("/", 1)[-1]
    keys = {m.get("key", "").lower(): m.get("key", "") for m in catalog}
    for candidate in (want, tail):
        if candidate in keys:
            return keys[candidate]
    for m in catalog:                       # `google/gemma-4-12b-qat` style keys
        key = m.get("key", "")
        publisher = (m.get("publisher") or "").lower()
        if want in (f"{publisher}/{key.lower()}", key.lower().rsplit("/", 1)[-1]):
            return key
    return None


def _instance_ctx(inst: dict) -> int:
    """A loaded instance's context window. LM Studio reports it inside the
    instance's `config` (the load-time settings block, verified against 0.4);
    the top level is checked too in case that ever moves. 0 = it didn't say —
    treated as "don't touch it"."""
    for source in (inst.get("config") or {}, inst):
        for field in ("context_length", "contextLength", "loaded_context_length"):
            val = source.get(field)
            if isinstance(val, (int, float)) and val > 0:
                return int(val)
    return 0


def probe_context(base_url: str, model_id: str, *, api_key: str = "",
                  transport: httpx.BaseTransport | None = None) -> dict:
    """What context window `model_id` is actually running in, if LM Studio says.

    Returns {"loaded": n, "max": n} with whichever it knows (0 = it didn't say),
    so the UI can show a real ceiling on a machine where CONTEXT_LENGTH was never
    set. Never raises — an unreachable or older server just yields zeros, and the
    readout falls back to showing the used side alone.

    The two numbers are NOT interchangeable. `loaded` is the window she is running
    in; `max` is the largest that model could be loaded with, and they are worlds
    apart — a gemma-4-12b reports `max_context_length` 262144 while LM Studio's
    own default loads a small fraction of it. Only `loaded` belongs on a gauge;
    `max` is what to tell someone they're leaving on the table."""
    out = {"loaded": 0, "max": 0}
    root = _api_root(base_url)
    try:
        with httpx.Client(timeout=_QUERY_TIMEOUT_S, transport=transport,
                          headers=auth_headers(api_key)) as client:
            r = client.get(f"{root}/api/v1/models")
            r.raise_for_status()
            catalog = r.json()["models"]
    except Exception as e:
        log.debug("LM Studio context probe failed at %s (%s)", root, e)
        return out
    key = _resolve_key(catalog, model_id)
    if key is None:
        return out
    entry = next(m for m in catalog if m.get("key") == key)
    for field in ("max_context_length", "maxContextLength"):
        if isinstance(entry.get(field), (int, float)):
            out["max"] = int(entry[field])
            break
    loaded = [_instance_ctx(i) for i in (entry.get("loaded_instances") or [])]
    out["loaded"] = max(loaded, default=0)
    return out


def ensure_resident(base_url: str, model_ids: list[str], *,
                    context_length: int = 0,
                    timeout: float = _LOAD_TIMEOUT_S, api_key: str = "",
                    transport: httpx.BaseTransport | None = None) -> list[str]:
    """Pin `model_ids` in LM Studio's memory, with no idle TTL. Never raises.

    `context_length` (CONTEXT_LENGTH in .env, 0 = leave it to LM Studio) is the
    window a model is loaded WITH — the knob that answers "Context size has been
    exceeded", since LM Studio's per-model default is usually well under what the
    model can do. It applies to a load we perform; it is never a reason to redo
    someone else's. A model already pinned is used exactly as it stands, whatever
    window it is in, and the shortfall is logged rather than reloaded away.

    Returns the keys that ended up resident — for the caller's boot panel, and
    short of the whole list when something could not be loaded.

    Best-effort by design: an unreachable server, an LM Studio too old to have the
    developer API, a model that isn't downloaded, or one that will not fit in RAM
    are all reasons to log and carry on. YuriOS still runs — the models just get
    JIT-loaded the old way, which is slow, not broken."""
    root = _api_root(base_url)
    wanted = list(dict.fromkeys(model_ids))   # chat and utility are often the same
    resident: list[str] = []
    try:
        with httpx.Client(timeout=_QUERY_TIMEOUT_S, transport=transport,
                          headers=auth_headers(api_key)) as client:
            r = client.get(f"{root}/api/v1/models")
            r.raise_for_status()
            catalog = r.json()["models"]
    except Exception as e:
        log.warning("LM Studio model list unavailable at %s (%s) — leaving model "
                    "residency to LM Studio's JIT loader", root, e)
        return resident

    for model_id in wanted:
        key = _resolve_key(catalog, model_id)
        if key is None:
            log.warning("LM Studio has no model matching %r — download it in LM "
                        "Studio, or fix the id in .env", model_id)
            continue
        entry = next(m for m in catalog if m.get("key") == key)
        instances = entry.get("loaded_instances") or []
        # the window is a chat knob: an embedding model has no conversation to
        # hold, and its own tiny window is the right one
        want = context_length if entry.get("type", "llm") == "llm" else 0
        # An instance with no TTL is already pinned — nothing to do, full stop.
        # Not even a window smaller than CONTEXT_LENGTH earns a reload: those are
        # someone's loaded weights, the seconds are real, and a server another
        # process is also using is not ours to churn. We adopt the window it is
        # in and say so. One WITH a TTL was JIT-loaded (by us on an earlier run,
        # or by anything else on this machine): it expires on idle and comes back
        # through the evicting path, so trade it for a pinned one. Loading on top
        # of either would just make a second instance and pay for the weights
        # twice.
        pinned = [i for i in instances if i.get("remaining_ttl_seconds") is None]
        if pinned:
            have = max((_instance_ctx(i) for i in pinned), default=0)
            if 0 < want and 0 < have < want:
                # Not a fault, and deliberately not a warning: the window you
                # loaded her in is the window she gets, and CONTEXT_LENGTH only
                # ever described a load we perform. Said once so the gauge's
                # number has a provenance, and then left alone.
                log.info("LM Studio: %s is loaded in a %d-token window — hers "
                         "for this run; CONTEXT_LENGTH=%d in .env applies to a "
                         "load she does herself, so it takes a reload in LM "
                         "Studio to change", key, have, want)
            else:
                log.info("LM Studio: %s already resident", key)
            resident.append(key)
            continue
        try:
            with httpx.Client(timeout=timeout, transport=transport,
                              headers=auth_headers(api_key)) as client:
                for inst in instances:
                    log.info("LM Studio: dropping the TTL'd instance of %s", key)
                    client.post(f"{root}/api/v1/models/unload",
                                json={"instance_id": inst["id"]}).raise_for_status()
                # no ttl_seconds → no idle unload. No context_length → LM Studio's
                # own per-model default, the same config its UI would load with;
                # set it and she gets the window .env asked for.
                payload: dict = {"model": key}
                if want > 0:
                    payload["context_length"] = int(want)
                # Said BEFORE the call, not after: this is the one step of boot
                # that can hold everything else for minutes (a 27B off a cold
                # disk), and a log that only speaks once it returns looks
                # identical to a hang — to a person reading it and to the start
                # command watching it (yurios/cli.py).
                log.info("LM Studio: loading %s into memory%s — a cold model "
                         "off disk can take minutes", key,
                         f" in a {want}-token window" if want > 0 else "")
                r = client.post(f"{root}/api/v1/models/load", json=payload)
                r.raise_for_status()
            log.info("LM Studio: pinned %s in memory (%.1fs)",
                     key, r.json().get("load_time_seconds", 0.0))
            # The window we asked for and the window we got are two claims, and
            # a server that quietly seats a smaller one is exactly how a
            # conversation ends in "Context size has been exceeded" three hours
            # later. This is the only place that knows the load was OURS, so it
            # is the only place the shortfall is worth a warning.
            if want > 0:
                got = probe_context(base_url, key, api_key=api_key,
                                    transport=transport)["loaded"]
                if 0 < got < want:
                    log.warning("LM Studio loaded %s in a %d-token window, not "
                                "the CONTEXT_LENGTH=%d it was asked for — that "
                                "is what fit", key, got, want)
            resident.append(key)
        except Exception as e:
            detail = getattr(getattr(e, "response", None), "text", "") or str(e)
            log.warning("LM Studio would not load %s (%s) — it will be JIT-loaded "
                        "per request instead", key, detail.strip()[:200])
    return resident


def evict(base_url: str, model_ids: list[str], *, api_key: str = "",
          transport: httpx.BaseTransport | None = None) -> list[str]:
    """Unload every loaded instance of `model_ids` — the mirror of
    `ensure_resident()`, for lending the GPU to something else for a while
    (the local selfie forge is the one caller: a resident SDXL render and a
    resident chat model do not fit one 16 GB card at once).

    Every instance goes — pinned and TTL'd alike — because the goal is free
    VRAM, and a TTL'd instance holds exactly as much as a pinned one. Returns
    the keys that were actually evicted (a model with nothing loaded is a
    skip, not an error), so the caller can restore just those.

    Best-effort like its mirror: an unreachable server, an old LM Studio
    without the developer API, or a model id that resolves to nothing are all
    log-and-carry-on — the render goes ahead either way (its own offload
    fallback is the backstop)."""
    root = _api_root(base_url)
    wanted = list(dict.fromkeys(model_ids))
    evicted: list[str] = []
    try:
        with httpx.Client(timeout=_QUERY_TIMEOUT_S, transport=transport,
                          headers=auth_headers(api_key)) as client:
            r = client.get(f"{root}/api/v1/models")
            r.raise_for_status()
            catalog = r.json()["models"]
    except Exception as e:
        log.warning("LM Studio model list unavailable at %s (%s) — nothing "
                    "to evict; the render keeps its offload fallback", root, e)
        return evicted

    for model_id in wanted:
        key = _resolve_key(catalog, model_id)
        if key is None:
            log.warning("LM Studio has no model matching %r to evict", model_id)
            continue
        entry = next(m for m in catalog if m.get("key") == key)
        instances = entry.get("loaded_instances") or []
        if not instances:
            log.info("LM Studio: %s is not loaded — nothing to evict", key)
            continue
        try:
            with httpx.Client(timeout=_QUERY_TIMEOUT_S, transport=transport,
                              headers=auth_headers(api_key)) as client:
                for inst in instances:
                    client.post(f"{root}/api/v1/models/unload",
                                json={"instance_id": inst["id"]}).raise_for_status()
                    log.info("LM Studio: evicted %s (instance %s)", key, inst["id"])
            evicted.append(key)
        except Exception as e:
            detail = getattr(getattr(e, "response", None), "text", "") or str(e)
            log.warning("LM Studio would not unload %s (%s) — the render keeps "
                        "its offload fallback", key, detail.strip()[:200])
    return evicted


def loaded_llms(base_url: str, *, exclude: Sequence[str] = (), api_key: str = "",
                timeout: float = _QUERY_TIMEOUT_S,
                transport: httpx.BaseTransport | None = None) -> dict[str, int]:
    """Every chat model LM Studio has in memory right now, minus `exclude`,
    keyed to the window it is loaded in (0 = it didn't say). Never raises.

    The VRAM parker's view of the server as a whole rather than of one
    character's config. A host runs every character against one LM Studio,
    so the model filling the card is often not the rendering character's at
    all — a neighbour whose brain is local while hers is hosted, or anything
    else someone loaded by hand. Lending the GPU means lending *those*, and
    giving them back means giving them back in the window they were in, which
    is why the window comes with the key: the renderer's CONTEXT_LENGTH says
    nothing about someone else's load.

    Embedding models are left out — a hundred megabytes is not what stands
    between a render and the card, and evicting one only costs its owner a
    reload. `exclude` takes configured ids (the CHAT_MODEL alphabet) and is
    resolved through the same catalog, so a caller can pass its own models
    without knowing LM Studio's keys for them."""
    root = _api_root(base_url)
    try:
        with httpx.Client(timeout=timeout, transport=transport,
                          headers=auth_headers(api_key)) as client:
            r = client.get(f"{root}/api/v1/models")
            r.raise_for_status()
            catalog = r.json()["models"]
    except Exception as e:
        log.debug("LM Studio model list unavailable at %s (%s)", root, e)
        return {}
    skip = {_resolve_key(catalog, m) for m in exclude} - {None}
    out: dict[str, int] = {}
    for entry in catalog:
        key = entry.get("key", "")
        instances = entry.get("loaded_instances") or []
        if (not key or key in skip or not instances
                or entry.get("type", "llm") != "llm"):
            continue
        out[key] = max((_instance_ctx(i) for i in instances), default=0)
    return out
