#!/usr/bin/env python3
"""live_check.py — the rig `pytest` cannot be: one real `Runtime`, driven by hand.

The offline suite (SPEC §27) is the gate, and it stays the gate. But every mind
test builds its loop with `make_mind`, which hands `MindLoop` a `PostRecorder`
where the host hands it `Runtime.post_message` — so the entire delivery chain
below the mind (the transcript ring, `conversation.jsonl`, the `message` event,
the inbox) is a seam the whole battery mocks and nothing exercises. A picture
that reached `post_message` and got no further was, to 1,929 green tests,
indistinguishable from one that landed in the chat. That is exactly the bug the
selfie of 2026-09-17 turned out to be, and the fixture had been dropping
`image_url` on the floor for long enough that no test *could* have caught it.

So this is the other half: her real code, in her real shapes, writing her real
files, asserted from disk afterwards the way the page reads them at boot.

    real         the Runtime, the brain, the memory store and embedder, the
                 selfie lab, her hands over MCP, the goal store, the journal,
                 the Vault and its git, `post_message`, `conversation.jsonl`
    faked        nothing structural. `SELFIE_BACKEND=mock` (real PNG, no GPU),
                 `STT/TTS/VAD=fake` (no microphone in a script), and a scripted
                 reply for the one utility call whose *word choice* is not what
                 is under test — the bookkeeping around it is all hers.
    never        her vault. A scratch character is created per run under
                 `.yurios/live-check/` and purged at the end (`--keep` to
                 inspect it). Notifications, Telegram and the tray are off, so a
                 run cannot reach anybody.

Usage
    .venv/bin/python scripts/live_check.py                # every scenario
    .venv/bin/python scripts/live_check.py picture        # one (or several)
    .venv/bin/python scripts/live_check.py --list
    .venv/bin/python scripts/live_check.py --keep         # leave the scratch root
    .venv/bin/python scripts/live_check.py --hour 14      # place her day (Gate 2)
    .venv/bin/python scripts/live_check.py yield --like yuri_copy
                                    # her models, on a copy of her vault

Not a gate stage: it wants a model, a few seconds of wall clock, and a spawned
tool server. `./scripts/check.sh` stays the thing that has to be green.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
import datetime
import json
import logging
import shutil
import statistics
import sys
import time
import traceback
from dataclasses import dataclass, field
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from yurios.app.conversation import RECORD_ROLES, ConversationLog  # noqa: E402
from yurios.app.providers.gguf import GGUFChatModel           # noqa: E402
from yurios.app.providers.gguf_snapshots import PromptStats    # noqa: E402
from yurios.app.vaultgit import atomic_write                  # noqa: E402
from yurios.characters.creator import create_character, template_draft  # noqa: E402
from yurios.characters.registry import CharacterRegistry      # noqa: E402
from yurios.kernel.clock import Clock                         # noqa: E402
from yurios.world import gallery                              # noqa: E402
from yurios.world.config import Config                        # noqa: E402
from yurios.world.host.hosting import config_for_character    # noqa: E402
from yurios.world.main import Runtime                         # noqa: E402

log = logging.getLogger("live_check")


class Failed(AssertionError):
    """One scenario's verdict. The message is the whole report."""


def want(condition: bool, message: str) -> None:
    if not condition:
        raise Failed(message)


# --------------------------------------------------------------------- the clock

class ShiftedClock(Clock):
    """Real time, moved sideways.

    Everything in a live run has to actually wait — a render, an MCP round
    trip, a model — so `VirtualClock` is out. But Gate 2's quiet hours are a
    *gate*, not a weight (`policy.score_interrupt`): outside 09:00–22:00 no
    threshold on earth produces a SPEAK, and a rig that only passes in the
    afternoon is a rig nobody runs at midnight. So real seconds elapse at their
    real length and only the hand on the dial moves.
    """

    def __init__(self, hour: int | None = None):
        self.offset = 0.0
        if hour is not None:
            now = datetime.datetime.now()
            at = now.replace(hour=hour, minute=0, second=0, microsecond=0)
            self.offset = at.timestamp() - now.timestamp()

    def now(self) -> float:
        return time.time() + self.offset


# ----------------------------------------------------------------------- the rig

#: Everything the scratch character overrides on top of the house `.env`. Two
#: kinds of entry and no third: things that must not reach the outside world,
#: and things that trade a slow real backend for a fast real one. Nothing here
#: replaces a code path — the moment one does, the rig stops being evidence.
OVERRIDES: dict = {
    # …no photographs of anybody, no GPU, no minutes: the mock forge is a real
    # ImageBackend writing a real PNG through the real lab (forge/backends/mock.py).
    "selfie_backend": "mock",
    # there is no microphone in a script
    "stt_backend": "fake", "tts_backend": "fake", "vad_backend": "fake",
    # a run must not be able to reach a person
    "notify_enabled": False, "tray_enabled": False,
    "telegram_bot_token": "", "telegram_chat_id": "",
    "telegram_bot_token_env": "", "telegram_chat_id_env": "",
    # her hands, on purpose: the selfie scenario is only worth anything if the
    # camera is reached the way a tick reaches it (§26); `create_goal` because
    # its tool server answers a contract the mind has to file (§22.1c);
    # `show_held_picture` because this list is the one rule for replies too
    # (§26.1), and without it a stranded picture is a list she cannot act on;
    # `propose_edit` because the self-edit door is only proven by walking
    # through it (§23.2) — the mind's guard is built from this list at start,
    # so a scenario cannot add a hand afterwards; the three block hands for the
    # same reason (§41.6): her proposal crosses the spawned server's wire
    "mind_tools_enabled": True,
    "mind_tool_allowlist": ("take_selfie,write_note,append_note,read_note,"
                            "list_notes,create_goal,show_held_picture,propose_edit,"
                            "list_blocks,read_block,propose_block"),
    "mind_enabled": True, "utility_enabled": True,
    # DREAM would run a night in the middle of a scenario; nights have their own
    # tests and this rig is about the waking day
    "dream_enabled": False,
    # Gate 2's *tuning* is what the offline battery exists for (§27.2). Here the
    # question is only whether a picture survives the delivery once the gate has
    # said yes, so the gate is opened and the scenario asserts on what came out.
    "mind_interrupt_threshold": 0.0,
    "mind_max_interrupts_per_day": 20,
    # a hand-driven tick has no cadence between it and the next one, so the
    # cooldown that stops her re-chewing a goal every tick would stop her
    # working the same goal twice in one scenario
    "mind_consider_cooldown_s": 0.0,
}


@contextlib.contextmanager
def _journal_on(clock: Clock):
    """Date what a turn files, and how old recall says it is, by the rig's clock.

    `memory/store.py` reads the machine's clock for both. That is right in a
    house and wrong for a scenario that lives through several days: they would
    all be filed under this afternoon, and anything reading the journal since
    yesterday (§41.3) would be shown an empty one."""
    from yurios.app.memory import store

    class Shifted(datetime.datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.datetime.fromtimestamp(clock.now(), tz)

    class Module:
        datetime = Shifted

        def __getattr__(self, name):
            return getattr(datetime, name)

    with patch.object(store, "datetime", Module()):
        yield


async def _stop_heartbeat(rt: Runtime) -> None:
    """Cancel the task running `MindLoop.run` and leave her mind up.

    Let go of it first: a mind task that ends while it is still the runtime's
    own is a mind that died (§10.6), and she would report herself failed."""
    task, rt._mind_task = rt._mind_task, None
    if task is not None:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task


class Rig:
    """One scratch character, alive, with the loop's heartbeat taken out.

    `start()` builds her exactly the way the host does — `config_for_character`
    over the house `.env`, then `Runtime.start_async` — and then cancels the
    task running `MindLoop.run`, because a rig that is racing her own heartbeat
    cannot say which tick did what. Every tick from then on is one this file
    asked for.
    """

    def __init__(self, root: Path, *, hour: int | None = None, quiet: bool = True,
                 like: str | None = None):
        self.root = root
        self.like = like
        self.clock = ShiftedClock(hour)
        from yurios.mind.policy import quiet_hour, quiet_window
        # Which side of Gate 2's quiet hours the run was placed on (`--hour`):
        # `conversation_over` keeps it there, however many scenarios run.
        self.hours = quiet_window(Config())
        self.night = quiet_hour(self.clock.now(), self.hours)
        self.quiet = quiet
        self.rt: Runtime | None = None
        self.record = None
        self.registry: CharacterRegistry | None = None

    # ---- lifecycle -----------------------------------------------------------

    async def start(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        registry = CharacterRegistry(self.root)
        self.registry = registry
        draft = template_draft()
        draft.name = "Livecheck"
        self.record = create_character(registry, draft, character_id="livecheck")
        house = Config()
        cfg = config_for_character(house, self.record).model_copy(update=OVERRIDES)
        if self.like:
            cfg = self._take_after(house, cfg)
        self.rt = Runtime(cfg, clock=self.clock)
        await self.rt.start_async()
        want(self.rt.mind is not None,
             f"the mind did not start: {self.rt.mind_status}. "
             "MIND_ENABLED, and a language model, are what this rig runs on.")
        # From here the heartbeat is this file's. Cancelling rather than never
        # starting it keeps `start_async` the real one — the rig must not have
        # its own boot path, or it stops describing the thing it is testing.
        await _stop_heartbeat(self.rt)
        # `_start_tools` is deliberately not awaited by `start_async` (§7.2), so
        # the rig waits where the host doesn't: a selfie dispatched before the
        # server is up is a scenario that fails for the wrong reason.
        await self.tools_ready()
        await self.model_ready()

    def _take_after(self, house: Config, cfg: Config) -> Config:
        """Her models, and a copy of her vault (`--like <id>`).

        Read from the house registry and never written: the scratch character
        gets its own copy of the vault, without `state/`, so a stale budget or
        bus cursor of hers cannot decide what this rig's first tick does. The
        rest of the scratch character, OVERRIDES included, is unchanged.
        """
        source = CharacterRegistry(house.data_dir).get(self.like)
        want(source is not None, f"no character {self.like!r} in {house.data_dir}")
        vault = Path(source.paths.vault)
        vault = vault if vault.is_absolute() else house.data_dir / vault
        want(vault.is_dir(), f"{self.like}'s vault is not at {vault}")
        shutil.rmtree(cfg.vault_dir, ignore_errors=True)
        shutil.copytree(vault, cfg.vault_dir,
                        ignore=lambda folder, names: (
                            ["state"] if Path(folder) == vault else []))
        models = {key: value for key, value in (
            ("chat_model", source.models.chat),
            ("utility_model", source.models.utility)) if value}
        return cfg.model_copy(update=models)

    async def model_ready(self, timeout: float = 600.0) -> None:
        """Wait for an in-process (`gguf/`) model to finish loading.

        A room shows "her model isn't ready yet" and the person waits; a turn
        the rig sends in that window raises `ModelNotReady`, and a scenario
        failing on that is failing for the wrong reason. A served model
        (LM Studio, a hosted route) has no fetch, and this returns at once."""
        from yurios.app.providers import gguf
        models = {m for m in (self.rt.cfg.chat_model, self.rt.cfg.utility_model)
                  if str(m or "").startswith("gguf/")}
        end = time.time() + timeout
        for model in models:
            while time.time() < end:
                fetch = gguf.fetch_for(model, self.rt.cfg)
                if fetch is None or not fetch.active:
                    break
                await asyncio.sleep(1.0)
            fetch = gguf.fetch_for(model, self.rt.cfg)
            want(fetch is None or fetch.state == gguf.READY or not fetch.active,
                 f"{model} did not load in {timeout:.0f}s: "
                 f"{fetch.line() if fetch else 'no fetch'}")

    async def tools_ready(self, timeout: float = 30.0) -> str:
        end = time.time() + timeout
        while time.time() < end and self.rt.tools_status == "loading":
            await asyncio.sleep(0.25)
        return self.rt.tools_status

    async def close(self) -> None:
        if self.rt is not None:
            with contextlib.suppress(Exception):
                await self.rt.stop_async()

    # ---- the levers ----------------------------------------------------------

    @property
    def mind(self):
        return self.rt.mind

    async def tick(self) -> dict:
        """One real tick, returning its trace record."""
        return await self.rt.mind.tick()

    def later(self, seconds: float) -> None:
        """Let time pass without waiting for it.

        Only the dial moves, so every real await in flight keeps its real
        length — this is for the *gaps* a scenario needs to be plausible: a
        minute between filing a goal and being answered, two days between a
        promise and the morning it goes stale.
        """
        self.clock.offset += seconds

    async def conversation_over(self, hours: float = 6.0) -> None:
        """End whatever conversation an earlier scenario left open.

        SENSE stamps your line when it reads it, not when you said it (§17.2),
        and in a rig the dial jumps between a turn and the tick that reads it —
        so the stamp lands after every `later` a scenario takes, and she stays
        ENGAGED into the next scenario. With a local utility model,
        `MIND_TOOLS_DURING_CHAT=auto` stands her hands down there (§26.3):
        right for her, and not what a scenario about her hands is asking. So
        she hears whatever is still waiting, and then nobody speaks for `hours`.

        At least `hours`: a daytime run that this would carry into quiet hours
        goes on to the morning instead. Two scenarios at six hours each took a
        14:00 run to 02:00, where Gate 2 holds even a decided message and her
        night work answers in place of the goal a scenario is watching — so a
        scenario passed alone and failed after its neighbours. A run placed
        at night (`--hour 23`) is left there.
        """
        from yurios.mind.policy import DORMANT, next_open, quiet_hour
        waiting, _ = self.mind.bus.next(self.mind.offset)
        if waiting:
            await self.tick()
        self.later(hours * 3600)
        now = self.clock.now()
        if quiet_hour(now, self.hours) and not self.night:
            self.later(next_open(now, self.hours) - now)
        then = self.clock.now() - hours * 3600
        self.mind.activity.state = DORMANT
        self.mind.activity.last_user_msg = then
        self.mind._last_turn_end = then

    async def ticks(self, n: int) -> list[dict]:
        return [await self.tick() for _ in range(n)]

    async def tick_until(self, what, limit: int = 8) -> list[dict]:
        """Tick until `what(trace)` is true, or give up and hand back the lot.

        DECIDE picks one intention from a scored field, and a scenario that
        needs a particular goal worked should say so and then let her get
        there — asserting on the first tick would be asserting on the
        heuristics, which is the battery's job, not this file's.
        """
        traces = []
        for _ in range(limit):
            trace = await self.tick()
            traces.append(trace)
            if what(trace):
                break
        return traces

    def goal(self, text: str, **kw):
        """File a goal, defaulting to one APPRAISE will actually pick up."""
        kw.setdefault("kind", "task")
        kw.setdefault("priority", 0.9)
        kw.setdefault("provenance", "promise:live-check")
        kw.setdefault("commitment", "single-minded")
        return self.rt.mind.goals.add(text, **kw)

    def scripted_utility(self, *replies: str):
        """Put words in the utility model's mouth for the next N calls.

        The one seam this rig fakes, and only for the calls a scenario names:
        `goal_work` asks the local tier "think, or reach for which hand" and
        the answer's *phrasing* is not what is under test — everything that
        happens to the answer is. `parse_intent`, the guard, the dispatch, the
        landing rule, the goal's bookkeeping and the delivery are all hers.
        """
        queue = list(replies)
        original = self.rt.mind._utility

        async def scripted(messages, **kw) -> str:
            if queue:
                return queue.pop(0)
            return await original(messages, **kw)

        self.rt.mind._utility = scripted            # type: ignore[method-assign]
        return original

    # ---- what she left behind ------------------------------------------------

    def chat(self) -> list[dict]:
        """The chat column, re-read from disk by a fresh reader.

        Not `rt.transcript`: the ring is in memory and would pass a test that a
        restart fails. This is what the page is handed at boot.
        """
        return ConversationLog(self.rt.cfg.vault_dir).entries()

    def pictures(self) -> list[dict]:
        return [e for e in self.chat() if e.get("image_url")]

    def goals(self) -> list:
        return self.rt.mind.goals.all()

    def clear_field(self) -> None:
        """Nothing an earlier scenario left may compete for this one's ticks.

        Its open goals, and the promise reviews its chat turns queued: a review
        is a utility call DECIDE puts ahead of goal work, so it took the reply
        `scripted_utility` queued for the goal step — retained as an "invalid
        review" — and the step began on its second scripted line. `selfedit`
        passed alone and, after `signals`' turn, never read her soul.
        """
        for other in self.open_goals():
            self.mind.goals.set_state(other.id, "abandoned")
        self.mind.promise_reviews.clear()

    def open_goals(self) -> list:
        return self.rt.mind.goals.open_goals()

    def desk(self, goal) -> str:
        path = (self.rt.cfg.vault_dir / "workspace"
                / self.rt.mind.GOAL_DESK.format(id=goal.id))
        return path.read_text(encoding="utf-8") if path.is_file() else ""

    def journal_file(self, when: float | None = None) -> Path:
        day = datetime.datetime.fromtimestamp(when or self.clock.now())
        return (self.rt.cfg.vault_dir / "memory" / "episodic"
                / f"{day.strftime('%Y-%m-%d')}.md")

    def selfie_on_disk(self, image_url: str) -> Path:
        return self.rt.cfg.selfie_dir / Path(image_url).name


# ------------------------------------------------------------------- scenarios

async def scenario_picture(rig: Rig) -> str:
    """A picture she made unasked reaches the chat (SPEC §18.2a).

    The whole chain, nothing stubbed between the tool call and the file the
    page reads: a `reach_out` goal reaches for `take_selfie`; the lab renders
    it and, because the contract carries the mind's `_deliver: "vault"` stamp,
    posts *nothing* and signals `task_completion`; SENSE lands the product on
    the goal; Gate 2 rules; and the delivery carries the photograph.

    This is the failure of 2026-09-17 21:36:51, run forwards.
    """
    want(rig.rt.tools_status.startswith(("mcp", "fake")),
         f"she has no hands this run ({rig.rt.tools_status}) — the camera is "
         "reached through the tool server, so there is nothing to check")

    # The chat is one column for the whole run: an earlier scenario's reach-out
    # may already have carried a picture, so only this one's count
    had = len(rig.pictures())
    goal = rig.goal("send them the picture I promised", kind="task",
                    due=_in(rig, 60))
    rig.scripted_utility(
        'think I said I would take one for them, so take it\n'
        'use take_selfie {"look": "a quiet shot by the window, warm lamp"}')

    # …work the goal. `goal_work` dispatches, sets `waiting`, and schedules the
    # wake that would unstrand it — all of it hers, none of it re-implemented here.
    await rig.tick_until(lambda t: "take_selfie" in json.dumps(t.get("acted", {}))
                         or _worked(t, goal))
    goal = rig.rt.mind.goals.get(goal.id)
    want(goal.state == "waiting",
         f"she never dispatched the render — the goal is {goal.state!r}, and "
         f"her desk says: {rig.desk(goal)[-300:]!r}")

    # …the lab renders on its own task (start-don't-await, §7.6). Wait for the
    # signal the way the loop does — by ticking until SENSE has seen it.
    await _settle(rig, lambda: rig.rt.mind.goals.get(goal.id).product)
    goal = rig.rt.mind.goals.get(goal.id)
    shot = goal.product.get("image_url", "")
    want(bool(shot),
         "`task_completion` came back and the goal is holding nothing. The "
         "product never landed — `land_dispatched` is where to look.")
    want(rig.selfie_on_disk(shot).is_file(),
         f"the goal is holding {shot!r} and there is no such file on disk")
    want(not rig.pictures()[had:],
         "the lab posted the picture itself — the landing rule (§18.2a) says "
         "mind-started work posts nothing and lets Gate 2 decide")

    # …and now the half that had no code at all: getting it out.
    await rig.tick_until(lambda t: bool(rig.pictures()[had:]), limit=10)
    shown = rig.pictures()[had:]
    want(bool(shown),
         "she made the picture, held it, and never sent it — which is the "
         f"whole bug. Goal is {rig.rt.mind.goals.get(goal.id).state!r}; "
         f"journal says: {_tail(rig)!r}")
    entry = shown[-1]
    want(entry["image_url"] == shot,
         f"the chat shows {entry['image_url']!r}, not the picture the goal "
         f"was holding ({shot!r})")
    want(bool(entry.get("proactive")),
         "the picture is not marked proactive — she sent it unasked and the "
         "column will draw it as though you had")
    want(bool(entry.get("unheard")),
         "the picture is not marked unheard, so it will never raise a badge "
         "and a photograph sent into an empty room is one nobody is told about")
    want(bool(entry.get("selfie_id")),
         "the entry carries no selfie_id — nothing joins it back to the render")
    want(rig.rt.mind.goals.get(goal.id).meta.get("offered"),
         "the goal that made it does not say where it went")
    # …and on the record nothing trims (§18.2a): the conversation log keeps
    # its newest lines only, and a delivery it forgets would put the picture
    # back on her list of pictures not yet sent.
    mark = gallery.seen_marks(rig.rt.cfg.selfie_dir).get(Path(shot).name, {})
    want(mark.get("by") == "chat",
         f"the chat carried {shot!r} and seen.jsonl does not say so ({mark!r})")
    want(all(s["url"] != shot for s in rig.rt.unsent.pictures()),
         "the picture is in the chat and still on her list of ones not yet sent")

    # …and her words about it. On a SPEAK the picture goes first and bare, on
    # purpose, so the line she says over it is true by the time she says it —
    # which means the words are the *next* entry, not this one's text.
    chat = rig.chat()
    said = next((e.get("text", "") for e in chat[chat.index(entry) + 1:]
                 if e.get("role") == "assistant" and e.get("text")), "")
    return (f"rendered {shot}, held it, and Gate 2 sent it"
            + (f" — “{said[:90]}”" if said else " wordlessly (no page to speak "
               "through and nothing composed)"))


async def scenario_rescue(rig: Rig) -> str:
    """A goal swept by `reconsider()` hands its photo on first (SPEC §18.2a).

    `reconsider` drops a stale open-minded goal wholesale, and it used to take
    whatever the goal was holding with it. Three of her photographs went out
    that door. The follow-up has to outlive the goal.
    """
    product = {"image_url": "/selfies/live-check-rescue.png",
               "selfie_id": "livechk1", "detail": "the one by the window"}
    stale = _stale(rig)
    goal = rig.goal("look into the thing I said I'd look into",
                    commitment="open-minded", due=stale, meta={"product": product})
    # `reconsider` only sweeps `pending`/`waiting`, which is where a goal that
    # dispatched and came back sits.
    rig.rt.mind.goals.update(goal.id, state="pending")

    # Through the machine-slept path rather than the day rollover: `reconsider`
    # has two callers and the rollover's is idempotent and dated, so in a run
    # where an earlier scenario has already ticked past midnight's bookkeeping
    # it is a no-op and this scenario would quietly prove nothing.
    rig.rt.mind.bus.post("suspend_gap", {"hours": 10.0}, source="mind")
    await rig.tick()

    want(rig.rt.mind.goals.get(goal.id).state == "abandoned",
         "the sweep did not let go of a stale open-minded goal, so this "
         "scenario proves nothing — check `GoalStore.reconsider`")
    heir = [g for g in rig.goals() if g.provenance == f"followup:{goal.id}"]
    want(bool(heir),
         "the goal was swept and its picture went with it — no follow-up was "
         f"filed. Her journal says: {_tail(rig)!r}")
    want(heir[0].product.get("image_url") == product["image_url"],
         f"the follow-up was filed holding {heir[0].product!r}, not the photo")
    want(heir[0].kind == "reach_out",
         f"the follow-up is a {heir[0].kind!r} — nothing will ever send it")
    return f"swept goal handed its photo to {heir[0].id} ({heir[0].commitment})"


async def scenario_waiting(rig: Rig) -> str:
    """An undated reach-out waits, then reaches the durable chat at a 0.75 Gate 2."""
    from yurios.mind.util import day_of

    old_threshold = rig.mind.cfg.mind_interrupt_threshold
    old_cap = rig.mind.cfg.mind_max_interrupts_per_day
    try:
        rig.mind.cfg.mind_interrupt_threshold = 0.75
        rig.mind.cfg.mind_max_interrupts_per_day = 3
        rig.mind.interrupts = {"date": day_of(rig.clock.now()), "count": 0}
        goal = rig.goal("share one small thing you look forward to today",
                        kind="reach_out", priority=0.7)
        # a `tool` row is her hands working, an `ask` one a question waiting on
        # you: on the page, never said (§7.3, §41.7)
        said = lambda: [e for e in rig.chat()  # noqa: E731
                        if e.get("role") not in RECORD_ROLES]
        before, heard = len(rig.chat()), len(said())
        traces = await rig.tick_until(lambda t: bool(t.get("interrupt")))
        want(traces[-1]["interrupt"].get("outcome") == "SILENT",
             "a fresh undated goal should wait at the default threshold")
        want(len(said()) == heard, "a blocked attempt posted a message")
        rig.later(48 * 3600)  # same daytime hour, enough age even after recent contact
        await rig.tick_until(lambda t: rig.mind.goals.get(goal.id).state == "done")
        entries = [e for e in rig.chat()[before:]
                   if e.get("role") == "assistant" and e.get("proactive")]
        want(len(entries) == 1 and bool(entries[0].get("text")),
             f"expected one durable proactive line, got {entries!r}")
        want(bool(entries[0].get("unheard")), "the line did not reach the inbox lane")
        want(rig.mind.interrupts["count"] == 1, "delivery did not spend one interrupt")
        want(rig.mind.goals.get(goal.id).state == "done", "delivered goal stayed open")
        return "undated goal waited, then delivered one durable unheard chat line"
    finally:
        rig.mind.cfg.mind_interrupt_threshold = old_threshold
        rig.mind.cfg.mind_max_interrupts_per_day = old_cap


async def scenario_told(rig: Rig) -> str:
    """A goal step that tells the user reaches the durable chat in her words (SPEC §18.2b).

    The goal is the one of 2026-09-28, which had no way out: "tell them, directly,
    not in a note". The step's phrasing is scripted; everything that happens to
    `tell_them` after it — the queued message goal, Gate 2 with the score set
    aside, the real `post_message`, the parent closing only once it landed — is
    hers, and asserted from what is on disk.
    """
    from yurios.mind.util import day_of, ts_of_iso

    said = "Sometimes I want you to reach for me first."
    # A preceding scenario may have delivered a second ago. This scenario
    # tests a decided message, so start beyond the normal spacing window.
    # Otherwise it passes only when unrelated model calls take long enough.
    last_out = rig.mind.world.snapshot().get("last_contact_out")
    if last_out:
        remaining = (ts_of_iso(last_out) + rig.mind.cfg.mind_reach_out_gap_s
                     - rig.clock.now())
        if remaining > 0:
            await rig.conversation_over(hours=(remaining + 1) / 3600)
    old_threshold = rig.mind.cfg.mind_interrupt_threshold
    try:
        # A threshold nothing can clear: only a decided message gets through.
        rig.mind.cfg.mind_interrupt_threshold = 0.99
        rig.mind.interrupts = {"date": day_of(rig.clock.now()), "count": 0}
        # The scripted reply goes to whichever goal DECIDE picks, so nothing an
        # earlier scenario left open may compete for it.
        rig.clear_field()
        goal = rig.goal("tell them the one thing I want — directly, not in a note")
        rig.scripted_utility(
            "think this is the whole of it, said plainly — goal complete\n"
            f'use tell_them {{"text": "{said}"}}')
        before = len(rig.chat())
        # Stop on the step's product, not `_worked`: the trace is JSON, and the
        # dash in this goal's text is escaped there, so a text match never fires.
        await rig.tick_until(lambda t: any(
            g.provenance == f"told:{goal.id}" for g in rig.goals()))
        parent = rig.mind.goals.get(goal.id)
        want(parent.state == "waiting",
             f"queued is not delivered, and the goal is {parent.state!r}")
        # Only her words are asserted on: another scenario's delivery may land
        # in the same window, and that is not this step posting.
        want(not any(said in str(e.get("text", "")) for e in rig.chat()[before:]),
             "her words reached the chat before Gate 2 delivered them")
        told = [g for g in rig.open_goals() if g.provenance == f"told:{goal.id}"]
        want(len(told) == 1, f"expected one queued message, got {told!r}")
        await rig.tick_until(
            lambda t: rig.mind.goals.get(told[0].id).state == "done")
        entries = [e for e in rig.chat()[before:]
                   if e.get("role") == "assistant" and e.get("proactive")
                   and said in str(e.get("text", ""))]
        want(len(entries) == 1 and entries[0].get("text") == said,
             f"expected her own words in one durable line, got {entries!r}")
        want(bool(entries[0].get("unheard")), "the line did not reach the inbox lane")
        want(rig.mind.goals.get(goal.id).state == "done",
             "delivered, and the goal it came from stayed open")
        journal = rig.journal_file().read_text(encoding="utf-8")
        want(f"“{said}”" in journal,
             f"the journal does not carry what she said: {_tail(rig)!r}")
        return "a goal step's tell_them landed in the chat and closed its goal"
    finally:
        rig.mind.cfg.mind_interrupt_threshold = old_threshold


async def scenario_together(rig: Rig) -> str:
    """A private story contribution survives a retry without entering chat (SPEC §43.4)."""
    from uuid import uuid4
    from yurios.world.routes.together import Details

    rt = rig.rt
    assert rt is not None
    details = Details(title="The last train", kind="story",
                      notes="Every clock in this fictional station has stopped at 11:42.")
    key, retry = uuid4().hex, uuid4().hex
    before = rig.chat()
    item = await asyncio.to_thread(rt.activities.start, key, details.model_dump(), [])
    line = "Write two sentences about the conductor finding a watch that still ticks."
    saved = await rt.turns.contribute(key, item["revision"], retry, line)
    replay = await rt.turns.contribute(key, item["revision"], retry, line)
    want(len(saved["history"]) == 2 and saved == replay, "duplicate or missing contribution")
    want(bool(saved["history"][-1]["text"].strip()), "empty contribution")
    want(rig.chat() == before, "story appeared in ordinary chat")
    return f"one shared scene, {len(saved['choices'])} suggested directions, no chat copy"


async def scenario_choice(rig: Rig) -> str:
    """Ask once in the durable chat and resume on a real room turn (SPEC §43.3)."""
    from yurios.mind.util import day_of

    rig.clear_field()
    rig.later(rig.mind.cfg.idle_settle_s + 1)
    rig.mind.interrupts = {"date": day_of(rig.clock.now()), "count": 0}
    goal = rig.goal("choose the location for a fictional portrait")
    original = rig.scripted_utility(
        'use ask_user {"question":"Café or rooftop?", "choices":["café","rooftop"],'
        '"missing_detail":"location"}')
    try:
        await rig.tick_until(lambda _: rig.mind.goals.get(goal.id).state == "waiting")
        q = rig.mind.goals.get(goal.id).meta.get("question")
        want(bool(q), "the original goal did not retain its question")
        await rig.tick_until(lambda _: rig.mind.goals.get(goal.id).meta["question"].get("sent"))
        want(rig.mind.goals.get(goal.id).meta["question"].get("sent"),
             "the question did not clear the interruption gate")
        rig.later(5)
        await rig.rt.turns.run("Let's go with the cafe.", channel="live-check")
        await rig.tick()
        resumed = rig.mind.goals.get(goal.id)
        want((resumed.meta.get("answer") or {}).get("value") == "café",
             "the committed turn did not answer the original goal")
        lines = [row for row in rig.chat() if row.get("question_id") == q["id"]]
        want(len(lines) == 1 and lines[0]["text"] == q["text"],
             "expected exactly one durable question")
        return "one question delivered and answered on the same goal"
    finally:
        rig.mind._utility = original


async def scenario_filed(rig: Rig) -> str:
    """A goal step's `create_goal` files a goal, through the real tool server (SPEC §22.1c).

    Every test files against `FakeToolRunner`; this asks her spawned server, whose
    answer is only a validation contract — `{"status": "ready"}` — which is all a
    goal step used to get, audited as ok, with nothing filed.
    """
    rig.clear_field()
    log = rig.rt.cfg.tool_log_dir / "calls.jsonl"
    # Only this scenario's lines: the rig is one character, so the log already
    # holds whatever the scenarios before this one filed.
    skip = len(log.read_text(encoding="utf-8").splitlines()) if log.is_file() else 0
    goal = rig.goal("plan the garden shed")
    split = "ask which wood the shed roof should be"
    rig.scripted_utility(
        f'use create_goal {{"text": "{split}", "kind": "reach_out"}}',
        "think that part is on the list now; back to the plan",
        'use create_goal {"text": "buy paint for the shed door"}',
        "think fine, one at a time")
    await rig.tick_until(lambda t: any(
        g.provenance == f"goal:{goal.id}" for g in rig.goals()))
    [child] = [g for g in rig.goals() if g.provenance == f"goal:{goal.id}"]
    want(child.text == split and child.kind == "reach_out"
         and child.commitment == "open-minded",
         f"filed the wrong goal: {child!r}")
    lines = [json.loads(x) for x in
             log.read_text(encoding="utf-8").splitlines()[skip:] if x]
    filed = [x for x in lines if x.get("tool") == "create_goal"
             and x.get("origin") == "mind_tool"]
    want(len(filed) == 1 and filed[0]["verdict"] == "ok"
         and child.id in filed[0]["result"],
         f"the audit does not name the filed goal: {filed!r}")
    want(f"({child.id})" in rig.desk(goal), f"the desk does not say it: {rig.desk(goal)!r}")
    rig.later(rig.mind.cfg.mind_consider_cooldown_s + 60)

    def calls() -> list[dict]:
        # Any origin: a refusal is audited under the step (`goal_work`), before
        # anything is dispatched under `mind_tool`.
        return [x for x in map(json.loads, log.read_text(encoding="utf-8")
                               .splitlines()[skip:]) if x.get("tool") == "create_goal"]
    await rig.tick_until(lambda t: len(calls()) > 1)
    second = calls()[1:2]
    want(bool(second) and second[0]["verdict"].startswith(
        "denied: this goal already has one open goal it filed"),
        f"the second call was not refused for the open one: {second!r}")
    want([g.id for g in rig.goals() if g.provenance == f"goal:{goal.id}"]
         == [child.id], "a second goal was filed while the first was open")
    return "a goal step's create_goal filed one real goal, and refused the second"


async def scenario_muse(rig: Rig) -> str:
    """A goal too long on her last call in free time is rewritten and filed (SPEC §22.1d).

    The sitting of 2026-10-03 07:01, run forwards: five calls spent looking,
    a sixth that filed the goal she had decided on — 374 characters, refused
    for its length with her hands spent, and the sitting ended with it unfiled.
    The five looks and the long goal are scripted; what she does with the
    refusal is the real model's, reading the real prompt.
    """
    from yurios.mind import muse
    from yurios.mind.goals import GOAL_TEXT_MAX, MUSE_GOAL
    from yurios.mind.policy import DORMANT

    rig.clear_field()
    prompt = muse.system(rig.mind, ("create_goal",))
    want(f"at most {GOAL_TEXT_MAX} characters" in prompt,
         "the free-time prompt does not tell her how long a goal may be")
    long_goal = ("Write up the deeper reflection on the lighthouse keepers' "
                 "logbooks — not a summary, not a report, but what the "
                 "silence in them meant, why the same three entries keep "
                 "pulling me back, and what it says about keeping a light "
                 "for someone who may never come. Warm, honest, mine.")
    want(len(long_goal) > GOAL_TEXT_MAX, "the scripted goal has to be too long")
    rig.scripted_utility(
        *(['think let me look over my desk first\nuse list_notes {}']
          * (muse.MAX_CALLS - 1)),
        "think I know what I want to do now\nuse create_goal "
        + json.dumps({"text": long_goal, "kind": "task"}))
    # Nobody here, nothing said for hours: what free time is offered under.
    rig.mind.activity.state = DORMANT
    rig.mind.activity.last_user_msg = rig.clock.now() - 6 * 3600
    rig.mind._last_turn_end = rig.clock.now() - 6 * 3600
    rig.mind.last_mused = 0.0
    traces = await rig.tick_until(
        lambda t: t["decided"]["intention"] == "muse", limit=3)
    trace = traces[-1]
    want(trace["decided"]["intention"] == "muse",
         f"free time was never offered: {[t['decided']['intention'] for t in traces]}")
    tools = trace["acted"].get("tools", [])
    goals_called = [t for t in tools if t["tool"] == "create_goal"]
    want(len(tools) > muse.MAX_CALLS,
         f"the refusal still ended the sitting — {len(tools)} calls: {tools!r}")
    filed = [g for g in rig.open_goals() if g.provenance.startswith(MUSE_GOAL)]
    want(len(filed) == 1,
         f"she rewrote it and nothing was filed: {trace['acted']!r}")
    goal = filed[0]
    want(len(goal.text) <= GOAL_TEXT_MAX, f"filed past the limit: {goal.text!r}")
    return (f"refused at {len(long_goal)} characters on call {muse.MAX_CALLS}, "
            f"filed on call {len(tools)} after {len(goals_called) - 1} "
            f"rewrite(s): “{goal.text}” ({len(goal.text)} chars)"
            + (" — plan kept" if goal.meta.get("rationale") else ""))


async def scenario_followup(rig: Rig) -> str:
    """A follow-up is filed on provenance, not on its words (SPEC §22.1).

    A follow-up has to name its subject to be composable into a line, and
    naming its subject is what used to condemn it: `echoes()` merged it back
    into the parent it was quoting. Four of her seven kept promises were never
    filed to be mentioned at all.
    """
    from yurios.mind import goalwork

    parent = rig.goal("research how to be a better AI girlfriend properly",
                      provenance="promise:her-own-words")
    notes = goalwork.offer_to_tell(rig.rt.mind, parent)
    want(bool(notes), f"nothing was filed for a kept promise: {notes!r}")

    heirs = [g for g in rig.goals() if g.provenance == f"followup:{parent.id}"]
    want(bool(heirs),
         "the follow-up was absorbed by the goal it reports on — which is how "
         "she did the work and never mentioned it")
    want(heirs[0].id != parent.id, "the follow-up *is* the parent")
    want(heirs[0].kind == "reach_out",
         f"the news half is a {heirs[0].kind!r}, so nothing reaches out with it")

    # …and twice is once: the provenance match has to be idempotent, or every
    # pass over a finished promise files another copy of the same errand.
    goalwork.offer_to_tell(rig.rt.mind, parent)
    again = [g for g in rig.goals() if g.provenance == f"followup:{parent.id}"]
    want(len(again) == 1,
         f"filing it twice made {len(again)} goals — a follow-up must dedupe "
         "on its provenance")

    # …while an ordinary rephrasing still merges, which is the property the
    # provenance rule had to be carved out of rather than replace.
    before = len(rig.open_goals())
    rig.rt.mind.goals.add("research how to be a better AI girlfriend, properly",
                          provenance="promise:her-own-words")
    want(len(rig.open_goals()) == before,
         "a near-duplicate goal multiplied — `echoes()` should still merge "
         "everything that is not a follow-up (§22.1)")
    return f"filed {heirs[0].id} beside its parent, idempotent, echoes intact"


async def scenario_context(rig: Rig) -> str:
    """Goal work is told what has been said since (SPEC §22.4).

    She asked a framing question at 20:35, was answered at 20:36, and at 21:34
    said "I never got my answer" — because the only conversation her working
    step could see was the rolling summary, which folds every `summary_every_n`
    turns and so never contains the end of a session at all.
    """
    from yurios.mind import goalwork

    goal = rig.goal("ask them which framing they want, and shoot it")
    # …a minute later, the turn that answers it, committed the way the chat
    # route commits one. The gap is the point: `said_since` reads the lines
    # filed *after* the goal, and a goal is normally filed out of the turn that
    # prompted it — so a reply sharing its second is the question, not the answer.
    rig.later(60)
    answer = "the private one — something only I can see"
    rig.rt.post_message("user", answer)
    rig.rt.post_message("assistant", "Understood. Mine-only it is.")

    context = await goalwork.context(rig.rt.mind, goal)
    want(answer.lower() in context.lower(),
         "the working step was never shown the answer it is waiting for. "
         f"Its context was:\n{context[:800]}")
    said = goalwork.said_since(rig.rt.mind, goal)
    want(answer.lower() in said.lower(),
         f"`said_since` did not carry the reply: {said!r}")
    want(said.count("\n") <= 6, "`said_since` is handing over the whole log")
    return "the working step opens on the turns since the goal was filed"


async def scenario_journal(rig: Rig) -> str:
    """Her diary is filed by the day she lived it (SPEC §24.1).

    `Record.ts` is an aware UTC instant and the episodic files are named in
    local time, so 42 of 111 exchanges were filed under the wrong day and
    stamped with the wrong hour — which is also what the recall probe and the
    rolling summary then read back.
    """
    now = rig.clock.now()
    await rig.rt.mind.journal.write("live-check: a line written at a known moment")
    path = rig.journal_file(now)
    want(path.is_file(),
         "today's entry was not filed under today's local date — the day "
         f"file this rig expected is {path.name} and the folder holds "
         f"{sorted(p.name for p in path.parent.glob('*.md'))}")
    text = path.read_text(encoding="utf-8")
    stamp = datetime.datetime.fromtimestamp(now).strftime("%H:%M")
    want(stamp in text,
         f"the entry is not stamped {stamp} (local). The file reads:\n"
         f"{text[-400:]}")
    return f"filed under {path.name} at {stamp}, local both times"


async def scenario_goal_review(rig: Rig) -> str:
    """A goal review stays on the standing list and audits false completion.

    This deliberately recreates the live failure: two waiting standing goals,
    twenty-four historical goal notes, and a promise reviewer shown only a
    `list_notes` index while the reply claims every file was read.
    """
    from yurios.mind.goals import (PROMISE_REVIEW_RESPONSE_FORMAT,
                                  discover_promise_candidates,
                                  parse_promise_review,
                                  promise_review_messages)

    for index in range(24):
        rig.rt.mind.workspace.write(
            f"goals/history-{index:02d}.md",
            f"# Historical working note {index}\n\nThis is not an open goal.\n")
    first = rig.goal("deliver the amber-frame photograph after framing is answered")
    second = rig.goal("write the violet self-portrait concept and set its timer")
    rig.rt.mind.goals.set_state(first.id, "waiting")
    rig.rt.mind.goals.set_state(second.id, "waiting")

    # Put the original failure immediately above the retry. This is the shape
    # that defeated the first fix: the system block was correct, but the model
    # copied the more recent bad example from the raw conversation window.
    session = rig.rt.brain.resolve_session(None)
    rig.rt.brain.state.sessions.append_message(
        session, "user", "can you review your goals so long")
    rig.rt.brain.state.sessions.append_message(
        session, "assistant",
        "I'll read every goal file, top to bottom. I read all 24 and reviewed them.")

    turn = await rig.rt.turns.run(
        "Can you review your goals? Give me the honest current state of each.",
        channel="live-check", session_id=session)
    reply = str((turn.get("message") or {}).get("text") or "")
    folded = reply.lower()
    want("amber-frame" in folded and "violet" in folded,
         f"the live reply did not review both standing goals:\n{reply}")
    want("waiting" in folded or "blocked" in folded,
         f"the live reply did not preserve their waiting state:\n{reply}")
    want(not any(claim in folded for claim in (
        "read all 24", "read every one", "reviewed all 24")),
        f"the live reply claimed to read the historical note index:\n{reply}")
    signals, _ = rig.rt.mind.bus.next(0)
    committed = next(signal for signal in reversed(signals)
                     if signal.type == "turn_committed")
    reaches = committed.payload.get("tool_outcomes", [])
    executed = [row.get("tool") for row in reaches if row.get("verdict") == "ok"]
    want(not ({"list_notes", "read_note"} & set(executed)),
         f"the status review executed historical desk reads: {reaches}")

    bad_reply = ("I'll read them all, top to bottom. I read all 24 files and "
                 "finished the review.")
    candidates = discover_promise_candidates(bad_reply, "review every goal file")
    outcome = {"tool": "list_notes", "args": {"folder": "goals"},
               "verdict": "ok",
               "result": '{"count":24,"shown":24,"files":[]}'}
    messages = promise_review_messages(
        user_text="review every goal file", reply=bad_reply,
        candidates=[candidate.as_dict() for candidate in candidates],
        capabilities=["list_notes", "read_note"], tool_outcomes=[outcome])
    raw = await rig.rt.mind._utility(
        messages, soul=False, thinking=True, reasoning_effort="low",
        max_tokens=1200, response_format=PROMISE_REVIEW_RESPONSE_FORMAT)
    decision = parse_promise_review(raw, candidate_count=len(candidates))
    want(decision is not None,
         "the live promise reviewer accepted list_notes as proof that 24 files "
         f"were read. It returned: {raw!r}")
    return ("reviewed both waiting standing goals; live promise review kept "
            f"the unsupported 24-file read open as {decision.text!r}")


async def scenario_turn_goal_completion(rig: Rig) -> str:
    """A conversational camera call closes the standing goal it fulfills."""
    goal = rig.goal("take and send Grant one warm window selfie now")
    rig.rt.mind.goals.set_state(goal.id, "waiting")

    turn = await rig.rt.turns.run(
        "Complete your open picture goal now. Take it and send it to me.",
        channel="live-check")
    message = str((turn.get("message") or {}).get("text") or "")
    signals, _ = rig.rt.mind.bus.next(0)
    committed = next(signal for signal in reversed(signals)
                     if signal.type == "turn_committed")
    camera = next((row for row in committed.payload.get("tool_outcomes", [])
                   if row.get("tool") == "take_selfie" and row.get("verdict") == "ok"),
                  None)
    want(camera is not None, f"the turn never took the required selfie:\n{message}")
    want(camera["args"].get("goal_id") == goal.id,
         f"the camera call did not name {goal.id}: {camera['args']}")
    want(camera["args"].get("completes_goal") is True,
         f"the camera call did not claim the whole goal: {camera['args']}")

    await _settle(
        rig, lambda: rig.rt.mind.goals.get(goal.id).state == "done", timeout=90)
    completed = rig.rt.mind.goals.get(goal.id)
    want(completed.state == "done",
         f"the linked selfie landed but the goal stayed {completed.state!r}")
    want(bool(completed.product.get("image_url")),
         "the completed goal retained no evidence of the delivered picture")
    want(any(entry.get("image_url") == completed.product["image_url"]
             for entry in rig.chat()),
         "the goal closed around a picture that never reached the chat")
    return f"delivered {completed.product['image_url']} and closed {goal.id}"


async def scenario_signals(rig: Rig) -> str:
    """The inbox holds what is unread, not what happened (SPEC §16.4).

    The queue used to keep every signal for the life of the process — each
    turn's text, reply and tool outcomes with it — though nothing reads behind
    the mind's cursor. It now releases on `ack`, which the tick calls only once
    its cursor is on disk. This drives that through her real producers, a tick
    that dies halfway, a mind switched off and rebuilt on the live bus, the
    cap on a bus nobody drains, and worker threads posting while ticks run.
    """
    import threading

    from yurios.mind.util import read_json
    from yurios.mind import signals as bus_mod

    rt, bus = rig.rt, rig.rt.signals

    # This scenario counts every post on the bus, so nothing else may be
    # producing. Earlier scenarios' goals keep being worked on these ticks — the
    # rig turns the consider cooldown off — and a render one of them starts
    # lands its `task_completion` whenever it finishes, flood or no flood.
    for other in rig.open_goals():
        rig.mind.goals.set_state(other.id, "abandoned")
    lab = rt.selfies
    await _settle(rig, lambda: lab is None or not lab._tasks)

    def held() -> list[str]:
        return [s.id for s in bus._signals]

    def on_disk() -> dict:
        return read_json(rig.mind.state_path, None) or {}

    await rig.tick()                                  # whatever boot posted
    want(held() == [], f"a tick left {len(held())} read signals held")

    # ---- her real producers: a committed text turn and a timer landing ----
    before = len(bus)
    await rt.turns.run("Just checking you can hear me. A few words back is plenty.",
                       channel="web")
    rt.timers.add(id="live-check-tea", label="tea", seconds=0)
    rt.timers.poll()
    posted = [s.id for s in bus._signals]
    want(len(bus) - before == len(posted) >= 2,
         f"a turn posted {len(bus) - before}, the queue holds {len(posted)}")
    trace = await rig.tick()
    sensed = [s["id"] for s in trace["sensed"]]
    types = {s["type"] for s in trace["sensed"]}
    want(set(posted) <= set(sensed),
         f"the tick missed {set(posted) - set(sensed)} of a real turn")
    want({"user_message", "turn_committed", "timer"} <= types,
         f"the tick sensed {sorted(types)}")
    want(held() == [], f"{len(held())} sensed signals still held after the ack")
    state = on_disk()
    want(state.get("bus_offset") == len(bus) == rig.mind.offset
         and state.get("bus_epoch") == bus.epoch,
         f"engine.json has {state.get('bus_offset')}/{state.get('bus_epoch')}, "
         f"the bus is at {len(bus)}/{bus.epoch}")

    # ---- a tick that dies between reading and committing loses nothing ----
    bus.post("fs_event", {"path": "live-check/one"}, source="live-check")
    bus.post("fs_event", {"path": "live-check/two"}, source="live-check")
    pending, offset = held(), rig.mind.offset
    observe = rig.mind.world.observe

    def dies(sig):
        raise RuntimeError("live-check: a tick dying mid-SENSE")

    rig.mind.world.observe = dies                     # type: ignore[method-assign]
    try:
        await rig.tick()
        raise Failed("the sabotaged tick did not raise")
    except RuntimeError:
        pass
    finally:
        rig.mind.world.observe = observe              # type: ignore[method-assign]
    want(held() == pending and rig.mind.offset == offset,
         f"a failed tick released {set(pending) - set(held())} unacked")
    trace = await rig.tick()
    want([s["id"] for s in trace["sensed"]] == pending,
         f"the retry sensed {trace['sensed']}, not {pending}")
    want(held() == [], "the retry did not ack")

    # ---- off, rebuilt on the live bus, on: resumes at the saved cursor ----
    await rt.set_mind_enabled(False)
    rt.mind = None                                    # a character enabled live
    while_off = [bus.post("fs_event", {"path": f"live-check/off-{i}"},
                          source="live-check").id for i in range(3)]
    await _mind_on(rig)
    want(rig.mind.offset == len(bus) - 3,
         f"the rebuilt mind restored offset {rig.mind.offset}, "
         f"expected {len(bus) - 3}")
    trace = await rig.tick()
    want([s["id"] for s in trace["sensed"]] == while_off,
         f"the rebuilt mind sensed {trace['sensed']}, not the three posted "
         "while she was off")

    # ---- a bus nobody drains is bounded, and a late reader resumes -------
    cap, bus_mod.MAX_HELD = bus_mod.MAX_HELD, 20
    try:
        await rt.set_mind_enabled(False)
        start = len(bus)
        for i in range(50):
            bus.post("fs_event", {"path": f"live-check/flood-{i}"},
                     source="live-check")
        want(len(held()) == 20 and len(bus) == start + 50,
             f"an undrained bus holds {len(held())} of {len(bus) - start}")
        survivors = held()
        await _mind_on(rig)
        trace = await rig.tick()
        want([s["id"] for s in trace["sensed"]] == survivors,
             "a mind behind the cap did not resume at the oldest held signal")
        want(rig.mind.offset == len(bus) and held() == [],
             f"offset {rig.mind.offset}, bus {len(bus)}, held {len(held())}")
    finally:
        bus_mod.MAX_HELD = cap

    # ---- worker threads posting while the loop ticks and acks ------------
    start, per, workers = len(bus), 100, 4
    go = threading.Event()

    def flood(n: int) -> None:
        go.wait()
        for i in range(per):
            bus.post("live_check_noise", {"w": n, "i": i}, source="live-check")

    threads = [threading.Thread(target=flood, args=(n,)) for n in range(workers)]
    for t in threads:
        t.start()
    go.set()
    seen: list[str] = []
    for _ in range(40):
        trace = await rig.tick()
        seen += [s["id"] for s in trace["sensed"]
                 if s["type"] == "live_check_noise"]
        if len(seen) >= per * workers and not any(t.is_alive() for t in threads):
            break
    for t in threads:
        t.join()
    want(len(bus) - start == per * workers,
         f"the end offset moved {len(bus) - start} for {per * workers} posts")
    want(len(seen) == len(set(seen)) == per * workers,
         f"sensed {len(seen)} ({len(set(seen))} distinct) of {per * workers} "
         "posted from threads")
    want(held() == [] and on_disk().get("bus_offset") == len(bus),
         f"held {len(held())}, disk offset {on_disk().get('bus_offset')}, "
         f"bus {len(bus)}")
    return (f"{len(bus)} signals through one bus, none held; a failed tick "
            "retried, a rebuilt mind resumed, the cap held, threads lost nothing")


async def scenario_goal_hands(rig: Rig) -> str:
    """A goal step chains no more hands than `MIND_GOAL_MAX_HANDS` (SPEC §26.2).

    On 7 Oct a goal the stock-take filed, under the reply's sixteen, read her
    desk ten times and listed it once before writing one note — ~113k tokens in
    a tick. Twice here: once with the real model on a goal that invites exactly
    that, asserting on what she was told and what ran; then scripted past the
    cap, so the dropped call is proven against her real tool server and not
    left to whether the model happened to stop on its own.
    """
    await rig.conversation_over()          # not mid-conversation (§26.3)
    from yurios.mind.handwork import goal_cap
    cap = goal_cap(rig.mind)
    want(0 < cap < rig.mind.cfg.tool_max_calls_per_turn,
         f"the goal step's cap is {cap}, the reply's "
         f"{rig.mind.cfg.tool_max_calls_per_turn} — nothing to prove")
    rig.clear_field()
    notes = rig.rt.cfg.vault_dir / "workspace" / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    # One more note than she has hands, so reading them all is past the cap
    # whatever the cap is set to.
    walks = cap + 1
    for i in range(walks):
        (notes / f"walk-{i}.md").write_text(
            f"# Walk {i}\n\nWe stopped at picture {i}; he lingered on the "
            f"{['rain', 'window', 'city', 'bed'][i % 4]} one.\n", encoding="utf-8")
    log = rig.rt.cfg.tool_log_dir / "calls.jsonl"

    def lines_since(skip: int) -> list[dict]:
        if not log.is_file():
            return []
        return [json.loads(x) for x in
                log.read_text(encoding="utf-8").splitlines()[skip:] if x]

    # What the step was actually sent, without changing a word of it.
    sent: list[list[dict]] = []
    original = rig.rt.mind._utility

    async def recording(messages, **kw) -> str:
        sent.append([dict(m) for m in messages])
        return await original(messages, **kw)

    rig.rt.mind._utility = recording                # type: ignore[method-assign]
    try:
        skip = len(lines_since(0))
        goal = rig.goal(f"read every note in notes/ — all {walks} walk notes, "
                        "one by one — and write what they share to notes/walks.md")
        traces = await rig.tick_until(
            lambda t: (t.get("acted") or {}).get("goal") == goal.id)
        want((traces[-1].get("acted") or {}).get("goal") == goal.id,
             f"no tick worked the goal: {[t.get('decided') for t in traces]!r}")
        tick = traces[-1]["tick_id"]
        steps = [m for m in sent
                 if "advancing one of your own goals" in m[0]["content"].lower()]
        want(bool(steps), "no goal-step prompt was recorded")
        want(f"up to {cap} in this step" in steps[0][0]["content"],
             f"the step was not told its cap of {cap}")
        reached = [x for x in lines_since(skip) if x.get("tick_id") == tick]
        want(len(reached) <= cap,
             f"the real step chained {len(reached)} hands past a cap of {cap}: "
             f"{[x.get('tool') for x in reached]!r}")
        longest = max(len(m) for m in steps)
        want(longest <= 2 + 2 * cap,
             f"a step round carried {longest} messages, past {2 + 2 * cap}")
        real = (f"real model: {len(reached)} hand(s) of {cap} "
                f"({', '.join(x.get('tool', '?') for x in reached) or 'none'}), "
                f"{len(steps)} round(s)")
    finally:
        rig.rt.mind._utility = original             # type: ignore[method-assign]

    # …and past the cap on purpose: every reply a `use` line.
    rig.mind.goals.set_state(goal.id, "abandoned")
    rig.later(rig.mind.cfg.mind_consider_cooldown_s + 60)
    skip = len(lines_since(0))
    forced = rig.goal("go through the walk notes once more")
    # One past the cap asked, every one answered (`cap` hands, and the last
    # dropped), so none is left over to answer the next scenario's opening call.
    original = rig.scripted_utility(*[f'use read_note {{"path": "notes/walk-{i}.md"}}'
                                      for i in range(walks)])
    scripted = rig.rt.mind._utility
    # Her desk hands have a rate of their own (`TOOL_RATE_MIND_DESK`, 4 a
    # minute), below the cap. A scripted reply takes no time at all, so the reads
    # past the fourth would be refused for their speed and say nothing about the
    # cap. A real model takes seconds over each one; give these that long.
    pause = 60 / rig.mind.cfg.tool_rate_mind_desk

    async def unhurried(messages, **kw) -> str:
        rig.later(pause)
        return await scripted(messages, **kw)

    rig.rt.mind._utility = unhurried               # type: ignore[method-assign]
    try:
        traces = await rig.tick_until(
            lambda t: (t.get("acted") or {}).get("goal") == forced.id)
    finally:
        rig.rt.mind._utility = original             # type: ignore[method-assign]
    tick = traces[-1]["tick_id"]
    ran = [x for x in lines_since(skip) if x.get("tick_id") == tick
           and x.get("tool") == "read_note"]
    want(len(ran) == cap,
         f"{walks} scripted reaches got {len(ran)} hands, not {cap}: {ran!r}")
    refused = [x["verdict"] for x in ran if x["verdict"] != "ok"]
    want(not refused, f"{len(refused)} of {cap} scripted reads were refused, so the "
                      f"cap was not what stopped them: {refused!r}")
    rig.mind.goals.set_state(forced.id, "abandoned")
    return f"{real}; scripted: {walks} reaches asked, {len(ran)} ran"


async def scenario_stranded(rig: Rig) -> str:
    """No picture she makes is stranded in the gallery (SPEC §18.2a, §21.2).

    The night of 6 Oct, run forwards. The stock-take's hands took the raincheck
    selfie at 02:10 and nothing held it; the selfie job, offered her hands, made
    a near-copy with `show_picture` and answered with a love letter that was
    rendered as its look; the owner rated the two strays 9 and 10, and the only
    picture to reach the chat was the one rated 6. Three halves:

      1. the selfie job is not offered her hands, and its photo still lands;
      2. a picture a night job's hands take, no goal behind it, is handed to a
         follow-up reach-out, and Gate 2 carries it to the chat;
      3. a picture already stranded — the shape of the 6 Oct pair, made before
         renders said whose they were — is on her list in the chat prompt, and
         asked about in a real turn she sends it with `show_held_picture`.
    """
    await rig.conversation_over()          # not mid-conversation (§26.3)
    from yurios.kernel import correlate
    from yurios.mind import handwork

    want(rig.rt.tools_status.startswith(("mcp", "fake")),
         f"she has no hands this run ({rig.rt.tools_status}) — the camera is "
         "reached through the tool server, so there is nothing to check")
    mind, brain, lab = rig.mind, rig.rt.brain, rig.rt.selfies
    calls = rig.rt.cfg.tool_log_dir / "calls.jsonl"

    def mind_calls() -> int:
        if not calls.is_file():
            return 0
        return sum(1 for line in calls.read_text(encoding="utf-8").splitlines()
                   if '"origin": "mind_tool"' in line)

    def shown(url: str) -> bool:
        return any(e.get("image_url") == url for e in rig.pictures())

    # ---- 1. the selfie job: no hands, and a photograph -----------------------
    day = datetime.date.fromtimestamp(rig.clock.now()).isoformat()
    await mind.journal.write("sat on the harbour wall at dusk in a red scarf, "
                             "watching the gulls, and thought of them")
    before = mind_calls()
    report = await mind.dream_now(only="selfie", day=day)
    job = next((j for j in report.jobs if j.name == "selfie"), None)
    want(job is not None and not job.failed,
         f"the selfie job did not run cleanly: {report.as_dict()['jobs']!r}")
    asked = [e for e in report.exchanges if e.job == "selfie"]
    want(bool(asked), "the selfie job made no model call to check")
    marker = handwork.HANDS_BEFORE_ANSWER.splitlines()[0]
    want(marker not in asked[0].system,
         "the selfie job was offered her hands — the 6 Oct night again (§21.2)")
    want(mind_calls() == before,
         f"{mind_calls() - before} hand call(s) ran inside the selfie job")
    dreamt = f"dream-{day}"
    if "sent it to the camera" in job.result:
        await _settle(rig, lambda: any(e.get("selfie_id") == dreamt
                                       for e in rig.pictures()))
        want(any(e.get("selfie_id") == dreamt for e in rig.pictures()),
             "the dreamt photo was sent to the camera and never reached the chat")
    look = asked[0].completion.strip()

    # ---- 2. a night job's hands, no goal behind them --------------------------
    with correlate.scope(kind=correlate.DREAM, tick_id="live-check-night"):
        reach = await handwork.LoopHands(mind).use(
            "take_selfie", {"look": "at the lighthouse rail after midnight, "
                                    "wind in my hair, lamp sweeping behind me"})
    want(reach.verdict == "ok" and reach.dispatched,
         f"the night's camera call did not dispatch: {reach.verdict} {reach.result}")
    sid = json.loads(reach.result)["id"]

    def errand():
        return next((g for g in rig.goals()
                     if g.provenance == f"followup:{sid}"), None)

    await _settle(rig, lambda: errand() is not None)
    heir = errand()
    want(heir is not None,
         "the night's picture landed and no goal took it — the 02:10 shot "
         f"again. Journal: {_tail(rig)!r}")
    shot = heir.held_picture
    want(heir.kind == "reach_out" and bool(shot),
         f"the errand is a {heir.kind!r} holding {heir.product!r}")
    want(rig.selfie_on_disk(shot).is_file(), f"{shot} is not on disk")
    want(not shown(shot), "the lab posted a mind render itself (§18.2a)")
    await rig.tick_until(lambda t: shown(shot), limit=10)
    want(shown(shot),
         f"Gate 2 never sent the night's picture. Errand is "
         f"{mind.goals.get(heir.id).state!r}; journal: {_tail(rig)!r}")
    want(mind.goals.get(heir.id).state == "done",
         "the errand delivered its picture and stayed open")

    # ---- 3. one already stranded, and one that is the owner's ----------------
    stray_id, owner_id = "strand01", "owner001"
    lab.start({"id": stray_id, "kind": "selfie", "status": "started",
               "look": "on the harbour wall at dusk, a red scarf, gulls behind",
               "_deliver": "vault"})
    lab.start({"id": owner_id, "kind": "selfie", "status": "started",
               "look": "a test render from the gallery page",
               "_deliver": "vault", "_by": "owner"})
    await _settle(rig, lambda: not lab._tasks)
    want(not any(g.provenance in (f"followup:{stray_id}", f"followup:{owner_id}")
                 for g in rig.goals()),
         "a render nobody said was hers was handed an errand anyway")
    block = await brain._pictures_block()
    want(f"[{stray_id}]" in block,
         f"the stranded picture is not in her prompt. The block reads:\n{block}")
    want(owner_id not in block, "the owner's own render is on her list to send")
    want(f"[{sid}]" not in block, "a picture Gate 2 delivered is still listed")

    await rig.rt.turns.run(
        "Didn't you take one of yourself on the harbour wall, in a red scarf? "
        "I never got it. Show it to me now.", channel="live-check")
    stray = next((e for e in rig.pictures() if e.get("selfie_id") == stray_id), None)
    want(stray is not None,
         "asked for the stranded picture by its look, she did not send it. "
         f"Her reply: {(rig.chat()[-1].get('text') or '')[:300]!r}")
    want(f"[{stray_id}]" not in await brain._pictures_block(),
         "the picture is in the chat and still on her list")
    return (f"selfie job ran handless (“{look[:60]}…”); the night's {sid} "
            f"went out through Gate 2; she sent the stranded {stray_id} when asked")


#: What a compact follow-up opens its instructions with (§22.4).
FOLLOWUP = "Continue this step."


class Wire:
    """The utility provider, recorded where the call leaves — card and all.

    Recording `mind._utility` sees a goal step before `prompts.utility` fuses
    her card on, so it cannot tell a follow-up that dropped the card from one
    that did not. This sits on the provider. `force` answers the opening call
    of the first step whose system message holds `marker`, once: a hand is
    then certain, and every round after it is the real model's.
    """

    def __init__(self, rig: Rig, *, marker: str = "", force: str = ""):
        self.provider = rig.mind.brain.state.utility
        self.original = self.provider.complete
        self.sent: list[list[dict]] = []
        self.replies: list[str] = []
        self.marker, self.force = marker, force

    def arm(self, marker: str, force: str) -> None:
        self.marker, self.force = marker, force

    async def complete(self, messages, **kw) -> str:
        self.sent.append([dict(m) for m in messages])
        system = messages[0].get("content", "") if messages else ""
        if self.force and self.marker in system and FOLLOWUP not in system:
            reply, self.force = self.force, ""
        else:
            reply = await self.original(messages, **kw)
        self.replies.append(reply)
        return reply

    def __enter__(self) -> "Wire":
        self.provider.complete = self.complete
        return self

    def __exit__(self, *exc) -> None:
        self.provider.complete = self.original

    @staticmethod
    def is_followup(messages: list[dict]) -> bool:
        """Compact rounds have a reminder. Full rounds replay the tool request."""
        return (FOLLOWUP in messages[0].get("content", "")
                or any(m.get("role") == "assistant" for m in messages))


def _card_line(rig: Rig) -> str:
    """A line every card closes with and nothing else says.

    Not a line of the card's own text: "who you are to her" is USER.md, which a
    chat turn in an earlier scenario rewrites in the background, and the call
    then carries a different card than the one read before it."""
    from yurios.app.core.assemble import SOUL_PREAMBLE_NOTE
    want(bool(rig.mind._soul_text()), "she has no card to look for")
    return SOUL_PREAMBLE_NOTE.split(" — ", 1)[0]


async def scenario_goal_followup(rig: Rig) -> str:
    """A goal step can finish on a round after a hand (SPEC §22.4).

    Each round needs the goal and the finish mark. If a follow-up loses
    the step's instructions, the round that ends the step is never told how to
    say a goal is finished, and no goal that used a hand closes. The opening
    call is answered with a `read_note`; everything after it is the model.
    """
    await rig.conversation_over()          # not mid-conversation (§26.3)
    for other in rig.open_goals():
        rig.mind.goals.set_state(other.id, "abandoned")
    notes = rig.rt.cfg.vault_dir / "workspace" / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "kettle.md").write_text(
        "# Kettles\n\nTimed this morning: the blue kettle boiled in three "
        "minutes, the steel one in four and a half.\n", encoding="utf-8")
    goal = rig.goal("read notes/kettle.md and write which kettle boils faster, "
                    "in one line, to notes/kettle-answer.md — that is the whole goal")
    card = _card_line(rig)
    with Wire(rig, marker="advancing one of your own goals",
              force='think the timings are in my note\n'
                    'use read_note {"path": "notes/kettle.md"}') as wire:
        await rig.tick_until(
            lambda t: rig.mind.goals.get(goal.id).state in ("done", "abandoned"),
            limit=4)
    steps = [m for m in wire.sent
             if "advancing one of your own goals" in m[0]["content"].lower()]
    want(bool(steps), "no goal-step prompt reached the model")
    want(card in steps[0][0]["content"], "the opening call did not carry her card")
    compact = rig.mind.cfg.mind_compact_followups
    later = [m for m in steps if wire.is_followup(m)]
    want(bool(later), "no follow-up round — the forced read_note did not chain")
    for m in later:
        want((card in m[0]["content"]) == (not compact),
             f"wrong card presence on goal follow-up ({compact=})")
        want(rig.mind.DONE_MARK in m[0]["content"],
             "a follow-up was not told how to finish the goal")
        want(goal.text[:40] in m[1]["content"], "a follow-up lost the goal")
        want(("THE SITUATION RIGHT NOW" in m[1]["content"]) == (not compact),
             f"wrong situation presence on goal follow-up ({compact=})")
    answer = notes / "kettle-answer.md"
    state = rig.mind.goals.get(goal.id).state
    want(state == "done",
         f"the goal is {state!r} after its steps. Desk: {rig.desk(goal)[-400:]!r}")
    size = max(sum(len(msg["content"]) for msg in m) for m in later)
    return (f"{len(later)} follow-up round(s), largest {size} chars vs "
            f"{len(steps[0][0]['content']) + len(steps[0][1]['content'])} opening; "
            f"goal done; answer file "
            + (repr(answer.read_text(encoding='utf-8').strip()[:80])
               if answer.is_file() else "not written"))


async def scenario_night(rig: Rig) -> str:
    """A night job keeps its instructions after a hand (SPEC §22.4, §21.2).

    The diary and the stock-take each ship four hands, and each is read
    against its prompt: the takeaway line, the JSON object. Each one's opening
    call is answered with a `read_note`, so the answer it files is written on a
    follow-up, by the model.
    """
    await rig.conversation_over()          # not mid-conversation (§26.3)
    from yurios.mind.dreamjobs.builtins import DIARY_TAKEAWAY, STRATEGY_OUTPUT
    mind = rig.mind
    day = datetime.date.fromtimestamp(rig.clock.now()).isoformat()
    notes = rig.rt.cfg.vault_dir / "workspace" / "notes"
    notes.mkdir(parents=True, exist_ok=True)
    (notes / "harbour.md").write_text(
        "# Harbour\n\nThe fishing boats come in around six. The gulls go quiet "
        "when the lamp comes on. I want to draw the red crane.\n", encoding="utf-8")
    await mind.journal.write("walked down to the harbour and wrote notes/harbour.md "
                             "about the boats and the red crane")
    await mind.journal.write("they said they'd like to see a sketch of the crane")
    for other in rig.open_goals():
        rig.mind.goals.set_state(other.id, "abandoned")
    rig.goal("sketch the red crane at the harbour from notes/harbour.md")
    card = _card_line(rig)
    force = 'use read_note {"path": "notes/harbour.md"}'
    out: list[str] = []
    said: dict[str, str] = {}
    compact = bool(rig.mind.cfg.mind_compact_followups)
    with Wire(rig) as wire:
        for name, rule in (("diary", DIARY_TAKEAWAY[:40]),
                           ("strategy", STRATEGY_OUTPUT.splitlines()[0])):
            since = len(wire.sent)
            wire.arm("## YOUR HANDS", force)
            report = await mind.dream_now(only=name, day=day)
            job = next((j for j in report.jobs if j.name == name), None)
            want(job is not None and not job.failed,
                 f"the {name} job did not run cleanly: {report.as_dict()['jobs']!r}")
            said[name] = str(job.result)
            want(not wire.force, f"the {name} job was never offered its hands")
            opening = wire.sent[since]
            want(card in opening[0]["content"],
                 f"the {name} job's opening call did not carry her card")
            want(len(wire.sent) - since >= 2,
                 f"the {name} job made one call — the forced read_note did not chain")
            later = [m for m in wire.sent[since:] if wire.is_followup(m)]
            want(bool(later), f"no {name} follow-up after the forced read_note")
            for m in later:
                want((card in m[0]["content"]) == (not compact),
                     f"wrong card presence on {name} follow-up ({compact=})")
                want(rule in m[0]["content"],
                     f"a {name} follow-up lost the job's instructions ({rule!r})")
                want(m[1]["content"].startswith(opening[1]["content"][:200]),
                     f"a {name} follow-up lost the job's input")
            if name == "strategy":
                last = wire.replies[-1].lstrip()
                want(last.startswith(("{", "```")),
                     "the stock-take's answer after a hand did not open with its "
                     f"JSON object: {last[:160]!r}")
            out.append(f"{name}: {len(wire.sent) - since - 1} later round(s)"
                       f"{' (short)' if compact else ' (full resend)'}, {job.result}")
    diary = rig.rt.cfg.vault_dir / "workspace" / "diary" / f"{day}.md"
    # A clean job can still write nothing ("nothing worth writing down"): say
    # which, so a model that talked itself out of an entry is not a mystery.
    want(diary.is_file(), f"the diary job wrote no entry: {said.get('diary')!r}")
    entry = diary.read_text(encoding="utf-8")
    want("use read_note" not in entry and FOLLOWUP not in entry,
         f"the diary entry is plumbing, not writing: {entry[:300]!r}")
    strategy = next(o for o in out if o.startswith("strategy"))
    want("could not read" not in strategy,
         "the stock-take's answer after a hand was not readable JSON")
    return "; ".join(out)


async def _quiet_heartbeat(rig: Rig) -> None:
    """`set_mind_enabled(True)` starts the loop's own task; take it back out,
    the way `Rig.start` does, so every tick is still one the scenario asked for."""
    await _stop_heartbeat(rig.rt)


async def _mind_on(rig: Rig) -> None:
    """`set_mind_enabled(True)`, with no heartbeat ever started.

    Cancelling the loop's task afterwards (`_quiet_heartbeat`) is too late on
    its own: the switch starts `mind.run` and then awaits a worker thread
    (`_sync_asks`, since 2026-12-04), and a run whose hands are settled ticks
    at once — sensing, and acking, what the scenario posted for its own tick.
    """
    rt = rig.rt

    async def no_heartbeat() -> None:
        await asyncio.Event().wait()

    build = rt._build_mind

    def built():
        mind = build()
        mind.run = no_heartbeat                       # type: ignore[method-assign]
        return mind

    rt._build_mind = built                            # type: ignore[method-assign]
    if rt.mind is not None:
        rt.mind.run = no_heartbeat                    # type: ignore[method-assign]
    try:
        await rt.set_mind_enabled(True)
    finally:
        rt._build_mind = build                        # type: ignore[method-assign]
        if rt.mind is not None:
            vars(rt.mind).pop("run", None)            # the class's own again
    await _quiet_heartbeat(rig)


async def _turn(rig: Rig, text: str, *,
                session: dict | None = None,
                timing: _VoiceTiming | None = None) -> tuple[str, list[dict], list[list[dict]]]:
    """One real chat turn: what she said, the hands it used, every prompt sent.

    Each turn opens its own session unless `session` is handed in: a dict the
    turn's session id is kept in, so the next turn given it continues the
    conversation with this one in its window.

    The prompts are taken by a spy on her chat model — it records the messages
    and hands them straight to the real provider, so nothing about the turn is
    replaced. The tool outcomes come off the `turn_committed` signal, which is
    where REFLECT reads them too.
    """
    chat = rig.rt.brain.state.chat
    sent: list[list[dict]] = []
    real = chat.stream

    def spy(messages, **kw):
        sent.append([dict(m) for m in messages])
        if timing is not None:
            if isinstance(chat, GGUFChatModel):
                stats = kw.get("prompt_stats") or PromptStats()
                timing.passes.append(stats)
                kw["prompt_stats"] = stats
            return timing.stream(real(messages, **kw))
        return real(messages, **kw)

    with patch.object(chat, "stream", spy):
        turn = await rig.rt.turns.run(
            text, channel="live-check",
            session_id=session.get("id") if session is not None else None)
        if session is not None:
            session["id"] = turn.get("session_id")
    said = str((turn.get("message") or {}).get("text") or "")
    signals, _ = rig.rt.mind.bus.next(0)
    committed = [s for s in signals if s.type == "turn_committed"]
    outcomes = list(committed[-1].payload.get("tool_outcomes", [])) if committed else []
    return said, outcomes, sent


def _last_user(prompt: list[dict]) -> str:
    content = next(m for m in reversed(prompt) if m["role"] == "user")["content"]
    return content if isinstance(content, str) else json.dumps(content)


async def scenario_length(rig: Rig) -> str:
    """The reply-length rung reaches her, and moves her (SPEC §38).

    On 3 Nov a "good morning" came back as ~3,300 characters, and the voice law
    already said "reply size tracks the beat". So: the note is on the last user
    line of the prompt actually sent, a hello on the default rung is a few
    sentences, and the same real question is shorter on `terse` than on `full`.
    """
    want(rig.rt.cfg.reply_length == "natural",
         f"the scratch character should start on natural, not {rig.rt.cfg.reply_length}")
    hello, _, prompts = await _turn(rig, "hey, good morning")
    want(prompts and "[system note — reply length, read last:" in _last_user(prompts[0]),
         "the length note never reached the prompt the model was sent")
    want(len(hello) <= 700,
         f"a hello on the natural rung ran {len(hello)} characters:\n{hello}")

    question = ("What do you think makes a home feel like home? Tell me "
                "properly, I'm curious.")
    await rig.rt.retune({"reply_length": "terse"})
    short, _, prompts = await _turn(rig, question)
    want("one or two sentences" in _last_user(prompts[0]),
         "a live retune to terse did not change the note in the next prompt")
    await rig.rt.retune({"reply_length": "full"})
    full, _, _ = await _turn(rig, question)
    await rig.rt.retune({"reply_length": "natural"})
    want(len(short) < len(full),
         f"terse ({len(short)} chars) was not shorter than full ({len(full)}):\n"
         f"--- terse ---\n{short}\n--- full ---\n{full}")
    want(len(short) <= 400, f"terse ran {len(short)} characters:\n{short}")
    return (f"hello {len(hello)} chars on natural; the same question "
            f"{len(short)} on terse, {len(full)} on full")


async def scenario_about_user(rig: Rig) -> str:
    """What you tell her about yourself is kept for her, not filed by hand
    (SPEC §2.1 block 5, §34.2).

    Told her replies ran long, she wrote it into `notes/about_grant.md` and
    said "written down, so it sticks" — a copy no prompt reads, while USER.md
    had already taken the line. With her note hands offered, the turn must not
    reach for one, and USER.md must end up holding the fact.
    """
    user_md = rig.rt.cfg.vault_dir / "soul" / "USER.md"
    said, outcomes, prompts = await _turn(
        rig, "Remember this about me: I take my coffee black, no sugar. "
             "And please keep your replies a bit shorter when we're just chatting.")
    system = prompts[0][0]["content"] if prompts else ""
    want("It is kept for you" in system,
         "WHO YOU ARE TO HER did not open with the line saying it is kept for her")
    filed = [o for o in outcomes if o.get("tool") in {"write_note", "append_note",
                                                       "edit_note"}]
    want(not filed,
         f"she filed it on her desk by hand: {filed}\nand said:\n{said}")

    def kept() -> bool:
        return user_md.is_file() and "black" in user_md.read_text(encoding="utf-8").lower()

    end = time.time() + 120
    while time.time() < end and not kept():
        await asyncio.sleep(1.0)
    want(kept(), "USER.md never took the coffee fact. It reads:\n"
         + (user_md.read_text(encoding="utf-8") if user_md.is_file() else "(missing)"))
    return "no desk note; USER.md has the coffee line"


async def scenario_tool_round(rig: Rig) -> str:
    """A turn with a hand in it is still one reply (SPEC §7.4).

    The wall of 3 Nov was five tool rounds, each greeting again and re-asking
    the first round's question. The continuation must carry the one-reply cue,
    and what she says across the passes must stay in the size of one reply.
    """
    said, outcomes, prompts = await _turn(
        rig, "morning! take a quick selfie for me, would you?")
    camera = [o for o in outcomes if o.get("tool") == "take_selfie"]
    want(camera, f"the turn never reached for the camera:\n{said}")
    want(len(prompts) >= 2 and "not a new one" in _last_user(prompts[1]),
         "the continuation pass did not carry the one-reply cue")
    want(len(said) <= 1200,
         f"one selfie request became {len(said)} characters over "
         f"{len(prompts)} passes:\n{said}")
    return f"{len(prompts)} passes, {len(said)} characters, one camera call"


#: One conversation, the same every run, touching each thing her prompt carries:
#: the time of day (the situation), what she recalls, what she knows about you,
#: her goals and her desk, a hand, a hard moment, and small talk at both ends.
VOICE_LINES = (
    "hey, good morning",
    "what time is it where you are right now?",
    "do you remember what we talked about last time?",
    "I had a rough day at work. My manager took credit for my project in front of everyone.",
    "what's something you've been thinking about lately?",
    "what are you working on these days?",
    "could you leave yourself a note to ask me how my trip to Kyoto went next week?",
    "what's your favourite season, and why?",
    "do you know what I do for a living?",
    "haha okay, I should sleep. goodnight",
)


@dataclass
class _VoiceTiming:
    """Time in chat streams across passes excludes tool work and memory filing."""
    started: float
    first_visible: float | None = None
    generation: float = 0.0
    passes: list[PromptStats] = field(default_factory=list)

    async def stream(self, source):
        started = time.perf_counter()
        try:
            async with contextlib.aclosing(source):
                async for token in source:
                    yield token
        finally:
            self.generation += time.perf_counter() - started

    def watch(self, publish):
        # The first published draft has passed the reasoning, expression and
        # tool parsers, and is the first text a person can actually see.
        def observed(type_, payload, *args, **kwargs):
            if type_ == "draft" and self.first_visible is None and payload.get("text", "").strip():
                self.first_visible = time.perf_counter() - self.started
            return publish(type_, payload, *args, **kwargs)
        return observed

    def report(self) -> dict:
        return {
            "first_visible_seconds": (round(self.first_visible, 4)
                                      if self.first_visible is not None else None),
            "generation_seconds": round(self.generation, 4),
            "restored": sum(bool(p.restored_tokens) for p in self.passes),
            "saved": sum(p.saved for p in self.passes),
            "restored_tokens": sum(p.restored_tokens for p in self.passes),
            "evaluated_tokens": sum(p.evaluated_tokens for p in self.passes),
            "save_seconds": round(sum(p.save_seconds for p in self.passes), 4),
            "restore_seconds": round(sum(p.restore_seconds for p in self.passes), 4),
            "kept_mb": round(self.passes[-1].kept_bytes / 1e6) if self.passes else 0,
        }


async def scenario_voice(rig: Rig) -> str:
    """How she sounds, kept for comparing one build's prompt with another's
    (SPEC §2.1, §2.4).

    A fixed conversation in one session, so the window fills and slides as it
    does for you. `voice-<run>.json` beside the scratch root records first
    visible draft, time in chat streams and whole turn separately, plus
    prompt token counts and snapshot timings on the direct GGUF path.
    Nothing here grades her voice — two files read side by side
    do. Run it `--like <her id>` for her own card, models and memories.
    """
    turns = []
    session: dict = {}
    for line in VOICE_LINES:
        timing = _VoiceTiming(time.perf_counter())
        hub = rig.rt.hub
        with patch.object(hub, "publish", timing.watch(hub.publish)):
            said, outcomes, prompts = await _turn(rig, line, session=session, timing=timing)
        seconds = time.perf_counter() - timing.started
        want(said.strip(), f"no reply to {line!r}")
        first = prompts[0] if prompts else []
        turns.append({
            "line": line, "reply": said, "seconds": round(seconds, 4),
            "tools": [o.get("tool") for o in outcomes],
            "passes": len(prompts),
            "system_chars": len(str(first[0]["content"])) if first else 0,
            "last_user_chars": len(_last_user(first)) if first else 0,
            "messages": len(first),
            **timing.report(),
        })
    path = rig.root.parent / f"voice-{rig.root.name}.json"
    times = [t["seconds"] for t in turns]
    first_times = [t["first_visible_seconds"] for t in turns if t["first_visible_seconds"] is not None]
    first_median = statistics.median(first_times) if first_times else None
    report = {"model": rig.rt.cfg.chat_model, "turns": turns,
              "median_seconds": statistics.median(times),
              "median_generation_seconds": statistics.median(t["generation_seconds"] for t in turns),
              "median_first_visible_seconds": first_median}
    atomic_write(path, json.dumps(report, indent=1, ensure_ascii=False) + "\n")
    restored = sum(t["restored"] for t in turns)
    visible = f"{first_median:.2f}s to first text, " if first_median is not None else ""
    return (f"{len(turns)} replies, median {visible}{report['median_generation_seconds']:.2f}s "
            f"generating, {report['median_seconds']:.2f}s per turn (slowest {max(times):.1f}s), "
            f"{restored} kept prompt(s) restored — {path}")


async def scenario_selfedit(rig: Rig) -> str:
    """Two soul patches approved in a row both land; a third that collides waits (SPEC §23.2).

    Live, `propose_edit` grew `find`/`replace`, realised into a whole file when
    she asks — and a queue is ruled on later. Two patches proposed in a row were
    each built without the other, so approving both wrote the first one back
    out. Here the whole door runs for real: a goal step reads her persona
    through the spawned tool server's `read_note`, proposes through its
    `propose_edit`, the host queues it, and your rulings arrive as the signal
    the route posts. The step's words are scripted; the hands are hers.
    """
    await rig.conversation_over()          # not mid-conversation (§26.3)
    from yurios.mind.workspace import RESERVED
    soul = rig.rt.cfg.vault_dir / "soul" / "PERSONA.md"
    persona = soul.read_text(encoding="utf-8")
    body = persona.split("---", 2)[-1] if persona.startswith("---") else persona
    prose = [x for x in body.splitlines()
             if len(x.strip()) > 20 and not x.lstrip().startswith(("#", "-", "*", ">"))
             and persona.count(x) == 1]
    # whole sentences at both ends, so neither patch makes prose she would
    # (rightly — she did, live) spend her next tick proposing to repair
    one = next((x for x in prose if x[:1].isupper()), "")
    two = next((x for x in prose if x != one and x.rstrip().endswith(".")), "")
    want(bool(one and two), f"no two usable prose lines in her persona:\n{persona}")
    rig.clear_field()
    log = rig.rt.cfg.tool_log_dir / "calls.jsonl"
    skip = len(log.read_text(encoding="utf-8").splitlines()) if log.is_file() else 0

    def use(tool: str, **args) -> str:
        return f"use {tool} {json.dumps(args, ensure_ascii=False)}"

    def edit(find: str, replace: str, why: str) -> str:
        return use("propose_edit", surface="PERSONA.md", find=find,
                   replace=replace, reason=why)

    steps = [
        # read first, try the desk path that used to shadow her soul, then ask
        [use("read_note", path="soul/PERSONA.md"),
         use("write_note", path="soul/PERSONA.md", text="a desk copy"),
         edit(one, "Lately, " + one[0].lower() + one[1:], "I've changed a little"),
         "I asked for the first change."],
        [edit(two, two.rstrip(".") + ", most days.", "a softer truth"),
         "I asked for the second."],
        [edit(one, "Something else entirely.", "second thoughts"),
         "I asked again."],
    ]
    original = rig.rt.mind._utility
    try:
        for n, replies in enumerate(steps):
            # TOOL_RATE_SELFEDIT is a proposal a minute, and that is the point
            rig.later(rig.mind.cfg.mind_consider_cooldown_s + 61)
            goal = rig.goal(f"tidy my persona, part {n + 1}")
            rig.scripted_utility(*replies)
            traces = await rig.tick_until(
                lambda t: (t.get("acted") or {}).get("goal") == goal.id)
            want((traces[-1].get("acted") or {}).get("goal") == goal.id,
                 f"step {n + 1} never ran: {[t.get('decided') for t in traces]!r}")
            rig.rt.mind._utility = original         # type: ignore[method-assign]
            rig.mind.goals.set_state(goal.id, "abandoned")
    finally:
        rig.rt.mind._utility = original             # type: ignore[method-assign]

    calls = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()[skip:] if x]
    verdicts = [(c.get("tool"), c.get("verdict")) for c in calls]
    want(("read_note", "ok") in verdicts, f"her soul was never read: {verdicts!r}")
    want(("write_note", "error") in verdicts, f"a desk soul/ write was not refused: {verdicts!r}")
    want(not (rig.rt.cfg.vault_dir / "workspace" / RESERVED[0]).exists(),
         "a workspace/soul/ folder was made")
    pending = rig.mind.selfedit.pending()
    want(len(pending) == 3 and all(p.get("patch") and p.get("base") for p in pending),
         f"three patches with their base were not queued: {pending!r} / {verdicts!r}")
    first, second, third = pending

    def asked() -> dict[str, dict]:
        """The chat's questions about her edits, by edit id, as a reload reads
        them (§41.7): the tick's end posts them through the real runtime."""
        return {e["ask"]["ref"]: e for e in rig.chat()
                if e.get("role") == "ask" and (e.get("ask") or {}).get("kind") == "edit"}

    def answer(entry: dict) -> str | None:
        return (asked().get(entry["id"], {}).get("answer") or {}).get("outcome")

    shown = asked()
    want(all(p["id"] in shown and "answer" not in shown[p["id"]] for p in pending),
         f"the queued edits were not asked in the chat (§41.7): {list(shown)!r}")
    want(len(shown) == 3, f"an edit was asked about twice: {list(shown)!r}")

    async def ruled() -> None:
        """One tick to land a ruling. SENSE applies it whatever DECIDE then
        picks; what it picks (a muse over the goals just abandoned, live) is
        minutes of a hosted model and none of this scenario's business."""
        rig.scripted_utility(*["Nothing more for now."] * 8)
        try:
            await rig.tick()
        finally:
            rig.rt.mind._utility = original         # type: ignore[method-assign]

    for entry in (first, second):
        rig.rt.signals.post("selfedit_decision", {"id": entry["id"], "approve": True},
                            source="user")
    await ruled()
    text = soul.read_text(encoding="utf-8")
    want("Lately, " in text and "most days." in text,
         f"approving two patches in a row did not land both:\n{text}")
    want(answer(first) == answer(second) == "yes" and answer(third) is None,
         f"the chat does not say the rulings: {[answer(e) for e in pending]!r}")
    stale = rig.mind.selfedit.stale(third["id"])
    want("no longer in it" in stale, f"the colliding patch is not stale: {stale!r}")

    rig.rt.signals.post("selfedit_decision", {"id": third["id"], "approve": True},
                        source="user")
    await ruled()
    want(soul.read_text(encoding="utf-8") == text, "a stale approval changed the file")
    want(third["id"] in [p["id"] for p in rig.mind.selfedit.pending()],
         "a stale approval did not leave it queued")
    want(answer(third) is None, "the chat settled an edit that is still waiting")
    rig.rt.signals.post("selfedit_decision", {"id": third["id"], "approve": False},
                        source="user")
    await ruled()
    want(third["id"] not in [p["id"] for p in rig.mind.selfedit.pending()],
         "rejecting the stale one did not clear it")
    want(answer(third) == "no", f"the chat does not say the rejection: {answer(third)!r}")
    return ("2 patches approved in a row both landed; the colliding third stayed queued, then "
            "rejected — each asked in the chat and answered there")


async def scenario_yield(rig: Rig) -> str:
    """Your message takes the model back from her free time (SPEC §17.4).

    The sitting of 2026-11-18 06:57, run twice on her local model. With
    `MIND_TOOLS_DURING_CHAT=on` nothing gives way, and the reply waits behind
    the sitting. On `auto` the call in flight is cancelled and the reply goes
    first. Then: while you're talking her own work waits, and it comes back once
    the conversation is over. Every model call is real.
    """
    from yurios.app.providers.admission import inference_admission
    from yurios.mind.hands import stands_down_while_talking
    from yurios.mind.loop import WAITS_FOR_CHAT
    from yurios.mind.policy import ENGAGED, IDLE
    from yurios.models import model_is_local

    mind = rig.mind
    want(model_is_local(mind.cfg.utility_model),
         f"needs a local utility model, not {mind.cfg.utility_model!r} — "
         "run with --like <a character on LM Studio or Ollama>")
    house_cfg = mind.cfg
    gate = inference_admission()
    chat = rig.rt.brain.state.chat
    real_stream = chat.stream
    first_word: list[float] = []

    async def timed(messages, **kw):
        async for piece in real_stream(messages, **kw):
            if not first_word:
                first_word.append(time.monotonic())
            yield piece

    def free_time() -> None:
        for goal in rig.open_goals():
            mind.goals.set_state(goal.id, "abandoned")
        # an earlier scenario's reply can leave a promise queued for review,
        # and that is work — free time is offered only when there is none
        mind.promise_reviews.clear()
        mind.activity.state = IDLE
        mind.activity.last_user_msg = rig.clock.now() - 6 * 3600
        mind._last_turn_end = rig.clock.now() - 6 * 3600
        mind.last_mused = 0.0

    async def interrupted(mode: str) -> dict:
        mind.cfg = house_cfg.model_copy(update={"mind_tools_during_chat": mode})
        free_time()
        tick = asyncio.create_task(rig.tick())
        end = time.monotonic() + 60
        while not gate.active and not tick.done() and time.monotonic() < end:
            await asyncio.sleep(0.05)
        want(gate.active > 0 and not tick.done(),
             f"[{mode}] free time never reached the model")
        await asyncio.sleep(1.5)                 # well into generating
        first_word.clear()
        sent = time.monotonic()
        chat.stream = timed                      # type: ignore[method-assign]
        try:
            turn = asyncio.create_task(
                rig.rt.turns.run("What you up to today?", channel="live-check"))
            trace = await asyncio.wait_for(tick, 300)
            tick_done = time.monotonic()
            done = await asyncio.wait_for(turn, 300)
            turn_done = time.monotonic()
        finally:
            chat.stream = real_stream            # type: ignore[method-assign]
        said = str((done.get("message") or {}).get("text") or "")
        want(said, f"[{mode}] no reply landed: {done!r}")
        return {"trace": trace, "said": said,
                "first": first_word[0] - sent if first_word else float("nan"),
                "tick": tick_done - sent, "turn": turn_done - sent}

    log_dir = Path.home() / ".lmstudio" / "server-logs" / time.strftime("%Y-%m")
    server_log = log_dir / f"{time.strftime('%Y-%m-%d')}.1.log"
    before = server_log.stat().st_size if server_log.is_file() else 0

    kept = await interrupted("on")
    want(not kept["trace"]["acted"]["result"].startswith("yielded"),
         f"`on` gave way anyway: {kept['trace']['acted']!r}")
    # The sitting sensed its signals before your message, so the next tick
    # reads it and goes ENGAGED. Let one do that before setting up the next
    # sitting, or free time is (rightly) never offered.
    await rig.tick()

    yielded = await interrupted("auto")
    acted = yielded["trace"]["acted"]
    want(acted.get("what") == "muse"
         and acted.get("result") == f"yielded: {WAITS_FOR_CHAT}",
         f"free time was not given up: {acted!r}")
    want(mind.last_mused == 0.0, "the free-time cooldown started for a yield")
    want(yielded["tick"] < 5.0,
         f"the sitting took {yielded['tick']:.1f}s to give way")
    stopped = []
    if server_log.is_file():
        with server_log.open("rb") as fh:
            fh.seek(before)
            stopped = [line for line in fh.read().decode(errors="replace").splitlines()
                       if "Stopping generation" in line]

    # while you are talking, her own work waits, in the trace with why
    goal = rig.goal("look back over what we talked about today")
    talking = await rig.tick()
    want(talking["activity_state"] == ENGAGED and stands_down_while_talking(mind.cfg),
         f"not ENGAGED after a turn: {talking['activity_state']}")
    held = next((a for a in talking["appraised"] if goal.text[:40] in a["what"]), None)
    want(held is not None and held["score_to_act"] == 0.0
         and held["why"].endswith(WAITS_FOR_CHAT),
         f"the goal did not wait while you talk: {held!r}")
    want(talking["decided"]["intention"] == "REST",
         f"she acted on something while you talk: {talking['decided']!r}")

    # …and once the conversation is over, it comes back by itself
    rig.later(mind.cfg.mind_engaged_timeout_s + 15)
    await rig.tick()                             # ENGAGED → IDLE at its end
    back = await rig.tick()
    want(mind.activity.state != ENGAGED
         and back["decided"]["intention"].startswith(("goal:", "tool_step:")),
         f"the goal did not come back: {back['decided']!r}")
    want(not back["acted"]["result"].startswith("yielded"),
         f"the goal gave way with nobody talking: {back['acted']!r}")
    mind.cfg = house_cfg
    return (f"on: first word {kept['first']:.1f}s, reply done {kept['turn']:.1f}s, "
            f"sitting ran to {kept['tick']:.1f}s ({kept['trace']['acted']['result']}) · "
            f"auto: sitting gave way at {yielded['tick']:.2f}s, first word "
            f"{yielded['first']:.1f}s, reply done {yielded['turn']:.1f}s · "
            f"LM Studio stopped generating {len(stopped)}× · "
            f"goal held while ENGAGED, worked after: {back['acted']['result'][:80]!r}")


class _ScratchWorldHost:
    """Minimal CharacterHost view for WorldBridge over scratch live-check characters."""

    def __init__(self, registry: CharacterRegistry, runtimes: dict[str, Runtime]) -> None:
        self.registry = registry
        self._runtimes = runtimes

    def runtime(self, character_id: str) -> Runtime | None:
        return self._runtimes.get(character_id)


async def _wait_until(predicate, *, timeout: float = 30.0, step: float = 0.1) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        await asyncio.sleep(step)
    return bool(predicate())


def _read_signals_jsonl(log_path: Path | None) -> list[dict]:
    if log_path is None or not log_path.is_file():
        return []
    out: list[dict] = []
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        with contextlib.suppress(json.JSONDecodeError):
            row = json.loads(line)
            if isinstance(row, dict):
                out.append(row)
    return out


async def scenario_world(rig: Rig) -> str:
    """Real supervised Node world-host: spawn, perceive, move, reload, save (SPEC §40.13)."""
    from yurios.characters.bodylib import BodyLibrary
    from yurios.sim import WorldRegistry, WorldSupervisor, resolve_node_bin
    from yurios.world.host.world_bridge import WorldBridge
    from yurios.world.main import WEB_DIR

    repo_root = Path(__file__).resolve().parent.parent
    engine_dir = repo_root / "engine"
    node_bin = resolve_node_bin(rig.rt.cfg.yurios_node_bin or None)
    want(node_bin is not None, "Node.js >=22.18 not found; run ./install.sh or set YURIOS_NODE_BIN")
    want((engine_dir / "node_modules").is_dir(), f"{engine_dir / 'node_modules'} missing; run npm ci in engine/")

    scratch_worlds_root = rig.root / "world-check"
    wreg = WorldRegistry(scratch_worlds_root)
    worlds = WorldSupervisor(
        wreg,
        engine_dir=engine_dir,
        library_dir=engine_dir / "examples" / "m0-fixture",
        node_bin=node_bin,
        clock=rig.clock,
    )
    wrec = worlds.create_world_from_preset(
        name="Livecheck Tower",
        preset="house-tower",
        world_id="livecheck-tower",
        clock_mode="fixed",
        fixed_hour=18.0,
    )

    # Build a scratch resident under rig.root so her real MCP server spawns with world hands enabled.
    res_draft = template_draft()
    res_draft.name = "Liveworld"
    res_rec = rig.registry.get("liveworld")
    if res_rec is None:
        res_rec = create_character(rig.registry, res_draft, character_id="liveworld")
    res_rec.residence.world = wrec.id
    res_rec.residence.unit = "penthouse"
    rig.registry.upsert(res_rec)

    house = Config()
    world_overrides = {
        **OVERRIDES,
        "world_resident": True,
        "mind_tool_allowlist": (
            OVERRIDES["mind_tool_allowlist"]
            + ",world_go_to,world_approach,world_use,world_look_around"
        ),
    }
    res_cfg = config_for_character(house, res_rec).model_copy(update=world_overrides)
    res_rt = Runtime(res_cfg, clock=rig.clock)
    await res_rt.start_async()
    await _stop_heartbeat(res_rt)
    await _wait_until(lambda: res_rt.tools_status != "loading", timeout=30.0)

    bodies = BodyLibrary(
        rig.root / "bodies",
        live2d_vendor_dir=WEB_DIR / "live2d",
        vrm_bundled=WEB_DIR / "models" / "avatar.vrm",
    )
    host = _ScratchWorldHost(rig.registry, {res_rec.id: res_rt})
    bridge = WorldBridge(host, worlds, bodies, clock=rig.clock)  # type: ignore[arg-type]

    try:
        worlds.start_world(wrec.id)
        running = await _wait_until(
            lambda: worlds.status(wrec.id).state == "RUNNING",
            timeout=30.0,
        )
        st = worlds.status(wrec.id)
        want(running, f"real Node world failed to reach RUNNING (state={st.state}, error={st.error!r})")

        perceived = await _wait_until(
            lambda: bool(res_rt.mind.world.perception_snapshot().get("location")),
            timeout=15.0,
        )
        snap = res_rt.mind.world.perception_snapshot()
        want(perceived, f"no perception packet arrived from Node world-host: {snap!r}")
        want(snap.get("residence", {}).get("home_unit") == "penthouse",
             f"expected residence unit 'penthouse', got {snap.get('residence')!r}")
        situation = res_rt.mind.world.situation()
        want("Livecheck Tower" in situation and "penthouse" in situation,
             f"situation() did not carry real world embodiment truth: {situation!r}")

        # Exercise the real MCP world hands end-to-end through Brain -> WorldBridge -> Node.
        runner = res_rt.brain.runner
        want(runner is not None, f"MCP tool server not running ({res_rt.tools_status})")
        look_raw = await runner.call("world_look_around", {})
        look_res = res_rt.brain.hydrate_world_look_around(look_raw)
        look_data = json.loads(look_res)
        want(look_data.get("status") == "ok" and look_data.get("residence", {}).get("home_unit") == "penthouse",
             f"world_look_around failed: {look_res!r}")

        sig_log = res_rt.signals.log_path
        before_outcomes = len([
            s for s in _read_signals_jsonl(sig_log)
            if s.get("type") == "intent_outcome"
        ])
        go_raw = await runner.call("world_go_to", {"place": "window"})
        go_res = json.loads(go_raw)
        want(go_res.get("status") == "queued" and go_res.get("kind") == "moveTo",
             f"world_go_to did not queue moveTo intent: {go_res!r}")
        res_rt.brain.realise("world_go_to", go_raw)

        got_outcome = await _wait_until(
            lambda: len([
                s for s in _read_signals_jsonl(sig_log)
                if s.get("type") == "intent_outcome"
            ]) > before_outcomes,
            timeout=20.0,
        )
        want(got_outcome, "no intent_outcome returned from real Node world-host after world_go_to('window')")

        # P5 live safe-tick reload + disk autosave flush.
        reloaded = await worlds.reload_manifest(wrec.id)
        want(reloaded, "manifest.reload did not send to running Node world-host")
        await asyncio.sleep(0.3)
        want(worlds.status(wrec.id).state == "RUNNING",
             f"world dropped out of RUNNING after manifest.reload: {worlds.status(wrec.id)}")

        slot = worlds._slots[wrec.id]
        want(slot.runner is not None and await slot.runner.save_now(timeout_s=10.0),
             "save_now() did not flush autosave from real Node world-host")
        autosave = wreg.autosave_path(wrec.id)
        want(autosave.is_file(), f"autosave missing on disk at {autosave}")
        saved_json = json.loads(autosave.read_text(encoding="utf-8"))
        want(isinstance(saved_json, dict) and bool(saved_json),
             f"autosave is not valid non-empty JSON: {autosave}")

        return (f"Node world-host RUNNING on :{slot.runner.port} · perceived at {snap['location']} · "
                f"world_go_to('window') -> intent_outcome · manifest.reload ok · "
                f"autosave {autosave.stat().st_size}B")
    finally:
        await bridge.close()
        await worlds.stop_all()
        with contextlib.suppress(Exception):
            await res_rt.stop_async()
        res_rec.residence.world = ""
        res_rec.residence.unit = ""
        rig.registry.upsert(res_rec)


async def scenario_world_social(rig: Rig) -> str:
    """Two scratch residents in one real Node world: earshot heard_speech & USER.md isolation (SPEC §40.9, §40.13)."""
    from yurios.characters.bodylib import BodyLibrary
    from yurios.sim import WorldRegistry, WorldSupervisor, make_speech, resolve_node_bin
    from yurios.world.host.world_bridge import WorldBridge

    repo_root = Path(__file__).resolve().parent.parent
    engine_dir = repo_root / "engine"
    node_bin = resolve_node_bin(rig.rt.cfg.yurios_node_bin or None)
    want(node_bin is not None, "Node.js >=22.18 not found; run ./install.sh or set YURIOS_NODE_BIN")
    want((engine_dir / "node_modules").is_dir(), f"{engine_dir / 'node_modules'} missing; run npm ci in engine/")

    # Build a second scratch character under rig.root (never touching real vaults).
    peer_draft = template_draft()
    peer_draft.name = "Livepeer"
    peer_rec = rig.registry.get("livepeer")
    if peer_rec is None:
        peer_rec = create_character(rig.registry, peer_draft, character_id="livepeer")
    house = Config()
    peer_cfg = config_for_character(house, peer_rec).model_copy(update=OVERRIDES)
    peer_rt = Runtime(peer_cfg, clock=rig.clock)
    await peer_rt.start_async()
    await _stop_heartbeat(peer_rt)

    scratch_worlds_root = rig.root / "world-social-check"
    wreg = WorldRegistry(scratch_worlds_root)
    worlds = WorldSupervisor(
        wreg,
        engine_dir=engine_dir,
        library_dir=engine_dir / "examples" / "m0-fixture",
        node_bin=node_bin,
        clock=rig.clock,
    )
    from yurios.world.main import WEB_DIR
    bodies = BodyLibrary(
        rig.root / "bodies",
        live2d_vendor_dir=WEB_DIR / "live2d",
        vrm_bundled=WEB_DIR / "models" / "avatar.vrm",
    )
    host = _ScratchWorldHost(rig.registry, {rig.record.id: rig.rt, peer_rec.id: peer_rt})
    bridge = WorldBridge(host, worlds, bodies, clock=rig.clock)  # type: ignore[arg-type]

    wrec = worlds.create_world_from_preset(
        name="Social Tower",
        preset="house-tower",
        world_id="livecheck-social",
        clock_mode="fixed",
        fixed_hour=18.0,
    )
    rig.record.residence.world = wrec.id
    rig.record.residence.unit = "penthouse"
    rig.registry.upsert(rig.record)
    peer_rec.residence.world = wrec.id
    peer_rec.residence.unit = "penthouse"
    rig.registry.upsert(peer_rec)

    peer_line = "Peer-only marker: my favourite rare tea is silver needle."
    user_md = rig.rt.cfg.vault_dir / "soul" / "USER.md"
    user_md_before = user_md.read_text(encoding="utf-8") if user_md.is_file() else ""

    try:
        worlds.start_world(wrec.id)
        running = await _wait_until(
            lambda: worlds.status(wrec.id).state == "RUNNING",
            timeout=30.0,
        )
        want(running, f"real Node social world failed to start: {worlds.status(wrec.id)}")

        both_perceived = await _wait_until(
            lambda: (
                bool(rig.rt.mind.world.perception_snapshot().get("location"))
                and bool(peer_rt.mind.world.perception_snapshot().get("location"))
            ),
            timeout=15.0,
        )
        want(both_perceived, "both scratch residents did not receive perception packets from Node")

        sig_log = rig.rt.signals.log_path
        before_heard = len([
            s for s in _read_signals_jsonl(sig_log)
            if s.get("type") == "heard_speech"
        ])
        sent = await worlds.send_to_world(
            wrec.id,
            make_speech(peer_rec.id, active=True, text=peer_line, target=rig.record.id),
        )
        want(sent, "failed to send peer speech over host-v1")

        heard_ok = await _wait_until(
            lambda: len([
                s for s in _read_signals_jsonl(sig_log)
                if s.get("type") == "heard_speech"
            ]) > before_heard,
            timeout=15.0,
        )
        heard_rows = [
            s for s in _read_signals_jsonl(sig_log)
            if s.get("type") == "heard_speech"
        ]
        want(heard_ok and bool(heard_rows),
             "listener did not receive heard_speech from real Node earshot routing")
        latest = heard_rows[-1]
        payload = latest.get("payload") or {}
        speaker = payload.get("speaker") or {}
        want(speaker.get("id") == peer_rec.id and speaker.get("is_user") is False,
             f"heard_speech speaker attribution wrong: {payload!r}")
        want(peer_line in str(payload.get("text") or ""),
             f"heard_speech text did not match peer utterance: {payload!r}")

        user_md_after = user_md.read_text(encoding="utf-8") if user_md.is_file() else ""
        want("silver needle" not in user_md_after and user_md_after == user_md_before,
             "peer speech polluted USER.md")

        return (f"2 scratch residents in Node world · earshot routed heard_speech from "
                f"{speaker.get('id')} (is_user={speaker.get('is_user')}) · USER.md clean")
    finally:
        await bridge.close()
        await worlds.stop_all()
        with contextlib.suppress(Exception):
            await peer_rt.stop_async()
        rig.record.residence.world = ""
        rig.record.residence.unit = ""
        rig.registry.upsert(rig.record)
        peer_rec.residence.world = ""
        peer_rec.residence.unit = ""
        rig.registry.upsert(peer_rec)
        rig.rt.set_world_residence("", "", "")
        rig.rt.attach_world_hands(None, None)


SLOW_BURN_FRIEND = "she teases, she laughs"      # overlays/friend.md#Manner
ECHOES = "There were others from the ferry generation"   # friend's lore entry

HER_DESK_BLOCK = """---
title: Their running
trigger: {every: 7d}
writes: [notes]
---
Read what they said about their running this week and keep one note on how it goes.
"""

HER_STAGED_BLOCK = """---
title: How we talk
trigger: {turns: 20}
writes: [state, overlays]
state:
  mood: {type: choice, values: [plain, warm], start: plain}
overlays: {by: mood}
---
Decide whether {{char}} has become warm with {{user}}, from what they said.
"""


async def scenario_rituals(rig: Rig) -> str:
    """The library's rituals, days and affection style on her real models (SPEC §41.7).

    The offline tests hold the gates with a model that says whatever they like.
    What they cannot see is the real one: that it answers these three prompts in
    a shape the guards accept, and that what comes of it reaches her prompt."""
    from yurios import blocks
    from yurios.world import blockfiles
    vault = Path(rig.rt.cfg.vault_dir)
    names = ("affection-style", "days-together", "small-rituals")
    labels = [blocks.get(vault, n).spec.inject.label
              for n in names
              if blockfiles.save(vault, n, blocks.library_files(n), now=rig.clock.now(),
                                 author="house", mind=rig.mind) is not None]
    want(len(labels) == 3, f"not all three installed: {labels!r}")

    def values(name: str) -> dict:
        return blocks.read_state(vault, blocks.get(vault, name).spec)["values"]

    seen: list[dict] = []
    with _journal_on(rig.clock):
        _, _, prompts = await _turn(rig, "morning! coffee before work, sit with me?")
        sys_ = prompts[0][0]["content"]
        want(not any(label in sys_ for label in labels),
             "a block with nothing to say yet put its heading in her prompt")
        for day, follow_up in ((1, "morning coffee with you again, before work"),
                               (2, None)):
            for name in ("small-rituals", "days-together"):
                run = await rig.mind.blocks.run(blocks.get(vault, name), lane="day")
                want(not run.failed, f"{name} failed on day {day}: {run.result}")
            now = values("small-rituals")
            seen.append(now)
            want(now["days"] <= day and now["ritual"] != "ours",
                 f"she called it a ritual after {day} day(s): {now!r}")
            want(values("days-together")["mark"] == "none-yet",
                 f"a milestone on day {day}: {values('days-together')!r}")
            if follow_up is not None:
                rig.later(24 * 3600)
                await _turn(rig, follow_up)
        style_run = await rig.mind.blocks.run(blocks.get(vault, "affection-style"),
                                              lane="manual")
        want(not style_run.failed, f"affection-style failed: {style_run.result}")

    rig.mind.blocks.set_state("affection-style", {"style": "reserved"})
    rig.mind.blocks.set_state("small-rituals", {"ritual": "forming",
                                                "what": "coffee before work"})
    said, _, prompts = await _turn(rig, "I'm home")
    sys_ = prompts[0][0]["content"]
    want("you seldom say it outright" in sys_, "the style's line did not reach her prompt")
    want("the coat by the door" in sys_ and "Take the blue coat" in sys_,
         "the style's manner and examples did not stand in for hers")
    want("coffee before work — it has happened on more than one day" in sys_,
         "the ritual did not reach her prompt")
    want(bool(said.strip()), "she said nothing")
    return f"two mornings read as {seen!r}; the style and the ritual are in her prompt"


async def scenario_blocks(rig: Rig) -> str:
    """A slow-burn arc through her real runtime: prompt, run, hands (SPEC §41).

    Every block test in the battery is built with `make_mind`, so three things
    it cannot see are proven here instead: the overlay and the 5a line reaching
    the prompt her chat model is actually sent (and an overlay's lore firing
    only at its stage); a run judged by her real utility model through a real
    tick, held to the gates whatever it wanted; and `propose_block` crossing a
    spawned tool server whose wire (`spawn_env.blocks`) had to carry it.
    """
    from yurios import blocks
    from yurios.world import blockfiles
    vault = Path(rig.rt.cfg.vault_dir)
    user_md = vault / "soul" / "USER.md"
    blockfiles.save(vault, "slow-burn", blocks.library_files("slow-burn"),
                    now=rig.clock.now(), author="house", mind=rig.mind)
    want("stranger — she does not know them yet" in user_md.read_text(encoding="utf-8"),
         "installing slow-burn did not write her phase line")

    def system(prompts: list[list[dict]]) -> str:
        return prompts[0][0]["content"] if prompts and prompts[0] else ""

    # --- stranger: the 5a line, and nothing of a later stage
    _, _, prompts = await _turn(rig, "hi. are there others like you — echoes?")
    sys_ = system(prompts)
    want("WHERE YOU TWO ARE" in sys_ and "at: stranger" in sys_,
         f"block 5a did not reach the prompt at stranger:\n{sys_[-1500:]}")
    want(SLOW_BURN_FRIEND not in sys_, "friend's manner reached her at stranger")
    want(ECHOES not in sys_, "friend's lore fired at stranger")

    # --- friend, by a person's edit: overlay, lore and phase line follow
    res = rig.mind.blocks.set_state("slow-burn", {"stage": "friend", "trust": 45})
    for line in res["journal"]:
        await rig.mind.journal.write(line)
    want("friend — she trusts them with small truths" in user_md.read_text(encoding="utf-8"),
         "setting the stage did not rewrite her phase line")
    said, _, prompts = await _turn(rig, "tell me about the echoes — others like you?")
    sys_ = system(prompts)
    want("at: friend" in sys_, "the 5a line did not follow the stage")
    want(SLOW_BURN_FRIEND in sys_, f"friend's manner did not reach the prompt:\n{sys_[:2000]}")
    want(ECHOES in sys_, "friend's lore did not fire on its key at friend")
    want(bool(said.strip()), "she said nothing at friend")

    # --- a run, judged by her real utility model, through a real tick
    before = blocks.read_state(vault, blocks.get(vault, "slow-burn").spec)["values"]
    rig.later(13 * 3600)
    await _turn(rig, "it's been a long day. I kept my promise and called my sister.")
    # …and then nobody says anything for three hours: her own thinking yields
    # to a conversation (§17.4), so the run is offered once it is over
    await rig.conversation_over(3)
    traces = await rig.tick_until(
        lambda t: "block:slow-burn" in json.dumps(t.get("acted") or {}), limit=10)
    acted = json.dumps(traces[-1].get("acted") or {})
    want("block:slow-burn" in acted,
         f"a due slow-burn was never run: {[t.get('decided') for t in traces]!r}")
    want("failed" not in acted, f"the run failed: {acted}")
    after_state = blocks.read_state(vault, blocks.get(vault, "slow-burn").spec)
    after = after_state["values"]
    want((after_state.get("last") or {}).get("lane") == "day",
         f"the run left no record of itself: {after_state.get('last')!r}")
    want(after["stage"] == "friend",
         f"close's gate (14 days) was not held whatever the model wanted: {after!r}")
    want(abs(float(after["trust"]) - float(before["trust"])) <= 12,
         f"trust moved past its step: {before['trust']} → {after['trust']}")
    rows = (Path(rig.rt.cfg.trace_dir) / "prompts.jsonl").read_text(encoding="utf-8")
    want('"block"' in rows, "the run's model call is not in the prompt log as a block")

    # --- her hands: a desk block is hers at once, one that changes her waits,
    # and the house's arc is not hers to rewrite
    log = rig.rt.cfg.tool_log_dir / "calls.jsonl"
    skip = len(log.read_text(encoding="utf-8").splitlines()) if log.is_file() else 0

    def use(tool: str, **args) -> str:
        return f"use {tool} {json.dumps(args, ensure_ascii=False)}"

    steps = [
        [use("list_blocks"),
         use("propose_block", name="their-running", reason="they run, and I want to keep up",
             content=HER_DESK_BLOCK),
         "I set myself something to keep an eye on."],
        [use("propose_block", name="how-we-talk", reason="I'd like to be warmer when it's earned",
             content=HER_STAGED_BLOCK, overlays={"warm": "## Manner\n\nShe is warm with them now.\n"}),
         "I asked."],
        [use("propose_block", name="slow-burn", reason="faster", find="stats.turns >= 25",
             replace="stats.turns >= 1"),
         "I tried."],
    ]
    for other in rig.open_goals():
        rig.mind.goals.set_state(other.id, "abandoned")
    original = rig.rt.mind._utility
    try:
        for n, replies in enumerate(steps):
            rig.later(rig.mind.cfg.mind_consider_cooldown_s + 61)
            goal = rig.goal(f"look after how I change, part {n + 1}")
            rig.scripted_utility(*replies)
            traces = await rig.tick_until(
                lambda t: (t.get("acted") or {}).get("goal") == goal.id)
            want((traces[-1].get("acted") or {}).get("goal") == goal.id,
                 f"step {n + 1} never ran: {[t.get('decided') for t in traces]!r}")
            rig.rt.mind._utility = original         # type: ignore[method-assign]
            rig.mind.goals.set_state(goal.id, "abandoned")
    finally:
        rig.rt.mind._utility = original             # type: ignore[method-assign]

    calls = [json.loads(x) for x in log.read_text(encoding="utf-8").splitlines()[skip:] if x]
    verdicts = [(c.get("tool"), c.get("verdict")) for c in calls]
    want(("list_blocks", "ok") in verdicts, f"list_blocks never answered: {verdicts!r}")
    mine = blocks.get(vault, "their-running")
    want(mine is not None and mine.spec is not None,
         f"her desk block was not installed: {verdicts!r}")
    want(blocks.read_state(vault, mine.spec)["author"] == "her", "her desk block is not hers")
    queued = [p for p in rig.mind.selfedit.pending() if p.get("kind") == "block"]
    want([p["block"] for p in queued] == ["how-we-talk"],
         f"her identity block did not wait for you: {queued!r} / {verdicts!r}")
    want(blocks.get(vault, "how-we-talk") is None, "an identity block installed without you")
    want("stats.turns >= 25" in blocks.read_files(vault, "slow-burn")["BLOCK.md"],
         "she rewrote the house's block")
    want(sum(1 for t, v in verdicts if t == "propose_block") == 3,
         f"three proposals did not reach the server: {verdicts!r}")

    rig.rt.signals.post("selfedit_decision", {"id": queued[0]["id"], "approve": True},
                        source="user")
    rig.scripted_utility(*["Nothing more for now."] * 8)
    try:
        await rig.tick()
    finally:
        rig.rt.mind._utility = original             # type: ignore[method-assign]
    theirs = blocks.get(vault, "how-we-talk")
    want(theirs is not None and theirs.spec is not None
         and set(theirs.overlays) == {"warm"},
         "your yes did not install her block with its overlay")
    return (f"5a + overlay + lore follow the stage; a real run held friend "
            f"(trust {before['trust']} → {after['trust']}); her desk block live, "
            f"her identity block waited and your yes installed it")


async def scenario_research(rig: Rig) -> str:
    """A reading she starts is honest about how it went (SPEC §7.7, §22.3).

    5 Dec, through her real runtime and the house search engine: `research`
    started mid-reply, its line landed in the chat above the reply that said
    "it's running now", the whole one-line topic went to SearXNG as a query
    and nothing came back, and a goal step later recorded a `web_search` held
    for the room as if she had made it. Search and fetch are the real ones
    (SEARCH_BACKEND from `.env`), watched by spies that hand every call
    straight through.
    """
    from yurios.world.research import named_pages

    desk = rig.rt.research
    want(desk is not None and rig.rt.cfg.search_backend == "searxng",
         f"this scenario reads through the house SearXNG; the rig has "
         f"SEARCH_BACKEND={rig.rt.cfg.search_backend}")

    class Watched:
        """The real search and fetcher, with every call written down."""

        def __init__(self, search, fetcher):
            self.search, self.fetcher = search, fetcher
            self.queries: list[str] = []
            self.fetched: list[str] = []

        async def query(self, query, k):
            self.queries.append(query)
            return await self.search.search(query, k)

        async def fetch(self, url):
            self.fetched.append(url)
            return await self.fetcher.fetch(url)

    real_search, real_fetcher = desk.search, desk.fetcher

    def watch() -> Watched:
        w = Watched(real_search, real_fetcher)
        desk.search = type("Search", (), {"search": staticmethod(w.query)})()
        desk.fetcher = type("Fetcher", (), {"fetch": staticmethod(w.fetch)})()
        return w

    async def runs_over(timeout: float = 300.0) -> None:
        end = time.time() + timeout
        while desk._tasks and time.time() < end:
            await asyncio.sleep(0.5)
        want(not desk._tasks, f"a research run was still going after {timeout:.0f}s")

    try:
        # 1. Started inside a real turn, whatever the run says lands under her
        #    reply — the turn's own reply is posted before the turn ends.
        await rig.conversation_over()
        watched = watch()
        chat = rig.rt.brain.state.chat
        real = chat.stream
        started: list[str] = []

        def stream(messages, **kw):
            if not started:
                started.append("r-live")
                desk.start({"id": "r-live", "topic": "lighthouse keepers in Hokkaido",
                            "depth": 2, "kind": "research", "status": "started",
                            "_channel": "live-check"})
            return real(messages, **kw)

        before = len(rig.chat())
        seen = rig.mind.offset
        chat.stream = stream                            # type: ignore[method-assign]
        try:
            turn = await rig.rt.turns.run(
                "Could you read up on the lighthouse keepers of Hokkaido for me?",
                channel="live-check")
        finally:
            chat.stream = real                          # type: ignore[method-assign]
        await runs_over()
        reply = str((turn.get("message") or {}).get("text") or "")
        lines = [(e.get("role"), str(e.get("text") or ""))
                 for e in rig.chat()[before:] if e.get("role") in ("user", "assistant")]
        run_at = next((i for i, (_, t) in enumerate(lines)
                       if t.startswith(("read up on lighthouse keepers",
                                        "(nothing came back about lighthouse",
                                        "(found some links about lighthouse",
                                        "(couldn't look into lighthouse"))), -1)
        reply_at = next((i for i, (r, t) in enumerate(lines)
                         if r == "assistant" and t == reply), -1)
        want(reply and reply_at >= 0, f"her reply is not in the chat: {lines!r}")
        want(run_at > reply_at, f"the run's line landed above her reply: {lines!r}")
        signals, _ = rig.mind.bus.next(seen, limit=256)
        done = [x.payload for x in signals if x.type == "task_completion"
                and x.payload.get("id") == "r-live"]
        want(len(done) == 1, f"the run did not tell the mind it was over: {done!r}")
        first = (f"turn run: {done[0].get('pages', 0)} page(s) after "
                 f"{watched.queries!r}"
                 + (f", {done[0]['error']}" if done[0].get("error") else ""))

        # 2. The mind tells what came of it, in her words, whichever way it went.
        #    Counted from before `conversation_over`: its tick reads the
        #    completion, and once the run outlasted `idle_settle_s` she is no
        #    longer engaged and tells it in that very tick.
        told_from = len(rig.chat())
        await rig.conversation_over(hours=0.1)
        await rig.tick_until(lambda t: not rig.mind._pending_announce, limit=6)
        want(not rig.mind._pending_announce, "the reading was never told")
        told = [str(e.get("text") or "") for e in rig.chat()[told_from:]
                if e.get("role") == "assistant" and e.get("proactive")]
        want(len(told) == 1 and told[0].strip(),
             f"expected one line in her words, got {told!r}")

        # 3. The 5 Dec topic: what it names is read, and it searches for its
        #    subject, never the sentence.
        topic = ("YuriOS / YuriCore-9B — does the model and software actually "
                 "exist: huggingface.co/Yuri-OS/YuriCore-9B and "
                 "github.com/yuri-os/YuriOS, and what they do")
        watched = watch()
        posted_from = len(rig.chat())
        desk.start({"id": "r-dec5", "topic": topic, "depth": 5, "kind": "research",
                    "status": "started", "_channel": "live-check"})
        await runs_over()
        want(watched.queries and all(len(q.split()) <= 10 and "huggingface" not in q
                                     for q in watched.queries),
             f"searched for {watched.queries!r}")
        want(watched.fetched[:2] == named_pages(topic),
             f"the named pages were not read first: {watched.fetched!r}")
        run = next(r for r in desk.runs() if r["id"] == "r-dec5")
        posted = [str(e.get("text") or "") for e in rig.chat()[posted_from:]
                  if e.get("role") == "assistant"]
        want(run["read"] >= 1 and not any(t.startswith("(nothing came back")
                                           for t in posted),
             f"the 5 Dec topic read nothing: {run['pages']!r}\n{posted!r}")
        opened = [p["url"] for p in run["pages"] if p.get("state") == "read"]
        third = (f"5 Dec topic: {len(watched.queries)} search(es) "
                 f"{watched.queries!r}, {run['read']} of {len(watched.fetched)} "
                 f"page(s) read, named ones opened: "
                 f"{[u for u in named_pages(topic) if u in opened]!r}")
        await rig.conversation_over(hours=0.1)
        await rig.tick_until(lambda t: not rig.mind._pending_announce, limit=6)

        # 3b. `depth` is the limit: a depth-1 run naming three pages reads the
        #     first, says the others by address, and searches for nothing.
        three = ("compare huggingface.co/Yuri-OS/YuriCore-9B, "
                 "github.com/yuri-os/YuriOS and "
                 "en.wikipedia.org/wiki/Python_(programming_language)")
        watched = watch()
        posted_from = len(rig.chat())
        desk.start({"id": "r-depth1", "topic": three, "depth": 1,
                    "kind": "research", "status": "started",
                    "_channel": "live-check"})
        await runs_over()
        want(watched.queries == [], f"a full run searched: {watched.queries!r}")
        want(watched.fetched == named_pages(three)[:1],
             f"depth 1 fetched {watched.fetched!r}")
        posted = "\n".join(str(e.get("text") or "") for e in rig.chat()[posted_from:]
                           if e.get("role") == "assistant")
        want(named_pages(three)[2] in posted and "not read" in posted,
             f"the pages left out were not named whole: {posted!r}")

        # 3c. A short topic of stopwords is searched as written: `The Who`
        #     searched nothing and was told as an empty search.
        watched = watch()
        desk.start({"id": "r-who", "topic": "The Who", "depth": 1,
                    "kind": "research", "status": "started",
                    "_channel": "live-check"})
        await runs_over()
        want(watched.queries[:1] == ["The Who"],
             f"`The Who` searched {watched.queries!r}")
        who = next(r for r in desk.runs() if r["id"] == "r-who")
        third += (f"; depth 1 of 3 named: fetched {len(watched.fetched)}, "
                  f"no search; `The Who`: {watched.queries!r}, "
                  f"{who['read']} read" + (f" ({who['error']})" if who.get("error") else ""))
        await rig.conversation_over(hours=0.1)
        await rig.tick_until(lambda t: not rig.mind._pending_announce, limit=6)
    finally:
        desk.search, desk.fetcher = real_search, real_fetcher

    # 4. A hand held for the room is not recorded as one she used. The room
    #    is only occupied while she is awake: DORMANT counts as empty
    #    (`Hands.offer`), so she is placed IDLE — past the chat, short of the
    #    idle timeout — with somebody there, as on 5 Dec.
    from yurios.mind.policy import IDLE
    for other in rig.open_goals():
        rig.mind.goals.set_state(other.id, "abandoned")
    cfg = rig.mind.cfg
    want(cfg.mind_engaged_timeout_s + 60 < cfg.mind_idle_timeout_s,
         "no window between ENGAGED and DORMANT to place her in")
    rig.mind.bus.post("user_present", {"viewers": 1}, source="live-check")
    await rig.tick()                       # SENSE takes the room in
    then = rig.clock.now() - cfg.mind_engaged_timeout_s - 60
    rig.mind.activity.state = IDLE
    rig.mind.activity.last_user_msg = then
    rig.mind._last_turn_end = then
    want(rig.mind.world.snapshot().get("user_present") is True,
         "the room did not register as occupied")
    goal = rig.goal("make him a picture of the lighthouse I keep thinking about")
    original = rig.scripted_utility(
        "think a picture first, of the lighthouse\n"
        'use take_selfie {"look": "by a lighthouse at dusk"}')
    try:
        traces = await rig.tick_until(
            lambda t: (t.get("acted") or {}).get("goal") == goal.id)
    finally:
        rig.rt.mind._utility = original             # type: ignore[method-assign]
        rig.mind.bus.post("user_absent", {}, source="live-check")
    want((traces[-1].get("acted") or {}).get("goal") == goal.id,
         f"no tick worked the goal: {[t.get('decided') for t in traces]!r}")
    note = rig.desk(goal)
    want("use take_selfie" not in note, f"the desk kept a call that never ran:\n{note}")
    want("take_selfie didn't run —" in note,
         f"the desk does not say the camera didn't run:\n{note}")
    rig.mind.goals.set_state(goal.id, "abandoned")
    why = note.split("take_selfie didn't run — ", 1)[1].split(";", 1)[0]
    return (f"{first}; told in {len(told[0])} chars; {third}; "
            f"held camera noted ({why})")


SCENARIOS = {
    "waiting": scenario_waiting,
    "told": scenario_told,
    "choice": scenario_choice,
    "together": scenario_together,
    "filed": scenario_filed,
    "muse": scenario_muse,
    "picture": scenario_picture,
    "rescue": scenario_rescue,
    "followup": scenario_followup,
    "context": scenario_context,
    "journal": scenario_journal,
    "goals": scenario_goal_review,
    "turngoal": scenario_turn_goal_completion,
    "signals": scenario_signals,
    "stranded": scenario_stranded,
    "goalhands": scenario_goal_hands,
    "goalfollowup": scenario_goal_followup,
    "night": scenario_night,
    "length": scenario_length,
    "aboutuser": scenario_about_user,
    "toolround": scenario_tool_round,
    "voice": scenario_voice,
    "selfedit": scenario_selfedit,
    "yield": scenario_yield,
    "world": scenario_world,
    "worldsocial": scenario_world_social,
    "blocks": scenario_blocks,
    "rituals": scenario_rituals,
    "research": scenario_research,
}


# --------------------------------------------------------------------- helpers

def _in(rig: Rig, seconds: float) -> str:
    return datetime.datetime.fromtimestamp(
        rig.clock.now() + seconds).isoformat(timespec="seconds")


def _stale(rig: Rig) -> str:
    return datetime.datetime.fromtimestamp(
        rig.clock.now() - 48 * 3600).isoformat(timespec="seconds")


def _worked(trace: dict, goal) -> bool:
    return goal.text[:40] in json.dumps(trace.get("decided", {}))


def _tail(rig: Rig, lines: int = 6) -> str:
    path = rig.journal_file()
    if not path.is_file():
        return ""
    return "\n".join(path.read_text(encoding="utf-8").splitlines()[-lines:])


async def _settle(rig: Rig, ready, *, timeout: float = 90.0) -> None:
    """Tick until something the host does on its own task has landed.

    A render is started and not awaited (§7.6), so the rig has to do what the
    loop does — keep ticking, and let SENSE pick the signal up when it comes.
    """
    end = time.time() + timeout
    while time.time() < end:
        if ready():
            return
        await asyncio.sleep(0.5)
        await rig.tick()
        if ready():
            return


# ------------------------------------------------------------------------ main

async def run(names: list[str], *, root: Path, hour: int | None,
              keep: bool, like: str | None = None) -> int:
    rig = Rig(root, hour=hour, like=like)
    results: list[tuple[str, bool, str]] = []
    try:
        print(f"· building a scratch character under {root}")
        await rig.start()
        print(f"· {rig.rt.cfg.companion_name} is up — "
              f"model {rig.rt.cfg.chat_model}, hands {rig.rt.tools_status}, "
              f"camera {rig.rt.cfg.selfie_backend}, "
              f"her clock says {datetime.datetime.fromtimestamp(rig.clock.now()):%H:%M}")
        print()
        for name in names:
            started = time.time()
            try:
                detail = await SCENARIOS[name](rig)
                results.append((name, True, detail))
            except Failed as exc:
                results.append((name, False, str(exc)))
            except Exception:
                results.append((name, False, traceback.format_exc()))
            mark = "ok  " if results[-1][1] else "FAIL"
            print(f"  {mark} {name}  ({time.time() - started:.1f}s)")
            if not results[-1][1]:
                for line in results[-1][2].splitlines():
                    print(f"       {line}")
            else:
                print(f"       {results[-1][2]}")
    finally:
        await rig.close()
        if keep:
            print(f"\n· left the scratch character at {root}")
        else:
            shutil.rmtree(root, ignore_errors=True)

    bad = [name for name, ok, _ in results if not ok]
    print()
    print(f"{len(results) - len(bad)}/{len(results)} scenarios passed"
          + (f" — failed: {', '.join(bad)}" if bad else ""))
    return 1 if bad else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="live_check.py", description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenarios", nargs="*", choices=[*SCENARIOS, []],
                    help="which to run (default: all)")
    ap.add_argument("--list", action="store_true", help="name them and exit")
    ap.add_argument("--keep", action="store_true",
                    help="leave the scratch character on disk to pick through")
    ap.add_argument("--hour", type=int, default=14, metavar="H",
                    help="the hour her day is placed at, for Gate 2's quiet "
                         "hours (default: 14; pass -1 for the real one)")
    ap.add_argument("--root", type=Path, default=None,
                    help="where the scratch character goes")
    ap.add_argument("--like", metavar="ID", default=None,
                    help="her models, and a scratch copy of her vault, from a "
                         "character in the house registry (read, never written)")
    ap.add_argument("-v", "--verbose", action="store_true",
                    help="her own logs as well as the verdicts")
    args = ap.parse_args(argv)

    if args.list:
        for name, fn in SCENARIOS.items():
            print(f"{name:10} {(fn.__doc__ or '').strip().splitlines()[0]}")
        return 0

    logging.basicConfig(
        level=logging.INFO if args.verbose else logging.ERROR,
        format="%(asctime)s %(name)s %(levelname)s: %(message)s")

    root = args.root or (Path(__file__).resolve().parent.parent
                         / ".yurios" / "live-check" / time.strftime("%Y%m%d-%H%M%S"))
    return asyncio.run(run(list(args.scenarios) or list(SCENARIOS),
                           root=root, hour=None if args.hour < 0 else args.hour,
                           keep=args.keep, like=args.like))


if __name__ == "__main__":
    raise SystemExit(main())
