"""YuriOS — the server entrypoint (SPEC §1, §15).

One process, one origin: the Build #1 brain and Build #2 voice loop,
the `EventHub` carrying every host→frontend event, the MCP tool loop, the
timer board, the selfie lab — Build #4's whole body, unchanged — and behind it
the thing Build #4 only pretended to have: **the mind** (`mind/`), an always-on
cognitive tick loop fed by the inbound `SignalBus`, holding the same strings
the idle machine used to. Run:

    python -m yurios.world                 # reads HOST/PORT from .env (§11)

The voice stack loads off-thread (B2's pattern — her body renders in seconds,
her voice follows), but only for as long as somebody is in one of her rooms
(`voicestack.py`, SPEC §9.9): on a node hosting a registry of characters,
warming every autostarted one's Kokoro/whisper/silero at boot cost gigabytes
nobody was listening to. The async machinery (tool runner, timers, the mind)
starts on FastAPI startup so it lives on the server's event loop.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import datetime
import json
import logging
import re
import threading
import uuid
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from fastapi import FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import MutableHeaders

from yurios import paths as yurios_paths
from yurios.desktop.voice.emotion import speakable
from yurios.desktop.voice.fillers import FillerBank
from yurios.desktop.voice.ws_limits import VoiceConnectionLimiter, uvicorn_ws_options

from yurios.mind.together import Activities
from yurios.mind import acts
from yurios.mind.hands import permits
from yurios.mind.lane import shared_lane
from yurios.mind.loop import MindLoop
from yurios.mind.promptlog import PromptLog
from yurios.mind.signals import SignalBus
from yurios.mind.workspace import OutsideTheDesk, Workspace
from yurios.models import is_configured

from .asks import Asks
from .avatar.controller import VrmController
from .boot import BootBoard
from .brain_protocol import AutonomousBrain
from .channels.manager import ChannelManager
from yurios.app.config import REPLY_LENGTHS
from yurios.app.providers import gguf
from yurios.app.providers.admission import waited_on
from yurios.app.conversation import (INTERNAL_FIELDS, RECORD_ROLES, ConversationLog, swipeable,
                                    unanswered)
from yurios.app.corpus import CorpusLogger, UnratableLine
from yurios.app.routes.chat import drop_owed, resume_owed
from ..kernel.clock import Clock
from .config import Config
from . import gallery, raw_assets, runtime
from .context import ContextMeter
from ..kernel.hub import EventHub
from .inbox import Inbox
from .readahead import ReadAhead
from .thoughts import ThoughtStore
from .turns import NotSwipeable, NotUnanswered, RuntimeStopping, TextTurns
from .selfies import SelfieLab
from .uploads import Uploads
from .situation import render_visual_situation
from .tools.client import MultiToolRunner, load_servers
from .tools.guard import Guard
from .tools.timers import TimerBoard, delivery_id
from .voicestack import VoiceStack

log = logging.getLogger("world.main")
WEB_DIR = Path(__file__).resolve().parent.parent.parent / "web"
DIST_DIR = WEB_DIR / "dist"   # Vite build output (cd web && npm run build); served at / (§3)
#: How much of the conversation the in-memory ring holds (SPEC §2.6).
RING_SIZE = 200
#: Correlate kinds whose tool calls are made in something she is saying to you
#: — a reply, a greeting, a murmur, a reach-out. Anything else is her working on
#: her own, and its notice is drawn quieter (`post_tool_notice`).
REPLY_ORIGINS = frozenset({"chat_turn", "greeting", "ambient", "compose"})

#: The argument that says what a call was *about*, in the order worth showing.
_NOTICE_ARGS = ("path", "query", "url", "label", "topic", "name", "surface",
                "text", "look", "subject", "folder", "action")


#: A page's place in its note, from the head of a `read_note` answer — which
#: is all an audit line keeps (200 characters), and why `read_note` puts its
#: line numbers ahead of its text.
_PAGE_FIELD = re.compile(r'"(start_line|end_line|line_count)":\s*(\d+)')


def _span_read(args: object, result: str) -> tuple[int, int, int | None] | None:
    """`(first, last, of)` — the lines a `read_note` covered. The answer says
    what was served; the request is the fallback, for a refused read or a head
    too long to reach the numbers. `last` is 0 for "to the end", and `of` is
    None when only the request was there to go on."""
    got = {k: int(v) for k, v in _PAGE_FIELD.findall(result or "")}
    if {"start_line", "end_line", "line_count"} <= set(got) and got["end_line"]:
        return got["start_line"], got["end_line"], got["line_count"]
    if not isinstance(args, dict):
        return None
    try:
        start, end = int(args.get("start_line") or 1), int(args.get("end_line") or 0)
    except (TypeError, ValueError):
        return None
    return (start, end, None) if end or start > 1 else None


def _lines_read(args: object, result: str) -> str:
    """`lines 49–142 of 206` — what a `read_note` covered, so three reads of
    one long note look like reading on rather than reading the same thing
    three times."""
    span = _span_read(args, result)
    if span is None:
        return ""
    start, end, count = span
    if not end:
        return f"from line {start}"
    return f"lines {start}–{end}" + (f" of {count}" if count is not None else "")


#: How much of a search the chip keeps (SPEC §7.3): the rows, and enough of each
#: to recognise it by. The notice lives in the conversation log, so this is
#: bounded the way a line of it is, not the way the search was.
SEARCH_ROWS_KEPT = 10
_SEARCH_FIELD_CHARS = {"title": 200, "url": 600, "snippet": 400}
_URL_FIELD = re.compile(r'"url":\s*"((?:[^"\\]|\\.)*)"')


def _search_rows(full: str) -> list[dict]:
    """What a `web_search` returned, as `{title, url, snippet}` rows — from the
    whole answer, which only the observers see. Unparseable is no rows."""
    try:
        data = json.loads(full)
    except (TypeError, ValueError):
        return []
    rows = data.get("results") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    kept = []
    for row in rows[:SEARCH_ROWS_KEPT]:
        if not isinstance(row, dict) or not isinstance(row.get("url"), str):
            continue
        kept.append({k: " ".join(str(row.get(k) or "").split())[:cap]
                     for k, cap in _SEARCH_FIELD_CHARS.items()})
    return kept


def _page_url(args: object, full: str, result: str) -> str:
    """The address a `read_page` landed on: the answer's `url` (after any
    redirect, and the one its shelf copy is filed under), else what she asked."""
    for text in (full, result):
        if not text:
            continue
        try:
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get("url"), str):
                return data["url"]
        except ValueError:
            if match := _URL_FIELD.search(text):
                try:
                    return json.loads(f'"{match.group(1)}"')
                except ValueError:
                    pass
    url = args.get("url") if isinstance(args, dict) else None
    return url.strip() if isinstance(url, str) else ""


#: The hands that name one note on her desk by `path` — a notice for one of
#: these links to the note (SPEC §7.3). `delete_note` is not here: what it
#: names is gone.
NOTE_TOOLS = frozenset({"read_note", "write_note", "append_note", "edit_note",
                        "count_note_lines"})


def tool_notice_text(tool: str, args: object, result: str = "") -> str:
    """`read_note · goals/g-1.md` — the tool and the one argument that says what
    it touched, short enough for a chip. A read says which lines as well."""
    detail = ""
    if isinstance(args, dict):
        for key in _NOTICE_ARGS:
            value = args.get(key)
            if value not in (None, ""):
                detail = " ".join(str(value).split())
                break
        if not detail and args.get("minutes") is not None:
            detail = f"{args['minutes']} min"
    if len(detail) > 60:
        detail = detail[:59].rstrip() + "…"
    if tool == "read_note" and (lines := _lines_read(args, result)):
        detail = f"{detail} · {lines}" if detail else lines
    return f"{tool} · {detail}" if detail else tool


#: What one `GET /api/history` hands a page that asks for no particular window.
HISTORY_PAGE = 100
#: The most one call may ask for — a client cannot turn this route into a dump.
HISTORY_MAX = 200

#: Where a reply of hers can be asked again (SPEC §39.1): the rooms, which
#: redraw her line in place. Telegram has already delivered the one it got and
#: a voice reply was said aloud — another reply there would contradict what
#: you were given rather than replace it.
SWIPE_CHANNELS = ("web",)


class Runtime:
    """Everything a connection needs, built once (B2 §2's Runtime, extended)."""

    def __init__(self, cfg: Config, *, brain=None, chat_model=None,
                 utility_model=None, embedder=None, tool_runner=None,
                 clock: Clock | None = None,
                 controller: VrmController | None = None):
        self.cfg = cfg
        self.voice_ws_limiter = VoiceConnectionLimiter(cfg.voice_ws_max_connections)
        # Injected models/brains are test and embedding seams with a working model
        # behind them; only a normal fresh runtime is intentionally unconfigured.
        self.model_configured = bool(
            chat_model is not None or brain is not None
            or is_configured(cfg.chat_model))
        self.clock = clock or Clock()
        # the one outbound bus (SPEC §10): chat, drafts, and the puppet channel
        # all fan out here; /api/events drains it. An injected controller (the
        # tests' spy) is re-pointed at the app's hub so it joins the same bus.
        self.hub = EventHub()
        self.controller = controller or VrmController(hub=self.hub)
        self.controller.hub = self.hub
        # the transcript ring (SPEC §2.6 — YuriOS parity): what /api/history
        # backfills and every `message` event appends to. Still just the visible
        # chat — her *memory* is the Vault, and nothing here is ever read back
        # into a prompt — but no longer only in memory: `app/conversation.py`
        # keeps the same entries on disk, so the ring wakes up holding the end
        # of the last conversation instead of opening her room onto a blank
        # column. The ring stays the live copy and the archive stays the deep
        # one; the log is what /api/history pages back through, a screenful on
        # load and a handful at a time behind the button at the top.
        #
        # One file, two readers: the same log is where the §7.1 window comes
        # from (`app/sessions.py`). A line is one row carrying both columns —
        # what the page drew and what the model produced — because they are one
        # line, and keeping two files in step was a bug waiting to happen.
        self.chatlog = ConversationLog(cfg.vault_dir)
        if cut := self.chatlog.unwind_interrupted():
            log.warning("%d line(s) of theirs lost her reply when she last went down; "
                        "they can be sent again", len(cut))
        self.activities = Activities(cfg.vault_dir, self.clock)
        self._transcript_lock = threading.RLock()
        self.transcript: list[dict] = self.chatlog.tail(RING_SIZE)
        # Her list of pictures not yet sent, as the gallery's tiles show it
        # (§18.2a). Its own reader beside the brain's: both follow the same
        # files from where they last stopped, and building one reads nothing.
        self.unsent = gallery.Unsent(cfg.selfie_dir, self.chatlog.path,
                                     now=self.clock.now)
        # …and the corpus her replies are filed in, for the one thing a room
        # writes there: what you thought of a reply (SPEC §37). The brain keeps
        # its own handle for the turns; both only ever append.
        self.corpus = CorpusLogger(cfg.corpus_dir)
        self.thoughts = ThoughtStore(cfg.corpus_dir, cfg.save_chat_reasoning)
        # how full her context window is (SPEC §11): the masthead readout, fed by
        # the chat provider on every model pass and published as a sticky
        # `context` event. CONTEXT_LENGTH names the initial ceiling; a direct GGUF
        # provider or LM Studio probe replaces it with the window actually in use.
        self.context = ContextMeter(self.hub, limit=cfg.context_length,
                                    reply_max=cfg.max_reply_tokens,
                                    trace_dir=cfg.trace_dir,
                                    max_trace_bytes=cfg.mind_trace_max_bytes)
        self.stopping = asyncio.Event()        # ends open SSE streams on shutdown
        self._live_tasks: set[asyncio.Task] = set()
        self._committing: set[asyncio.Task] = set()   # live, and past her reply
        # the boot log the UI shows while she wakes (SPEC §6.4). Voice services
        # are declared here and resolved on the warm-up thread; tools/mind on
        # the event loop (start_async) — tools without holding the rest of
        # boot (SPEC §7.2); selfies is known now. /api/boot serves it.
        self.boot = BootBoard(who=cfg.character_id)
        self._gguf_boot: dict[str, tuple[str, gguf.BootListener]] = {}
        # …and which of her models are ours to fetch: an injected one is not.
        self._gguf_ours = {"chat": False, "utility": False}
        # absent from the allowlist = no hand (§7.3) — runtime.tool_rates
        self.guard = Guard(rates_per_min=runtime.tool_rates(cfg),
                           log_dir=cfg.tool_log_dir, clock=self.clock,
                           max_bytes=cfg.tool_log_max_bytes)
        # …with its pending countdowns read back off disk (§7.5): at a
        # ceiling of a day, a timer has a whole night to be restarted through.
        self.timers = TimerBoard(self.clock, vault=cfg.vault_dir)
        self.timers.on_change = self._publish_timers
        # Pictures *in* (SPEC §35): the shelf a photo you send her lands on,
        # and whether the model she is speaking through can be sent one at all.
        # The store is built unconditionally and creates nothing until the first
        # save; `image_input` is settled on the event loop (start_async), because
        # answering it means asking her provider and a constructor may not wait
        # on a network. Until then the composer sees `false` — a paperclip that
        # appears a second late is better than one that appears and errors.
        self.uploads = Uploads(cfg.upload_dir, max_px=cfg.chat_image_max_px,
                               keep=cfg.upload_keep)
        self.image_input = False
        self.image_input_status = "not probed yet"
        # The park window's door (§7.6, world/vram.py): shut while a render has
        # borrowed her brain's VRAM, so a turn arriving mid-render queues here
        # instead of loading the chat model back onto the card the render is
        # still filling. Built unconditionally — every turn waits on it, and
        # with no camera it simply never closes.
        #
        # Process-wide, not one per runtime. A host runs every character in
        # this process and they share one GPU and one LM Studio server, so a
        # door that only her own turns wait at is not a door: it was Yuri's
        # dream call that loaded the model back onto the card Adia's render was
        # holding, and both parks logged success while doing it.
        from .vram import shared_gate
        self.park_gate = shared_gate()
        # her camera (SPEC §7.6) — runtime.build_camera
        self.selfies: SelfieLab | None
        self.selfies, self.selfies_status = runtime.build_camera(self)
        #: server name -> calls/minute for the tools it turns out to offer,
        #: filled from mcp-servers.json and spent at discovery (start_async).
        self._external_rates: dict[str, int] = {}
        #: Entries of `mcp-servers.json` not started yet: other people's code
        #: does not run before the owner allows her tools (SPEC §44.6).
        self._unmounted: list[dict] = []
        self._own_hands_up = False
        self._discovered: list = []            # every tool found, offered or not
        self._images_asked: tuple[str, bool] | None = None
        self._catching: asyncio.Task | None = None
        # Her reading desk (SPEC §7.7) — runtime.build_reading.
        self.research, self.research_status = runtime.build_reading(self)
        # Whether the providers behind her voice are ours to rebuild (SPEC §31.4).
        # An injected brain or an injected model belongs to the caller — a live
        # model swap moves the Config knobs and leaves the object alone.
        self._owns_models = brain is None and chat_model is None
        # What indexes her memory, and whether it worked (SPEC §2.4). Written by
        # runtime.build_brain and, once the weights land, by the thread that
        # waits for them — so it outlives the boot line, which the enter gate no
        # longer waits on and the panel takes away with it. A wrong EMBED_DIM
        # leaves a companion who talks and never remembers; /api/health is where
        # "why is she silent?" gets asked, so it has to be sayable there.
        self.memory_status = "off"
        # Whether her model's server answers (SPEC §31.5) — asked by
        # runtime.build_brain before it builds anything on that server, then
        # kept true by failed turns and, while one is down, a slow re-ask.
        from .connection import ConnectionWatch
        self.connection = ConnectionWatch(cfg, self.hub,
                                          fallback=self._fallback_line,
                                          on_recovered=self._server_recovered)
        # `brain` is injectable for the same reason as B2's: the route tests run
        # against a FakeBrain (no Vault, no SQLite). The real one is a ToolBrain,
        # and building it loads models — runtime.build_brain.
        self.brain = brain if brain is not None else runtime.build_brain(
            self, chat_model=chat_model, utility_model=utility_model,
            embedder=embedder)
        #: Whether this brain can carry a mind, asked once instead of one
        #: attribute at a time (world/brain_protocol.py). A `ToolBrain` can; the
        #: conversational fake a route test injects cannot, and everything the
        #: mind would have wired is skipped rather than half-wired.
        self.autonomous = isinstance(self.brain, AutonomousBrain)
        if self.autonomous:
            self.brain.state.park_gate = self.park_gate
            self.brain.state.store.clock = self.clock
            self.brain.state.store.on_change = lambda: self.hub.publish("memory", {})
        # the meter reads the prompt where every path funnels through: the chat
        # provider itself (reply, greeting, ambient, each tool-loop pass)
        self._wire_context_meter()
        # …and the prompt log records what was actually in it (SPEC §24.2). Wired
        # here rather than from the mind, because greetings and chat turns happen
        # whether or not the loop is running, and they are half the record.
        if self.autonomous:
            self.brain.set_prompt_log(PromptLog.from_config(cfg, self.clock))
            # Is her body on a screen right now? (SPEC §2.5) The hub knows: the
            # sanctuary and the Live2D room count, the text room does not.
            self.brain.set_body_probe(lambda: self.hub.body_viewers > 0)
            # One rule for every call she makes (§26.1): the house switch, her
            # own, and the allowlist — a reply's hands and a tick's are the
            # same hands.
            self.brain.set_hands_policy(self.hands_permit)
        # Every call, from every door, is a small line in the chat (§7.3).
        self.guard.observe(self.post_tool_notice)
        self.guard.observe(self.tell_mind_of_call)
        self._tool_runner = tool_runner        # injected, or built at startup
        # Set once tool discovery has an answer — wired, failed, or never
        # started. The mind's first tick waits on it (bounded) so a restart's
        # first appraisal is not made against hands that are seconds away.
        self.tools_settled = asyncio.Event()
        self.tools_status = "off"
        self.tool_count = 0
        # the inbound inbox (SPEC §16): everything that happens to her becomes a
        # typed signal here, and the mind's SENSE drains it. Producers (the
        # voice route, the events route, a landed timer) post facts; the loop
        # decides what they mean.
        self.signals = SignalBus(self.clock, log_dir=cfg.trace_dir,
                                 max_bytes=cfg.mind_signal_max_bytes)
        self.mind: MindLoop | None = None
        self.mind_status = "disabled"
        # Timers that landed with no mind running to announce them (§7.5), and
        # whether start-up has got as far as knowing there is none.
        self._landed: list[dict] = []
        self._telling: asyncio.Task | None = None
        self._quiet_changed = asyncio.Event()
        self._mind_decided = False
        # What is waiting on you, said in the chat as well as the panel
        # (§41.7, §23.2): a block stage parked for your OK, an edit she queued.
        # The edit queue is read through her mind, which is what rules on it.
        self.asks = Asks(vault_dir=cfg.vault_dir, chatlog=self.chatlog,
                         transcript=self.transcript, hub=self.hub, clock=self.clock,
                         ring_size=RING_SIZE,
                         edits=lambda: (self.mind.selfedit.pending_view()
                                        if self.mind is not None else []),
                         blocks_enabled=lambda: bool(getattr(self.cfg, "blocks_enabled", True)),
                         transcript_lock=self._transcript_lock)
        # Her half of the two switches behind her hands (§26.1). Held here
        # because the host seeds it from her record before there is a mind to
        # tell, and because a revoke has to survive the mind being rebuilt.
        self._hands_granted = True
        self._tools_detail = ""        # the boot panel's tools line, once discovered
        # the channel seam (SPEC §10.5): one text-turn runner shared by every
        # non-voice medium, and the manager that runs the in-process channel
        # adapters (Telegram now; WhatsApp / a game-engine NPC API later).
        self.turns = TextTurns(self)
        self.readahead = ReadAhead(self)       # her next prompt, read early (§2.4)
        self.channels = ChannelManager.from_config(cfg)
        self.channels_status = "off"
        # …and where her initiative waits when none of those media is listening
        # (world/inbox.py). The transcript ring above is in-memory and shows only
        # to an open page; a reach-out decided at 3am with nobody home has to
        # survive both the empty room and the restart that follows it.
        self.inbox = Inbox(cfg.vault_dir)

        # Her voice is the heaviest thing this process holds and only `/ws/voice`
        # wants it, so it loads when someone enters one of her rooms and goes when
        # the last of them leaves (SPEC §9.9, world/voicestack.py). On a node with
        # a registry that is the difference between one resident voice stack and
        # one per autostarted character.
        self.voice = VoiceStack(cfg, self.boot)
        runtime.declare_services(self)
        # per-connection ambient injectors (SPEC §15.5): session_id → coroutine fn.
        # The mind speaks *through a live voice connection* so barge-in and the
        # OutEvent stream work exactly as they do for a real turn.
        self._ambient: dict[str, Callable[..., Awaitable[bool]]] = {}
        self.voice_rooms: set[asyncio.Task] = set()
        # in-flight turn count + its idle gate (§7.6): the selfie lab's parker
        # must never unload her LLM while a turn streams from it.
        self._turns_in_flight = 0
        #: who holds the model right now, newest last: (token, label, detail)
        #: (`busy`, §2.6)
        self._busy: list[tuple[object, str, str]] = []
        self.turns_idle = asyncio.Event()
        self.turns_idle.set()
        self._tasks: list[asyncio.Task] = []
        self._mind_task: asyncio.Task | None = None
        self.loop: asyncio.AbstractEventLoop | None = None   # set at startup

        # Sessions already greeted this run. She speaks first on arrival (§9.8),
        # but a *reconnect* is not a new arrival — and during a voice warm several
        # connections release together, so without this they would all greet.
        self.greeted: set[str] = set()
        # When the last viewer left. A new session inside GREET_REJOIN_S is a
        # flap (SSE reconnect, room switch), not someone walking in.
        self.presence_left_at: float | None = None
        # Combined spatial + non-world presence (SPEC §40.7):
        # effective_present = (hub.viewers > 0) OR spatial_present.
        self.spatial_present: bool = False
        self._effective_present: bool = False
        # Embodied simulated World hooks (SPEC §40.8–§40.9): populated by WorldBridge
        # and forwarded into MindLoop/WorldModelStore even if mind boots later.
        self._world_residence: tuple[str, str, str] | None = None
        self._world_about = ""
        self.world_weather: str | None = None
        self._world_driver_cb: Callable[[str], None] | None = None
        self._world_on_spoken: Callable[[dict], None] | None = None
        self._world_peer_reply: Callable[[dict, str], Any] | None = None

    # The voice stack used to be four attributes on the Runtime and everything
    # downstream reads them by name (the route, /api/health, the desktop route's
    # shape). It moved behind `self.voice` when it became load-on-demand; these
    # keep every reader working and reading the *current* stack rather than a
    # stale reference to weights that have since been freed.

    #: A page that was here this recently did not leave. SSE reconnects and
    #: room switches mint a new session_id; without this they greet again.
    GREET_REJOIN_S = 60.0

    def _publish_timers(self) -> None:
        """Keep every room's pending-countdown view current (SPEC §7.5, §10)."""
        self.hub.publish("timers", self.timers.snapshot(), sticky="timers")
        if not self.timers.due.empty() and self.mind is not None:
            self.mind.bus.wake.set()
        self._tell_landed()

    def _mindless(self) -> bool:
        """Start-up is over and nothing is ticking: she is reactive, or paused."""
        return self._mind_decided and (self._mind_task is None or self._mind_task.done())

    def _tell_landed(self) -> None:
        """Keep the promises that came due while no mind was running (SPEC §7.5).

        A timer somebody asked for is not her own initiative, so it does not wait
        for permission to have any: it is said plainly in the chat. A reading they
        asked for needs none of this: the desk posts what became of it itself."""
        if self.loop is None or self.stopping.is_set() or not self._mindless():
            return
        while not self.timers.due.empty():
            t = self.timers.due.get_nowait()
            self._landed.append({"id": t.id, "label": t.label, "due": t.due})
        if self._landed and (self._telling is None or self._telling.done()):
            self._telling = self.loop.create_task(self._tell_plainly(), name="promises")
            self._tasks.append(self._telling)
            self._telling.add_done_callback(self._forget_task)

    async def _tell_plainly(self) -> None:
        while self._landed:
            if left := activity.quiet_left(self.cfg):
                self._quiet_changed.clear()
                await self.clock.sleep(left, wake=self._quiet_changed)
                continue
            await self.wait_no_turn()
            if activity.quiet(self.cfg):       # Quiet may have started during that turn
                continue
            item = self._landed[0]
            due = float(item["due"])
            self.post_message(
                "assistant", acts.plain_telling(item, max(0.0, self.clock.now() - due)),
                proactive=True, unheard=not self.hub.viewers,
                delivery_id=delivery_id(item["id"], item["due"]))
            self._landed.pop(0)
            async with self.timers.off_loop():
                if self.mind is not None:      # paused: her own list has it too
                    acts.complete_timer_promises(self.mind, item)
                else:
                    self.timers.ack(item["id"], due)

    @property
    def effective_present(self) -> bool:
        """Combined presence (SPEC §40.7): non-world SSE viewer OR spatial earshot in a 3D World."""
        return self.hub.viewers > 0 or self.spatial_present

    def _sync_presence(self, *, source: str) -> None:
        """Emit ``user_present`` / ``user_absent`` strictly on transitions of effective presence."""
        now_present = self.effective_present
        if now_present == self._effective_present:
            return
        self._effective_present = now_present
        if now_present:
            self.readahead.nudge()
            self.signals.post(
                "user_present",
                {"viewers": self.hub.viewers, "spatial": self.spatial_present},
                source=source,
            )
        elif not self.stopping.is_set():
            self.presence_left_at = self.clock.now()
            self.signals.post("user_absent", {}, source=source)

    def on_viewer_connected(self) -> None:
        """Called by `/api/events?presence=1` when a non-world viewer attaches (SPEC §40.7)."""
        self._sync_presence(source="frontend")

    def on_viewer_disconnected(self) -> None:
        """Called by `/api/events?presence=1` when a non-world viewer detaches (SPEC §40.7)."""
        self._sync_presence(source="frontend")

    def set_spatial_presence(self, near: bool, *, source: str = "world") -> None:
        """Update spatial presence from a running 3D World's `user.near` state (SPEC §40.7)."""
        self.spatial_present = bool(near)
        self._sync_presence(source=source)

    def world_driver_mode(self) -> str:
        """Return `'schedule'` when mind is off/paused/DORMANT/exhausted, else `'external'` (SPEC §40.8)."""
        if self.mind is None or self.mind_status != "running":
            return "schedule"
        return self.mind.desired_world_driver()

    @property
    def world_residence(self) -> tuple[str, str, str] | None:
        """`(world_id, world_name, unit_id)` the WorldBridge last wired, or None."""
        return self._world_residence

    def set_world_residence(self, world_id: str, world_name: str, unit_id: str,
                            about: str = "") -> None:
        """Record this character's simulated World residence on her WorldModelStore (SPEC §40.8)."""
        self._world_residence = (world_id, world_name, unit_id) if world_id else None
        self._world_about = about if world_id else ""
        if self.mind is not None:
            self.mind.world.set_residence(
                world_id=world_id, world_name=world_name, unit_id=unit_id, about=about,
            )

    def set_world_weather(self, weather: str | None) -> None:
        """Propagate simulated World weather into her WorldModelStore (SPEC §40.8)."""
        self.world_weather = str(weather).strip().lower() if weather else None
        if self.mind is not None:
            self.mind.world.update_world_weather(self.world_weather)

    def attach_world_hands(
        self,
        dispatch: Callable[[dict], None] | None,
        look_around: Callable[[], dict] | None,
        driver_cb: Callable[[str], None] | None = None,
        on_spoken: Callable[[dict], None] | None = None,
        on_peer_reply: Callable[[dict, str], Any] | None = None,
    ) -> None:
        """Wire in-process world intent dispatch, perception hydration, driver sync,
        and P4 earshot speech hooks (SPEC §40.8–§40.9).

        Wired means her body is in a running World, and that is the whole of what
        offers her world hands (`world_embodied`, read per call by `hands_permit`
        and her mind's `Hands`); `None` takes them away again, mid-run, with no
        restart — a World closing, a move out, a residence given while she runs.
        """
        self.cfg.world_embodied = dispatch is not None
        self._world_driver_cb = driver_cb
        self._world_on_spoken = on_spoken
        self._world_peer_reply = on_peer_reply
        if self.autonomous:
            self.brain.set_world_hands(dispatch, look_around)
        if self.mind is not None:
            self.mind.set_driver_callback(driver_cb)
            self.mind.set_peer_reply_callback(on_peer_reply)
        elif driver_cb is not None:
            driver_cb(self.world_driver_mode())

    async def reply_to_peer(self, speaker: dict, text: str) -> dict:
        """Ask the host's world bridge + turn arbiter to run a peer-speech reply (SPEC §40.9)."""
        cb = getattr(self, "_world_peer_reply", None)
        if cb is None:
            return {"spoken": False, "reason": "no_world_bridge"}
        res = cb(speaker, text)
        if asyncio.iscoroutine(res):
            return await res
        return res if isinstance(res, dict) else {"spoken": False, "reason": "invalid"}

    def still_in_the_room(self) -> bool:
        """True when a greeting would be a reconnect, not an arrival (§9.8).

        Another page is already open, or the last viewer left inside
        GREET_REJOIN_S. The arriving page is itself a viewer, so the count
        that means "already company" is more than one.
        """
        if self.hub.viewers > 1 or (self.spatial_present and self.hub.viewers >= 1):
            return True
        if self.presence_left_at is None:
            return False
        return (self.clock.now() - self.presence_left_at) < self.GREET_REJOIN_S

    @property
    def tts(self):
        return self.voice.tts

    @property
    def stt(self):
        return self.voice.stt

    @property
    def vad(self):
        return self.voice.vad

    @property
    def filler_bank(self) -> FillerBank | None:
        return self.voice.filler_bank

    @property
    def tts_name(self) -> str:
        return self.voice.tts_name

    @property
    def stt_name(self) -> str:
        return self.voice.stt_name

    @property
    def vad_name(self) -> str:
        return self.voice.vad_name

    @property
    def voice_ready(self) -> threading.Event:
        return self.voice.ready

    def _wire_context_meter(self) -> None:
        """Point the chat provider at the meter, if this brain has a real one.

        One attachment covers every path she speaks through — reply, greeting,
        ambient self-talk, each pass of the tool loop — because they all end at
        the same `state.chat.stream()`. An injected test brain (no AppState) or a
        fake model (no `meter` attribute) simply leaves the gauge at zero."""
        chat = getattr(getattr(self.brain, "state", None), "chat", None)
        if chat is not None and hasattr(chat, "meter"):
            chat.meter = self.context
            direct_limit = getattr(chat, "context_limit", 0)
            if direct_limit:
                self.context.set_limit(direct_limit, "direct gguf")

    # ---- pictures you send her (SPEC §35) ----

    async def save_upload(self, data: bytes):
        """Put one sent picture on the shelf, off the event loop.

        Decoding, orienting and re-encoding a phone photo is real CPU work, and
        this loop is also carrying a token stream and the SSE fan-out — the same
        reason TTS synthesis runs in a thread (desktop/voice/turn.py)."""
        return await asyncio.to_thread(self.uploads.save, data)

    # ---- the inbound inbox (SPEC §16) ----

    def post_signal(self, type_: str, payload: dict | None = None,
                    source: str = "host"):
        """Put one fact on the bus for SENSE to find.

        A bound method rather than `self.signals.post` handed round directly,
        because the two off-turn workers (the camera, the reading desk) are
        built before the bus is and would capture a name that doesn't exist
        yet. It also keeps the rule that producers post facts and never call
        into the mind: this is the whole of the seam they get.
        """
        return self.signals.post(type_, payload, source=source)

    # ---- the transcript (SPEC §2.6) ----

    def post_message(self, role: str, text: str, *, image_url: str | None = None,
                     proactive: bool = False, channel: str | None = None,
                     client_id: str | None = None,
                     reply_to: str | None = None,
                     reasoning: dict | None = None,
                     selfie_id: str | None = None,
                     report_path: str | None = None,
                     report_title: str | None = None,
                     report_job: str | None = None,
                     unheard: bool = False,
                     session_id: str | None = None,
                     speaker: dict | None = None,
                     question_id: str = "",
                     origin: str | None = None,
                     delivery_id: str = "") -> dict:
        """Commit one chat entry: append the ring, publish the `message` event.
        `proactive` marks lines she spoke unprompted (greeting, ambient, a
        finished selfie) — the YuriOS flag, same meaning. `channel` names the
        medium a turn arrived through (cli, telegram, …; None = this origin's
        own frontends) so channels can filter their own echoes (SPEC §10.5).

        `unheard` files the entry in her inbox as well (world/inbox.py): she said
        this on her own initiative and may have said it to an empty room, so it
        waits on disk until somebody has actually been in to see it. It is set
        by the caller rather than inferred here, because only the caller knows:
        `hub.subscribers` counts channel adapters too; `hub.viewers` is the
        pages. "No subscribers" stopped meaning "nobody is home" the moment
        Telegram is configured. The mind's
        SUGGEST line and its undeliverable SPEAK say so explicitly (§18.3); a
        greeting never does, because a greeting is answered *to* somebody who
        just arrived.

        `report_path`/`report_title`/`report_job` name a document on her desk
        that this line is *about* — a night's report a DREAM job was told to
        deliver (§18.2a). The line is the whole message; the path is what the
        chat view turns into a card you can open, the same way `image_url` is
        what it turns into a picture."""
        # A delivery that already became a line is that line, not a second one
        # (§18.4.8): the act that sent it was cut short before it could say so.
        if previous := self.chatlog.delivered(delivery_id):
            if previous.get("unheard"):
                self.inbox.add(previous)       # idempotent, if that landed too
            return previous
        # `session_id` is what lets this line and the model's own version of it
        # be one row (app/conversation.py) rather than two files' worth of the
        # same sentence. Only the turn paths pass one: a selfie, a digest or a
        # mind reach-out belongs on the page and in no prompt's window (§9.9).
        drawn = self.chatlog.undrawn(session_id, role) if session_id else None
        # Any line drawn under her last reply settles it (SPEC §39.1, §39.4):
        # it can no longer be asked again, and whichever reply stood is the one
        # kept. The ring names the line that was newest, from memory; the log
        # is read (whole) only when that line could have been one.
        settles = self._open_line() if role not in RECORD_ROLES else None
        entry: dict = {"id": (drawn or {}).get("id") or uuid.uuid4().hex[:8],
                       # dedup key: a page may see a message live AND in its
                       # /api/history backfill (a race the client resolves by
                       # id, not by guessing)
                       "role": role, "text": text,
                       "ts": datetime.datetime.fromtimestamp(
                           self.clock.now()).isoformat(timespec="seconds")}
        if question_id:
            if previous := self.chatlog.line(question_id):
                self.inbox.add(previous)  # idempotent if the inbox write also reached disk
                return previous
            entry.update(id=question_id, question_id=question_id)
        if delivery_id:
            entry["delivery_id"] = delivery_id
        if image_url:
            entry["image_url"] = image_url
        if proactive:
            entry["proactive"] = True
        if origin:
            # Which kind of initiative this was — a murmur said to herself, an
            # opener for somebody who arrived, a reach-out she decided on. The
            # room says "she spoke first" for the last two; a murmur wearing that
            # label reads as a greeting nobody answered (§9.8, §15.5).
            entry["origin"] = origin
        if channel:
            entry["channel"] = channel
        if client_id:
            entry["client_id"] = client_id
        if reasoning:
            entry["reasoning"] = reasoning
        if reply_to:
            # the request this line answers (§10.5) — the sending room's cue
            # that its turn is over, though the request is still writing memory
            entry["reply_to"] = reply_to
        if selfie_id:
            entry["selfie_id"] = selfie_id
        if report_path:
            entry["report_path"] = report_path
            entry["report_title"] = report_title or report_path
            entry["report_job"] = report_job or ""
        if unheard:
            # on the wire as well as on disk: the notification channel filters on
            # it, and an open chat view uses it to clear the badge for a line it
            # just rendered — being in the room is what "seen" means (§32.5).
            entry["unheard"] = True
        if session_id:
            entry["session_id"] = session_id
        if isinstance(speaker, dict):
            entry["speaker"] = {
                "id": str(speaker.get("id") or ""),
                "name": str(speaker.get("name") or ""),
                "is_user": bool(speaker.get("is_user", True)),
            }
        if (drawn or {}).get("turn_id"):
            # Filed before it was drawn — a voice reply persists before the
            # socket posts it — so it can be rated from the moment it lands
            # (SPEC §37.1). A text reply is the other order: `turn_filed`.
            entry["rateable"] = True
        with self._transcript_lock:
            self.transcript.append(entry)
            del self.transcript[:-RING_SIZE]
        # …and the same entry to disk, so the column survives the next restart
        # (app/conversation.py). Verbatim and unconditional: a line that is only
        # in the ring is a line the next boot draws as nothing. `drawn` means the
        # window already has this line — the greeting, whose text the brain
        # appends before this posts it — so the page's half patches that row
        # instead of adding a second copy of the same sentence.
        if drawn is not None:
            self.chatlog.attach_drawn(drawn["id"], entry)
        else:
            self.chatlog.add(entry)
        if unheard:
            # before the publish: the notification channel and an open page both
            # react to the event, and both want a badge that already exists.
            self.inbox.add(entry)
        if image_url and role != "user":
            # One of her pictures reached the chat: say so where nothing trims
            # it (§18.2a). The log above keeps only its newest lines, and a
            # delivery it forgets would put the picture back on her list. Before
            # the publish, so a gallery that reloads on the message sees it.
            sent = gallery.note_sent(self.cfg.selfie_dir, image_url,
                                     now=self.clock.now())
            if sent is not None:
                self.hub.publish("gallery", {"action": "seen", "seen": True,
                                             "days_left": None, **sent})
        self.hub.publish("message", entry)
        if (self.mind is not None and role in ("user", "assistant")
                and (speaker or {}).get("is_user") is not False):
            # What she has been over lately (SPEC §15.5). Text and timestamp
            # only — embedding happens when something asks, so a turn pays
            # nothing for it.
            self.mind.topics.note(text, role=role, origin=origin or "")
        # SPEC §40.9: notify the WorldBridge when a resident speaks (reply/murmur)
        # or when the human user speaks to her so earshot neighbours hear/overhear.
        if role in ("assistant", "user") and text:
            on_spoken = getattr(self, "_world_on_spoken", None)
            if callable(on_spoken):
                try:
                    on_spoken(entry)
                except Exception:  # noqa: BLE001
                    log.debug("world speech hook error", exc_info=True)
        if settles is not None:
            her = self.chatlog.line(settles["id"])
            if her and her.get("turn_id"):
                self._went_on_from(her, by="user" if role == "user" else "stood")
        return entry

    # ---- another reply in her last one's place (SPEC §39) ----

    def _open_line(self) -> dict | None:
        """The newest line on the page, when it is a reply of hers from a room
        — the one line that may still be open to another reply (§39.1)."""
        with self._transcript_lock:
            last = next((e for e in reversed(self.transcript)
                         if e.get("role") not in RECORD_ROLES), None)
        if last and last.get("id") and last.get("role") == "assistant" \
                and last.get("channel") in SWIPE_CHANNELS:
            return last
        return None

    def _went_on_from(self, her: dict, *, by: str = "user") -> None:
        """A line was drawn after `her` reply, so it can no longer be asked
        again — and if there was more than one to choose from, the one that
        stood is the one kept (§39.4): `by` "user" when your line settled it,
        "stood" when one of hers did and the choice was simply left in place."""
        alts, chosen = her.get("alts") or [], her.get("swipe", 0)
        if len(alts) > 1:
            self.corpus.log_preference(
                her["id"], chosen=her["turn_id"],
                rejected=[a["turn_id"] for i, a in enumerate(alts)
                          if i != chosen and a.get("turn_id")], by=by)
        if her.get("channel") in SWIPE_CHANNELS and her.get("turn_id"):
            self._publish_swipe(her, regenerable=False)

    def swipe_target(self, message_id: str) -> tuple[str, dict, dict]:
        """`(session, your line, her reply)` for a reply that can be asked
        again (§39.1) — hers, filed, from a room, and still the newest line of
        the conversation. Raises `KeyError` for a line this conversation
        does not hold and `NotSwipeable` for one it cannot redo. Reads the log
        whole: call it off the event loop."""
        row = self.chatlog.line(message_id)
        if row is None:
            raise KeyError(message_id)
        pair = self.chatlog.last_exchange()
        session_id = str(row.get("session_id") or "")
        if (pair is None or not session_id or pair[1].get("id") != message_id
                or not pair[1].get("turn_id")
                or pair[1].get("channel") not in SWIPE_CHANNELS):
            raise NotSwipeable(message_id)
        return session_id, pair[0], pair[1]

    def add_swipe(self, message_id: str, text: str, reasoning: dict | None = None) -> dict:
        """Another reply of hers drawn in `message_id`'s place, and standing."""
        self.chatlog.add_swipe(message_id, text, reasoning)
        return self._publish_swipe(self.chatlog.line(message_id) or {},
                                   regenerable=True)

    def pick_swipe(self, message_id: str, index: int) -> dict:
        """One of her replies on that line made the one that stands."""
        self.chatlog.pick(message_id, index)
        return self._publish_swipe(self.chatlog.line(message_id) or {},
                                   regenerable=True)

    def swipe_entry(self, message_id: str, *, regenerable: bool = True) -> dict:
        """Her line as `_publish_swipe` describes it, without publishing — what
        a route answers with once the turn behind it has been filed."""
        return self._swipe_entry(self.chatlog.line(message_id) or {},
                                 regenerable=regenerable)

    def _swipe_entry(self, row: dict, *, regenerable: bool) -> dict:
        entry = {k: v for k, v in row.items() if k not in INTERNAL_FIELDS}
        entry["regenerable"] = regenerable
        entry["rateable"] = bool(row.get("turn_id"))
        rating = self.corpus.standing().get(row["turn_id"]) \
            if row.get("turn_id") else None
        if rating:
            entry["thumbs"] = rating["thumbs"]
        return self.thoughts.visible(entry)

    def _publish_swipe(self, row: dict, *, regenerable: bool) -> dict:
        """Tell every room what her line says now (§39.5): the whole line, the
        way history draws it, so a page repaints it in place — which reply of
        how many, whether it can still be asked again, and the thumb that stands
        on *this* reply, since a rating belongs to a reply and not a bubble."""
        entry = self._swipe_entry(row, regenerable=regenerable)
        with self._transcript_lock:
            for e in self.transcript:
                if e.get("id") == row.get("id"):
                    e.pop("reasoning", None)
                    for k in ("text", "swipe", "swipes", "reasoning"):
                        if k in entry:
                            e[k] = entry[k]
        self.hub.publish("swipe", entry)
        return entry

    # ---- a line of yours that never got its answer (SPEC §2.6) ----

    def unanswered_line(self, message_id: str) -> dict:
        """Your line, when its turn never happened and it can be sent again or
        deleted. Raises `KeyError` for a line this conversation does not hold
        and `NotUnanswered` for one that was answered (or is being). Reads the
        log whole: call it off the event loop."""
        row = self.chatlog.line(message_id)
        if row is None:
            raise KeyError(message_id)
        if not unanswered(row):
            raise NotUnanswered(message_id)
        return row

    def mark_unanswered(self, message_id: str) -> None:
        """Her turn on your line broke: say so in every room, so the line wears
        its "no reply" and its two buttons wherever the conversation is open —
        not only in the tab that sent it. A turn that died before the brain
        admitted the line is unwound here too, so the log says the same thing
        the page does."""
        row = self.chatlog.line(message_id)
        if row is None or row.get("role") != "user":
            return
        if not row.get("unwound"):
            self.chatlog.unwind(message_id)
        self.hub.publish("unanswered", {"id": message_id})

    def discard_line(self, message_id: str) -> None:
        """Delete an unanswered line of yours from the conversation and every
        room (SPEC §2.6). Nothing but the page ever held it. Her last reply
        above it is the newest line again, so it may be asked again again.
        The caller checked `unanswered_line`."""
        self.chatlog.discard(message_id)
        with self._transcript_lock:
            self.transcript[:] = [e for e in self.transcript if e.get("id") != message_id]
        self.hub.publish("message_removed", {"id": message_id})
        pair = self.chatlog.last_exchange()
        if pair and pair[1].get("turn_id") and pair[1].get("channel") in SWIPE_CHANNELS:
            self._publish_swipe(pair[1], regenerable=True)

    def hands_permit(self, tool: str) -> bool:
        """May she use `tool` right now — in a reply, a greeting, a reach-out or
        her own work? The one rule (SPEC §26.1), read live: the house switch,
        her switchboard toggle, and `MIND_TOOL_ALLOWLIST`."""
        return bool(self.cfg.mind_tools_enabled and self._hands_granted
                    and activity.tool_allowed(self.cfg, tool, background=activity.autonomous.get())
                    and permits(self.cfg, tool))

    def tell_mind_of_call(self, line: dict) -> None:
        """Every audit line, from both guards, to whichever mind is live now —
        looked up per call, so a mind switched on later still hears replies'."""
        if self.mind is not None:
            self.mind.tool_called(line, talking=line.get("origin") in REPLY_ORIGINS)

    def post_tool_notice(self, line: dict) -> dict | None:
        """One audit line as a small notice in the chat (SPEC §7.3).

        A row of its own, `role: "tool"`, so it lands in the column where the
        call happened — above the reply it was made for, or on its own when she
        was working alone — and survives a reload. It is never in a prompt's
        window (only a turn admits a line to that, app/conversation.py), never
        in the inbox, and the channels only forward `assistant` lines.
        `background` is a call she made on her own rather than in something she
        was saying: the page draws those quieter.
        """
        tool = str(line.get("tool") or "")
        if not tool or tool.startswith("("):
            return None                            # "(unparsed marker)" is not a call
        verdict = str(line.get("verdict") or "")
        entry: dict = {
            "id": uuid.uuid4().hex[:8], "role": "tool",
            "text": tool_notice_text(tool, line.get("args"),
                                     str(line.get("result") or "")),
            "ts": datetime.datetime.fromtimestamp(
                self.clock.now()).isoformat(timespec="seconds"),
            "tool": tool,
            "verdict": verdict.split(":", 1)[0] or "ok",
        }
        if verdict.startswith("denied"):
            entry["why"] = verdict.partition(":")[2].strip()
        args = line.get("args")
        if tool in NOTE_TOOLS and isinstance(args, dict) and isinstance(args.get("path"), str) \
                and args["path"].strip():
            # The page opens the note from here (SPEC §7.3): the whole path,
            # where the text may have clipped it, and for a read the lines it
            # covered, so the note opens on what she was looking at.
            entry["note"] = args["path"].strip()
            if tool == "read_note" and (span := _span_read(args, str(line.get("result") or ""))):
                entry["lines"] = [span[0], span[1]]
        full = line.get("full")
        full = full if isinstance(full, str) else ""
        if tool == "web_search" and isinstance(args, dict):
            # The results ride on the chip (SPEC §7.3): nothing else keeps them,
            # and a search re-run later is a different search.
            entry["query"] = " ".join(str(args.get("query") or "").split())
            if (rows := _search_rows(full)):
                entry["results"] = rows
        elif tool == "read_page" and (url := _page_url(args, full, str(line.get("result") or ""))):
            entry["url"] = url                      # its shelf copy is filed under this
        if line.get("origin") not in REPLY_ORIGINS:
            entry["background"] = True
        with self._transcript_lock:
            self.transcript.append(entry)
            del self.transcript[:-RING_SIZE]
        self.chatlog.add(entry)
        self.hub.publish("message", entry)
        return entry

    def history(self, *, limit: int = HISTORY_PAGE,
                before: str | None = None) -> dict:
        """One window of the visible conversation, oldest first (SPEC §2.6).

        What `GET /api/history` answers. Two shapes, one method: with no
        `before` it is the *end* of the conversation — what a page opening
        backfills, and after a restart that is the disk copy rather than an
        empty ring. With `before` it is the entries immediately **older** than
        that message id, which is what the button at the top of the column asks
        for, six at a time.

        `has_more` says whether the walk can continue, so the client can retire
        the button when the archive runs out instead of offering a press that
        returns nothing. An unknown `before` — an id compacted off the end of
        the log — is the same answer as reaching the floor: nothing older, and
        no more to ask for.
        """
        entries = self._visible()
        redo = swipeable(entries)
        if before:
            cut = next((i for i, e in enumerate(entries)
                        if e.get("id") == before), None)
            if cut is None:
                return {"messages": [], "has_more": False}
            entries = entries[:cut]
        limit = max(1, min(int(limit), HISTORY_MAX))
        window = self._with_swipes(self._with_ratings(entries[-limit:]), redo)
        # a line of yours whose turn never happened says so after a reload too,
        # with the same two buttons it had live (SPEC §2.6)
        window = [{**e, "unanswered": True} if unanswered(e) else e for e in window]
        window = [self.thoughts.visible(e) for e in window]
        return {"messages": window, "has_more": len(window) < len(entries)}

    @staticmethod
    def _with_swipes(entries: list[dict], redo: set[str]) -> list[dict]:
        """Say which reply of hers can still be asked again (SPEC §39.1), and
        keep the replies it was chosen from off the wire — the page is told
        which one of how many, never the others' words. Copies."""
        out = []
        for e in entries:
            if "alts" in e:
                e = {k: v for k, v in e.items() if k not in INTERNAL_FIELDS}
            if (e.get("id") in redo and e.get("turn_id")
                    and e.get("channel") in SWIPE_CHANNELS):
                e = {**e, "regenerable": True}
            out.append(e)
        return out

    def _with_ratings(self, entries: list[dict]) -> list[dict]:
        """Say which lines can be rated, and how (SPEC §37.1): a line of hers
        with a corpus record behind it is `rateable`, and carries `thumbs` when
        a rating stands on it. Copies — the ring's entries are the live ones."""
        if not any(e.get("turn_id") for e in entries):
            return entries
        standing = self.corpus.standing()
        out = []
        for e in entries:
            if e.get("turn_id") and e.get("role") == "assistant":
                e = {**e, "rateable": True}
                if (rating := standing.get(e["turn_id"])):
                    e["thumbs"] = rating["thumbs"]
            out.append(e)
        return out

    def turn_filed(self, message_id: str) -> bool:
        """A reply already on the page now has its corpus record — the text
        turn's order, where the stream ends and is drawn before the turn
        persists. Says so on the bus, so every open room can offer the 👍/👎
        on a line it drew a moment ago without a reload (SPEC §37.1) — and,
        when it is the newest line of the conversation and came from a room,
        the ‹ › that asks for another reply in its place (§39.5)."""
        row = self.chatlog.line(message_id)
        if not row or not row.get("turn_id") or row.get("role") != "assistant":
            return False
        with self._transcript_lock:
            for e in self.transcript:
                if e.get("id") == message_id:
                    e["rateable"] = True
        self.hub.publish("rating", {"id": message_id, "thumbs": 0})
        pair = self.chatlog.last_exchange()
        if (pair is not None and pair[1].get("id") == message_id
                and row.get("channel") in SWIPE_CHANNELS):
            self._publish_swipe(row, regenerable=True)
        return True

    def rate(self, message_id: str, thumbs: int) -> dict:
        """What you thought of one of her replies (SPEC §37.2). By transcript
        id, never by corpus id: the page names the line it drew and this
        resolves the record, so nothing that is not a reply of hers can be
        filed as one. `0` takes a rating back.

        Raises `KeyError` for a line this conversation does not hold and
        `UnratableLine` for one with nothing behind it to rate — a greeting, a
        reach-out, a selfie, your own words. Reads the log whole: call it off
        the event loop."""
        row = self.chatlog.line(message_id)
        if row is None:
            raise KeyError(message_id)
        turn_id = row.get("turn_id")
        if row.get("role") != "assistant" or not turn_id:
            raise UnratableLine(message_id)
        self.corpus.log_rating(turn_id, thumbs)
        rating = {"id": message_id, "thumbs": thumbs}
        self.hub.publish("rating", rating)
        return rating

    def _visible(self) -> list[dict]:
        """The whole conversation a page may draw, oldest first: the archive,
        then whatever the ring holds that never reached it.

        The two are normally the archive being a superset of the ring, and this
        merges them by id anyway, for the case where they are not — a Vault on
        a read-only mount, or no Vault at all (the bare-runtime tests). The log
        is best-effort by design (app/conversation.py); the ring is not, and a
        failed write must not take a line off the screen it is already on.
        """
        entries = self.chatlog.entries()
        with self._transcript_lock:
            ring = list(self.transcript)
        if not entries:
            return ring
        known = {e.get("id") for e in entries}
        # Both are oldest-first, and anything the ring holds that the archive
        # does not is newer than all of it — the log only ever fails forward.
        return entries + [e for e in ring if e.get("id") not in known]

    def spoke_first_today(self) -> int:
        """How many lines she opened on her own today — every row the chat
        column tags "she spoke first": a greeting, a reach-out, a timer, a
        night's report. Counted off the conversation itself, because Gate 2's
        tally (`interrupts_today`) is only the reach-outs it let through, and
        a panel quoting that under this name disagreed with the column beside
        it. Reads the log whole: call it off the event loop."""
        today = datetime.datetime.fromtimestamp(self.clock.now()).date().isoformat()
        return sum(1 for e in self._visible()
                   if e.get("proactive") and str(e.get("ts", "")).startswith(today))

    def spoken_line(self, message_id: str) -> str | None:
        """The words of one line **she** said, by transcript id (SPEC §9.11).

        What the replay button resolves to. The voice socket carries the id and
        never the words, and this is why: the only thing that can come back out
        of it is something she already said, in this room, to this person. A
        wire that took text would be a text-to-speech endpoint wearing her
        voice, which is a different feature and not the one anybody asked for.

        Three places to look, because a page shows lines from all of them. The
        ring is memory and holds the last couple of hundred; the inbox is the
        disk copy of what she said into an empty room (§18.4), and after a
        restart it is the only copy still on screen. The log is the deep one,
        and it has to be here: the walk back at the top of the column (§2.6)
        pages through it, so without it every line older than the ring came back
        with a speaker button that answered "that line has fallen out of the
        transcript" — a control that is drawn precisely where it cannot work.
        Newest first in each — an id is unique, so the order is only about
        finding it sooner. Her lines only: `role` is the ring's field and inbox
        rows have no role at all, since everything in that file is hers.

        A line carrying a `report_path` (§18.2a) is the one line whose words
        are not its own: the pointer resolves to the document on her desk,
        sanded for her mouth by `speakable` (desktop/voice/emotion.py), and
        the line itself is what remains when the desk no longer holds it.
        """
        with self._transcript_lock:
            ring = list(self.transcript)
        for entries in (ring, self.inbox.entries(),
                        self.chatlog.entries()):
            for entry in reversed(entries):
                if entry.get("id") != message_id:
                    continue
                if entry.get("role", "assistant") == "user":
                    return None
                text = (entry.get("text") or "").strip()
                # A report line is a pointer, and the lede is the pointer's
                # label — press the button on the overnight brief and she
                # reads the brief, not its first 280 characters (§18.2a). The
                # line itself is the fallback for a file that has left the
                # desk since.
                return self._report_aloud(entry) or text or None
        return None

    def _report_aloud(self, entry: dict) -> str:
        """The document a report line points at, as words she can say (§9.11).

        Empty when the line is no report, the file is gone, or what the desk
        holds sands down to nothing — the caller falls back to the line
        itself, so a report that left the desk is read as the lede it shipped
        with rather than answered with silence. Resolved through the desk's
        own sandbox (`mind/workspace.py`), the same way the chat card's
        "read it" button resolves it, so a `report_path` can name a place on
        her desk and never a place outside it.
        """
        rel = str(entry.get("report_path") or "")
        if not rel:
            return ""
        mind = self.mind
        workspace = (mind.workspace
                     if mind is not None and mind.workspace is not None
                     else Workspace(self.cfg.vault_dir / "workspace"))
        try:
            return speakable(workspace.read(rel, default=""))
        except (OutsideTheDesk, OSError):
            return ""

    # ---- ambient speech seam (B4 §8.4; today's obligations are SPEC §8, §9) ----

    def attach_ambient(self, session_id: str,
                       inject: Callable[..., Awaitable[bool]]) -> None:
        self._ambient[session_id] = inject

    def detach_ambient(self, session_id: str) -> None:
        self._ambient.pop(session_id, None)

    async def speak_ambient(self, cue: str, *,
                            origin: str | None = None) -> bool:
        """Offer the cue to each connected voice session; the first one free to
        speak takes it. False = nobody could (no client, or a turn in flight) —
        the caller decides whether that's a drop or a re-queue (§8.3)."""
        if (not activity.allowed(self.cfg, "voice") or not activity.allowed(self.cfg, "autonomy")
                or activity.quiet(self.cfg)):
            return False
        for session_id, inject in list(self._ambient.items()):
            try:
                if await inject(cue, origin=origin):
                    return True
            except Exception:
                log.exception("ambient inject failed (session %s)", session_id)
        return False

    # ---- engagement notifications from the voice route (SPEC §15.3) ----

    def turn_started(self, proactive: bool = False) -> None:
        self._turns_in_flight += 1
        self.turns_idle.clear()
        # Counted on the process-wide door too: a neighbour's camera may lend
        # out the model this turn is streaming from (§7.6a), and it waits on
        # the door's count, not on this runtime's.
        self.park_gate.enter(turn=True)
        if self.mind:
            self.mind.turn_started(proactive=proactive)

    @asynccontextmanager
    async def busy(self, label: str,
                   detail: str = "") -> AsyncIterator[Callable[[str, str], None]]:
        """The model is hers, not yours, for a moment — and the room says so.

        One process-wide inference gate means a background call (the memory
        extractor after a turn, a night's consolidation, her own goal work)
        stands in front of the next thing you ask her. On a local model that
        wait is seconds to minutes, and the room's only signal was dots that
        say "she is writing" while she is in fact doing something else. So the
        holder of the model names the work: `busy {on, label}` on the bus, one
        label per runtime, cleared when the call returns (SPEC §2.6).

        The event is sticky so a room opened mid-call learns it too, and it is
        published through the hub like everything else — no polling, and the
        CLI and the switchboard see the same sentence the room does.

        A wait that is not a moment says what it is waiting for: `detail`,
        which the room shows in place of "just a sec" (her model waking, §2.4).
        The context yields `say(label, detail)`, so a hold still running can
        repaint itself; the room hears it while it is the newest holder."""
        # Holders may overlap (§2.6): the label shown is the newest still
        # running, and `on: false` waits for the last of them — one returning
        # must not tell the room the model is free while another holds it.
        token = object()
        self._busy.append((token, label, detail))
        self._say_busy()

        def say(new_label: str, new_detail: str = "") -> None:
            for i, held in enumerate(self._busy):
                if held[0] is token:
                    if held[1:] != (new_label, new_detail):
                        self._busy[i] = (token, new_label, new_detail)
                        if i == len(self._busy) - 1:
                            self._say_busy()
                    return

        try:
            yield say
        finally:
            self._busy[:] = [held for held in self._busy if held[0] is not token]
            self._say_busy()

    def _say_busy(self) -> None:
        """Put the newest holder on the bus — or that the model is free."""
        if not self._busy:
            self.hub.publish("busy", {"on": False, "label": ""}, sticky="busy")
            return
        _token, label, detail = self._busy[-1]
        payload = {"on": True, "label": label}
        if detail:
            payload["detail"] = detail
        self.hub.publish("busy", payload, sticky="busy")

    #: How often a turn waiting on her model repaints the progress it shows.
    #: A step (downloaded → checking → ready) wakes it at once; this is for the
    #: bytes of a download, which move every second and are not worth a bus
    #: event every second in every open room.
    MODEL_WAIT_REPAINT_S = 2.0

    def model_waking(self) -> gguf.Fetch | None:
        """The fetch her chat model is still waiting on, or None (SPEC §2.4).

        Read off `cfg` at call time, so a model picked live is the one asked
        about. Only a `gguf/` model has one: a hosted or LM Studio model has a
        server that does its own waiting."""
        model = self.cfg.chat_model or ""
        if not model.startswith("gguf/"):
            return None
        fetch = gguf.fetch_for(model, self.cfg)
        return fetch if fetch is not None and fetch.active else None

    async def model_ready(self) -> None:
        """Hold a turn someone is waiting on until her model can answer (§2.4).

        A restart loads her in-process model again: seconds when its preflight
        is on record, minutes the first time, longer still while the file is
        downloading. A line sent in that window used to come straight back as
        "turn failed: her model isn't ready yet", from a room with nothing wrong
        with it; she was waking up. So the turn waits here, and the room is told
        what it is waiting for: `busy` reads "waking up", with the fetch's own
        line (downloading, checking it loads, loading into memory) as its
        detail, repainted as the fetch moves. The turn goes ahead the moment
        the fetch is done.

        Only a fetch still under way is waited on. None at all, one already
        ready, or one that failed returns at once — the last so the turn fails
        with the reason, the honest answer to a download that broke or a file
        that will not load. Called *before* `turn_started`, like the park gate:
        a turn waiting on a load is not yet talking to her brain. The mind does
        not come through here; a tick has nobody waiting on it, and logs the
        wait instead (mind/loop.py)."""
        model = self.cfg.chat_model or ""
        failed = gguf.fetch_for(model, self.cfg) if model.startswith("gguf/") else None
        if failed is not None and failed.state == gguf.FAILED and failed.retryable:
            # A download that broke is started again by the next caller once it
            # has rested (`gate` does it too) — and this turn is that caller, so
            # it waits on the retry rather than being the one told "not yet".
            gguf.ensure_downloaded(model, self.cfg)
        fetch = self.model_waking()
        if fetch is None:
            return
        loop = asyncio.get_running_loop()
        moved = asyncio.Event()
        last = [fetch.state]

        def heard(f: gguf.Fetch) -> None:          # on the fetch's own thread
            if f.state == last[0]:
                return              # bytes, not a step: the repaint has those
            last[0] = f.state
            try:
                loop.call_soon_threadsafe(moved.set)
            except RuntimeError:    # the loop is gone, and its waiter with it
                pass

        log.info("turn waiting for her model: %s", fetch.line())
        fetch.listen(heard)
        try:
            async with self.busy("waking up", fetch.line()) as say:
                while True:
                    moved.clear()
                    if not fetch.active:
                        break
                    say("waking up", fetch.line())
                    try:
                        await asyncio.wait_for(moved.wait(),
                                               self.MODEL_WAIT_REPAINT_S)
                    except asyncio.TimeoutError:
                        pass
        finally:
            fetch.unlisten(heard)
        log.info("turn done waiting for her model: %s", fetch.line())

    async def camera_done(self) -> None:
        """Hold a turn at the park gate until a render gives her model back,
        and tell the room so (SPEC §7.6a).

        The dots would say she is writing, for minutes on a Mac. `busy` names
        the picture instead: hers, or another character's on the same GPU.
        Before `turn_started`, always — the park waits on that counter."""
        if self.park_gate.is_open:
            return
        lab = self.selfies
        hers = lab is not None and bool(lab.active_ids())
        pauses = hers and lab is not None and lab.can_pause() and waited_on()
        async with self.busy(
                "taking a photo" if hers else "waiting for the camera",
                "she'll answer you first, then finish it" if pauses else
                "she'll answer when it's done" if hers else
                "another character's picture has the GPU"):
            with self.park_gate.asking() if waited_on() else nullcontext():
                await self.park_gate.wait()

    def turn_ended(self) -> None:
        if self._turns_in_flight > 0:      # a stray end must not spend a
            self.park_gate.leave()         # neighbour's count on the door
        self._turns_in_flight = max(0, self._turns_in_flight - 1)
        if self._turns_in_flight == 0:
            self.turns_idle.set()
        if self.mind:
            self.mind.turn_ended()
        self.readahead.nudge()

    def visual_situation(self) -> str:
        """Where she actually is, as a camera would see it (§7.6). The selfie
        lab's gap-filler: what she doesn't describe comes from here rather than
        from a dice roll, so an unprompted shot at 2am in the rain looks like
        2am in the rain."""
        return render_visual_situation(self.clock, controller=self.controller)

    async def wait_no_turn(self) -> None:
        """Return at a moment no turn is in flight — checked as it returns (§7.7).

        `turns_idle.wait()` alone resolves when the event is set, but its
        caller resumes on a later turn of the event loop, and a second turn
        can start in between: a research run then posted its line with that
        turn's reply still streaming. The check below runs as this returns,
        so a caller that posts without awaiting anything first posts between
        turns, never inside one.
        """
        while not self.turns_idle.is_set():
            await self.turns_idle.wait()

    async def wait_turns_idle(self) -> None:
        """Block until nothing is talking to her brain. The selfie lab's VRAM
        parker is the one caller (§7.6): unloading her LLM while a turn is
        still streaming from it kills that stream mid-reply — the draft
        vanishes from the chat as if the turn were cancelled. A parked render
        always waits for a quiet moment first.

        Two counters, because there are two ways to be mid-sentence with her.
        A turn is one; the mind loop's off-turn utility calls (§15 — dream
        jobs, consolidation, knowledge extraction) are the other, and they run
        at exactly the hour the camera is busiest, since a dreamt selfie is
        started by one of those jobs and the next job starts before it lands.
        Evicting under either one kills it."""
        await self.turns_idle.wait()
        await self.park_gate.wait_idle()

    # ---- async lifecycle (runs on the server's event loop) ----

    async def _probe_image_input(self) -> None:
        """Settle `image_input` from the provider (app/providers/vision.py).

        The status string beside it is the point as much as the flag: "text
        only" with no reason attached is what sends someone to the docs looking
        for a switch that was never the problem. It shows in /api/health and,
        when the answer is no, in the boot panel."""
        from yurios.app.providers.vision import probe
        reachable = activity.contactable(self.cfg, self.cfg.chat_model)
        self._images_asked = (self.cfg.chat_model, reachable)
        try:
            if self.cfg.chat_image_input == "auto" and not reachable:
                # Asked as soon as it may be: `permissions_changed` comes back here.
                self.image_input, self.image_input_status = False, "waiting for online replies to be allowed"
            else:
                self.image_input, self.image_input_status = await probe(self.cfg)
        except Exception as e:                 # noqa: BLE001 — never a boot failure
            log.warning("could not tell whether %s takes images (%s) — assuming "
                        "text only", self.cfg.chat_model, e)
            self.image_input, self.image_input_status = False, f"probe failed: {e}"
        log.info("pictures to her: %s (%s)",
                 "on" if self.image_input else "off", self.image_input_status)
        # Sticky, so a page that opens an hour from now learns it on subscribe
        # and a model swapped live (retune) reaches every open room at once —
        # the §10 rule that cross-surface state is an event, not a poll.
        self.hub.publish("capabilities",
                         {"image_input": self.image_input,
                          "detail": self.image_input_status},
                         sticky="capabilities")

    async def start_async(self) -> None:
        self.loop = asyncio.get_running_loop()
        # the render thread closes/opens the gate from off-loop; tell it where
        self.park_gate.bind(self.loop)
        self._publish_brain()
        # A server boot found down is watched from here on (SPEC §31.5)
        self.connection.bind(self.loop)
        # Can she be shown a picture? (SPEC §35) Her provider is asked once, at
        # boot, and the answer rides the `hello` event to every room — that is
        # what puts the paperclip in the composer, or leaves it out. Never fatal:
        # a probe that cannot reach the server answers "text only", which is a
        # room without a paperclip, not a room without her.
        await self._probe_image_input()
        self._publish_reply_length()
        # the hands (SPEC §7.2): spawn/connect, discover, wire — or degrade.
        # tools_backend=off, a missing `mcp` install, or a dead server all leave
        # her hand-less but talking; /api/health says which happened.
        runner = self._tool_runner
        if runner is None and self.cfg.tools_backend == "mcp":
            from .tools.client import McpToolRunner
            from .tools.spawn_env import ToolServerEnv
            # Everything that crosses into her hands' process, in one object
            # (tools/spawn_env.py): what each knob is called, what it means
            # when it is absent, and how a Config answers it. The server reads
            # the same object on the other side, so the two cannot drift.
            runner = McpToolRunner(env=ToolServerEnv.from_config(self.cfg).to_environ())
            # …plus anybody else's hands (§7.2). With no MCP_SERVERS file this
            # is skipped entirely and she runs on her own server alone, exactly
            # as before — the wrapper only appears when there is something to
            # wrap. A file that won't parse is loud and then ignored: third-
            # party hands are an addition, never a reason she boots without her
            # own.
            try:
                extra = load_servers(self.cfg.mcp_servers) if self.cfg.mcp_servers else []
            except Exception as e:
                log.warning("MCP_SERVERS (%s) couldn't be read — running on her "
                            "own server alone: %s", self.cfg.mcp_servers, e)
                extra = []
            if extra:
                # Wrapped even when nothing may use them yet, so that allowing it
                # later mounts them without a restart (`_mount_servers`).
                runner = MultiToolRunner([("yurios", runner)])
                for entry in extra:
                    self._external_rates[entry["name"]] = (
                        entry["rate"] if entry["rate"] is not None
                        else self.cfg.tool_rate_external)
                self._unmounted = extra
        elif runner is None and self.cfg.tools_backend == "fake":
            from .tools.fakes import FakeToolRunner
            runner = FakeToolRunner()
        if runner is not None and not self.autonomous:
            runner = None                      # injected test brain has no hands
        if runner is not None:
            # Spawn/discover off the rest of boot (SPEC §7.2). The stdio
            # session has to live on this loop — anyio cancel scopes cannot
            # move to a thread — but the wait for it must not. Only a turn
            # that arrives before the board settles waits, briefly, on its own.
            self.boot.start("tools", detail=self.cfg.tools_backend)
            # …and say so, rather than "off" — which is what /api/health and
            # `yurios status` reported for the seconds a spawn takes, about a
            # character whose hands were on their way.
            self.tools_status = "loading"
            self.brain.set_hands_boot(self.tools_settled)
            self._tool_runner = runner
            self._tasks.append(asyncio.create_task(
                self._start_tools(runner), name="tools-boot"))
        elif self.cfg.tools_backend != "off":
            # declared pending but no runner (e.g. a test brain) — settle it
            self.boot.done("tools", state="skipped", detail="no hands")
        if runner is None:
            self.tools_settled.set()           # nothing is on its way

        # The room's weather (§6.2). Off by default, and retired for residents
        # living in a simulated World where weather comes from the World (§40.8).
        if self.cfg.rain_intensity > 0 and not self.cfg.world_resident:
            self.controller.set_rain(self.cfg.rain_intensity)

        # Publish the restored board before its scheduler can land anything.
        # This is startup state, not constructor work: bare runtimes in tests and
        # embedders have not opened the outbound event lifecycle yet.
        self._publish_timers()
        self._tasks.append(asyncio.create_task(self.timers.run(),
                                               name="timer-board"))
        # the mind (SPEC §15): built over the real brain's stores. An injected
        # test brain (no AppState) leaves her mindless but talking — the route
        # suites exercise the wires without the loop.
        if self.cfg.mind_enabled and not self.model_configured:
            self.mind_status = "waiting for model selection"
            self.boot.done("mind", state="skipped", detail="choose a language model")
        elif (self.cfg.mind_enabled and self.autonomous
              and activity.allowed(self.cfg, "autonomy")):
            try:
                self.mind = self._build_mind()
                self.mind_status = "running"
                self.boot.done("mind", detail=f"running · {self.mind.activity.state}")
                self._start_mind_task()
                # a stage parked or an edit queued before the restart is asked
                # about now, not after her first heartbeat (§41.7)
                await self._sync_asks()
            except Exception as e:  # noqa: BLE001 — she talks even mindless
                self._mind_not_started(e)
        elif self.cfg.mind_enabled:
            if self.autonomous:
                self.mind_status = "paused"
            self.boot.done("mind", state="skipped", detail=(
                "paused by activity settings" if self.autonomous else "no brain state"))

        # the channels (SPEC §10.5): each adapter polls its medium and renders
        # the hub; a failed channel leaves her reachable everywhere else.
        if self.channels.configured:
            self.boot.start("channels")
            detail, ok = await self.channels.start_all(self)
            self.channels_status = detail
            if ok:
                self.boot.done("channels", detail=detail)
            else:
                self.boot.done("channels", state="failed", detail=detail)
        self._mind_decided = True
        self._tell_landed()                    # what landed before that was known
        self.catch_up_memory()
        self.readahead.nudge()

    def _behind(self, coroutine, *, name: str) -> None:
        """Run something slow behind the caller; Stop cancels it with the rest."""
        task = asyncio.create_task(coroutine, name=name)
        self._tasks.append(task)
        task.add_done_callback(self._forget_task)

    # ---- what the owner allows her, changed while she is up (SPEC §44.6) ----

    async def permissions_changed(self, *, mind: bool) -> None:
        """Catch up with the owner's choices: after one is saved, after a pause
        or a resume, and after she moved to another model. `mind` is her own
        autonomy switch, which this can only narrow.

        Quick. Whatever asks a server goes on behind it, because this answers a
        button that every character on the node is waiting behind."""
        if self.stopping.is_set():
            return
        self._quiet_changed.set()
        if not activity.allowed(self.cfg, "voice"):
            # An idle listener may never send us another frame. Wake the room
            # itself so it detaches the injector and releases the voice stack.
            while self.voice_rooms:
                self.voice_rooms.pop().cancel()
        if self.autonomous:
            try:
                await self.set_mind_enabled(mind and activity.allowed(self.cfg, "autonomy"))
            except Exception as e:  # noqa: BLE001 — as at start: the rest is not her mind's
                self._mind_not_started(e)
            if self.mind is not None:
                self.mind.bus.wake.set()       # Quiet may be over: look again now
        self._tell_landed()
        state = getattr(self.brain, "state", None)
        if state is not None:
            resume_owed(state)
        if self._owns_models:
            runtime.fetch_gguf(self, **self._gguf_ours)    # her utility model may be wanted now
        reachable = activity.contactable(self.cfg, self.cfg.chat_model)
        if self._owns_models and self._images_asked != (self.cfg.chat_model, reachable):
            self._behind(self._probe_image_input(), name="image-input")
            if reachable and self.cfg.chat_model.startswith("lm_studio/"):
                self._behind(self._repin_lmstudio(), name="lmstudio-repin")
        self.connection.ask_again()
        if self._unmounted:
            self._behind(self._mount_servers(), name="tool-servers")
        embedder = getattr(getattr(state, "store", None), "embedder", None)
        if embedder is not None and activity.allowed(self.cfg, "recall"):
            if not (getattr(embedder, "ready", True) or getattr(embedder, "needs_restart", False)):
                # Its download was refused until now. It catches up as it lands.
                runtime.announce_embedder(self, embedder, self.cfg)
            else:
                self.catch_up_memory()

    @property
    def memory_needs_restart(self) -> bool:
        """Her memory was built off, or for another model: only a restart moves it."""
        store = getattr(getattr(self.brain, "state", None), "store", None)
        return bool(getattr(getattr(store, "embedder", None), "needs_restart", False))

    def memory_answered(self, answered: bool) -> None:
        """Her memory server went quiet, or came back. Called from a worker."""
        if self.loop is None or self.stopping.is_set():
            return
        try:
            self.loop.call_soon_threadsafe(
                self.catch_up_memory if answered else self.connection.ask_again)
        except RuntimeError:                   # the loop has closed under us
            pass

    def catch_up_memory(self) -> None:
        """Index what was said while memory search was off, paused or out of
        reach, behind whatever she is doing now (SPEC §2.4, §44.6)."""
        store = getattr(getattr(self.brain, "state", None), "store", None)
        index = getattr(store, "index", None)
        if (store is None or index is None or self.loop is None or self.stopping.is_set()
                or not (index.stale or index.behind())
                or getattr(store.embedder, "disabled", False)
                or not getattr(store.embedder, "ready", True)
                or (self._catching is not None and not self._catching.done())):
            return
        self._catching = self.loop.create_task(self._catch_up_memory(store), name="memory-catch-up")

    async def _catch_up_memory(self, store) -> None:
        """Not among `_tasks`: a cancel would let go of the Vault lock with a
        worker still writing. It stops between rows instead, and `stop_async`
        waits for it before it closes the index.

        A rebuild's vectors are made before the lock is taken. That is one model
        call for every line she has ever kept, and a reply needs the same lock
        to be written down."""
        from yurios.app.main import rebuild_vectors, refresh_memory
        try:
            more = True
            while more and not self.stopping.is_set():
                made = None
                if store.index.stale:
                    made = await asyncio.to_thread(
                        rebuild_vectors, store, self.cfg, self.stopping.is_set)
                    if made is None:
                        return
                async with self.brain.state.vault_lock:
                    more = not self.stopping.is_set() and await asyncio.to_thread(
                        refresh_memory, store, self.cfg, self.stopping.is_set, made)
        except Exception as e:  # noqa: BLE001 — the mark stands, so it is tried again
            log.warning("memory search is still behind (%s: %s)", type(e).__name__, e)

    async def _mount_servers(self) -> None:
        """Start the owner's extra tool servers once her tools are allowed, at
        boot or the moment they are (SPEC §7.2, §44.6)."""
        if not self._own_hands_up:
            return                             # start-up comes here itself
        runner = self._tool_runner
        if (not self._unmounted or not isinstance(runner, MultiToolRunner)
                or not (activity.allowed(self.cfg, "reply_tools")
                        or activity.allowed(self.cfg, "tools"))):
            return
        from .tools.client import McpToolRunner
        entries, self._unmounted = self._unmounted, []
        specs = await runner.mount(
            [(entry["name"], McpToolRunner(command=entry["command"], env=entry["env"]))
             for entry in entries],
            untrusted=[entry["name"] for entry in entries if entry.get("trusted") is False])
        self._wire_tools(runner, specs)

    def _wire_tools(self, runner, specs: list) -> None:
        """Admit what discovery found, and hand it to her brain."""
        self._discovered = specs
        # `GOALS_ENABLED` gets the spawned server ready while the mind is
        # still booting. If that boot failed (or the fake runner advertised
        # everything), do not tell the model it has a hand with no GoalStore
        # behind it.
        if getattr(self.brain, "goals", None) is None:
            specs = [spec for spec in specs
                     if spec.name not in ("create_goal", "show_held_picture")]
        # Discovery is the allowlist for tools nobody here could name in
        # advance (§7.3) — that is, a third-party server's. Hers are
        # deliberately NOT admitted this way: the rates in __init__ are
        # her allowlist, and they encode decisions discovery can't see
        # (SELFIE_BACKEND=off leaves the camera out of the buckets, and
        # the fake runner advertises it regardless). Auto-admitting
        # everything would quietly hand back the hands config took away.
        #
        # Only `MultiToolRunner` keeps `started` as the (name, child)
        # list this walks; a single runner uses the same attribute for
        # a plain "did I come up" bool. Iterating that raised
        # `TypeError: 'bool' object is not iterable` — inside the except
        # below, so `TOOLS_BACKEND=fake` booted her handless with one
        # warning and no discovery ever ran.
        servers = getattr(runner, "started", None)
        for name, child in (servers if isinstance(servers, list) else []):
            if name == "yurios":
                continue
            rate = self._external_rates.get(name, self.cfg.tool_rate_external)
            for spec in specs:
                if runner.server_of(spec.name) == name and \
                        self.guard.allow(spec.name, rate):
                    log.info("tools: %s admitted at %d/min (from the %r "
                             "server)", spec.name, rate, name)
        self.brain.set_tools(runner, specs)
        self.tool_count = len(specs)
        self.tools_status = ("fake" if type(runner).__name__ == "FakeToolRunner"
                             else "mcp")
        detail = f"{self.tools_status} · {len(specs)} tools"
        if isinstance(runner, MultiToolRunner):
            detail += f" · {len(runner.started)} servers"
            for name, why in runner.failures.items():
                log.warning("tools: %s is not mounted (%s)", name, why)
        self._tools_detail = detail
        self.boot.done("tools", detail=self._tools_line())

    async def _start_tools(self, runner) -> None:
        """Discover, admit, wire. The boot line stays on `loading` until this
        returns (SPEC §7.2). A dead server is tools-off, not a raised start."""
        from .tools.client import start_failure
        try:
            specs = await runner.start()
            self._wire_tools(runner, specs)
            # hers first, so nobody else's can take the name of one (§7.2)
            self._own_hands_up = True
            await self._mount_servers()
        except asyncio.CancelledError:
            for key in self.boot.unresolved(("tools",)):
                self.boot.done(key, state="skipped", detail="stopped")
            raise
        except Exception as e:
            # peeled out of its task groups — the wrapper's own message is
            # "unhandled errors in a TaskGroup", which names nothing (§7.2)
            why = start_failure(e)
            log.warning("tool backend failed — she has no hands this run: %s", why)
            self.tools_status = f"failed: {why}"
            self.tool_count = 0
            self._tool_runner = None
            self.boot.done("tools", state="failed", detail=why[:80])
        finally:
            self.tools_settled.set()

    def start_live_task(self, coroutine, *, name: str) -> asyncio.Task:
        """Admit and track a turn or voice room before it can touch this
        runtime's stores; Stop cancels or finishes it (SPEC §29.5)."""
        if self.stopping.is_set():
            coroutine.close()
            raise RuntimeStopping("character is stopping")
        task = asyncio.create_task(coroutine, name=name)
        self._live_tasks.add(task)
        task.add_done_callback(self._live_tasks.discard)
        return task

    def committing(self) -> None:
        """The calling turn has posted her reply: Stop finishes it, not cancels it.

        Past this point the turn is in the transcript. Cancelling the rest would
        only turn a turn that happened into an error for whoever asked (SPEC §29.5)."""
        task = asyncio.current_task()
        if task in self._live_tasks:
            self._committing.add(task)
            task.add_done_callback(self._committing.discard)

    async def stop_async(self) -> None:
        self.stopping.set()                    # open SSE streams end themselves
        state = getattr(self.brain, "state", None)
        if writes := getattr(state, "writes", None):
            # Cancelling live turns below can itself wake the quiet waiter.
            writes.stopping = True
        # HTTP turns and voice connections are request tasks, not background
        # tasks. They must finish before the memory index and voice are closed:
        # cancelled if they have not posted her reply yet, waited out if they have.
        live = list(self._live_tasks)
        for task in live:
            if task not in self._committing:
                task.cancel()
        await asyncio.gather(*live, return_exceptions=True)
        # Then her mind and her timers, before anything they reach for closes: a
        # tick still running here could start a render, a search or a message on
        # a camera, a desk or a channel that had just been shut.
        background = list(self._tasks)
        for t in background:
            t.cancel()
        await asyncio.gather(*background, return_exceptions=True)
        self._tasks.clear()
        await self.connection.stop()
        await self.voice.close()               # cancel a pending unload; free the weights
        await self.channels.stop_all()
        if self.selfies is not None:
            await self.selfies.close()
        if self.research is not None:
            await self.research.close()
        if state is not None:
            # Active writes finish before we discard queued work (§2.6).
            await drop_owed(state)
        if self._catching is not None:
            # A rebuild reads her files and calls the embedder under no lock.
            await asyncio.gather(self._catching, return_exceptions=True)
        if self.autonomous:
            # A turn cancelled above may have been committing: its post-turn
            # writes are shielded and hold this lock until the last worker
            # lands. Wait them out, so the index closes under no writer.
            async with self.brain.state.vault_lock:
                pass
        if self._tool_runner is not None:
            try:
                await self._tool_runner.close()
            except Exception:
                log.exception("tool runner close failed")
        store = getattr(getattr(self.brain, "state", None), "store", None)
        index = getattr(store, "index", None)
        if index is not None:
            try:
                index.close()
            except Exception:
                log.exception("memory index close failed")
        # A server embedder keeps one pooled connection open (providers/http.py).
        # Closing is safe even for an embedder another character shares: the
        # client is rebuilt on its next call.
        close = getattr(getattr(store, "embedder", None), "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                log.exception("embedder close failed")

    # ---- her brain settings, changed while she is talking (SPEC §31.4) ----

    async def retune(self, wanted: dict) -> dict:
        """Move this runtime onto another model (or route, or key) in place.

        `wanted` is the character's *effective* brain settings — her record's
        overrides already resolved against the host's `.env`
        (`host.config_for_character`), so this method never has to know that
        characters exist. Only the fields that actually differ move; the answer
        names them, so the caller can say "nothing changed" honestly.

        The swap itself is synchronous and instant: the next model call — the
        very next token if a turn is streaming — goes to the new provider. What
        *isn't* instant is pinning a local model into LM Studio's memory, so that
        runs behind the answer; until it lands, LM Studio JIT-loads her the slow
        way, which is late, not broken (§3.1)."""
        from . import rewire

        changes = rewire.differences(self.cfg, wanted)
        state = getattr(self.brain, "state", None) if self._owns_models else None
        applied = rewire.apply(state, self.cfg, changes, meter=self.context)
        if {"chat_model", "utility_model"}.intersection(applied):
            # Release this character's old boot lines even if the transfer
            # stalls and never reports another byte. Others may still need it.
            # One she has moved onto is fetched and checked in view (§2.4).
            runtime.fetch_gguf(self, **self._gguf_ours)
        # How forward she is (§18.2e) is the mind's, and no model server's business.
        # It is woken so a sleep planned on the old knobs is planned again.
        model_moved = bool(set(applied) - set(rewire.REACH_OUT_FIELDS))
        if self.mind is not None and set(applied) & set(rewire.REACH_OUT_FIELDS):
            self.mind.bus.wake.set()
        if applied and self._owns_models:
            # The flag /api/onboarding and /api/health report is a snapshot
            # taken at boot; a model chosen live (a switchboard override lands
            # here, no restart) must retire the first-run chooser — and a
            # cleared override must revive it.
            self.model_configured = is_configured(self.cfg.chat_model)
        if "reply_length" in applied:
            self._publish_reply_length()
        if {"chat_model", "chat_thinking"}.intersection(applied):
            self._publish_brain()
        if "chat_model" in applied:
            # A different model has different senses (§35). Re-asked here, on
            # the swap, so the composer's paperclip appears or disappears with
            # the model rather than at the next restart.
            await self._probe_image_input()
        if model_moved and self._owns_models:
            # a new model may live on a different server (SPEC §31.5)
            asked = asyncio.create_task(self.connection.recheck(quiet=True),
                                        name="connection-recheck")
            self._tasks.append(asked)
            asked.add_done_callback(self._forget_task)
        if model_moved and self.cfg.chat_model.startswith("lm_studio/"):
            task = asyncio.create_task(self._repin_lmstudio(), name="lmstudio-repin")
            self._tasks.append(task)           # cancelled with the rest on shutdown…
            task.add_done_callback(self._forget_task)    # …and forgotten once done
        return {"applied": applied, "chat_model": self.cfg.chat_model,
                "utility_model": self.cfg.utility_model}

    def _publish_brain(self) -> None:
        """The live reply model and reasoning switch, for every room (SPEC §31.4)."""
        self.hub.publish("brain", {"chat_model": self.cfg.chat_model,
                                   "chat_device": gguf.device_of(self.cfg.chat_model),
                                   "chat_thinking": self.cfg.chat_thinking},
                         sticky="brain")

    def _publish_reply_length(self) -> None:
        """Say how long her replies run, to every room (SPEC §38).

        Sticky, like `capabilities`: a room opened later learns it on attach,
        and a nudge from one room moves the control in every other open one —
        the §10 rule that cross-surface state is an event, not a poll."""
        self.hub.publish("reply_length",
                         {"level": self.cfg.reply_length,
                          "levels": list(REPLY_LENGTHS)},
                         sticky="reply_length")

    def _forget_task(self, task: asyncio.Task) -> None:
        """Drop a finished one-shot task from the shutdown list, whichever order
        it and `stop_async`'s clear() happen in."""
        try:
            self._tasks.remove(task)
        except ValueError:
            pass

    async def _repin_lmstudio(self) -> None:
        """Load the newly chosen LM Studio model and re-read the window it got.

        Off the event loop and off the answer's critical path: a cold model off
        disk is a minute, and she is mid-conversation. The context gauge's
        ceiling belongs to whichever model is loaded *now*, so it is re-probed
        here rather than left showing the old model's window."""
        try:
            if self.cfg.lmstudio_preload:
                from yurios.app.main import _preload_lmstudio
                await asyncio.to_thread(_preload_lmstudio, self.cfg,
                                        chat=True, embed=False)
            await asyncio.to_thread(runtime.probe_context_window, self, self.cfg)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("could not pin the newly selected model in LM Studio")

    def _fallback_line(self) -> str:
        """What she is answering through while her server is away, if not it.

        Only the GGUF fallback (SPEC §2.4) does this: an lm_studio/… model built
        while LM Studio was down runs on the built-in llama.cpp runner instead.
        Said beside the banner, because it is why a turn is slow, or fails on a
        download, rather than failing on the server."""
        # asked from the build thread too, before `self.brain` exists
        chat = getattr(getattr(getattr(self, "brain", None), "state", None), "chat", None)
        if (type(chat).__name__ == "GGUFChatModel"
                and self.cfg.chat_model.startswith("lm_studio/")):
            return "her replies are going to the built-in GGUF runner until it is back"
        return ""

    async def _server_recovered(self, links) -> None:
        """A server that was down answers again: put her back on it (SPEC §31.5).

        Two things a boot without it left undone. Her providers may be the GGUF
        fallback — rebuilt here, so the next token comes from LM Studio again —
        and nothing was pinned, so her models are loaded and pinned now, behind
        the answer, exactly as a live model swap does it (§31.4)."""
        # Her memory may be on it, whoever built her models.
        self.catch_up_memory()
        if not self._owns_models or getattr(self.brain, "state", None) is None:
            return
        if not any(link.provider == "lmstudio" for link in links):
            return
        from . import rewire
        if self._fallback_line():
            await asyncio.to_thread(rewire.rebuild, self.brain.state, self.cfg,
                                    meter=self.context)
            log.info("LM Studio is back — her replies leave the GGUF fallback")
        if self.cfg.lmstudio_preload:
            from yurios.app.main import _preload_lmstudio
            pinned = await asyncio.to_thread(
                _preload_lmstudio, self.cfg, chat=True,
                embed=self.cfg.embed_backend == "lm_studio")
            if pinned and "models" in self.boot:
                self.boot.done("models", detail=f"{len(pinned)} resident · no idle unload")
        await asyncio.to_thread(runtime.probe_context_window, self, self.cfg)

    async def _sync_asks(self) -> None:
        """Bring the chat's asks up to date with what is waiting (world/asks.py).
        Best-effort: a question that misses the chat is still in the panel."""
        try:
            await asyncio.to_thread(self.asks.sync)
        except Exception:  # noqa: BLE001
            log.warning("couldn't bring the chat's asks up to date", exc_info=True)

    async def set_mind_enabled(self, enabled: bool) -> None:
        """Pause/resume autonomy without taking conversation offline."""
        if enabled and activity.allowed(self.cfg, "autonomy") and self.model_configured:
            if self.mind is None:
                if not self.autonomous:
                    raise RuntimeError("this brain has no autonomy state")
                self.mind = self._build_mind()
                if self._own_hands_up:         # create_goal has a GoalStore now
                    self._wire_tools(self._tool_runner, self._discovered)
            if self._mind_task is None or self._mind_task.done():
                self._start_mind_task()
            self.mind_status = "running"
            if self._world_driver_cb is not None:
                self._world_driver_cb(self.world_driver_mode())
            # The room's boot panel is read long after boot; a line still
            # saying "skipped" about a mind that is running is a panel that lies.
            if "mind" in self.boot:
                self.boot.done("mind", detail=f"running · {self.mind.activity.state}")
            await self._sync_asks()
            return
        # Let go of it before cancelling: `_mind_ended` reads a task that is no
        # longer hers as one somebody meant to stop.
        task, self._mind_task = self._mind_task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        if self.mind is not None:
            # Promises she had noticed and not yet kept do not wait for her.
            self._landed += self.mind.hand_back()
            self._tell_landed()
        self.mind_status = "paused"
        if self._world_driver_cb is not None:
            self._world_driver_cb("schedule")
        if "mind" in self.boot:
            self.boot.done("mind", state="skipped", detail="paused")

    def _mind_not_started(self, why: Exception) -> None:
        """Say so, and leave her talking without one."""
        log.error("mind failed to start", exc_info=why)
        self.mind_status = f"failed: {why}"
        if "mind" in self.boot:
            self.boot.done("mind", state="failed", detail=str(why)[:80])

    def _start_mind_task(self) -> None:
        """Run her mind as a task, and notice if it ever ends on its own (§15)."""
        if self.mind is None:
            raise RuntimeError("no mind to run")
        self._mind_task = asyncio.create_task(self.mind.run(), name="mind")
        self._tasks.append(self._mind_task)
        self._mind_task.add_done_callback(self._mind_ended)

    def _mind_ended(self, task: asyncio.Task) -> None:
        """Say so when the loop that never returns has returned.

        `MindLoop.run` survives a failed tick, but not a failure around one, and
        nothing awaited this task before shutdown: a dead mind left
        `mind_status` on "running", so `/api/health` answered `ok` about a
        companion who had stopped thinking. Pausing her and stopping her
        runtime both end the task too, and neither is news."""
        self._forget_task(task)
        failure = None if task.cancelled() else task.exception()
        if self.stopping.is_set() or task is not self._mind_task:
            return
        why = (f"{type(failure).__name__}: {failure}" if failure is not None
               else "cancelled" if task.cancelled() else "her loop ended")
        self.mind_status = f"failed: {why}"
        log.error("her mind stopped: %s", why, exc_info=failure)
        if "mind" in self.boot:
            self.boot.done("mind", state="failed", detail=why[:80])
        if self._world_driver_cb is not None:
            self._world_driver_cb("schedule")

    def _build_mind(self) -> MindLoop:
        """The one way a mind is made — at boot and when switched on live.

        Two copies of this drifted once: the live switch built a mind that never
        heard her hands were revoked (`granted` defaults to on) and never told
        the room about a tool call, so a character with hands off whose mind was
        turned on from the board had her hands back until the next restart."""
        mind = MindLoop(self.cfg, self.clock, bus=self.signals,
                        brain=self.brain, controller=self.controller,
                        timers=self.timers, hub=self.hub,
                        speak=self.speak_ambient,
                        post_message=self.post_message,
                        park_gate=self.park_gate, asks=self.asks,
                        lane=shared_lane())
        mind.set_hands_enabled(self._hands_granted)
        mind.set_hands_boot(self.tools_settled)
        mind.set_tick_callback(self.readahead.nudge)
        if self._world_residence is not None:
            wid, wname, uid = self._world_residence
            mind.world.set_residence(world_id=wid, world_name=wname, unit_id=uid,
                                     about=self._world_about)
        if self.world_weather is not None:
            mind.world.update_world_weather(self.world_weather)
        if self._world_driver_cb is not None:
            mind.set_driver_callback(self._world_driver_cb)
        if self._world_peer_reply is not None:
            mind.set_peer_reply_callback(self._world_peer_reply)
        if mind.hands.guard is not None:
            mind.hands.guard.observe(self.post_tool_notice)
            mind.hands.guard.observe(self.tell_mind_of_call)
        return mind

    def set_hands_enabled(self, enabled: bool) -> None:
        """Grant or revoke this character's autonomous hands, live (§26, amended).

        Synchronous and never restarts her: the whole value of a kill switch is
        that it lands before the next tick, and one that needed a rebuild would
        be a setting wearing a switch's clothes. A revoke cancels nothing
        already dispatched and denies everything after it, in the audit.

        Recorded even when there is no mind yet: `start()` seeds this from her
        record before `start_async` builds one, and a mind rebuilt later (a
        model change, a restart of the loop alone) must not come back with the
        hands she was refused.
        """
        self._hands_granted = bool(enabled)
        if self.mind is not None:
            self.mind.set_hands_enabled(enabled)
        if self._tools_detail and "tools" in self.boot:
            self.boot.done("tools", detail=self._tools_line())

    def set_user_name(self, name: str) -> None:
        """Call the person by a new name from her next line, live (SPEC §11).

        Synchronous and never restarts her: a name typed into the switchboard's
        first-run ask is not worth her conversation. Most of her reads
        `cfg.user_name` at call time — the reply, the greeting, the mind's
        prompts, the summaries — and `cfg` is one object shared by all of them
        (`rewire`'s rule), so setting it there reaches them. Four places took a
        copy when she was built, and each is moved here: the SOUL's `{{user}}`
        macro, the memory store's labels and names, and the mind's world model.
        (The tools block is cached under the name, so it needs nothing.) A mind
        built later reads the new name from `cfg`.
        """
        self.cfg.user_name = name
        state = getattr(self.brain, "state", None)
        loader = getattr(state, "soul_loader", None)
        if loader is not None:
            loader.user_name = name
        store = getattr(state, "store", None)
        if store is not None:
            store.set_user_name(name)
        if self.mind is not None:
            self.mind.world.user_name = name

    def _tools_line(self) -> str:
        """The tool server's boot line, and whether she may use it. The server
        is spawned whatever her switch says, so that granting hands is instant;
        a line that only said "17 tools" read as hands on when they were off."""
        hands = self.cfg.mind_tools_enabled and self._hands_granted
        return self._tools_detail + ("" if hands else " · hands off")


# uvicorn waits this long for open connections to drain on Ctrl+C before it
# cancels them (SPEC §10). The one long-lived connection is the /api/events SSE
# stream; it watches server.should_exit and bows out within ~1 s, so this cap is
# only the safety net for a wedged client. Without any cap uvicorn's default is
# an *unbounded* wait — which is the Ctrl+C hang.
SHUTDOWN_GRACE_SECONDS = 5


class _RawAssetNoCache:
    """Pure-ASGI header shim: mark the unhashed, served-raw paths no-cache
    (revalidate every load) without buffering the body the way BaseHTTPMiddleware
    would. See the note at its registration in create_app for why this isn't
    @app.middleware.

    Not the Vite bundle: dist/assets/* filenames carry a content hash, so a
    changed file is a changed URL and the old body can be cached forever. These
    paths keep their names across edits, which is exactly when a browser's
    heuristic freshness serves yesterday's script."""

    PREFIXES = ("/models/", "/js/", "/shared/", "/live2d/")

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or not scope.get("path", "").startswith(self.PREFIXES):
            await self.app(scope, receive, send)
            return

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_wrapper)


def build_server(app: FastAPI, cfg: Config):
    """The one configured uvicorn server, shared by every launch path (`python
    -m yurios.world`, the desktop window, the demo). Sets the graceful-shutdown cap and
    stashes the server on app.state so routes/events.py can watch should_exit —
    together these make a single Ctrl+C exit cleanly instead of hanging (§10)."""
    import uvicorn

    class _Server(uvicorn.Server):
        # uvicorn binds SIGINT/SIGTERM to handle_exit; the "Shutting down" INFO
        # log is muted at log_level="warning", so without this Ctrl+C looks like
        # a hang for the ~1 s the graceful stop takes. Print a notice on the
        # first press (not the second force-quit), then defer to uvicorn.
        def handle_exit(self, sig, frame):
            if not self.should_exit:
                print("\n  shutting down… (Ctrl+C again to force)", flush=True)
            super().handle_exit(sig, frame)

    server = _Server(uvicorn.Config(
        app, host=cfg.host, port=cfg.port, log_level="warning",
        timeout_graceful_shutdown=SHUTDOWN_GRACE_SECONDS,
        **uvicorn_ws_options(cfg)))
    app.state.server = server
    return server


def create_app(cfg: Config | None = None, *, brain=None, chat_model=None,
               utility_model=None, embedder=None, tool_runner=None,
               clock: Clock | None = None,
               controller: VrmController | None = None,
                manage_lifespan: bool = True,
                mount_frontend: bool = True,
                protect_access: bool = True,
                limit_http_body: bool = True) -> FastAPI:
    cfg = cfg or Config()
    rt = Runtime(cfg, brain=brain, chat_model=chat_model,
                 utility_model=utility_model, embedder=embedder,
                 tool_runner=tool_runner, clock=clock, controller=controller)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if manage_lifespan:
            await rt.start_async()
        yield
        if manage_lifespan:
            await rt.stop_async()

    app = FastAPI(title="YuriOS", docs_url=None, redoc_url=None, openapi_url=None,
                  lifespan=lifespan)
    app.state.rt = rt
    from yurios.app.providers.admission import InferenceAdmission
    app.state.turn_admission = InferenceAdmission(active=1, queue=2)

    if limit_http_body:
        from yurios.security import install_http_boundaries
        install_http_boundaries(app)

    if protect_access:
        from yurios.security import install_owner_security
        install_owner_security(app, cfg)

    # StaticFiles sends ETag/Last-Modified but no Cache-Control, so browsers —
    # and the desktop window's persistent cache (§6.5) — apply heuristic
    # freshness and can keep serving a stale body after the file on disk changes
    # — a body under web/models/, or an edited script under web/js/ or
    # web/shared/ that the Live2D page loads by its unhashed name.
    # no-cache = still cached, but revalidated every load: a 304 normally, the
    # new bytes the moment the file on disk differs.
    #
    # A pure-ASGI shim, deliberately NOT @app.middleware("http"): that decorator
    # is a BaseHTTPMiddleware, which re-streams *every* response — including the
    # long-lived /api/events SSE body (routes/events.py) — through an internal
    # memory stream, and on shutdown-cancel that surfaces as a noisy
    # "Exception in ASGI application". Rewriting one header on http.response.start
    # leaves streaming bodies untouched.
    app.add_middleware(_RawAssetNoCache)

    from yurios.desktop.routes import settings as b2_settings

    from .routes import channels, chat, events, health, live2d, memory, mind, together, voice_ws
    from .routes import blocks as block_routes
    from .routes import camera, connection, gallery, inbox, onboarding, rate, uploads
    app.include_router(health.router)
    app.include_router(connection.router)
    app.include_router(onboarding.router)
    app.include_router(events.router)
    app.include_router(voice_ws.router)
    # the sanctuary's channel switches (SPEC §10.5): the telegram sending
    # toggle lives beside the controls that reach the same runtime.
    app.include_router(channels.router)
    # what she said while nobody was listening (SPEC §18.4): the pending run the
    # chat view shows on entry, and the desktop shell's notification stream.
    app.include_router(inbox.router)
    # the text-turn seam over HTTP (SPEC §10.5): what the CLI chat — and any
    # future remote frontend — drives instead of the voice socket.
    app.include_router(chat.router)
    # …and the picture that can come with one (SPEC §35): the composer puts the
    # file here first, then names it in the turn.
    app.include_router(uploads.router)
    # …and what you thought of her answer (SPEC §37): 👍/👎 on a reply, filed
    # beside the corpus record it is about, for the export to join.
    app.include_router(rate.router)
    # the inner-life surface (SPEC §24.3): journal, goals, pending self-edits,
    # the tick trace — what converts autonomy from creepy to an inner life.
    app.include_router(mind.router)
    app.include_router(together.router)
    app.include_router(memory.router)
    # …and what changes her over time (SPEC §41.7): the block roster, a run
    # you can watch, the state a person may set, and her prompt at any stage.
    app.include_router(block_routes.router)
    # …and the shelf of everything her camera has made (SPEC §7.6): the chat
    # column's third panel reads the forge's ledger through here, and writes
    # back the one thing the ledger cannot know — whether the shot was any good.
    app.include_router(gallery.router)
    # Owner-requested shots (SPEC §36): the same lab as her hands, without a
    # mind tick. Declared next to the gallery because that is where they land.
    app.include_router(camera.router)
    # The second body (SPEC §6.6): Build #2's Live2D client, under
    # web/live2d/ and served as-is — it speaks the same B2 §10 /ws/voice wire
    # the forked route preserves bit-for-bit, so the previous build's whole
    # body plugs in as just another client. Its two API needs come from the
    # settings router (called, not copied — it edits THIS build's
    # .env) and the re-aimed rig registry in routes/live2d.py.
    app.include_router(b2_settings.router)
    app.include_router(live2d.router)

    # Its entry page, ahead of the mount: served raw, it is the one page Vite
    # never sees, so its /shared/ and /js/ references are stamped here (SPEC §32.1)
    @app.get("/live2d/", include_in_schema=False)
    @app.get("/live2d/index.html", include_in_schema=False)
    async def live2d_page():
        return raw_assets.page(WEB_DIR / "live2d" / "index.html", WEB_DIR)

    @app.get("/live2d/preview/", include_in_schema=False)
    @app.get("/live2d/preview.html", include_in_schema=False)
    async def live2d_preview_page():
        return raw_assets.page(WEB_DIR / "live2d" / "preview.html", WEB_DIR, frame_self=True)

    # The fetched rigs live with her data, not the program (SPEC §45), so their
    # mount goes first: Starlette takes the first mount whose prefix matches.
    from . import live2d_vendor
    if live2d_vendor.VENDOR != WEB_DIR / "live2d" / "vendor":
        # Made now, so a page asking before the first fetch gets a 404, not
        # StaticFiles' 500 for a folder that isn't there.
        try:
            live2d_vendor.VENDOR.mkdir(parents=True, exist_ok=True,
                                       mode=yurios_paths.PRIVATE_DIR_MODE)
        except OSError:
            pass
        app.mount("/live2d/vendor", StaticFiles(directory=live2d_vendor.VENDOR,
                                                check_dir=False), name="live2d-vendor")
    app.mount("/live2d", StaticFiles(directory=WEB_DIR / "live2d", html=True),
              name="live2d")
    # Her body + animations are large binaries kept out of the Vite bundle
    # (web/vite.config.js publicDir:false); serve them straight from web/models.
    # The _RawAssetNoCache shim above keeps /models/ revalidated.
    app.mount("/models", StaticFiles(directory=WEB_DIR / "models", html=True),
              name="models")
    # The settings panel's one shared source (SPEC §11): web/shared/settings.{js,css},
    # served raw so BOTH the bundled VRM app and the raw Live2D client load the
    # exact same file — one codepath for the .env editor, no per-frontend copy.
    app.mount("/shared", StaticFiles(directory=WEB_DIR / "shared"), name="shared")
    # …and the same deal one directory over, for the two frontend scripts that
    # aren't the settings panel: web/js/chat.js and web/js/boot.js are classic,
    # dependency-free IIFEs precisely so BOTH pages can run them (see their file
    # headers). The VRM page gets them bundled by Vite; the raw Live2D client
    # asks for /js/chat.js by path — which, without this mount, falls through to
    # the dist mount below and 404s, since the build emits only hashed assets/.
    # Serving web/js raw is what makes that path real in a built deploy.
    app.mount("/js", StaticFiles(directory=WEB_DIR / "js"), name="js")
    # The sanctuary app itself is the Vite build (web/dist, → §3). check_dir=False
    # so a fresh checkout that hasn't run `npm run build` still boots — / just
    # 404s until then, and the warning tells them what to run — instead of raising
    # at mount time and taking the whole server (and the test suite) down with it.
    if mount_frontend and not (DIST_DIR / "index.html").exists():
        log.warning("frontend not built — run `cd web && npm install && npm run build`; "
                    "serving %s (/ will 404 until then)", DIST_DIR)
    if mount_frontend:
        @app.get("/", include_in_schema=False)
        @app.get("/index.html", include_in_schema=False)
        async def standalone_index():
            entry = DIST_DIR / "index.html"
            if not entry.is_file():
                raise HTTPException(404, "frontend not built")
            return raw_assets.page(entry, WEB_DIR)

        app.mount("/", StaticFiles(directory=DIST_DIR, html=True, check_dir=False),
                  name="web")
    return app


def app() -> FastAPI:
    """uvicorn factory: `uvicorn world.main:app --factory`."""
    return create_app()
