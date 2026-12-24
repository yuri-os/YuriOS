"""/api/health — the truth about what's actually wired (B2 §3's honesty rule).

Backends degrade gracefully (voice falls back to fakes, tools to off), so the
health endpoint is where "why is she silent / why won't she set a timer?" gets
answered without reading logs.
"""
from __future__ import annotations

from fastapi import APIRouter, Request

from yurios.app.providers import gguf

router = APIRouter()


def _degradations(rt) -> list[str]:
    """What is wrong with her right now, in the order a person would want it.

    `ok` used to be the literal `True` — it said the route was mounted, which
    the 200 already said. A companion with no model, or with her channels dead,
    is up and not working, and the endpoint that exists to answer "why is she
    silent?" has to be the one that admits it. A fake somebody *chose* is not a
    degradation; a real voice that was asked for and fell back to one is.
    """
    out: list[str] = []
    if not rt.model_configured:
        out.append("no language model configured")
    else:
        # configured, and her server isn't answering — the commonest reason of
        # all for a silent companion (SPEC §31.5)
        watch = getattr(rt, "connection", None)
        if watch is not None:
            out.extend(watch.degradations())
    for label, status in (("channels", rt.channels_status), ("tools", rt.tools_status),
                          ("mind", rt.mind_status), ("web", rt.research_status),
                          ("selfies", rt.selfies_status),
                          ("memory", rt.memory_status)):
        text = str(status or "")
        if "failed" in text:
            out.append(f"{label}: {text}")
    voice = getattr(rt, "voice", None)
    if voice is not None:
        out.extend(f"voice: {what} could not load — `yurios doctor` says why"
                   for what in voice.missing())
    # Working from memory: a restart would lose what is listed here (§15.4).
    mind = getattr(rt, "mind", None)
    for what, why in (getattr(mind, "unsaved", None) or {}).items():
        out.append(f"her {what} is not being saved: {why}")
    return out


@router.get("/api/health")
async def health(request: Request) -> dict:
    rt = request.app.state.rt
    degraded = _degradations(rt)
    return {
        # up AND working, not merely reachable — `degraded` names the difference
        "ok": not degraded,
        "degraded": degraded,
        "character": rt.cfg.companion_name,
        # Which brain she is speaking through *right now*: a character may run on
        # her own model rather than the one in .env, and that can be changed
        # mid-conversation (§31.4), so this reads the live Config, not the file.
        "model": rt.cfg.chat_model,
        # where that model runs, once it has loaded — a direct gguf/ route only;
        # a server's models are the server's to place (§2.4)
        "model_device": gguf.device_of(rt.cfg.chat_model),
        "model_configured": rt.model_configured,
        # does the server behind that model answer, and can we start it (§31.5)
        "connection": (rt.connection.snapshot()
                       if getattr(rt, "connection", None) is not None else None),
        "utility_model": rt.cfg.utility_model if rt.cfg.utility_enabled else None,
        "channels": rt.channels_status,    # "off" | "telegram · @bot" | "… failed: …" (§10.5)
        # loaded/listeners are the on-demand stack (§9.9): "unloaded" backends
        # with no listeners is her at rest, not her broken — she loads them when
        # somebody opens /ws/voice.
        "voice": rt.voice.status(),
        # What indexes her memory, and whether it worked (§2.4). The boot board
        # carries this too, but the enter gate no longer waits on that line and
        # the panel leaves with the gate — so a wrong EMBED_DIM, which is a
        # companion who talks and never remembers, would otherwise be a log line
        # that scrolled past. "loading: …" while the weights come.
        "memory": rt.memory_status,        # "<model> · <n>d" | "loading: …" | "failed: …"
        "tools": rt.tools_status,          # "mcp" | "fake" | "loading" | "off" | "failed: …"
        "tool_count": rt.tool_count,       # discovered calls admitted to the brain
        "mind": rt.mind_status,            # "running" | "disabled" | "failed: …" (§15)
        "activity": rt.mind.activity.state if rt.mind else None,
        "selfies": rt.selfies_status,      # "openrouter" | "diffusers" | "krea2" | "anima" | "mock" | "<backend> (unavailable — …)" | "off" (§7.6)
        # whether she can be *sent* a picture, and why we think so (§35) — the
        # composer takes this off the bus, but "why is there no paperclip?" is
        # exactly the kind of question this endpoint exists to answer
        "image_input": rt.image_input,
        "image_input_detail": rt.image_input_status,
        "web": rt.research_status,         # "searxng" | "fake" | "off" (§7.7)
        "viewers": rt.hub.viewers,         # chat rooms / CLI, not debug or adapters
        "context": rt.context.snapshot(),  # prompt tokens vs the window (§11)
    }


@router.get("/api/context")
async def context(request: Request) -> dict:
    """How full her context window is (SPEC §11) — what the masthead readout
    shows, for a caller that isn't holding the event stream open.

    `limit` is CONTEXT_LENGTH when .env set one, else whatever LM Studio admitted
    to at boot, else null: a hosted route never says how big its window is, and a
    made-up ceiling would be worse than none. `used` is the last prompt measured —
    exact when the server volunteered usage, a ~4-chars/token estimate otherwise
    (`exact` says which). The turn has to fit `used + reserve`, not `used`."""
    return request.app.state.rt.context.snapshot()


@router.get("/api/boot")
async def boot(request: Request) -> dict:
    """The startup board (SPEC §6.4) the enter gate polls while she wakes — each
    service's pending → loading → ready|failed|skipped state, with timings. Not
    on the /api/events bus on purpose: that stream only opens after the enter
    gesture, and this is what fills the wait *before* it (world/boot.py).

    Her name rides along for the same reason: with a registry of characters
    (world/host.py) the gate has to say whose room this is, and it paints long
    before the `hello` event that would otherwise tell it."""
    rt = request.app.state.rt
    return {**rt.boot.snapshot(), "character": rt.cfg.companion_name}
