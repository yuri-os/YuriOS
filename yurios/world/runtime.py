"""How a `Runtime` is assembled — the four heavy things and the boot panel.

`Runtime.__init__` is one object's worth of state (the bus, the guard, the
transcript ring, the timers, the inbox, the task list) plus four subsystems that
are each a real build: the tool allowlist behind her `Guard`, her camera, her
reading desk, and her brain — the last of which starts an embedding model (off
the boot path, SPEC §2.4) and may pin gigabytes into LM Studio before it returns.

Those four had grown to two thirds of a 273-line constructor, and the effect was
that the *shape* of a Runtime — what a connection actually gets — could not be
read without reading all of it. They live here now, as functions. What stays in
the constructor is the assignment and the order, which is the part that has to
be read in sequence: the guard exists before the brain that spends it, the park
gate before the camera that shuts it, the camera and the desk before the brain
that is handed both.

Each builder takes the half-built `Runtime` and reads what it needs off it —
these are not general-purpose factories and pretending otherwise would mean
threading eight arguments through to say the same thing. Two of them hand it
bound methods (`post_message`, `speak_ambient`) that reach state built *after*
them; that is deliberate and pre-existing, and it works because those are
callbacks a worker invokes later, never at build time.

`rt` is deliberately unannotated. Naming its type means importing `Runtime`,
and `tests/test_layering.py` reads a `TYPE_CHECKING` import off the parse tree
like any other — correctly, since a cycle you only pay for at type-check time
is still a cycle in the dependency graph.
"""
from __future__ import annotations

from yurios import activity

import logging
import threading

from yurios.mind.workspace import DESK_TOOLS, SKILL_TOOLS

from .brain import ToolBrain
from .config import Config
from .context import short_tokens
from .research import Researcher
from .selfies import SelfieLab, build_forge
from .tools.fetch import build_fetcher
from .tools.search import build_provider

log = logging.getLogger("world.runtime")

#: Embodied 3D world hands (SPEC §7.1, §40.8). Held by the Guard whenever the house runs
#: worlds; offered only while `cfg.world_embodied`.
WORLD_TOOLS = ("world_go_to", "world_approach", "world_use", "world_look_around")


def tool_rates(cfg: Config) -> dict[str, int]:
    """The allowlist her `Guard` is built from: tool name → calls per minute.

    Absence is the refusal (SPEC §7.3). A hand she may not use is not rated at
    zero and denied on the way past — it is simply not in this dict, which is
    the same rule `list_tools` follows on the server side: no hand, not a dead
    one. So every `if` below decides existence, not a budget.
    """
    # Cancelling is the same hand turned round, so it shares the bucket's size:
    # whoever may set a countdown may take one back (§7.5).
    rates = {"set_timer": cfg.tool_rate_timer, "cancel_timer": cfg.tool_rate_timer}
    if cfg.mind_enabled:
        rates["create_goal"] = cfg.tool_rate_goal
        # Not behind the camera: a picture a goal already holds is in the
        # gallery whether or not the camera is on now (§18.2a).
        rates["show_held_picture"] = cfg.tool_rate_goal
    if cfg.selfie_backend != "off":
        rates["take_selfie"] = cfg.tool_rate_selfie
        rates["show_picture"] = cfg.tool_rate_picture
    if cfg.search_backend != "off":            # …and the same rule for the web (§7.7)
        rates["web_search"] = cfg.tool_rate_search
        rates["read_page"] = cfg.tool_rate_read
        rates["research"] = cfg.tool_rate_research
    # her desk (§34.2), the same allowlist rule once more. The rate is
    # generous because these are local file writes with no cost and no
    # outside party — the bucket is here to catch a loop, not to ration.
    if cfg.workspace_enabled:
        for tool in DESK_TOOLS:
            rates[tool] = cfg.tool_rate_desk
    if cfg.skills_enabled:
        for tool in SKILL_TOOLS:
            rates[tool] = cfg.tool_rate_desk
    # the self-edit door (§23). Advertised only where the mind runs, because
    # the queue it writes into is only read there — and rationed hard: this
    # is the one hand that reaches at who she is, and a proposal a minute
    # is not deliberation, it is a loop with a git history.
    if cfg.mind_enabled:
        # Soul reads belong to the self-edit door even with the desk off (§23.3).
        rates["read_note"] = cfg.tool_rate_desk
        rates["propose_edit"] = cfg.tool_rate_selfedit
        # …and her blocks (§41.6), which share the door's reason for living
        # only where the mind runs: a proposal that waits is read there.
        if getattr(cfg, "blocks_enabled", True):
            for tool in ("list_blocks", "read_block", "propose_block"):
                rates[tool] = cfg.tool_rate_blocks
    # Whether they are offered is `cfg.world_embodied`, read per call (§40.8).
    if cfg.world_hands or cfg.world_resident:
        for tool in WORLD_TOOLS:
            rates[tool] = cfg.tool_rate_world
    return rates


def build_camera(rt) -> tuple[SelfieLab | None, str]:
    """Her camera (SPEC §7.6): the forge behind the SelfieLab, and its status.

    Built even when tools are faked — tests inject a fake runner but still want
    the realisation path — and `off` leaves her without one. Requires
    `rt.park_gate`, which the constructor sets first because every turn waits
    on it whether or not there is a camera to shut it.
    """
    cfg = rt.cfg
    if cfg.selfie_backend == "off":
        return None, "off"
    forge, status = build_forge(cfg)
    from .vram import LLMParker

    async def camera_call(messages: list[dict], *, local_only: bool = False) -> str | None:
        # Resolve the current chat model after boot and after any live rewiring.
        # Finish the originating turn first, then count this call before a
        # camera can park the model. No tools, transcript or persona are sent.
        if not rt.autonomous:
            return None
        await rt.wait_no_turn()
        if not await rt.park_gate.wait():
            return None
        async with rt.park_gate.hold():
            chat = rt.brain.state.chat
            if local_only:
                # Check the actual provider after waiting. Settings may have
                # switched to a hosted model while the shot was queued.
                from yurios.app.providers.gguf import GGUFChatModel
                if not isinstance(chat, GGUFChatModel):
                    return None
            stream = chat.stream(messages, temperature=0, max_tokens=128, thinking=False,
                                 activity_purpose="images")
            return "".join([token async for token in stream]).strip()

    async def compact(messages: list[dict]) -> str | None:
        return await camera_call(messages, local_only=True)

    def show(shot_id: str, event: dict | None) -> None:
        # Sticky while it runs, so a room opened halfway through says so too.
        key = ("selfie_progress", shot_id)
        if event is None:
            rt.hub.clear_sticky(key)
        else:
            rt.hub.publish("selfie_progress", event, sticky=key)

    # The floor comes off the backend that was actually built, not off
    # the config: SELFIE_BACKEND=diffusers resolves to either local
    # camera depending on the checkpoint. One that can't run yet keeps
    # its floor — the lab refuses its shots before the parker is asked.
    lab = SelfieLab(forge, clock=rt.clock,
                    post=rt.post_message,
                    speak=rt.speak_ambient,
                    notify=rt.hub.publish,
                    parker=LLMParker(
                        cfg,
                        resident_free_gib=forge.backend.RESIDENT_FREE_GIB,
                        gate=rt.park_gate),
                    quiet=rt.wait_turns_idle,
                    situation=rt.visual_situation, rate=camera_call, compact=compact,
                    signal=rt.post_signal,
                    # a loan closes her model: what changed in her prompt
                    # since it was kept is read before she is asked
                    after=lambda: rt.readahead.nudge(),
                    show=show,
                    unload_after_s=cfg.selfie_unload_after_s)
    lab.activity_cfg = cfg
    return lab, status


def build_reading(rt) -> tuple[Researcher | None, str]:
    """Her reading desk (SPEC §7.7) — the same start-don't-await shape as the
    camera, and the place a fetched page turns into a shelved document.

    The knowledge store is passed as a GETTER because it belongs to the
    MindLoop, which is built later (`start_async`) and not at all when she is
    mindless — see world/research.py.
    """
    cfg = rt.cfg
    if cfg.search_backend == "off":
        return None, "off"
    search = build_provider(cfg.search_backend, base_url=cfg.searxng_url,
                            language=cfg.search_language,
                            safesearch=cfg.search_safesearch)
    fetcher = build_fetcher(
        "fake" if cfg.search_backend == "fake" else "http",
        timeout=cfg.fetch_timeout_s, max_bytes=cfg.fetch_max_bytes)
    desk = Researcher(
        search, fetcher, clock=rt.clock,
        post=rt.post_message, speak=rt.speak_ambient,
        max_calls=cfg.research_max_calls,
        knowledge=lambda: rt.mind.knowledge if rt.mind else None,
        notify=rt.hub.publish, signal=rt.post_signal,
        # turns only, not the mind's utility calls: a chat line waits for her
        # reply to land, not for a night job to finish (§7.7). Read when the
        # run waits — the Runtime builds this desk before its turn counter.
        after_turn=lambda: rt.wait_no_turn())
    desk.activity_cfg = cfg
    return desk, cfg.search_backend


def build_brain(rt, *, chat_model, utility_model, embedder) -> ToolBrain:
    """The real brain: a `BrainAdapter` with the §7 tool loop wrapped round it.

    Only reached when nothing was injected — a route test's `FakeBrain` is
    assigned straight across, which is the point of the seam (no Vault, no
    SQLite, no embedder). Building this one starts the embedding model that
    indexes her memory (SPEC §2.4): with the sentence-transformers default that
    is a cold torch model on the CPU, as slow to wake as the voice stack. The
    load runs off-thread so her hands and mind are not sitting behind it, and
    the enter gate does not wait on it at all. A server-backed embedder
    (ollama / lm_studio) has no local weights to load; it still gets a line, so
    the panel names what indexes her.

    **The load is kicked off after the brain is built, not before.** Both are
    module imports — `sentence_transformers` on one thread, litellm behind
    `build_chat_model` on this one — and CPython serialises imports on a lock
    per module, so a thread is no escape from one: the build sat inside
    `import litellm` waiting on a lock the embedder's thread held, and paid for
    the load it was supposed to have handed off. Ordering them is the whole fix.
    By the time the second character builds there is nothing left to import.
    """
    from yurios.app.main import _default_embedder    # lazy: torch lives behind it
    cfg = rt.cfg
    # Her model server first (SPEC §31.5): asked — and, when it is a local one
    # that is down, started — before anything is built on it. A provider built
    # while LM Studio was away is the GGUF fallback, and it stays one.
    # Paused is not off: her replies still search what is already indexed.
    memory_off = not activity.allowed(cfg, "recall")
    if memory_off:
        embedder = activity.Memory(cfg)
    watch = getattr(rt, "connection", None)     # a bare test runtime has none
    if watch is not None:
        watch.boot(chat=chat_model is None, utility=utility_model is None,
                   embed=embedder is None, board=rt.boot,
                   autostart=cfg.model_server_autostart)
    pin_lmstudio(rt, chat_model, utility_model, embedder)
    fetch_gguf(rt, chat=chat_model is None, utility=utility_model is None)
    if not rt.model_configured:
        rt.boot.declare("models", "mind · language model", state="skipped",
                        detail="choose a model to connect")
    # Not `blocking`: a room whose embedder is still coming is a room (§6.4).
    rt.boot.declare("embed", "memory · embedding model", blocking=False)
    ours = embedder is None
    if ours:
        rt.boot.start("embed", detail=cfg.embed_model)
        rt.memory_status = f"loading: {cfg.embed_model}"
        try:
            embedder = _default_embedder(cfg, wait=False)   # inert; see above
        except Exception as e:
            rt.boot.done("embed", state="failed", detail=str(e)[:80])
            rt.memory_status = f"failed: {e}"
            raise
    elif memory_off:
        rt.memory_status = "off in Privacy and background activity"
        rt.boot.done("embed", state="skipped", detail=rt.memory_status)
    else:
        rt.boot.done("embed", detail="injected")
        rt.memory_status = "injected"
    if not memory_off and getattr(cfg, "_activity", None):
        embedder = activity.Memory(cfg, embedder)
        embedder.on_answer = getattr(rt, "memory_answered", None)   # a bare test runtime has none
    brain = ToolBrain.build(
        cfg, guard=rt.guard, timers=rt.timers,
        controller=rt.controller, selfies=rt.selfies,
        research=rt.research, post=rt.post_message, chat_model=chat_model,
        utility_model=utility_model, embedder=embedder)
    if ours:
        if getattr(embedder, "ready", True):
            rt.boot.done("embed", detail=f"{cfg.embed_model} · {cfg.embed_dim}d")
            rt.memory_status = f"{cfg.embed_model} · {cfg.embed_dim}d"
        else:
            announce_embedder(rt, embedder, cfg)
    return brain


def announce_embedder(rt, embedder, cfg: Config) -> None:
    """Start the weights, off-thread, and settle the line when they land (§2.4).

    `ensure_ready` is what begins the load — the constructor deliberately does
    not, so that this happens after the brain's own imports are done.
    """
    def run() -> None:
        try:
            getattr(embedder, "ensure_ready", lambda: None)()
            rt.boot.done("embed", detail=f"{cfg.embed_model} · {cfg.embed_dim}d")
            rt.memory_status = f"{cfg.embed_model} · {cfg.embed_dim}d"
            loop = getattr(rt, "loop", None)   # none yet: start_async asks for itself
            if loop is not None:
                loop.call_soon_threadsafe(rt.catch_up_memory)
        except activity.Denied as e:
            # Waiting for the owner, not broken: asked again when that changes.
            rt.boot.done("embed", state="skipped", detail=str(e)[:80])
            rt.memory_status = f"waiting: {e}"
        except Exception as e:
            rt.boot.done("embed", state="failed", detail=str(e)[:80])
            rt.memory_status = f"failed: {e}"
            log.exception("embedding model failed to load")
    threading.Thread(target=run, daemon=True,
                     name=f"embed-boot-{cfg.character_id or 'house'}").start()


def fetch_gguf(rt, *, chat: bool, utility: bool) -> None:
    """Fetch her in-process model in the background, on the board (SPEC §2.4).

    A `gguf/…` model has no server to ask, so the board used to call her ready
    the moment the brain was built, and the first download — gigabytes — then
    ran silently inside whichever call needed it first. Now the fetch starts
    here, off-thread and shared by every character on the same file, and her
    line shows how far it is: downloading, then the one-time check that it
    loads, then ready. It is `blocking`: a room whose model is still on its way
    has nobody in it to talk to, and the gate is where you would look.

    A live switch comes here too (SPEC §31.4): the lines of models she has left
    are settled, one she keeps goes on as it was, and one she has moved onto is
    fetched and load-checked in view like any other. Before that, a character
    switched onto a download still under way read "ready" with nothing loaded,
    and her next turn stopped for minutes without a word."""
    from yurios.app.providers import gguf
    cfg = rt.cfg
    rt._gguf_ours = {"chat": chat, "utility": utility}      # a live switch asks again
    # The room interprets a failure on `models` as a chat failure. Keep the
    # utility slot even when chat is hosted. A shared file needs just one line.
    by_key = {}
    if chat and (cfg.chat_model or "").startswith("gguf/"):
        by_key["models"] = cfg.chat_model
    wanted = activity.allowed(cfg, "summaries") or activity.held(cfg, "summaries")
    if (utility and wanted and (cfg.utility_model or "").startswith("gguf/")
            and cfg.utility_model != by_key.get("models")):
        by_key["models-1"] = cfg.utility_model
    lines: dict = {}
    for key, line in getattr(rt, "_gguf_boot", {}).items():
        if by_key.get(key) == line[0]:
            lines[key] = line
        else:
            line[1].retire()
    rt._gguf_boot = lines
    for key, model in by_key.items():
        if key in lines:
            continue
        label = "mind · utility model" if key == "models-1" else (
            "mind · language model" if model == cfg.utility_model else "mind · chat model")
        rt.boot.declare(key, label)

        def heard(fetch, key=key, model=model) -> None:
            if fetch.state == gguf.READY:
                rt.boot.done(key, detail=fetch.line())
                if model == cfg.chat_model:
                    # where she landed is known only now: tell the open rooms (§2.4)
                    publish = getattr(rt, "_publish_brain", None)
                    if callable(publish):
                        publish()
            elif fetch.state == gguf.FAILED:
                rt.boot.done(key, state="failed", detail=fetch.line()[:160])
            elif fetch.state == gguf.STARTING:
                rt.boot.start(key, fetch.line())
            else:
                rt.boot.progress(key, fetch.line())

        def still_wanted(model=model) -> bool:
            stopping = getattr(rt, "stopping", None)
            return (not (stopping and stopping.is_set())
                    and ((chat and rt.cfg.chat_model == model)
                         or (utility and rt.cfg.utility_model == model)))

        def skip(key=key) -> None:
            rt.boot.release(key, "no longer needed")

        listener = gguf.BootListener(heard, still_wanted, skip)
        lines[key] = (model, listener)
        try:
            gguf.ensure_downloaded(model, cfg, listener=listener)
        except Exception as e:  # a model id that names no repository, say
            rt.boot.done(key, state="failed", detail=str(e)[:160])


def pin_lmstudio(rt, chat_model, utility_model, embedder) -> None:
    """Load her LM Studio models and pin them there, before the first turn.

    The brain does this too (app.main._preload_lmstudio) — it has to, since
    Build #1 and the desktop boot without this panel. Doing it here as well
    buys the panel: a cold 6 GB model off disk is a minute of silence, and the
    enter gate should say which model it is waiting for rather than hang. The
    second call is a no-op by then (already resident costs one GET).

    Why pin at all: chat and embeddings share one LM Studio server, whose JIT
    loader evicts the previously JIT-loaded model to serve the next request —
    so every turn used to unload one to load the other (see
    providers/lmstudio.ensure_resident)."""
    from yurios.app.main import _lmstudio_ids, _preload_lmstudio
    cfg = rt.cfg
    chat = chat_model is None or utility_model is None
    if not cfg.lmstudio_preload:
        if chat:
            probe_context_window(rt, cfg)     # the readout still wants a ceiling
        return
    ids = _lmstudio_ids(cfg, chat=chat, embed=embedder is None)
    if not ids:
        return
    rt.boot.declare("models", "mind · language models")
    watch = getattr(rt, "connection", None)
    if watch is not None and watch.is_down("lmstudio"):
        # nothing to pin them in; the connection watch pins them when it is
        # back (SPEC §31.5), and the line above already says why
        rt.boot.done("models", state="skipped", detail="waiting for LM Studio")
        return
    rt.boot.start("models", detail=f"{len(ids)} on LM Studio")
    pinned = _preload_lmstudio(cfg, chat=chat, embed=embedder is None)
    # the window they were loaded with — the number the masthead gauge and
    # every "context size exceeded" both hang off (SPEC §11)
    window = probe_context_window(rt, cfg) if chat else ""
    if pinned:
        detail = f"{len(pinned)} resident · no idle unload"
        rt.boot.done("models", detail=f"{detail} · {window}" if window else detail)
    else:
        # she still runs: LM Studio JIT-loads per request, slowly (§3.1)
        rt.boot.done("models", state="failed", detail="none pinned — see the log")


def probe_context_window(rt, cfg: Config) -> str:
    """Ask LM Studio how big the window her chat model is loaded with is.

    Worth a call even when CONTEXT_LENGTH said: what .env asked for and what
    the server seated are not the same claim — a model somebody loaded by
    hand keeps the window they gave it, and one too big for the card comes
    back smaller. Only an lm_studio/… route has a local server to ask. Returns
    a short label for the boot panel, "" when nothing was learned."""
    if not cfg.chat_model.startswith("lm_studio/") or not activity.contactable(cfg, cfg.chat_model):
        return f"{short_tokens(cfg.context_length)} ctx" if cfg.context_length else ""
    from yurios.app.providers.lmstudio import probe_context
    found = probe_context(cfg.lmstudio_base_url,
                          cfg.chat_model.split("/", 1)[1],
                          api_key=cfg.lmstudio_api_key)
    # A window smaller than CONTEXT_LENGTH is news, not a fault: someone
    # loaded that model in LM Studio themselves and we run in what they
    # loaded (providers/lmstudio.ensure_resident — reloading 16 GB of
    # weights to widen a window is not ours to decide). The pinning path
    # says so already and knows whose load it was, so this only speaks for
    # the case nobody covered: preload off, LM Studio JIT-loading in
    # whatever its own config says. Once, at info — this runs per character
    # and on every model swap, and a warning that fires four times a boot
    # for a working setup teaches people to read past warnings.
    if not cfg.lmstudio_preload and found["loaded"] and cfg.context_length \
            and found["loaded"] != cfg.context_length:
        log.info("LM Studio has %s in a %d-token window, not the "
                 "CONTEXT_LENGTH=%d in .env — the gauge shows what she "
                 "actually has; LM Studio's own load config is what sets "
                 "it while LMSTUDIO_PRELOAD is off",
                 cfg.chat_model, found["loaded"], cfg.context_length)
    if not found["loaded"]:
        if cfg.context_length:                # asked for one; trust it
            return f"{short_tokens(cfg.context_length)} ctx"
        # Only the window she is actually LOADED in can go on the gauge. The
        # model's maximum is a different number entirely — often 30× bigger —
        # and showing it would promise room that isn't there. Say so instead.
        if found["max"]:
            log.info("LM Studio has not said what window %s is loaded in; it "
                     "can do up to %s tokens — set CONTEXT_LENGTH in .env to "
                     "pick one and put it on the gauge",
                     cfg.chat_model, found["max"])
        return ""
    rt.context.set_limit(found["loaded"], "lm studio")
    return f"{short_tokens(found['loaded'])} ctx"


def declare_services(rt) -> None:
    """Fill the boot panel, in the order it should read down (SPEC §6.4).

    Each line is one thing she wakes with and the state it is already in. The
    voice stack declares its own three (plus fillers) as it is built; tools
    and mind are kicked off on the event loop (`start_async`) — tools settle
    when discovery finishes, without holding the rest of boot (SPEC §7.2);
    selfies is settled by now and lands terminal.
    """
    cfg = rt.cfg
    rt.boot.declare(
        "tools", "hands · tool server",
        state="skipped" if cfg.tools_backend == "off" else "pending")
    rt.boot.declare(
        "selfies", "camera · selfie forge",
        state="skipped" if cfg.selfie_backend == "off" else "ready",
        detail="off" if cfg.selfie_backend == "off" else rt.selfies_status)
    rt.boot.declare(
        "mind", "mind · autonomy engine",
        state="pending" if cfg.mind_enabled else "skipped")
    rt.boot.declare(
        "channels", "channels · outside mediums",
        state="pending" if rt.channels.configured else "skipped",
        detail="" if rt.channels.configured else "none configured")
