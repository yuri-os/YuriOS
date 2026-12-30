"""The cognitive tick loop (SPEC §15) — SENSE → APPRAISE → DECIDE → ACT →
REFLECT → REGULATE, forever.

This file replaces Build #4's `world/idle.py` as the caller of everything the
host owns — the same `VrmController` strings, the same ambient-speech seam, the
same timer board — which was the entire point of that build's seams: nothing
below this file changed, the strings just got a real puppeteer. Where the idle
machine had states and dice, this loop has signals, salience, goals, and a
journal.

Three design rules keep it legible instead of chaotic (all normative):

  * **One intention per tick.** DECIDE commits to exactly one thing or to
    resting — the majority of all ticks. An agent that does one thing per
    heartbeat can be read like a diary; runaway fan-out cannot start.
  * **APPRAISE is cheap by construction.** It runs every tick, so it is pure
    heuristics — never a model call. The model is invoked only inside ACT, for
    work the loop has already decided is worth it. This one rule is what makes
    continuous presence economically possible.
  * **Everything is journaled.** The journal is simultaneously the audit trail
    and the product — the "what I did while you were out" surface.

Where conversation lives (SPEC §15.3): the reply itself stays on Build #2's
turn pipeline — the voice socket's sub-second reactive path, which no tick
cadence should ever sit in front of. The loop is that path's *observer and
consequence*: a user turn preempts it to ENGAGED from any state, and the
committed exchange arrives as a `turn_committed` signal that REFLECT folds in —
the world model updates, promises she made become goals she must keep. One
mind at two cadences; the loop owns everything between turns.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import json
import logging
import random
import weakref
from contextlib import contextmanager
from typing import Any, Awaitable, Callable, Iterator

from yurios import blocks as blocks_pkg
from yurios.app import vaultgit
from yurios.app.conversation import drawn
from yurios.app.providers.gguf import ModelNotReady
from yurios.models import model_is_local
from yurios.kernel import correlate
from yurios.world.avatar.controller import VrmController
from yurios.world.brain_protocol import AutonomousBrain
from yurios.kernel.clock import Clock
from yurios.kernel.hub import EventHub
from yurios.world.tools.timers import TimerBoard
from yurios.world.vram import ParkGate

from .budget import BudgetGovernor, cap_applies
from .dream import DreamConsolidator
from .dreamjobs import DreamRunner
from .goals import (OWN_JUDGEMENT, Goal, GoalStore, discover_promise_candidates,
                    same_reminder, settled_by_her_hands, solicited,
                    fallback_promises, timer_for_promise, told_of, trim)
from .hands import (Hands, build_guard, stands_down_while_talking,
                    strip_native_calls)
from .journal import Journal
from .knowledge import KnowledgeStore
from .lane import (MAINTENANCE, OWN, REQUESTED, BackgroundLane, LaneCancelled,
                   LaneDeferred, LaneHeld)
from .promptlog import PromptLog
from . import (acts, blockwork, goalwork, handed, handwork, housekeeping,
               muse, prompts, questions)
from .policy import (DORMANT, DREAM, ENGAGED, IDLE, ActivityController, Appraisal,
                     appraise_goal, appraise_signal)
from .selfedit import SelfEdit
from .signals import Signal, SignalBus, failure_of
from .topics import TopicHeat
from .interests import Interests
from .trace import TickTrace
from .util import StateFile, day_of, new_id, ts_of_iso
from .vaultio import MindVault
from .together import Activities
from .workspace import SkillStore, Workspace
from .world import UpdateResult, WorldModelStore

log = logging.getLogger("mind.loop")


class DreamInProgress(RuntimeError):
    """A night is already being run by hand for her (SPEC §21.3)."""

#: Live MindLoops grouped by their shared GPU/model gate (`ParkGate`), so a
#: conversation on one character yields background local-model calls running
#: for her neighbours on the same card without leaking across isolated gates.
_gate_loops: weakref.WeakKeyDictionary[ParkGate, weakref.WeakSet[MindLoop]] = (
    weakref.WeakKeyDictionary()
)

#: Why her own thinking stands down, as the trace and the panel read it (§17.4).
WAITS_FOR_CHAT = "she is mid-conversation — her own thinking waits until it is over"

#: …and the other reason (§17.3).
WAITS_FOR_TOKENS = "the day's tokens are spent — her own thinking waits for midnight"

SUSPEND_GAP_S = 2 * 3600.0

# Diary lines held while the diary cannot be written (SPEC §24.1).
UNWRITTEN_NOTES_MAX = 200

# How long the first tick waits for her tool server to answer (SPEC §26.3). A
# spawn takes 9–18 s on a node booting several characters; past this bound the
# tick goes ahead handless rather than letting a hung spawn stop her heart.
HANDS_BOOT_WAIT_S = 60.0

# where she gazes "out of the window" when there is no window to look at
# (SPEC §15.5): carried over from the retired sanctuary room's corner glass, and
# kept as a glance off to her side, head height, a step behind her. In a World
# she looks at her home's perceived `window` anchor instead (SPEC §40.8), so
# this is what the desktop body (SPEC §6.5) gets.
WINDOW_TARGET = {"x": -1.55, "y": 1.45, "z": 1.2}

class MindLoop:
    """The autonomy engine, assembled over the host's existing surfaces."""

    def __init__(self, cfg, clock: Clock, *,
                 bus: SignalBus,
                 brain: AutonomousBrain,                   # a ToolBrain, in practice
                 controller: VrmController,
                 timers: TimerBoard,
                 hub: EventHub,
                 speak: Callable[..., Awaitable[bool]],  # Runtime.speak_ambient
                 post_message,                             # Runtime.post_message
                 park_gate=None,                           # Runtime.park_gate
                 asks=None,                                # Runtime.asks
                 lane: BackgroundLane | None = None,       # lane.shared_lane()
                 rng: random.Random | None = None):
        self.cfg = cfg
        self.clock = clock
        self.bus = bus
        self.brain = brain
        self.controller = controller
        self.timers = timers
        self.hub = hub
        self.speak = speak
        self.post_message = post_message
        # What is waiting on you, kept in step with the chat (world/asks.py,
        # §41.7): synced at the end of every tick, told your ruling where it
        # lands. None in a mind built without a host.
        self.asks = asks
        # The camera's VRAM door (§7.6, world/vram.py). Her turns already wait
        # at it; so must everything down here, because a dream job asking the
        # utility model is exactly as good at loading a parked chat model back
        # onto a busy card as a turn is. One of our own by default, so a
        # MindLoop built without a host (tests, scripts) has a door that is
        # simply always open rather than a None to test for at every call.
        self.park_gate = park_gate if park_gate is not None else ParkGate()
        # The house's background lane (SPEC §44, mind/lane.py): where her own
        # thinking queues behind the other characters'. None in a mind built
        # without a host, which then thinks whenever it decides to.
        self.lane = lane
        self.rng = rng or random.Random(cfg.mind_seed or None)

        # the mind's home: the same Vault the brain already keeps (SPEC §15.2)
        self.vault = MindVault(cfg.vault_dir)
        self.activities = Activities(cfg.vault_dir, clock)
        # Together drafts that failed, by (activity, revision): passed over
        # until the owner changes the activity (§43.4, mind/together.py).
        self.together_failed: set[tuple[str, int]] = set()
        state = brain.state                    # the Build #1 AppState
        self.world = WorldModelStore(self.vault, clock, controller=controller,
                                     timers=timers, user_name=cfg.user_name,
                                     body_visible=lambda: hub.body_viewers > 0)
        brain.set_world(self.world)            # the §19.2 seam swap: every prompt
                                               # now carries the store's stage
        self.knowledge = KnowledgeStore(
            self.vault, state.embedder, clock,
            utility=self._utility if cfg.utility_enabled and state.utility else None,
            min_score=cfg.knowledge_min_score)
        brain.set_knowledge(self.knowledge)    # §20.2: the shelf joins the
                                               # prompt's knowledge slot
        # her desk and her skills (§34). Built before the dream runner, which
        # gives jobs a place to write, and before the brain seam below.
        self._desk_notes: list[str] = []       # drained by REFLECT, see below
        self.workspace = (Workspace(cfg.vault_dir / "workspace")
                          if cfg.workspace_enabled else None)
        self.skills = (SkillStore(cfg.vault_dir / "skills")
                       if cfg.skills_enabled else None)
        brain.set_workspace(self.workspace, self.skills,
                            on_write=self._desk_written)
        self.goals = GoalStore(self.vault, clock)
        #: (key, rendered, when) for `_soul_text` — see there.
        self._soul_cache: tuple = ((None, None), "", -1e18)
        self.selfedit = SelfEdit(self.vault, clock)
        brain.set_goals(self.goals, on_write=self._goal_written)
                                               # §22: her standing list joins the
                                               # conversational prompt, so the
                                               # talking-self and the intending-
                                               # self stop being two people
        brain.set_selfedit(self.selfedit)      # §23: `propose_edit` gets a door
        self.journal = Journal(self.vault, clock, hub, store=state.store)
        # The same memory the conversation recalls from (§22.4). Kept rather
        # than passed along, because goal work needs to ask it questions too:
        # semantic facts told her *what* is true of you, and nothing told her
        # when any of it happened.
        self.store = state.store
        # Blocks (§41): standing evaluations, due-checked in APPRAISE, run in
        # ACT by day and on the DREAM roster by night. The folder is written on
        # first sight, like `dreams/`, so it can be found to be edited.
        self.blocks = blockwork.BlockEngine(self)
        if getattr(cfg, "blocks_enabled", True):
            try:
                blocks_pkg.ensure_dir(cfg.vault_dir)
            except OSError:
                log.warning("could not seed vault/blocks", exc_info=True)
        # What she has already been over lately (SPEC §15.5) — a two-day window
        # of lines, similarity, and heat that cools. The murmur consults it
        # before saying the same thing again.
        self.topics = TopicHeat(clock, getattr(state.store, "embedder", None),
                                self.vault.vault / "state" / "topics.jsonl")
        self.interests = Interests(self)
        self.dream = DreamConsolidator(self.vault, state.store, clock,
                                       utility=self._utility
                                       if state.utility else None)
        # …and the pipeline it is now the first job of (§21.2). `self.dream`
        # stays the consolidator: it is still what §21 means and what the tests
        # pin, and the runner wraps rather than replaces it.
        self.dreams = DreamRunner(
            self.vault, state.store, clock, cfg,
            consolidator=self.dream, goals=self.goals,
            workspace=self.workspace, skills=self.skills,
            utility=self._utility if state.utility else None,
            selfie=(brain.selfies.start
                    if getattr(brain, "selfies", None) is not None else None),
            # The night's web hands (§7.7 applied to §21.2). The `Researcher` is
            # handed over whole rather than as two loose callables: it already
            # owns the search provider, the fetcher and `shelve()`, and keeping
            # them together is what makes "what she reads she keeps" true of the
            # unattended hours too.
            research=getattr(brain, "research", None),
            deliver_report=lambda *a, **k: acts.deliver_report(self, *a, **k),
            # A night's desk writes and its camera dispatch land in the same
            # audit as her daytime hands (§7.3), so the Tools page answers
            # "what did this actually do to the vault" for DREAM too.
            soul_text=self._soul_text,
            drives=self._soul_drives,
            # Her hands, for the jobs written in her own voice (§26.1).
            hands=handwork.LoopHands(self),
            extra_jobs=self.blocks.night_jobs,
            audit=(brain.guard.audit
                   if getattr(brain, "guard", None) is not None else None))
        state_dir = cfg.vault_dir / "state"
        self.activity = ActivityController(state_dir, clock, cfg,
                                           trace_dir=cfg.trace_dir)
        self.budget = BudgetGovernor(
            state_dir, clock,
            daily_tokens=cfg.mind_daily_tokens,
            count_local=cfg.mind_count_local_tokens,
            on_spent=lambda snap: self.hub.publish("budget_spent", {
                "date": snap["date"], "spent_tokens": snap["spent_tokens"],
                "daily_tokens": snap["daily_tokens"],
                "recent_hits": snap["recent_hits"]}))
        self.trace = TickTrace(cfg.trace_dir, clock, max_bytes=cfg.mind_trace_max_bytes)
        # Set by the runtime once tool discovery has answered (set_hands_boot);
        # None means nobody is spawning anything for her, so nothing to wait on.
        self._hands_settled: asyncio.Event | None = None
        # Her hands, in the loop (SPEC §26, as amended — mind/hands.py). Built
        # unconditionally and off by default: `enabled` is one property to read
        # rather than a None to test for at six call sites, and the guard is a
        # SECOND instance with its own buckets so a night of autonomous work can
        # never leave the morning's request rate-limited.
        self.hands = Hands(cfg=cfg, clock=clock,
                           guard=build_guard(cfg, clock),
                           runner=lambda: getattr(self.brain, "runner", None),
                           starting=lambda: (self._hands_settled is not None
                                             and not self._hands_settled.is_set()))
        # Share the runtime's sink when there is one, so her conversational
        # prompts and her private ones land in one file with one rotation state.
        # A test brain has none; build our own rather than lose the record.
        self.prompt_log = (getattr(brain, "prompt_log", None)
                           or PromptLog.from_config(cfg, clock))

        # rehydration snapshot (SPEC §15.4): a restart resumes, not forgets
        # Saved by the mind's state writer, off the event loop; REGULATE waits
        # for it before it releases the batch (`_settle_state`).
        self.state_file = StateFile(state_dir / "engine.json")
        self.state_path = self.state_file.path
        st = self.state_file.load(None) or {}
        # The offset indexes this bus's in-memory queue, so it only carries over
        # to a mind rebuilt on the same live bus. A restart used to restore it
        # onto a new, empty queue and skip that many of the first signals.
        # `SignalBus.next` catches an offset past the end, but not one short of
        # it: an offset of 1 skipped the one timer landed at boot (§7.5).
        self.offset: int = (st.get("bus_offset", 0)
                            if st.get("bus_epoch") == bus.epoch else 0)
        self.interrupts: dict = st.get("interrupts", {"date": "", "count": 0})
        self.considered: dict = st.get("considered", {})
        self.last_tick_ts: float | None = st.get("last_tick_ts")
        # When `run` expects the next heartbeat — the end of the sleep it is in.
        # A signal can wake her sooner; nothing makes her later. None until the
        # loop has slept once (a test ticking by hand never does).
        self.next_tick_at: float | None = None
        # goal id -> when to consider it next (SPEC §16, the `wakeup` signal).
        # A goal that decided "look at this again after lunch" said something the
        # hourly consider cooldown cannot express, and a restart that forgot it
        # would quietly turn a scheduled follow-up into an hourly one.
        self.wakeups: dict = st.get("wakeups", {})
        # Which day's reconsideration has already run (§22.2). Commitment
        # strategies used to apply only after a suspend gap — i.e. only when the
        # machine had slept two hours — so a goal that went stale while she was
        # awake was defended forever by a strategy that never got asked.
        self.reconsidered_on: str = st.get("reconsidered_on", "")
        # The one-shot §5.4 handoff, below. A date rather than a bool so the
        # journal line and the goal it files can be traced back to the day.
        self.bootstrapped_on: str = st.get("bootstrapped_on", "")
        # When she last had free time (§22.7) — persisted, so a restart does
        # not hand her a fresh sitting the moment it comes back up.
        self.last_mused: float = float(st.get("mused_at", 0) or 0)
        self._muse_filed = ""                  # the one goal this sitting filed
        # Documents handed to her desk (§34.6): the ones she has yet to sit down
        # with, and the last few she has, with what came of them. Persisted:
        # the bus is not replayed, and a document you gave her the minute
        # before a restart is still a document you gave her.
        waiting = st.get("handed", [])
        self.handed: list[dict] = [
            h for h in waiting if isinstance(h, dict) and h.get("path")
        ] if isinstance(waiting, list) else []
        reviews = st.get("promise_reviews", [])
        self.promise_reviews: list[dict] = [
            review for review in reviews
            if isinstance(review, dict)
            and isinstance(review.get("candidates"), list)
        ] if isinstance(reviews, list) else []
        delivered_timers = st.get("delivered_timers", [])
        self.delivered_timers: list[str] = [
            str(timer_id) for timer_id in delivered_timers[-100:]
            if timer_id
        ] if isinstance(delivered_timers, list) else []
        self.hands.load(st)
        #: The memory decisions last looked at (`acts.let_go_of_forgotten`).
        self.forgotten_as_of = 0

        self._recover_questions = True
        #: What is not reaching the disk, and why (§15.4). Empty when all is well.
        self.unsaved: dict[str, str] = {}
        self._unwritten_notes: list[str] = []
        self._session: str | None = None       # lazy brain session for her own words
        self._pending_announce: list = []      # timer promises awaiting delivery
        self._turns_in_flight = 0
        self._murmurs_since_user = 0      # murmurs since the last real turn
        self._user_turns_in_flight = 0
        self._turn_was_proactive: list[bool] = []
        self._last_turn_end = clock.now()
        self._next_self_talk = clock.now() + self._uniform(
            cfg.idle_talk_min_s, cfg.idle_talk_max_s)
        self._next_body_act = 0.0
        self._gaze_until = 0.0
        self._tick_id = ""
        # Her own model call in flight on the tick's task, and whether a user
        # turn asked for it back (SPEC §17.4, mind/prompts.py `_yielding`).
        self._tick_task: asyncio.Task | None = None
        # Work of hers somebody started from a button, off the tick (§17.3).
        self._by_hand: set[asyncio.Task | None] = set()
        self._dreaming_by_hand = False
        self._model_call: asyncio.Future | None = None
        self._model_yielded = False
        # Schedule-fallback driver notification (SPEC §40.8): invoked when the
        # mind drops into DORMANT/DREAM or exhausts its daily token budget.
        self._driver_cb: Callable[[str], None] | None = None
        self._tick_cb: Callable[[], None] | None = None
        self._peer_reply_cb: Callable[[dict, str], Any] | None = None
        self._last_world_driver: str | None = None
        _gate_loops.setdefault(self.park_gate, weakref.WeakSet()).add(self)

    def set_driver_callback(self, cb: Callable[[str], None] | None) -> None:
        """Register host callback notified when desired engine ActorDriver changes (SPEC §40.8)."""
        self._driver_cb = cb
        self._last_world_driver = None
        self._sync_world_driver()

    def set_tick_callback(self, cb: Callable[[], None] | None) -> None:
        """Told after a tick that heard or did something: her desk, her goals
        or what she knows may read differently in the next prompt (SPEC §2.4)."""
        self._tick_cb = cb

    def set_peer_reply_callback(self, cb: Callable[[dict, str], Any] | None) -> None:
        """Register host callback for arbitrated peer-resident speech replies (SPEC §40.9)."""
        self._peer_reply_cb = cb

    def desired_world_driver(self) -> str:
        """Return `'schedule'` under DORMANT/DREAM or exhausted budget, else `'external'` (SPEC §40.8)."""
        if self.activity.state in (DORMANT, DREAM) or self.budget.pressure() >= 1.0:
            return "schedule"
        return "external"

    def _sync_world_driver(self) -> None:
        cb = self._driver_cb
        if cb is None:
            return
        want = self.desired_world_driver()
        if want == self._last_world_driver:
            return
        self._last_world_driver = want
        try:
            cb(want)
        except Exception:  # noqa: BLE001 — driver sync must never break a tick
            log.exception("world driver sync callback failed")

    # ------------------------------------------------------------- host seams

    def _soul_text(self, *, full: bool = True) -> str:
        """The persona blocks her private prompts open with (mind/prompts.py)."""
        return prompts.soul_text(self, full=full)

    def _soul_drives(self) -> list[str]:
        """Current durable motives, loaded live like every other SOUL surface."""
        return prompts.soul_drives(self)

    async def _utility(self, messages: list[dict], *, soul: bool = False,
                       **params) -> str:
        """Local-tier utility call, debited against the governor (mind/prompts.py).

        Kept as a method because it is a *seam*: `__init__` hands this bound
        method to the knowledge store, the dream consolidator and the goal-work
        step as their `utility`, and five callers hold the reference.
        """
        return await prompts.utility(self, messages, soul=soul, **params)

    def _desk_written(self, tool: str, data: dict, *, notify: bool = True) -> None:
        """A desk tool changed a file, from the tool server's process (§34.2).

        The journal is the whole consequence. `workspace/` is not versioned
        (§34.1), so there is nothing to commit — but a note she wrote for
        herself is exactly what "what did she do while I was out" means, and
        with the file itself outside `git log` the journal line is the *only*
        record that it happened.

        Skills are versioned, so those do dirty the Vault. `commit_if_dirty`
        already no-ops when nothing is staged, so this stays a one-line rule
        rather than a special case per tool.
        """
        if tool in ("write_skill", "delete_skill"):
            self.vault.mark_dirty()
        what = data.get("path") or data.get("name") or "something"
        verb = {"write_note": "wrote myself a note",
                "append_note": "added to a note",
                "edit_note": "edited a note",
                "delete_note": "cleared a note off my desk",
                "write_skill": "wrote down how to do something",
                "delete_skill": "let go of a skill"}.get(tool, "changed")
        self._desk_notes.append(f"{verb}: {what}")
        action = {"write_note": "write", "append_note": "append",
                  "edit_note": "edit", "delete_note": "delete"}.get(tool)
        if action and notify:
            event = {"action": action, "path": what}
            if "bytes" in data:
                event["bytes"] = data["bytes"]
            self.hub.publish("workspace", event)

    def workspace_written(self, path: str) -> None:
        """Record a human editor write with the same journal semantics as a tool."""
        self._desk_written("write_note", {"path": path}, notify=False)

    def _goal_written(self, goal: Goal) -> None:
        """Refresh open inner-life surfaces after a conversational goal write."""
        self.hub.publish("mind", {"state": self.activity.state,
                                  "intention": "goal_created",
                                  "goal": goal.id})

    def _brain_session(self) -> str:
        if self._session is None:
            self._session = self.brain.resolve_session(None)
        return self._session

    async def _compose(self, cue: str) -> str:
        """One line in her own voice, without the voice pipeline — used when a
        reach-out finds no page open to speak through (SPEC §18.3)."""
        out: list[str] = []
        with (correlate.scope(kind=correlate.COMPOSE),
              self.budget.meter() as spend):
            async for tok in self.brain.stream_ambient(self._brain_session(), cue):
                out.append(tok)
        text = "".join(out).strip()
        if not spend.calls:                 # a provider that reports nothing
            self.budget.debit(cue, text, local=model_is_local(self.cfg.chat_model))
        # A compose call carries no tools, and DeepSeek answers a cue it
        # wants a hand for in its own call markup — which is not a line she
        # can say. Nothing is better than that (acts.py posts only a line).
        text = strip_native_calls(text)
        # …and drawn the way the column draws a reply: this line lands as chat
        # text, and a `[tender]` it kept was shown as a word (SPEC §18.3).
        return drawn(text)

    async def say_aloud(self, cue: str, *, origin: str | None = None) -> bool:
        """`speak`, on her own day's tokens like any line she composes (§17.3)."""
        with self.budget.meter() as spend:
            spoken = await self.speak(cue, origin=origin)
        if spoken and not spend.calls:
            self.budget.debit(cue, local=model_is_local(self.cfg.chat_model))
        return spoken

    # ---- notifications from the voice route (same surface the idle machine had)

    def _neighbours(self) -> list[MindLoop]:
        group = _gate_loops.get(self.park_gate)
        if not group:
            return []
        return [other for other in list(group) if other is not self]

    def turn_started(self, proactive: bool = False) -> None:
        self._turns_in_flight += 1              # bookkeeping: always, both kinds
        self._turn_was_proactive.append(bool(proactive))
        if not proactive:
            self._user_turns_in_flight += 1
            self._murmurs_since_user = 0        # the ladder starts over
            self.activity.preempt_engaged()     # only a real user turn forces ENGAGED
            self._yield_model()
            # Every character on this host shares the same local GPU/inference
            # slot, so a user turn on one yields every neighbour's background
            # thinking on a local model too (SPEC §17.4).
            for other in self._neighbours():
                other._yield_model()
        self.bus.wake.set()

    def yields_to_chat(self) -> bool:
        """Whether a model call made here gives way to a conversation (§17.4).

        This is the rule her hands follow in a conversation
        (`MIND_TOOLS_DURING_CHAT`, §26.3), applied to the call itself. It
        covers only calls on the tick's own task. A research run or a reading
        that was started and left running is work already given out, and its
        caller has no way to take a yield back.
        """
        return (self._tick_task is not None
                and asyncio.current_task() is self._tick_task
                and stands_down_while_talking(self.cfg))

    def governed(self) -> bool:
        """Whether a model call made here stops when the day's tokens are spent
        (SPEC §17.3): the tick's own, and work of hers started from a button.
        Not a reading already given out, whose bounds are its own (§7.7), and
        never a conversation's."""
        task = asyncio.current_task()
        return task is not None and (task is self._tick_task or task in self._by_hand)

    @contextmanager
    def by_hand(self) -> Iterator[None]:
        """This task is running work of hers because somebody pressed a button."""
        task = asyncio.current_task()
        self._by_hand.add(task)
        try:
            yield
        finally:
            self._by_hand.discard(task)

    def chat_has_model(self) -> bool:
        """You are talking to her: ENGAGED, or a turn on its way (including on
        a neighbouring character sharing the same local model)."""
        if self.activity.state == ENGAGED or self._turns_in_flight > 0:
            return True
        if stands_down_while_talking(self.cfg):
            return any(
                other._user_turns_in_flight > 0
                for other in self._neighbours()
            )
        return False

    def _yield_model(self) -> None:
        """A user turn takes back her own call in flight (§17.4)."""
        call = self._model_call
        if call is None or call.done() or not stands_down_while_talking(self.cfg):
            return
        self._model_yielded = True
        call.cancel()

    def turn_ended(self) -> None:
        self._turns_in_flight = max(0, self._turns_in_flight - 1)
        was_proactive = (
            self._turn_was_proactive.pop() if self._turn_was_proactive else False
        )
        if not was_proactive:
            self._user_turns_in_flight = max(0, self._user_turns_in_flight - 1)
        self._last_turn_end = self.clock.now()
        self.bus.wake.set()
        if self.lane is not None:
            self.lane.poke()
        for other in self._neighbours():
            if other.lane is not None and other.lane is not self.lane:
                other.lane.poke()

    def tool_called(self, line: dict, *, talking: bool) -> None:
        """One audit line from either guard — a document she has now read
        herself stops waiting for its sitting (§34.6). Persisted at once: the
        next tick may be a budget-blocked hour away."""
        if handed.opened(self, line, talking=talking):
            self._persist()

    def _engaged_now(self) -> bool:
        return (self._turns_in_flight > 0
                or (self.clock.now() - self._last_turn_end) < self.cfg.idle_settle_s)

    def _uniform(self, lo: float, hi: float) -> float:
        return self.rng.uniform(lo, hi)

    # ------------------------------------------------------------------- tick

    async def tick(self) -> dict:
        """One full pass. Returns the trace record (the tests assert over these)."""
        if not activity.allowed(self.cfg, "autonomy"):
            # Nothing SENSEs the bus now, so nothing else would clear this: a
            # signal already waiting would turn `run` into a spin that never
            # yields, and freeze the house with it.
            self.bus.wake.clear()
            return {"paused": True}
        ticket = activity.autonomous.set(True)
        self._tick_id = new_id("t")
        self._tick_task = asyncio.current_task()
        # Everything this tick reaches for — a model call, a tool, a prompt —
        # gets stamped with this id, so the debug page can put the tick trace
        # next to the prompt that phrased it and the audit line that ran it
        # (world/correlate.py). The ACT methods below refine `kind` in place.
        try:
            with correlate.scope(kind=correlate.TICK, tick_id=self._tick_id):
                return await self._tick()
        finally:
            activity.autonomous.reset(ticket)
            self._tick_task = None

    async def _tick(self) -> dict:
        now = self.clock.now()

        # ---- SENSE -----------------------------------------------------------
        # the machine sleeps too: a real gap gets ONE catch-up appraisal,
        # not a pile of stale reactions (SPEC §15.4)
        if self.last_tick_ts and (now - self.last_tick_ts) > max(
                SUSPEND_GAP_S, self.cfg.mind_dormant_cadence_s * 2):
            self.bus.post("suspend_gap",
                          {"hours": (now - self.last_tick_ts) / 3600},
                          source="mind")
        while not self.timers.due.empty():     # landed countdowns become signals
            t = self.timers.due.get_nowait()
            # `late_s` is ~0 for a timer that landed while she was up, and the
            # real gap for one restored across a restart (§7.5) — the
            # announcement must not call that one punctual. It is how late the
            # timer was *noticed*; what she says is measured as she says it.
            # `due` rides along so the announcement can `ack` exactly this
            # countdown once it is delivered (§7.5).
            self.bus.post("timer", {"label": t.label, "id": t.id, "due": t.due,
                                    "late_s": max(0.0, self.clock.now() - t.due)},
                          source="host")
        # …and the wakes the loop scheduled for itself (SPEC §16). A goal that
        # said "look at this again after lunch" said something the hourly
        # consider cooldown cannot express, and a run she dispatched and never
        # heard back from needs a floor under how long it may strand its goal.
        # Posted as signals rather than slept on, so `signals.jsonl` still
        # answers "what woke her at 3am" for this reason too.
        acts.open_the_night(self, now)
        for goal_id, at in sorted(self.wakeups.items(), key=lambda kv: kv[1]):
            if now >= float(at):
                self.wakeups.pop(goal_id, None)
                self.bus.post("wakeup", {"goal": goal_id}, source="mind")

        # Clear before draining so `bus.wake` tracks only events arriving after
        # SENSE — used to interrupt a background-lane wait immediately.
        self.bus.wake.clear()
        batch, new_offset = self.bus.next(self.offset)
        surprise = 0.0
        if batch:
            # Each observation can write the Vault, and every write fsyncs. On
            # the loop that stalled every room and World view on the node each
            # time you walked into or out of her earshot (§19).
            updates = await asyncio.to_thread(self._observe, batch)
            surprise = sum(0.5 * len(upd.surprises) for upd in updates)
        for sig in batch:
            self.blocks.saw(sig.type)          # a block's on_signal (§41.2)

        # bookkeeping signals fold into state during SENSE — they are internal
        # updates, never intentions, so they can't starve behind anything
        reflect_notes: list[str] = []
        actionable: list[Signal] = []
        for sig in batch:
            if sig.type == "user_message":
                self.activity.preempt_engaged()
            elif sig.type == "turn_committed":
                user_text = str(sig.payload.get("text", ""))
                reply = str(sig.payload.get("reply", ""))
                tool_outcomes = [dict(item) for item in
                                 sig.payload.get("tool_outcomes", [])
                                 if isinstance(item, dict)]
                if ((sig.payload.get("speaker") or {}).get("is_user") is not False
                        and await questions.hear(self, user_text, sig.id, sig.ts)):
                    reflect_notes.append("resumed a goal after their choice")
                    continue
                names = (self.cfg.user_name, self.cfg.companion_name)
                candidates = discover_promise_candidates(reply, user_text)
                explicit = [candidate for candidate in candidates
                            if candidate.confidence == "explicit"]
                assistant = [candidate for candidate in candidates
                             if candidate.confidence != "explicit"
                             and not same_reminder(candidate.text,
                                                   [c.text for c in explicit], names)]
                for candidate in explicit:
                    note = await acts.file_reminder(
                        self, candidate, user_text=user_text, reply=reply,
                        tool_outcomes=tool_outcomes, ref=sig.id[-8:])
                    if note:
                        reflect_notes.append(note)
                # What was just filed is not owed twice: her "I'll set nine o'clock
                # for the vet" is the same promise.
                tool_outcomes += [
                    {"tool": "create_goal", "verdict": "ok",
                     "args": {"text": f"remind {self.cfg.user_name} to {c.text}",
                              "kind": "reach_out"},
                     "result": json.dumps({"status": "created"})} for c in explicit]
                if assistant and acts.promise_review_available(self):
                    known = {str(review.get("signal_id", ""))
                             for review in self.promise_reviews}
                    if sig.id not in known:
                        normalized = [
                            {**candidate.as_dict(), "index": index}
                            for index, candidate in enumerate(assistant)]
                        self.promise_reviews.append({
                            "signal_id": sig.id,
                            "user_text": trim(user_text, 1000),
                            "reply": trim(reply, 3000),
                            "candidates": normalized,
                            "tool_outcomes": tool_outcomes,
                            "attempts": 0,
                        })
                        # The signal bus is not replayed after restart. Persist
                        # before the offset moves past it.
                        self._persist()
                elif assistant:
                    for candidate in fallback_promises(assistant):
                        if settled_by_her_hands(candidate.text, tool_outcomes, names):
                            continue
                        timer = timer_for_promise(
                            tool_outcomes, candidate.text, candidate.source,
                            user_text, reply)
                        note = await asyncio.to_thread(
                            acts.file_promise_candidate,
                            self, candidate, user_text=user_text, reply=reply,
                            timer=timer)
                        if note:
                            reflect_notes.append(note)
            elif sig.type == "selfedit_decision":
                content = sig.payload.get("content")
                res = self.selfedit.decide(
                    sig.payload.get("id", ""), bool(sig.payload.get("approve")),
                    content if isinstance(content, str) else None)
                if res:
                    reflect_notes.append(
                        f"you {res.outcome} my edit to {res.surface}"
                        + (", in your own words" if res.revised else ""))
                    if self.asks is not None:
                        self.asks.settle("edit", res.id,
                                         "yes" if res.outcome == "applied" else "no",
                                         revised=bool(res.revised))
            elif sig.type == "goal_decision":
                goal = self.goals.get(str(sig.payload.get("id", "")))
                if (goal is not None and sig.payload.get("abandon")
                        and goal.state not in ("done", "abandoned")):
                    # Let go of the work, not an undelivered picture it already
                    # made. The follow-up remains subject to Gate 2 (§18.2a).
                    reflect_notes += goalwork.offer_the_picture(self, goal)
                    self.goals.set_state(goal.id, "abandoned")
                    if question := goal.meta.get("question"):
                        self.hub.publish("goal_question", {"id": question["id"], "settled": True})
                    self.wakeups.pop(goal.id, None)
                    timer_id = str(goal.meta.get("timer_id") or "")
                    if timer_id.startswith(acts.REMINDER_ID):
                        async with self.timers.off_loop():
                            self.timers.cancel(timer_id)    # its only countdown
                    reflect_notes.append(
                        f"you let go of: {goal.text}")
                    # A message she decided to send, let go before it went:
                    # the goal it came from stops waiting for it (§18.2b).
                    reflect_notes += acts.settle_telling(self, goal,
                                                         delivered=False)
            elif sig.type == "suspend_gap":
                # ONE catch-up over the whole gap — but a goal that was
                # holding a picture for you hands it on before it goes (§18.2a)
                reflect_notes += goalwork.rescue_pictures(
                    self, self.goals.reconsider())
                reflect_notes.append(
                    f"the machine slept ~{sig.payload.get('hours', 0):.1f}h; "
                    "I caught up on what expired and what still matters")
            elif sig.type == "timer":
                self._pending_announce.append(sig.payload)
            elif sig.type == "handed":
                # Noticed now, whatever the hour — a journal line, no model.
                # Whether she sits down with it now is APPRAISE's (§34.6).
                note = handed.received(self, sig)
                if note:
                    reflect_notes.append(note)
            elif sig.type == "wakeup":
                # The wake IS the effect: clearing the consider cooldown is what
                # lets APPRAISE look at that goal again on this very tick. It is
                # bookkeeping, not an intention — "she woke up" was never a thing
                # for her to do.
                note = acts.wake_goal(self, str(sig.payload.get("goal", "")))
                if note:
                    reflect_notes.append(note)
            elif sig.type == "task_completion":
                # Bookkeeping first — the goal that dispatched this comes back
                # from `waiting` here, where it cannot starve behind another
                # intention — and then on to APPRAISE, which is where the
                # journal line about it is decided (the branch in ACT).
                note = acts.land_dispatched(self, sig)
                if note:
                    reflect_notes.append(note)
                reflect_notes += acts.close_arrived(self, sig)
                # A reading asked for in the chat that no voice told: owed the
                # telling, delivered like a landed timer (§7.7, §7.5).
                if acts.research_to_tell(sig.payload):
                    self._pending_announce.append({"kind": "research", **sig.payload})
                actionable.append(sig)
            elif sig.type in ("user_present", "user_absent"):
                pass                           # observed above; greeting is the
                                               # voice route's job in this build
            else:
                actionable.append(sig)

        reflect_notes += await acts.let_go_of_forgotten(self)
        if self._recover_questions:
            await questions.recover(self)
            self._recover_questions = False

        # REGULATE's daily duties, performed here rather than after ACT because
        # both of their outputs belong to *this* tick: the goals a rollover
        # retires or files are goals APPRAISE has to see now, and the lines it
        # writes are lines REFLECT has to journal now. Idempotent and dated, so
        # a restart at 23:59 does not do the day twice.
        reflect_notes.extend(self._day_rollover(now))
        # After the rollover, whose `reconsider` can retire a goal that has a
        # message waiting on it, and before ACT, which could send that message.
        reflect_notes.extend(goalwork.settle_strays(self))
        reflect_notes.extend(self._bootstrap_handoff(now))
        housekeeping.check_in(self, now)      # the silence itself (§18.2d)
        # Partner-model → PERSONA is gated, not daily: a DREAM rewrite at 2am
        # must be able to queue the same night, not wait for tomorrow's rollover.
        reflect_notes.extend(housekeeping.propose_learned_persona(self))

        # ---- APPRAISE (cheap by construction: heuristics, no model) ----------
        appraisals: list[Appraisal] = [
            appraise_signal(s, surprise=surprise) for s in actionable]
        # The house's own Quiet holds everything she would say unasked, a landed
        # timer included: kept, and told when it ends (§44.6).
        house_quiet = activity.quiet(self.cfg)
        if self._pending_announce and not self._engaged_now() and not house_quiet:
            appraisals.append(Appraisal(
                "announce", "impulse", 0.9,
                acts.announce_why(self._pending_announce[0])))
        eligible_reviews = acts.eligible_promise_reviews(self)
        if eligible_reviews and acts.promise_review_available(self):
            appraisals.append(Appraisal(
                "promise_review", "promise_review", 0.86,
                f"{eligible_reviews} committed exchange(s) awaiting review"))
        # Which of her hands, if any, are reachable this tick (§26, as amended).
        # Computed in APPRAISE and checked again at dispatch, so a hand that is
        # blocked shows up in the trace as a runner-up with its reason rather
        # than as an exception inside an act that already committed.
        offer = self.hands.offer(
            state=self.activity.state,
            pressure=self.budget.pressure(),
            user_present=bool(self.world.snapshot().get("user_present")))
        policy = self.store.style.policy(now)
        quiet = policy["interruptions"] == "quiet" or house_quiet
        paused = policy["background"] == "pause"
        at_limit = acts.contact_limit_reached(self)
        for g in self.goals.open_goals():
            if g.state == "waiting":
                q = g.meta.get("question")
                if (q and not q.get("sent") and not quiet and not self._engaged_now()
                        and now >= q.get("retry_at", 0)):
                    appraisals.append(Appraisal(g, "question", 1.0, "ask one missing detail"))
                continue
            if g.meta.get("timer_id"):
                # The TimerBoard owns this future delivery (§7.5). Appraising
                # the mirrored goal would send the reminder early and then let
                # the real countdown announce it a second time.
                continue
            last = self.considered.get(g.id)
            if last and (now - last) < self.cfg.mind_consider_cooldown_s:
                continue                       # don't re-chew one goal every tick
            if (g.kind == "reach_out"
                    and ((quiet and (house_quiet or not solicited(g)))
                         or (at_limit and acts.optional_contact(self, g)))
                    and not (goalwork.needs_preparing(self, g) and (bool(offer) or g.dated))):
                # Quiet holds her own initiative (§43.2). Getting a message
                # ready is still permitted work; sending it waits.
                continue
            a = appraise_goal(g, self.clock)
            # Only break ties between optional, unstarted subjects. A required
            # step or a promise never pays for talking about the same thing.
            if (g.provenance.startswith(OWN_JUDGEMENT) and not g.steps
                    and not g.dated and not g.product and not g.meta.get("answer")
                    and a.score >= self.cfg.mind_act_threshold):
                # Set aside by the owner (§43.1): never offered as a subject,
                # and the last of her optional plans to be picked — not dropped.
                aside = self.interests.is_aside(g.text)
                heat = 1.0 if aside else self.interests.penalty(g.text)
                if heat:
                    a.score = max(self.cfg.mind_act_threshold, a.score - .15 * heat)
                    a.why += "; set aside" if aside else f"; recent subject ({heat:.2f})"
            if offer and (g.kind != "reach_out"
                          or (goalwork.needs_preparing(self, g)
                              and not self._goes_as_it_is(g))):
                # Same goal, same score — the difference is only whether the
                # step she takes may be a reach as well as a thought (principle
                # 7: a tool call is a step of an open goal, never free-floating).
                # A reach-out gets one too while it is still being got ready
                # (§18.2c): the picture it is about is taken before the gate.
                a = Appraisal(g, "tool_step", a.score,
                              f"{a.why}; hands: {', '.join(offer.tools)}")
            appraisals.append(a)
        if offer.reason:
            # Configured, and blocked for a nameable reason. This exists to be *read* in the
            # trace, not to compete. With the house switch off there is no
            # reason string at all — off means invisible (principle 9).
            appraisals.append(Appraisal("tool_step", "impulse", 0.0, offer.reason, blocked=True))
        if (self.knowledge.can_read and self.knowledge.pending_docs()
                and not self.knowledge.busy):
            appraisals.append(Appraisal("ingest", "impulse", 0.55,
                                        "new document on the shelf"))
        # Blocks that are due (§41.2) — ledger and stats, no model.
        appraisals.extend(self.blocks.appraise())
        sitting = handed.appraise(self)        # a document you handed her (§34.6)
        if sitting is not None:
            appraisals.append(sitting)
        if (self.cfg.dream_enabled and self.cfg.utility_enabled
                and self.activity.state == DREAM and self.dreams.due()):
            appraisals.append(Appraisal("dream", "dream", 0.6, "DREAM backlog"))
        if (not quiet and self.activity.state == IDLE and not self._engaged_now()
                and not self.budget.spent()
                and self.world.snapshot().get("user_present")
                and now >= self._next_self_talk):
            appraisals.append(Appraisal(
                "self_talk", "impulse", self.cfg.mind_act_threshold + 0.05,
                "a long quiet stretch, with someone in the room"))

        # Free time (§22.7): with nothing above gate 1 and no goal merely
        # resting between its steps, REST forever is not a rest but a stop. A
        # reach-out is not work in progress: Gate 2 can hold one all night.
        busy = any(muse.cooling(self, g, now) for g in self.goals.open_goals()
                   if g.state != "waiting" and g.kind != "reach_out"
                   and not g.meta.get("timer_id"))
        free = muse.appraise(self, appraisals, busy=busy, now=now)
        if free is not None:
            appraisals.append(free)

        if paused:
            appraisals = [a for a in appraisals if not self._thinks(a) or
                          (isinstance(a.subject, Goal) and a.subject.kind == "reach_out"
                           and not goalwork.needs_preparing(self, a.subject))]
        if stands_down_while_talking(self.cfg) and self.chat_has_model():
            # Her own thinking waits for the conversation to end (§17.4). It
            # stays in the trace with the reason it waits, the way a held
            # hand does. If it were left to act, it would only be given up
            # at the model's door.
            appraisals = [Appraisal(a.subject, a.kind, 0.0,
                                    f"{a.why} — waits: {WAITS_FOR_CHAT}", blocked=True)
                          if self._thinks(a) else a for a in appraisals]

        if self.budget.spent():
            # Refused at the model's door as well (mind/prompts.py). Said here
            # so that the trace has the reason, and nothing is started in order
            # to be given up (§17.3).
            appraisals = [Appraisal(a.subject, a.kind, 0.0,
                                    f"{a.why} — waits: {WAITS_FOR_TOKENS}", blocked=True)
                          if not a.blocked and self._spends(a) else a for a in appraisals]

        if self.lane is not None:
            appraisals = self._lane_filter(appraisals, now)

        # ---- DECIDE: exactly one intention, or REST ---------------------------
        appraisals.sort(key=lambda a: (a.blocked, -a.score))
        eligible = [a for a in appraisals
                    if not a.blocked and a.score >= self.cfg.mind_act_threshold]
        chosen = eligible[0] if eligible else None
        decided = {"intention": self._describe(chosen),
                   "runners_up": [self._describe(a) for a in appraisals[1:4]],
                   # what her hands could reach for, and why not when they
                   # couldn't — the "what did she do at 4am" question, answered
                   # in the same record as the decision that answered it
                   "hands": {"available": list(offer.tools),
                             "blocked": offer.reason}}
        # more than one thing worth doing? one intention per tick still holds —
        # the runners-up just shorten the next heartbeat instead of piling into
        # this one (the DREAM chunking discipline, generalised)
        self._backlog = len(eligible) > 1 or eligible_reviews > 1

        # The batch is spent here, before the act and not after it (§16.4). What
        # an act does cannot be taken back, so nothing that fails from here on
        # may hand her the same signals to act on again.
        self.offset = new_offset
        self._persist()

        # ---- ACT: at most one act, through the host's own surfaces ------------
        acted: dict = {"what": None, "result": "rest"}
        interrupt: dict = {}
        yielded = waited = False
        if chosen is not None:
            considered = dict(self.considered)
            mused = self.last_mused
            try:
                acted, interrupt, act_notes = await self._act_in_lane(chosen, offer)
                reflect_notes.extend(act_notes)
            except prompts.Withheld as e:
                # Given up for you (§17.4), or out of tokens (§17.3), not failed. The goal's history does
                # not record it and its cooldown does not start, so the step
                # comes back once the conversation, or the day, is over. Anything her
                # hands did before the yield happened, and stays done.
                yielded = True
                self.considered, self.last_mused = considered, mused
                why = WAITS_FOR_TOKENS if isinstance(e, prompts.BudgetSpent) else WAITS_FOR_CHAT
                acted = {"what": self._describe(chosen), "result": f"yielded: {why}"}
            except (LaneHeld, LaneCancelled, LaneDeferred) as e:
                # Not started, so not attempted (SPEC §44): like a yield, the
                # goal's history does not record it and its cooldown does not
                # start. A held lane lets the next tick choose again; a job you
                # set aside stays out of DECIDE until it comes back; a deferred
                # waiter yields its queue spot so the next tick handles the new
                # event without freezing behind another character's slot.
                if isinstance(e, LaneDeferred) and stands_down_while_talking(self.cfg) and self.chat_has_model():
                    yielded = True
                    self.considered, self.last_mused = considered, mused
                    acted = {"what": self._describe(chosen),
                             "result": f"yielded: {WAITS_FOR_CHAT}"}
                else:
                    waited = True
                    self.considered, self.last_mused = considered, mused
                    verb = ("held" if isinstance(e, LaneHeld)
                            else "set aside" if isinstance(e, LaneCancelled)
                            else "deferred")
                    acted = {"what": self._describe(chosen), "result": f"{verb}: {e}"}
            except ModelNotReady as e:
                # her weights are still on their way (SPEC §2.4): a wait with a
                # progress line, said once a tick — not a traceback every tick.
                # A wait like a yield: the step did not happen, so the goal's
                # history does not record it and its cooldown does not start —
                # it comes back the first tick she can answer.
                waited = True
                self.considered, self.last_mused = considered, mused
                log.info("ACT waiting: %s", e)
                acted = {"what": "error", "result": f"waiting: {e}"}
            except Exception as e:  # noqa: BLE001 — a failed act never kills the loop
                log.exception("ACT failed")
                acted = {"what": "error", "result": f"error: {e}"}

        # ---- REFLECT: journal + trace, always ----------------------------------
        if chosen is not None and chosen.kind in ("goal", "tool_step"):
            acted.setdefault("goal", chosen.subject.id)
            if not (yielded or waited):
                goalwork.record_decision(self, chosen.subject, acted, interrupt)
        # Desk writes happened on the *turn's* task, outside this tick entirely
        # (§34.2). Drain them here so they are journalled in tick order with
        # everything else, rather than racing the journal from another task.
        while self._desk_notes:
            reflect_notes.append(self._desk_notes.pop(0))
        await self._write_journal(reflect_notes)
        trace_rec = {
            "activity_state": self.activity.state,
            "sensed": [{"type": s.type, "id": s.id} for s in batch],
            "appraised": [{"what": self._describe(a),
                           "score_to_act": round(a.score, 3),
                           "why": a.why} for a in appraisals],
            "decided": decided, "acted": acted, "interrupt": interrupt,
        }
        try:
            self.trace.record(tick_id=self._tick_id, **trace_rec)
            self._saved("trace")
        except OSError as e:
            self._saved("trace", e)

        # ---- REGULATE -----------------------------------------------------------
        # `due`, not `backlog`: a job waiting out a failure is owed, but must
        # not hold her in DREAM re-running it (SPEC §21.2).
        self.activity.update(dream_backlog=(self.cfg.dream_enabled
                                            and self.cfg.utility_enabled
                                            and bool(self.dreams.due())),
                             budget_pressure=self.budget.pressure())
        self._sync_world_driver()
        self._body_reflexes(now)
        # persist the cursor BEFORE the commit, not after: `git add -A` stages
        # the whole tree, so a tick that persisted afterwards left its own state
        # for the *next* commit to sweep up and mislabel
        self.last_tick_ts = now
        self._persist()
        # only with the cursor on disk is the batch let go (SPEC §16.4)
        if await self._settle_state():
            self.bus.ack(self.offset)
        # git is a subprocess: on the loop it stalls every room this host is
        # holding open, including the other characters' (SPEC §2.2)
        await asyncio.to_thread(
            self.vault.commit_if_dirty,
            f"tick {self._tick_id}: {decided['intention'][:60]}")
        if self.asks is not None:
            # a stage a run parked, an edit a step queued, one you ruled on:
            # the chat says what is waiting on you as the panel does (§41.7)
            try:
                await asyncio.to_thread(self.asks.sync)
            except Exception:                         # noqa: BLE001
                log.warning("couldn't bring the chat's asks up to date",
                            exc_info=True)
        self.hub.publish("mind", {"state": self.activity.state,
                                  "tick": self._tick_id,
                                  "intention": decided["intention"]})
        if self._tick_cb is not None and (batch or decided["intention"] != "REST"):
            self._tick_cb()
        return {"tick_id": self._tick_id, **trace_rec}

    # ---- the house's background lane (SPEC §44) ----------------------------------

    def _lane_key(self, a: Appraisal) -> str:
        """What a set-aside names: the goal, or the impulse."""
        if isinstance(a.subject, Goal):
            return f"goal:{a.subject.id}"
        return str(a.subject)

    def _lane_rank(self, a: Appraisal) -> int:
        """Asked for, her own, or maintenance (mind/lane.py)."""
        if isinstance(a.subject, Goal):
            goal = a.subject
            source = goal.provenance.split(":", 1)[0]
            if goal.kind == "maintenance" or source == "maintenance":
                return MAINTENANCE
            if source in ("user", "promise"):
                return REQUESTED
            return OWN
        if a.subject == "dream":
            return MAINTENANCE
        if a.subject == "handed":                  # a document you gave her
            return REQUESTED
        return OWN

    def _delivers_reach_out(self, a: Appraisal) -> bool:
        """A tool step or dated preparation still needs a slot before Gate 2."""
        goal = a.subject
        return (a.kind == "goal" and isinstance(goal, Goal) and goal.kind == "reach_out"
                and (self._goes_as_it_is(goal)
                     or not (goal.dated and goalwork.needs_preparing(self, goal))))

    def _goes_as_it_is(self, goal: Goal) -> bool:
        """A dated message that has come due on a spent day is sent without the
        step that gets it ready (SPEC §17.3): late is worse than plain."""
        return goal.dated and self.budget.spent() and goal.is_due(self.clock, 0)

    def _spends(self, a: Appraisal) -> bool:
        """Whether acting on this is thinking that a spent day refuses. A message
        she owes is not (one composed line, under Gate 2's own daily cap), nor
        is a shelf read without a model."""
        if a.subject == "ingest" and self.knowledge.utility is None:
            return False
        return self._uses_lane(a)

    def _uses_lane(self, a: Appraisal) -> bool:
        return self._thinks(a) and not self._delivers_reach_out(a)

    def _lane_filter(self, appraisals: list[Appraisal], now: float) -> list[Appraisal]:
        """Her thinking waits while the lane is held or you set it aside; the
        rest of the tick (signals, greetings, reach-outs) goes on."""
        assert self.lane is not None
        held = self.lane.held()
        character = self._lane_character()
        out = []
        for a in appraisals:
            if a.blocked or not self._uses_lane(a):
                out.append(a)
                continue
            if held:
                out.append(Appraisal(a.subject, a.kind, 0.0, f"{a.why} — waits: {held}",
                                     blocked=True))
                continue
            until = self.lane.set_aside_until(character, self._lane_key(a), now)
            if until is not None:
                out.append(Appraisal(a.subject, a.kind, 0.0,
                                     f"{a.why} — set aside by you for "
                                     f"{max(1, round((until - now) / 60))} more min",
                                     blocked=True))
                continue
            out.append(a)
        return out

    def _lane_character(self) -> str:
        return str(getattr(self.cfg, "character_id", "")
                   or getattr(self.cfg, "companion_name", "") or "her")

    async def _act_in_lane(self, chosen: Appraisal,
                           offer=None) -> tuple[dict, dict, list[str]]:
        """`_act`, behind a lane slot when the act is her own thinking."""
        if self.lane is None or not self._uses_lane(chosen):
            return await self._act(chosen, offer)
        def can_run() -> bool:
            return activity.allowed(self.cfg, "autonomy") and not (
                stands_down_while_talking(self.cfg) and self.chat_has_model())
        if not can_run():
            raise prompts.YieldedToChat()
        async with self.lane.slot(
                character=self._lane_character(),
                name=str(getattr(self.cfg, "companion_name", "") or ""),
                key=self._lane_key(chosen), what=self._describe(chosen),
                rank=self._lane_rank(chosen), clock=self.clock,
                ready=can_run, interrupt=self.bus.wake):
            if not can_run():
                raise prompts.YieldedToChat()
            return await self._act(chosen, offer)

    #: The impulses that are her own thinking, and so wait while you talk
    #: (§17.4). Not `announce` or `self_talk`, which are things she says.
    THINKING = ("promise_review", "ingest", "handed", "dream", "muse")

    def _thinks(self, a: Appraisal) -> bool:
        """Whether acting on this appraisal means a model call of her own."""
        if a.kind in ("goal", "block"):
            return True
        if a.kind == "tool_step":
            return isinstance(a.subject, Goal)      # not the 0.0 blocked line
        return isinstance(a.subject, str) and a.subject in self.THINKING

    def _describe(self, a: Appraisal | None) -> str:
        if a is None:
            return "REST"
        if a.kind == "signal":
            return f"signal:{a.subject.type}"
        if a.kind == "question":
            return f"question:{a.subject.id}"
        if a.kind == "goal":
            return f"goal:{a.subject.text[:50]}"
        if a.kind == "tool_step":
            return f"tool_step:{a.subject.text[:50]}"
        return str(a.subject)

    # --------------------------------------------------------------------- ACT

    async def _act(self, chosen: Appraisal,
                   offer=None) -> tuple[dict, dict, list[str]]:
        if chosen.kind == "question":
            return await acts.reach_out(self, chosen.subject)
        if chosen.subject == "announce":
            return await acts.announce(self)
        if chosen.subject == "self_talk":
            return await acts.self_talk(self)
        if chosen.subject == "ingest":
            return await acts.ingest(self)
        if chosen.subject == "handed":
            return await handed.consider(self, offer)
        if chosen.subject == "dream":
            acted, interrupt, notes = await acts.dream(self)
            # The impulse outranks the standing goal for the same leftover
            # (MAINTENANCE), so the close the goal would have done itself
            # has to happen from the act that cleared it (SPEC §22.5).
            notes += housekeeping.close_cleared_maintenance(self, "dream")
            return acted, interrupt, notes
        if chosen.subject == "promise_review":
            return await acts.promise_review(self, offer)
        if chosen.subject == "muse":
            return await muse.muse(self, offer)
        if chosen.kind == "block":
            return await self.blocks.act(str(chosen.subject).split(":", 1)[1])
        if chosen.kind == "signal":
            sig: Signal = chosen.subject
            if sig.type == "task_completion":
                task = sig.payload.get("task", "a task")
                # The completion is where the work *ended*, which is not the
                # same as where it succeeded (§16.3). Journalling the failure
                # as a finish is worse than not journalling it at all: the
                # line is what she reads back tomorrow, so a night the camera
                # OOM'd becomes a night she remembers taking a picture.
                if (err := failure_of(sig)):
                    return ({"what": "noted",
                             "result": f"task failed: {task} ({err})"}, {},
                            [f"it didn't come out: {task} ({err})"])
                # With what it *was*, when the producer said: "a selfie she
                # took" alone is the same sentence for every photo, and recall
                # handed her six of them in a row as six memories of nothing.
                detail = trim(str(sig.payload.get("detail") or ""), 240)
                what = f"{task} — {detail}" if detail else task
                if (sig.payload.get("kind") == "selfie"
                        and sig.payload.get("deliver") == "chat"):
                    # The night reads this line and nothing else about it, and
                    # planned to deliver pictures that had been seen for hours.
                    what += f" (in the chat; {self.cfg.user_name} has it)"
                return ({"what": "noted", "result": f"task done: {task}"}, {},
                        [f"finished something I'd started: {what}"])
            if sig.type == "intent_outcome":
                status = str(sig.payload.get("status") or "done")
                kind = str(sig.payload.get("kind") or "action")
                target = str(sig.payload.get("target") or "")
                reason = str(sig.payload.get("reason") or "")
                desc = f"{kind} {target}".strip()
                if status != "done":
                    why = f" ({reason})" if reason else ""
                    return ({"what": "noted",
                             "result": f"world intent {status}: {desc}{why}"}, {},
                            [f"couldn't finish {desc}: {status}{why}"])
                return ({"what": "noted",
                         "result": f"world intent done: {desc}"}, {},
                        [f"finished moving: {desc}"])
            if sig.type == "world_closing":
                detail = str(sig.payload.get("detail") or "closed")
                return ({"what": "noted",
                         "result": f"world closing ({detail})"}, {},
                        [f"my world paused ({detail})"])
            if sig.type == "world_arrived":
                place = str(sig.payload.get("place") or "somewhere new")
                return ({"what": "noted", "result": f"arrived at {place}"}, {}, [])
            if sig.type == "world_event":
                detail = trim(str(sig.payload.get("detail") or ""), 160)
                return ({"what": "noted", "result": f"world event: {detail}"}, {}, [])
            if sig.type == "heard_speech":
                return await acts.respond_heard_speech(self, sig)
            return ({"what": "noted", "result": f"noted {sig.type}"}, {}, [])
        if chosen.kind in ("goal", "tool_step"):
            goal: Goal = chosen.subject
            self.considered[goal.id] = self.clock.now()
            with correlate.scope(goal_id=goal.id):
                if goal.kind == "reach_out":
                    if sent := await acts.already_sent(self, goal):
                        return sent
                    if self._delivers_reach_out(chosen):
                        return await acts.reach_out(self, goal)
                    return await goalwork.prepare(self, goal, offer)
                return await self._act_goal_work(
                    goal, offer if chosen.kind == "tool_step" else None)
        return ({"what": None, "result": "rest"}, {}, [])










    async def dream_now(self, **kw):
        """Run the pipeline off-cadence — the debug page's trigger (§21.3).

        Deliberately the same call the tick makes, with the same correlate
        scope, so a hand-triggered night is indistinguishable from a real one
        in the prompt log and the trace. What it does NOT do is move the
        activity ladder: a night you asked for is not evidence she drifted into
        one, and a DREAM state written by a button would be a lie the timeline
        then shows you forever.
        """
        # One at a time, refused rather than queued: every request that waited
        # its turn on the night's lock was another paid night (§21.3).
        if self._dreaming_by_hand:
            raise DreamInProgress("a night is already being run by hand for her")
        if self.dreams.utility is not None and self.budget.spent():
            raise prompts.BudgetSpent
        if not activity.allowed(self.cfg, "autonomy"):
            raise DreamInProgress("Background work is off. Review House settings.")
        ticket = activity.autonomous.set(True)
        self._dreaming_by_hand = True
        try:
            with self.by_hand(), correlate.scope(kind=correlate.DREAM,
                                                 tick_id=self._tick_id):
                report = await self.dreams.run(**kw)
        finally:
            activity.autonomous.reset(ticket)
            self._dreaming_by_hand = False
        if report.dry_run:
            return report          # a rehearsal leaves no journal and no commit
        for note in report.notes:
            await self.journal.write(note)
        # A night asked for by hand finishes the same backlog, so it gets the
        # same close the tick's dream act gives the standing goal (SPEC §22.5).
        for note in housekeeping.close_cleared_maintenance(self, "dream"):
            await self.journal.write(note)
        await self._settle_state()
        await asyncio.to_thread(self.vault.commit_if_dirty,
                                f"dream (by hand): {report.summary[:60]}")
        return report

    # ---- initiative: gate 2 lives here (SPEC §18.2–§18.3) -----------------------


    # ---- the goal lifecycle's two return paths (SPEC §22, §16) ----------------




    #: Where a goal's working notes live (§34.1, §22). One file per goal, in her
    #: own workspace, so "what did she work out about this" is a file a person
    #: can open — and so the next tick can read back what the last one concluded
    #: instead of starting from the goal's one-line text every time.
    GOAL_DESK = "goals/{id}.md"





    async def _goal_context(self, goal: Goal) -> str:
        """What a working step is given to work from (mind/goalwork.py)."""
        return await goalwork.context(self, goal)

    async def _act_goal_work(self, goal: Goal,
                             offer=None) -> tuple[dict, dict, list[str]]:
        """Work one goal for one step (mind/goalwork.py) — the tick's most
        expensive act, and the only one that may reach for a hand (§26)."""
        return await goalwork.goal_work(self, goal, offer)

    #: The words a step uses when it means "this goal is finished". Deliberately
    #: a phrase she has to *choose*, not a heuristic over the note's contents: a
    #: goal closing itself because a paragraph sounded conclusive is how a
    #: standing commitment quietly disappears.
    DONE_MARK = "goal complete"





    # ---- the hands, in one tick (SPEC §26, as amended) -------------------------


    # ----------------------------------------------------------- body reflexes

    def _body_reflexes(self, now: float) -> None:
        """REGULATE's cheap aliveness (SPEC §15.5, §40.8): the idle machine's micro-acts,
        kept as reflexes — gaze drift, a small expression pulse, window-gazing.
        Reflexes, not intentions: no model, no journal, seeded RNG, and silent
        the moment she's engaged or nobody is present."""
        present = self.hub.viewers > 0 or bool(self.world.snapshot().get("user_present"))
        if self._engaged_now() or not present:
            return
        if self.activity.state not in (IDLE, ENGAGED):
            return                              # DORMANT/DREAM: the body rests
        if self._gaze_until and now >= self._gaze_until:
            self.controller.look_at_camera()
            self._gaze_until = 0.0
        if now < self._next_body_act:
            return
        act = self.rng.choice(("gaze_drift", "pulse", "posture", "recenter",
                               "rain_gaze"))
        if act == "gaze_drift":
            self.controller.look_at(self._uniform(-0.9, 0.9),
                                    self._uniform(0.9, 1.6),
                                    self._uniform(-2.0, -0.5))
        elif act == "pulse":
            self.controller.set_expression(
                self.rng.choice(("relaxed", "happy", "thinking")),
                self._uniform(0.35, 0.6), reset_ms=5000)
        elif act == "posture":
            self.controller.reset_bone()
            self.controller.set_bone("head", x=self._uniform(-2.0, 2.0),
                                     z=self._uniform(-3.0, 3.0))
        elif act == "recenter":
            self.controller.reset_bone()
            self.controller.look_at_camera()
        else:                                   # window gaze (SPEC §40.8 semantic anchor)
            if self.world.has_perceived_anchor("window"):
                self.controller.look_at_anchor("window")
            else:
                self.controller.look_at(WINDOW_TARGET["x"], WINDOW_TARGET["y"],
                                        WINDOW_TARGET["z"])
            self.controller.set_expression("relaxed", 0.5, reset_ms=0)
            self._gaze_until = now + self._uniform(5.0, 15.0)
        self._next_body_act = now + self._uniform(self.cfg.idle_act_min_s,
                                                  self.cfg.idle_act_max_s)

    # ------------------------------------------------------------------- misc

    def _observe(self, batch: list[Signal]) -> list[UpdateResult]:
        """SENSE's world-model update, run on a worker thread (§19)."""
        return [self.world.observe(sig) for sig in batch]

    async def _settle_state(self) -> bool:
        """Wait for what this tick saved to reach the disk (§15.4). False when
        some of it cannot: it is held in memory, and the next tick tries again."""
        try:
            await asyncio.to_thread(vaultgit.settle, self.vault.vault)
        except vaultgit.StateWriteError as e:
            self._saved("state", e)
            return False
        self._saved("state")
        return True

    async def _write_journal(self, notes: list[str]) -> None:
        """Her lines, in order, with any an earlier tick could not write first.
        What she did is done either way: a diary that cannot be written holds
        its lines, and does not fail the tick that did it (SPEC §24.1)."""
        self._unwritten_notes += notes
        while self._unwritten_notes:
            try:
                await self.journal.write(self._unwritten_notes[0])
            except OSError as e:             # kept, and /api/health says so
                del self._unwritten_notes[:-UNWRITTEN_NOTES_MAX]
                self._saved("journal", e)
                return
            except Exception:  # noqa: BLE001 — this line's own fault: not the rest's
                log.exception("a diary line could not be written")
            del self._unwritten_notes[0]
        self._saved("journal")

    def _saved(self, what: str, error: Exception | None = None) -> None:
        """Whether `what` is reaching the disk: `unsaved` is what health reads."""
        if error is None:
            if self.unsaved.pop(what, None):
                log.info("her %s is being saved again", what)
        else:
            if what not in self.unsaved:
                log.error("her %s is not being saved: %s", what, error)
            self.unsaved[what] = str(error)

    def _persist(self) -> None:
        """Queue the cursor snapshot for the state writer (§15.4)."""
        self.state_file.save({
            "bus_offset": self.offset, "bus_epoch": self.bus.epoch,
            "interrupts": self.interrupts,
            "considered": self.considered, "last_tick_ts": self.last_tick_ts,
            "wakeups": self.wakeups, "reconsidered_on": self.reconsidered_on,
            "bootstrapped_on": self.bootstrapped_on,
            "mused_at": self.last_mused,
            "promise_reviews": self.promise_reviews,
            "handed": self.handed,
            "delivered_timers": self.delivered_timers[-100:],
            # the fingerprint ledger and the daily call count, beside
            # `interrupts` and rolling at the same local midnight (§26, amended)
            **self.hands.snapshot()})

    # ---- REGULATE's daily duties ----------------------------------------------

    def _day_rollover(self, now: float) -> list[str]:
        """Local midnight: close yesterday, file what it left (mind/housekeeping.py)."""
        return housekeeping.day_rollover(self, now)

    #: The two standing leftovers that become goals rather than staying impulses
    #: (SPEC §22, provenance `maintenance:*`). Fixed text, because the dedupe in
    #: `GoalStore.add` is by text and a count in the title would file a new goal
    #: every morning.
    #: `(which, provenance, text, due_hours)`. The due time is what decides
    #: whether the goal is a *record* or a *plan*, because `appraise_goal` adds
    #: 0.35 once a goal is due and that is the difference between scoring under
    #: the ingest impulse and scoring over it:
    #:
    #:   * the shelf gets one. A drop she has not read for a day has stopped
    #:     being something the cheap impulse keeps declining to reach and
    #:     started being something she should go and do.
    #:   * DREAM does not. The night IS the schedule (§21, §17.1), and a goal
    #:     that outranked the dream window would be one half of the system
    #:     arguing with the other about when to consolidate.
    MAINTENANCE = (
        ("shelf", "maintenance:shelf",
         "read what's still sitting unread on my shelf", 24.0),
        ("dream", "maintenance:dream",
         "catch up on the nights I haven't consolidated yet", None),
    )

    def _leftover(self, which: str) -> bool:
        return housekeeping.leftover(self, which)

    def _file_maintenance(self) -> list[str]:
        """The maintenance goals this morning's Vault implies (mind/housekeeping.py)."""
        return housekeeping.file_maintenance(self)

    def _bootstrap_handoff(self, now: float) -> list[str]:
        """Once, and then never again (mind/housekeeping.py)."""
        return housekeeping.bootstrap_handoff(self, now)

    def set_hands_enabled(self, enabled: bool) -> None:
        """The live kill switch (SPEC §26, as amended, and §32).

        Revoking cancels nothing already dispatched — a research run that is
        halfway through somebody's website cannot be recalled and pretending
        otherwise would be a lie — but every subsequent call is denied, and the
        denial is audited like any other. Granting takes effect on the next tick
        without a restart, which is the property that makes this a switch rather
        than a setting.
        """
        self.hands.granted = bool(enabled)

    def set_hands_boot(self, settled: asyncio.Event) -> None:
        """Wire the runtime's "tool discovery has answered" event (SPEC §26.3).

        The server is spawned without being awaited (§7.2), so the mind starts
        while it is still coming up — and the first tick after a restart is the
        one carrying the suspend gap and every overdue wakeup. Appraising those
        against hands that are seconds away is how a goal step got done
        handless, and traced as "no tool server is running".
        """
        self._hands_settled = settled

    async def _await_hands(self) -> None:
        """Hold the first tick until her hands have an answer, at most
        HANDS_BOOT_WAIT_S. Only this task waits — boot, the port and the other
        characters' rooms are already running — and only when the hands could
        be offered at all: a character whose hands are off has nothing to wait
        for."""
        settled = self._hands_settled
        if settled is None or settled.is_set():
            return
        if not (getattr(self.cfg, "mind_tools_enabled", False)
                and self.hands.granted and self.hands.permitted_names):
            return
        await self.clock.sleep(HANDS_BOOT_WAIT_S, wake=settled)
        if not settled.is_set():
            log.warning("mind: her tool server has not answered after %.0fs — "
                        "the first tick goes ahead without hands",
                        HANDS_BOOT_WAIT_S)

    def set_goal_filing_enabled(self, enabled: bool) -> None:
        """The same switch, for goals she files herself (§22.1).

        Mutates the live config rather than a flag of its own, because the
        config object *is* the live one — `world/rewire.py` already changes
        models under a running brain the same way — and `DreamContext.file_goal`
        reads it at the moment it files. So switching off between two nights
        takes effect on the next one with no restart, and nothing already filed
        is disturbed: the goals she has are hers to finish or let go of, and
        withdrawing the permission is not the same act as deleting the work.
        """
        self.cfg.mind_goal_filing_enabled = bool(enabled)

    def hand_back(self) -> list[dict]:
        """The landed timers she has not announced yet, let go of: her mind is
        being paused, and a promise is not (SPEC §7.5)."""
        timers = [t for t in self._pending_announce
                  if t.get("kind") != "research" and t.get("due") is not None]
        self._pending_announce = [t for t in self._pending_announce if t not in timers]
        return timers

    def cadence(self) -> float:
        """REGULATE's other half: how long until the next heartbeat — the
        activity state's cadence, shortened if a goal comes due sooner or a
        backlog of actionable appraisals is waiting its turn."""
        if getattr(self, "_backlog", False):
            return 5.0                         # drain one intention at a time
        delay = self.activity.cadence()
        now = self.clock.now()
        quiet_left = activity.quiet_left(self.cfg)
        if quiet_left:                         # what it held is told when it ends
            delay = max(1.0, min(delay, quiet_left))
        for g in self.goals.open_goals():
            if g.due and g.state == "pending":
                left = ts_of_iso(g.due) - now
                if quiet_left and left <= 0 and g.kind == "reach_out":
                    continue                   # held until then, and nothing sooner
                delay = max(1.0, min(delay, left))
        # …and a wake she scheduled for herself (§16). Without this a follow-up
        # set for twenty minutes' time waits out a DORMANT cadence of fifteen
        # minutes and lands whenever the heartbeat happens to fall.
        for at in self.wakeups.values():
            delay = max(1.0, min(delay, float(at) - now))
        # A check-in is due by the clock, not by whichever DORMANT heartbeat
        # comes after it (§18.2d). One already due is waiting on something else.
        missed = housekeeping.check_in_at(self)
        if missed is not None and missed > now:
            delay = max(1.0, min(delay, missed - now))
        for review in self.promise_reviews:
            retry_at = float(review.get("retry_at", 0) or 0)
            if retry_at > now:
                delay = max(1.0, min(delay, retry_at - now))
        return delay

    async def run(self) -> None:
        """Production loop: tick, then sleep the regulated cadence — woken early
        by any new signal (the bus wake) so a user turn never waits on DORMANT."""
        self.bus.bind_loop()
        await self._await_hands()
        while True:
            try:
                await self.tick()
                self._saved("tick")
            except Exception as e:  # noqa: BLE001 — the heartbeat must never stop
                if isinstance(e, OSError):   # a full disk stops SENSE first
                    self._saved("tick", e)
                log.exception("tick failed")
                self.bus.wake.clear()
            delay = self.cadence()
            self.next_tick_at = self.clock.now() + delay
            await self.clock.sleep(delay, wake=self.bus.wake)

    # ---- the inner-life snapshot the /api/mind route serves (SPEC §24.3) ------

    def snapshot(self) -> dict:
        everything = self.goals.all()
        told = told_of(everything)
        return {
            "state": self.activity.state,
            "cadence_s": self.activity.cadence(),
            "next_tick_at": self.next_tick_at,
            # …and whether any model she runs on can spend that cap (§17.3)
            "budget": {**self.budget.snapshot(), "capped": cap_applies(self.cfg)},
            # `closed`, `made` and `heard` are what the panel's finished list
            # reads (§22.8, §24.3): when it closed, the files the work went
            # to, and whether anybody has been told.
            "goals": [{"id": g.id, "text": g.text, "kind": g.kind,
                       "state": g.state, "due": g.due,
                       "steps": g.steps, "last_step": g.meta.get("last_step"),
                       "waiting_on": g.dispatched.get("tool") if g.state == "waiting" else None,
                       "provenance": g.provenance,
                       "desk": self.GOAL_DESK.format(id=g.id),
                       "closed": g.closed or None, "made": g.made,
                       "heard": g.id in told}
                      for g in everything][-30:],
            "pending_edits": self.selfedit.pending_view(),
            # Goals of her own (§22.1), as the inner-life panel reads them.
            # `open` counts only hers against the cap, so the panel can say
            # "2 of 3" rather than leaving you to work out which of the goals
            # on the list were her idea.
            "goal_filing": {
                "enabled": bool(getattr(self.cfg,
                                        "mind_goal_filing_enabled", True)),
                "open": sum(1 for g in self.goals.open_goals()
                            if str(g.provenance or "").startswith(OWN_JUDGEMENT)),
                "max": int(getattr(self.cfg, "mind_self_goals_max", 3) or 0)},
            "shelf": self.knowledge.shelf(),
            # documents handed to her desk, read and not yet (§34.6, §24.3),
            # and whether a waiting one wakes her or waits for you
            "handed": [dict(h) for h in self.handed],
            "inbox_wake": bool(self.cfg.mind_inbox_wake),
            # Gate 2's spend, which only `reach_out` rolls over — so a count
            # stamped yesterday is today's zero, not today's number.
            "interrupts_today": (self.interrupts.get("count", 0)
                                 if self.interrupts.get("date")
                                 == day_of(self.clock.now()) else 0),
            "interrupts_per_day": self.cfg.mind_max_interrupts_per_day,
            "dream_backlog": self.dreams.backlog(),
            "dream_jobs": self.dreams.status(),
            "workspace": (self.workspace.digest(limit=10)
                          if self.workspace else ""),
            # her hands, as the switchboard and the inner-life page read them
            # (§26, as amended). `available` is empty and `granted` irrelevant
            # while the house switch is off — which is what "off means
            # invisible" looks like from outside.
            "hands": {"enabled": self.hands.enabled,
                      "granted": self.hands.granted,
                      "allowlist": list(self.hands.allowlist),
                      "calls_today": self.hands.spent.get("count", 0),
                      "calls_per_day": self.cfg.mind_tool_calls_per_day},
            "skills": [s.as_dict() for s in self.skills.all()]
                      if self.skills else [],
        }
