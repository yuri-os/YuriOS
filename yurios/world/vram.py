"""Parking the LLM for the local camera — the VRAM lender (§7.6's neighbour).

A resident chat model (~5 GiB) and a resident local render pipeline (~11 GiB
for SDXL; a Krea 2 transformer plus its text encoder is bigger still) do not
fit one 16 GB card at once, and the naive fixes are bad: CPU-offload renders
cost a minute, dropping the LLM costs her brain. So when a local render is
requested and the free VRAM won't hold a resident pipeline, the LLM is *parked*
for the duration of the render, then brought back. The card briefly belongs to
her camera, then goes back to her mind. Two shapes of brain, one loan each:

  - **LM Studio** (`lm_studio/…` ids): evicted over its developer REST API,
    then re-pinned through the same `ensure_resident` the boot path uses.
  - **Direct GGUF** (`gguf/…` ids, llama.cpp in this process): her contexts
    are closed in place by `providers/gguf.park()` and reloaded by `unpark()`
    — no server to ask, so the loan happens where the weights live.

Three rules, learned from the failure log:

  - **Park only when it buys something.** Free VRAM above the resident floor →
    the render fits alongside her brain; nobody gets evicted. Below it →
    parking turns a 70-second offload crawl into a 15-second resident render.
  - **Restore in `finally`, always.** A failed render (or a cancelled task)
    must never leave her brain unloaded. `ensure_resident` is idempotent and
    best-effort, so a botched park self-heals on the next render or restart.
  - **Never break the render to save the LLM.** Every measurement and HTTP
    call here is optional: no torch, no CUDA, no server, an old LM Studio —
    all mean "don't park", and the render falls back to its own offload path.

The mid-render race is closed from both sides. The selfie lab waits for a
quiet moment before parking (no turn in flight — Runtime.wait_turns_idle),
because evicting while a turn is streaming kills that stream mid-reply and
her draft vanishes from the chat as if cancelled. And a turn that *arrives*
while she is parked now queues at the `ParkGate` below instead of JIT-loading
the model straight back onto the card the render is mid-way through claiming
— which is the OOM this module used to list as accepted, and which duly
happened: evict at :01:47, a chat turn at :01:49, 4.4 GiB of chat model back
on a 16 GiB card, render dead at :02:16 with 53 MiB free.

**A turn is not the only thing that reaches her brain**, and that gap cost a
night of selfies. The mind loop (§15) calls the utility model off-turn —
dream jobs, consolidation, knowledge extraction — and those calls went to
LM Studio with no door in front of them at all. The DREAM selfie job is the
sharpest version: it asks the model to describe a day, starts the render, and
then, without waiting for anything, asks about the *next* day. So the request
that JIT-loads the whole chat model back onto the card arrives a few hundred
milliseconds into a render that just evicted it, four times a night. Two of
four dreamt selfies died of OOM that way, on a system whose logs said it had
parked correctly — because it had.

So both halves of the gate now cover both kinds of caller. `wait()` takes a
patience: a person waiting on a reply gets `_GATE_WAIT_S`, a dream job gets
`PATIENT_WAIT_S`, because nobody is watching a dream. And `hold()` is the
off-turn counterpart to `Runtime.turn_started` — the park waits for a live
utility call the same way it waits for a live turn, rather than pulling the
weights out from under one.

**And the door belongs to the card, not to the character.** A host runs every
character in one process against one GPU and one LM Studio server, so a gate
per runtime guards only the character whose own camera is rendering — and the
call that loaded the model back was *another character's*. The recovered log
of the night that lost two selfies reads, in one process:

    02:14:06  DREAM for Yuri queued: another night is running
    02:14:33  adia's lab: parking needs the GPU
    02:14:33  LiteLLM completion() qwen3.8-27b   ← someone else's dream call
    02:14:34  park: lending the GPU (0.3 GiB free)
    02:14:40  DREAM summarise failed — 400 fetch failed   ← evicted under it
    02:14:47  park: 14.3 GiB free — enough for a resident render
    02:17:38  diffusers: 4.1 GiB free   ← the 27B came back, 10.2 GiB, mid-load
    02:18:11  selfie render failed on the card — OutOfMemoryError

Both parks in that night logged success while it happened. So `shared_gate()`
is process-wide, `_PARK_LOCK` serialises the park windows across characters
(two resident pipelines on one card fit no better than a pipeline and a
brain), and the door tracks *which* parker shut it, so a second camera
deciding it need not park cannot open the window the first is standing in.

**And the loan is the card's too, not just the door.** A parker used to lend
out only the rendering character's *own* models — so a character whose brain
is hosted (OpenRouter) had nothing to park, while a neighbour's LM Studio model
sat on the very card she needed and the render died of OOM. The same render
from the neighbour's camera worked, because *her* parker knew the model. So a
park now lends every chat model LM Studio has loaded (`lmstudio.loaded_llms`),
hers or not, and gives each back in the window it was in — the renderer's
CONTEXT_LENGTH is no description of someone else's load. Turns are counted on
the shared door for the same reason (`ParkGate.enter`): a neighbour's reply
streaming from the model about to be lent is as much a reply as her own.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import asynccontextmanager, contextmanager
from typing import Callable, Optional

# The floor is the *backend's* — each local camera knows how much free VRAM its
# own resident weights need (ImageBackend.RESIDENT_FREE_GIB; ~11 GiB for SDXL,
# more for Krea 2's INT4 transformer plus its text encoder), and parking exists
# to get ABOVE it. A backend that isn't a resident local model says None, and
# the parker stays out of the way entirely.
from yurios import activity
from yurios.forge.backends.diffusers import DiffusersBackend

log = logging.getLogger("world.vram")

_DEFAULT_FLOOR_GIB = DiffusersBackend.RESIDENT_FREE_GIB
_WAIT_STEP_S = 0.5
_WAIT_BUDGET_S = 25.0     # LM Studio unloads are fast; don't stall a selfie
# Room a parked brain needs to come back to, beside a warm render pipeline.
# YuriCore-9B Q4_K_M at 32k context needs ~7.0 GiB on the card; this is that
# plus a small margin, because being wrong low here strands the card and being
# wrong high only costs one pipeline reload.
_BRAIN_HEADROOM_GIB = 7.5
# How many quiet polls mean an unload has really finished. One is not enough:
# llama.cpp hands VRAM back in stages, and a single flat reading mid-release
# used to end the wait with the card still full.
_SETTLE_POLLS = 3
# How long a turn will hold at the gate before going through anyway. Covers a
# whole park window (evict ≤25 s + render + re-pin ≈8 s) with room to spare;
# past that something is wedged, and a late reply beats a mute companion.
_GATE_WAIT_S = 90.0
# The same hold where the GPU shares the machine's RAM. A render there takes
# minutes, and a turn let through at ninety seconds loads her model back beside
# it: both swap, and the reply and the picture each arrive later than if the
# turn had waited. Still capped, for the render that never ends.
_SHARED_GATE_WAIT_S = 1800.0
# How long a *background* caller holds instead. Nobody is waiting on a dream
# job, so the cap that protects a conversation is the wrong one here: a nightly
# consolidation that arrives four minutes late costs nothing, and one that goes
# through mid-render costs the render. Long enough for a whole queue of selfies
# to drain, short enough that a wedged gate can't hang the loop forever.
PATIENT_WAIT_S = 900.0
# How long nobody has written before a paused render takes the GPU back. Each
# pause costs a reload of both models, so a conversation is not made to pay it
# again for every line of it.
PAUSE_SETTLE_S = 45.0
# How long a park waits for an off-turn model call to finish before evicting
# under it. Generous — a big local model with a thinking budget answers in
# minutes, not seconds — but bounded, because a wedged call must not mean no
# selfie ever renders again. Blowing it costs one dream job, which retries
# tomorrow; not blowing it would cost every selfie after this one.
_QUIET_WAIT_S = 240.0
# How long asking LM Studio what else is loaded may take. The answer is a local
# HTTP call that normally lands in milliseconds; a wedged server must not hold
# a render (or the warm-pipeline decision) for the general query timeout.
_NEIGHBOUR_PROBE_S = 3.0


#: The one door and the one loan, for the whole process. A YuriOS host runs
#: every character in one process (`world/host.py`), and they are not four
#: machines: one GPU, one LM Studio server, one set of weights that all four
#: of them park and un-park. A gate per runtime therefore stops only the
#: character whose own camera is rendering — which is how a night lost half
#: its selfies with every park in the log reporting success. Module-global for
#: the same reason `dreamjobs._NIGHT_LOCK` is: characters each build their own
#: camera, and nothing in the system should have to know they share a card.
_SHARED_GATE: Optional["ParkGate"] = None
#: Serialises the park windows themselves, across characters. Two cameras
#: rendering at once is two resident pipelines on one card, which no amount of
#: parking makes fit; the second render waits for the first.
_PARK_LOCK = threading.Lock()


def shared_gate() -> "ParkGate":
    """The process-wide park door (see `_SHARED_GATE`)."""
    global _SHARED_GATE
    if _SHARED_GATE is None:
        _SHARED_GATE = ParkGate()
    return _SHARED_GATE


def reset_shared_gate() -> None:
    """Drop the process-wide door — for tests, which must not inherit a gate
    another test left shut."""
    global _SHARED_GATE
    _SHARED_GATE = None


#: The card's one warm-pipeline slot, and the render lock in front of it
#: (SPEC §7.6a).
#:
#: The park window was made process-wide (above) and the door was made
#: process-wide, and a night still died of OOM — because the *pipeline* was
#: not. A local camera keeps its pipeline resident between renders on purpose
#: (25 seconds a selfie), and `can_keep_pipeline_warm` decides whether it may
#: by asking whether her brain still has room to come home beside it. On a
#: hosted brain — GLM over OpenRouter, say — there is no brain on this card at
#: all, so that question answers "yes, nothing else is competing for it" and
#: the pipeline stays warm forever. Which was true of the character asking and
#: false of the card: the neighbour's camera was competing for it. The idle
#: unload (`SELFIE_UNLOAD_AFTER_S`, default one hour) is the other half of
#: that gap: even one camera, with nobody else on the card, must not hold
#: eleven gigabytes until restart.
#:
#: Observed, on a 16 GiB card with an OpenRouter brain: Yuri renders at 17:05
#: and holds ~11 GiB warm for nine hours; YuriQuant's DREAM selfie loads a
#: second copy of the same checkpoint at 02:03 and dies of OOM; Yuri's dream
#: selfie succeeds 54 seconds later, because hers needed no load.
#:
#: So the card grants one warm pipeline at a time, and the claim is keyed on
#: the BACKEND rather than the camera: two characters sharing one backend
#: (`forge.backends.make_backend(shared=True)`) hold one claim between them
#: and nothing is torn down. Two on different checkpoints hand the card over.
_WARM_LOCK = threading.Lock()
_WARM: Optional[tuple[object, Callable[[], None]]] = None
#: One card, one render at a time, across characters. The lab's own lock kept
#: one of ITS jobs from reopening the gate under another's; this keeps one
#: character's camera out of another's render — needed by the claim above,
#: which would otherwise be free to hand the card away mid-render.
_RENDER_LOCK: Optional[asyncio.Lock] = None
#: The pending idle unload of a warm pipeline (SPEC §7.6a). Process-wide
#: because two cameras sharing one backend share one pile of weights, and
#: one of them timing out must not pull the card out from under the other.
_IDLE_TASK: Optional[asyncio.Task] = None


def claim_card(holder: object, release: Callable[[], None]) -> None:
    """Take the card's warm-pipeline slot for `holder`, handing back whoever
    had it. Called before a render loads, so the VRAM is actually free by the
    time this backend measures the card and decides whether it can be
    resident.

    `release` is the previous holder's teardown, run outside the lock's
    critical decision but before this returns: a claim that came back before
    the weights were gone would be a claim in name only.
    """
    global _WARM
    with _WARM_LOCK:
        previous = _WARM
        if previous is not None and previous[0] is holder:
            return                       # already ours — the warm case, and free
        _WARM = (holder, release)
    if previous is None:
        return
    log.info("card: another camera's pipeline was still resident — handing it "
             "back before this render loads")
    try:
        previous[1]()
    except Exception:
        # Never fatal: the worst case is the OOM we already had, and a render
        # that refuses to start because a *neighbour's* cleanup raised is worse
        # than one that tries and fails with a traceback naming the real cause.
        log.exception("card: couldn't release the previous camera's pipeline")


def release_card(holder: object) -> None:
    """`holder` has torn its own pipeline down — the slot is free. Keeps the
    next claim from logging a hand-back that already happened."""
    global _WARM
    with _WARM_LOCK:
        if _WARM is not None and _WARM[0] is holder:
            _WARM = None


def shared_render_lock() -> asyncio.Lock:
    """The process-wide render lock (see `_RENDER_LOCK`)."""
    global _RENDER_LOCK
    if _RENDER_LOCK is None:
        _RENDER_LOCK = asyncio.Lock()
    return _RENDER_LOCK


def cancel_idle_unload() -> None:
    """A render is about to use the card — don't drop it out from under it."""
    global _IDLE_TASK
    task, _IDLE_TASK = _IDLE_TASK, None
    if task is not None and not task.done():
        task.cancel()


def schedule_idle_unload(
    delay_s: float,
    release: Callable[[], None],
    lock: asyncio.Lock,
) -> None:
    """Drop a warm local pipeline if nobody renders for `delay_s` (SPEC §7.6a).

    Process-wide: two cameras sharing one backend share one timer. Negative
    delay (and 0) keep this a no-op — 0 is "don't stay warm" and the caller
    drops the pipeline itself rather than arming a wait. A new render
    cancels this via `cancel_idle_unload`. The teardown hops a worker so a
    torch `empty_cache` never lands on the event loop.
    """
    cancel_idle_unload()
    if delay_s <= 0:
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:                   # off-loop (a test calling _render)
        return

    async def _later() -> None:
        try:
            await asyncio.sleep(delay_s)
            async with lock:
                await asyncio.to_thread(release)
            log.info("card: idle %.0fs — unloaded the local render pipeline",
                     delay_s)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("card: idle unload of the local render pipeline failed")
        finally:
            global _IDLE_TASK
            if _IDLE_TASK is asyncio.current_task():
                _IDLE_TASK = None

    global _IDLE_TASK
    _IDLE_TASK = loop.create_task(_later(), name="selfie-idle-unload")


def idle_unload_pending() -> Optional[asyncio.Task]:
    """The armed idle-unload task, or None. Tests wait on it."""
    return _IDLE_TASK


def reset_card() -> None:
    """Drop the claim, the lock and a pending idle unload — for tests, for
    the same reason `reset_shared_gate` exists."""
    global _WARM, _RENDER_LOCK
    cancel_idle_unload()
    with _WARM_LOCK:
        _WARM = None
    _RENDER_LOCK = None


class ParkGate:
    """The park window, made waitable — the missing half of the quiet gate.

    `wait_turns_idle` stops a park from starting *on top of* a live turn. This
    stops the mirror case: a caller arriving *during* the park, whose first
    completion call JIT-loads the very model the parker just evicted, into the
    VRAM the render is still claiming. Callers wait at the door instead.

    Two kinds of caller come through it, and the difference is only how long
    they can afford to wait: a turn has a person on the other end of it, a
    dream job does not. `hold()` closes the loop for the second kind, which has
    no `turn_started` to announce itself with — the park waits for a live
    utility call rather than evicting under it.

    Open by default and open whenever no park is running, so every path that
    never parks — hosted backends, a card with headroom, tests — walks through
    without touching an event loop at all.

    Threading: the parker runs on a render worker thread (`asyncio.to_thread`),
    so mutations from off-loop hop to the loop; waiters are ordinary
    coroutines. Callers must wait *before* `turn_started`, or the park's quiet
    gate ends up waiting for a turn that is waiting for the park.
    """

    def __init__(self, *, timeout_s: float = _GATE_WAIT_S) -> None:
        self.timeout_s = timeout_s
        self._open = asyncio.Event()      # loop-agnostic since 3.10
        self._open.set()
        # Who is *through* the door and talking to her brain right now — the
        # counter the park's quiet wait reads. Turns have their own (the
        # Runtime's `_turns_in_flight`); this one is for the callers that are
        # not turns, and it exists because a park that evicts under a live
        # utility call kills that call exactly as it would kill a reply.
        self._idle = asyncio.Event()
        self._idle.set()
        self._holders = 0
        # Which parkers are holding the door shut. A set rather than a flag
        # because one card can have several cameras on it — one per character
        # runtime — and B deciding not to park must not open the door A's park
        # is standing behind. `open` from someone who never closed it is still
        # the no-op every path out of a park relies on.
        # Each with how long its render is worth waiting for (`close`).
        self._closers: dict = {}
        self._asking = 0                  # people held at the door (`asking`)
        self._turns = 0                   # turns that ever came through
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        """Remember the loop the waiters live on (Runtime.start_async)."""
        self._loop = loop

    @property
    def is_open(self) -> bool:
        """Recheck the door after waiting for another resource."""
        return self._open.is_set()

    @contextmanager
    def asking(self):
        """A person is held at this door, waiting for her to answer them. A
        render that can pause does, for as long as they need her (§7.6a)."""
        self._asking += 1
        try:
            yield
        finally:
            self._asking -= 1

    @property
    def wanted(self) -> bool:
        """Is somebody at the door? Read from the render's thread."""
        return self._asking > 0

    async def lull(self, settle_s: float = PAUSE_SETTLE_S) -> None:
        """Return once nobody has needed her for `settle_s`: how long a paused
        render leaves her with the person it paused for."""
        while True:
            await self.settled()           # counted from the end of her reply
            seen = self._turns
            await asyncio.sleep(settle_s)
            if self._turns == seen and not self._asking:
                return

    async def wait(self, *, timeout_s: Optional[float] = None) -> bool:
        """Hold this caller until the render gives her brain back. True = the
        way was clear (or cleared in time); False = the cap blew and the caller
        is going through anyway.

        `timeout_s` is how long *this* caller can afford to wait. The default
        is the conversational one: a person is on the other end of a turn, and
        past a minute and a half a late reply is worse than a risked render.
        Background work (the mind loop's utility calls, §15) passes
        `PATIENT_WAIT_S` instead, because nobody is sitting there. A render
        that shut the door for longer than that is waited out by both.
        """
        if self._open.is_set():
            return True
        cap = max(self.timeout_s if timeout_s is None else timeout_s,
                  *self._closers.values(), 0.0)
        log.info("park: a caller is waiting for the render to give the LLM back")
        try:
            await asyncio.wait_for(self._open.wait(), cap)
            return True
        except asyncio.TimeoutError:
            log.warning("park: still parked after %.0fs — letting the caller "
                        "through (it may load the model mid-render)", cap)
            return False

    @asynccontextmanager
    async def hold(self):
        """Mark one off-turn model call as in flight, for the park to wait on.

        The mirror of `Runtime.turn_started`, for everything that reaches her
        brain without being a turn. Enter it AFTER `wait()` and never before:
        a caller that announced itself and then queued at the door would be a
        park waiting for a call that is waiting for the park.

        Loop-thread only (the mind loop, the jobs it drives), so the counter
        needs no hop — unlike the door, which the render worker slams from
        `asyncio.to_thread`.
        """
        self.enter()
        try:
            yield
        finally:
            self.leave()

    def enter(self, *, turn: bool = False) -> None:
        """One caller is now talking to an LLM on the card. `hold()`'s body,
        and `Runtime.turn_started`'s second counter: the door is process-wide,
        so this is the one count of *every* character's live turns — a park
        lends a neighbour's model as readily as her own, and must not pull it
        out from under the neighbour's reply. Same rule as `hold()`: after
        `wait()`, never before. Loop-thread only."""
        self._holders += 1
        self._turns += turn
        self._idle.clear()

    def leave(self) -> None:
        """The mirror of `enter`. Never drops below zero."""
        self._holders = max(0, self._holders - 1)
        if self._holders == 0:
            self._idle.set()

    async def settled(self) -> None:
        """Return once nothing is talking to an LLM on the card. For a caller
        with no render to start, and so no cap: it has all the time there is."""
        while self._holders:
            await self._idle.wait()

    async def wait_idle(self, *, timeout_s: float = _QUIET_WAIT_S) -> bool:
        """Block until no off-turn model call is running. False = the cap blew
        and the park is going ahead anyway (see `_QUIET_WAIT_S`)."""
        if self._idle.is_set():
            return True
        log.info("park: waiting for %d model call(s) to finish before "
                 "lending the GPU", self._holders)
        try:
            await asyncio.wait_for(self._idle.wait(), timeout_s)
            return True
        except asyncio.TimeoutError:
            log.warning("park: a model call is still running after "
                        "%.0fs — parking under it (that call will fail)",
                        timeout_s)
            return False

    def close(self, owner=None, *, patience_s: float = 0.0) -> None:
        """Shut the door for `owner`: arriving callers queue until it opens.

        `owner` is whichever parker is borrowing the card — the door stays shut
        until every closer has let go, so two cameras on one GPU cannot open
        each other's park window. `patience_s` raises every caller's cap to at
        least that while this owner holds it (`LLMParker.patience_s`)."""
        self._hop(False, owner, patience_s)

    def open(self, owner=None) -> None:
        """Let them through, on `owner`'s behalf. Idempotent, and safe to call
        when this owner never closed it — every path out of a park runs it,
        including the ones that didn't park."""
        self._hop(True, owner)

    def _hop(self, opened: bool, owner=None, patience_s: float = 0.0) -> None:
        """Apply the flag on the loop that owns the waiters, from either side.
        No loop (tests, pre-startup, a closed loop) → set it directly; the
        Event is only ever *awaited* from the loop thread anyway."""
        def apply() -> None:
            if opened:
                self._closers.pop(owner, None)
            else:
                self._closers[owner] = patience_s
            self._open.set() if not self._closers else self._open.clear()

        loop = self._loop
        try:
            if asyncio.get_running_loop() is loop:      # already on it
                apply()
                return
        except RuntimeError:                           # not on any loop
            pass
        if loop is None or not loop.is_running():
            apply()
            return
        try:
            loop.call_soon_threadsafe(apply)
        except RuntimeError:                           # loop closed under us
            apply()


def _lmstudio_neighbours(cfg, exclude: list[str]) -> dict[str, int]:
    """What else LM Studio has loaded besides `exclude` (her own ids) — the
    parker's default probe, module-level so the suite can stub it out and
    never reach for localhost:1234."""
    from yurios.app.providers.lmstudio import loaded_llms
    return loaded_llms(cfg.lmstudio_base_url, exclude=exclude,
                       api_key=getattr(cfg, "lmstudio_api_key", ""),
                       timeout=_NEIGHBOUR_PROBE_S)


def _torch_free_gib() -> Optional[float]:
    """Free VRAM in GiB, or None when there's no torch/CUDA to ask — which the
    parker reads as "can't measure, don't touch anything"."""
    try:
        import torch
        if not torch.cuda.is_available():
            return None
        return torch.cuda.mem_get_info()[0] / 1024**3
    except Exception:
        return None


def _torch_shared_gib() -> Optional[float]:
    """What the render pipeline leaves of a GPU that shares the machine's RAM
    (Apple silicon), in GiB, or None when there isn't one.

    Metal's own working-set budget less what torch holds of it. Not free
    memory: macOS makes room by swapping, so with 15 GB of her model and the
    camera out on a 16 GB Mac's disk it still reported 59% free and no memory
    pressure at all.

    The blocks torch only caches go back first. They are not the pipeline, and
    a render leaves gigabytes of them: counted as held, they dropped a camera
    that had room to stay."""
    budget = _torch_shared_budget_gib()
    if budget is None:
        return None
    try:
        import torch
        torch.mps.empty_cache()
        return budget - torch.mps.driver_allocated_memory() / 1024**3
    except Exception:
        return None


def _torch_shared_budget_gib() -> Optional[float]:
    """All the memory Metal will give a GPU that shares the machine's RAM, in
    GiB, or None when there isn't one. A property of the Mac: it does not move
    with what is loaded, or with what else is open."""
    try:
        import torch
        if not torch.backends.mps.is_available():
            return None
        return torch.mps.recommended_max_memory() / 1024**3
    except Exception:
        return None


class LLMParker:
    """Decides when a render should borrow the LLM's VRAM, and runs the loan.

    One instance per runtime, shared by every SelfieLab render. The lock
    serialises renders through the park window: two overlapping selfies must
    not interleave park/render/restore (a restore mid-render is exactly the
    OOM this exists to prevent). Renderers queue; they don't race.
    """

    def __init__(self, cfg, *, free_probe: Callable[[], Optional[float]] = None,
                 shared_probe: Optional[Callable[[], Optional[float]]] = None,
                 shared_budget: Optional[Callable[[], Optional[float]]] = None,
                 resident_free_gib: Optional[float] = _DEFAULT_FLOOR_GIB,
                 gate: Optional[ParkGate] = None,
                 neighbours: Optional[Callable[[], dict[str, int]]] = None):
        self.cfg = cfg
        self._free = free_probe or _torch_free_gib
        # Asked only where `_free` has no answer: what a GPU sharing the
        # machine's RAM has left beside the pipeline (may it stay warm?), and
        # all it will ever give (must her model make way?). A parker given its
        # own card probe is not on this machine's GPU, so it gets no answer
        # here either.
        self._shared = shared_probe or (
            _torch_shared_gib if free_probe is None else lambda: None)
        self._shared_budget = shared_budget or (
            _torch_shared_budget_gib if free_probe is None else lambda: None)
        # Who else is on the LM Studio server (key → loaded window). Injected
        # by tests; the default asks the server, through `_lmstudio_neighbours`.
        self._neighbour_probe = neighbours
        # Shared with the Runtime, which is where turns wait on it. Owning one
        # by default keeps the parker usable standalone (tests, scripts).
        self.gate = gate or ParkGate()
        # None = the resolved backend keeps nothing resident on the card
        # (mock, openrouter, off) → never park. Passed in from the runtime,
        # which is the only place that knows which backend actually got built:
        # SELFIE_BACKEND=diffusers may resolve to either local backend.
        self.floor = resident_free_gib
        # What her brain needs to come home to after a render (GiB). Compared
        # against free VRAM *with the pipeline still resident*, so it answers
        # "can these two live together?" — see can_keep_pipeline_warm.
        self.brain_headroom = float(
            getattr(cfg, "selfie_warm_headroom_gib", _BRAIN_HEADROOM_GIB))
        # Process-wide, not per-parker: the thing being serialised is the card,
        # and every character's camera renders on the same one.
        self._lock = _PARK_LOCK
        # What `lend` took off the card and `give_back` owes it.
        self._lent: Optional[tuple[tuple[str, str], list[str], dict[str, int], list]] = None

    def _ids(self) -> list[str]:
        """Her LM Studio models, as the server names them (empty list when her
        brain doesn't touch that server)."""
        from yurios.app.main import _lmstudio_ids
        ids = _lmstudio_ids(self.cfg, chat=True, embed=True)
        return list(dict.fromkeys(ids))      # chat and utility are often one model

    def _server(self) -> tuple[str, str]:
        return self.cfg.lmstudio_base_url, getattr(self.cfg, "lmstudio_api_key", "")

    def _may_park(self, ids: list[str]) -> bool:
        # A local camera grants no access to another computer. Only probe
        # a remote LM Studio if she has an approved role on that server.
        return (getattr(self.cfg, "_activity", None) is None or bool(ids)
                or activity.local(self.cfg, "lm_studio/"))

    def _neighbours(self) -> dict[str, int]:
        """The chat models on her LM Studio server that are NOT hers — another
        character's brain, or anything else loaded there — keyed to the window
        each one is in. The card is shared, so they are as much in a render's
        way as her own (see the module docstring). Empty when parking is off or
        the camera keeps nothing on the card, without asking the server."""
        if not getattr(self.cfg, "selfie_llm_park", False) or self.floor is None:
            return {}
        ids = self._ids()
        if not self._may_park(ids):
            return {}
        if self._neighbour_probe is not None:
            return dict(self._neighbour_probe())
        return _lmstudio_neighbours(self.cfg, ids)

    def _gguf_resident(self) -> int:
        """Her in-process llama.cpp contexts — the direct gguf/ route, direct
        or reached through the LM-Studio-down fallback. 0 when her brain lives
        entirely elsewhere (Ollama/OpenRouter/…), or when nothing has loaded
        yet — then there is nothing here to park."""
        try:
            from yurios.app.providers import gguf
            return gguf.resident_count()
        except Exception:
            return 0

    def applicable(self) -> bool:
        """Is there anything to park, for a backend that benefits from it?

        Her own brain is checked first because it is free to check; only a
        character with no local brain of her own pays the server round trip
        that finds a neighbour's. May make that HTTP call — keep it off the
        event loop."""
        return bool(getattr(self.cfg, "selfie_llm_park", False)
                    and self.floor is not None
                    and (bool(self._ids()) or self._gguf_resident() > 0
                         or bool(self._neighbours())))

    def needs_park(self) -> bool:
        """Free VRAM below the resident floor → parking buys a fast render.

        On shared memory the test is size, not what is free: does Metal's whole
        budget hold this camera and her model together? Free memory answers
        nothing there, because macOS swaps to make some — a render that found
        "room" that way spent sixteen minutes on ninety seconds of steps."""
        if self.floor is None:
            return False
        free = self._free()
        if free is not None:
            return free < self.floor
        budget = self._shared_budget()
        return budget is not None and budget < self.floor + self.brain_headroom

    @property
    def patience_s(self) -> float:
        """How long a caller should wait out this parker's render, at least.
        Zero on a card, where the gate's own cap already covers one."""
        if self._free() is None and self._shared_budget() is not None:
            return _SHARED_GATE_WAIT_S
        return 0.0

    def can_keep_pipeline_warm(self) -> bool:
        """May the camera hold its pipeline on the card until the next render?

        The warm pipeline is worth 25 seconds a selfie, and on a card that fits
        both it costs nothing. On a card that does not, it is the bug this
        method exists to stop — and it is a *quiet* bug, because it makes the
        NEXT render fail, not this one:

          1. a render finds room, doesn't park, and keeps ~9 GiB warm;
          2. the next turn reloads her brain beside it — the card is now full;
          3. the render after that parks, which frees her brain and nothing
             else, and can never reach a floor that assumes an empty card;
          4. it renders into what's left and dies of OOM.

        Which reads exactly like "selfies fail randomly": the first one after a
        restart works, and then they don't. So the pipeline stays warm only
        while there is still room for her brain to come home beside it.

        On a Mac nothing fails: her brain and the pipeline share the RAM, and
        what does not fit is swapped, so every reply after a selfie waits on
        the disk. The same test, against Metal's budget rather than free VRAM.

        `SELFIE_UNLOAD_WHEN_TIGHT=false` takes the answer as yes.
        """
        if not getattr(self.cfg, "selfie_unload_when_tight", True):
            return True
        if not self.applicable():
            # No local brain to make room for, so nothing this parker can
            # measure says otherwise. It is NOT "nothing competes for the
            # card" — another character's camera does, and that is the
            # card-claim's job (`claim_card`), not this measurement's.
            return True
        free = self._free()
        if free is None:
            free = self._shared()
        if free is None:
            return True                  # can't measure → don't take the speed away
        if free >= self.brain_headroom:
            return True
        log.info("card: %.1f GiB beside the camera, her model needs %.1f — "
                 "not keeping the camera loaded", free, self.brain_headroom)
        return False

    def _await_free(self, before: float) -> bool:
        """Give the unload a moment to actually hand the VRAM back: poll until
        free memory stops growing (or we cross the floor), capped — a slow
        unload must never stall her camera for long.

        Returns whether the card came up to the floor. Two things here were
        learned from the failure log, and both are about *not lying quietly*:

        - Giving up needed more than one flat reading. llama.cpp releases in
          stages, so a single poll where free memory didn't move is a pause,
          not the end — and the old single-poll exit returned after ~1 second
          with the card still full.
        - Every exit says what it saw. The silent "settled higher" return was
          the reason a failing park looked identical in the log to one that
          never ran: "lending the GPU", then nothing, then OOM.
        """
        deadline = time.monotonic() + _WAIT_BUDGET_S
        best = before
        stalls = 0
        free = before
        while time.monotonic() < deadline:
            time.sleep(_WAIT_STEP_S)
            free = self._free()
            if free is None:
                return True                 # can't measure → don't block the render
            if self.floor is not None and free >= self.floor:
                log.info("park: %.1f GiB free — enough for a resident render", free)
                return True
            if free > best + 0.2:           # still climbing; keep waiting
                best, stalls = free, 0
                continue
            stalls += 1
            if stalls >= _SETTLE_POLLS:
                break
        log.warning("park: the unload settled at %.1f GiB free, below the %.0f "
                    "GiB floor — this render will offload. If it keeps "
                    "happening, something else is holding the card.",
                    free, self.floor or 0.0)
        return False

    @contextmanager
    def parked(self):
        """The render's wrapper: park if it buys speed, restore no matter what.

        Yields whether this render is running on borrowed VRAM — the caller
        must release any resident render pipeline BEFORE the `finally` below
        re-pins her brain, because the pipeline and the chat model are exactly
        the two things that don't fit on the card at once."""
        if not self.applicable() or not self.needs_park():
            # The lab shuts the gate before it waits for a quiet moment, and
            # the card can have freed up in between — a decision not to park
            # must never leave turns queued behind a door nobody will open.
            self.gate.open(self)
            yield False
            return
        with self._lock:
            try:
                self.lend()
                yield True
            finally:
                self.give_back()

    def lend(self) -> None:
        """Take every chat model off the card. Only inside `parked()`, which is
        also what gives them back; a render that pauses calls the pair again."""
        from yurios.app.providers import gguf
        from yurios.app.providers.lmstudio import evict
        server = self._server()
        ids = self._ids()
        # Read once, inside the lock: what gets lent is exactly what gets
        # given back, in the window it was in.
        others = self._neighbours()
        free = self._free()
        before = free or 0.0
        log.info("park: lending the GPU to one render — LM Studio %s, "
                 "%d in-process GGUF (%s, floor %.0f)",
                 ids + list(others), self._gguf_resident(),
                 "shared memory" if free is None else f"{before:.1f} GiB free",
                 self.floor or 0.0)
        # usually already shut by the lab; idempotent
        self.gate.close(self, patience_s=self.patience_s)
        if (ids or others) and (server != self._server() or not self._may_park(self._ids())):
            ids, others = [], {}
        self._lent = (server, ids, others, [])
        if ids or others:
            evict(server[0], ids + list(others), api_key=server[1])
        # Also runs with nothing resident: it drops the in-process load
        # gate for the whole render window, so no turn or mind tick can
        # start loading her brain onto the card the render is filling.
        self._lent = (server, ids, others, gguf.park(patience_s=self.patience_s))
        self._await_free(before)

    def give_back(self) -> None:
        """Her brain comes back even if the render died — and the reload is the
        same pinned, TTL-free residency the boot path builds. Idempotent."""
        from yurios.app.providers import gguf
        from yurios.app.providers.lmstudio import ensure_resident
        if self._lent is None:
            self.gate.open(self)
            return
        (server, ids, others, handles), self._lent = self._lent, None
        cfg = self.cfg
        log.info("park: restoring her brain (LM Studio %s, %d GGUF)",
                 ids + list(others), len(handles))
        try:
            # Never restore the previous account's models on a new server.
            if not (ids or others) or server != self._server() or not self._may_park(self._ids()):
                return
            timeout = getattr(cfg, "lmstudio_load_timeout_s", 600.0)
            url, key = server
            if ids:
                ensure_resident(
                    url, ids,
                    context_length=getattr(cfg, "context_length", 0),
                    timeout=timeout, api_key=key)
            # A neighbour's model comes back in its own window, one
            # load each, so one that won't fit can't take the rest down.
            for other, ctx in others.items():
                if server != self._server() or not self._may_park(self._ids()):
                    break
                ensure_resident(url, [other],
                                context_length=ctx, timeout=timeout,
                                api_key=key)
        finally:
            try:
                gguf.unpark(handles)
            finally:
                # Even a failed restore opens the door: the next turn
                # reloads her (LM Studio's JIT, gguf's lazy _load) —
                # the fallback the gate exists to postpone, not prevent.
                self.gate.open(self)
