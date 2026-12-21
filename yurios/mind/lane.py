"""The house's background lane (SPEC §44): one queue for every character's own thinking.

A host is one process holding every character on the node, and before this
each mind decided alone when to think. Four characters whose nights fell due
together, or whose free time and goal steps landed on the same minute, all
reached for the model at once: on one local model server that is four calls
queued behind each other and behind your conversation, and on one GPU it is
the night `world/vram.py` describes. DREAM already queued on its own lock
(`dreamjobs._NIGHT_LOCK`); goal steps, free time, reading and blocks did not.

The lane is where they all wait. A tick whose one intention is her own
thinking takes a slot before it acts and gives it back when the act ends.
Preparing a reach-out is work, delivering it goes straight to Gate 2.
What the lane decides:

- **How many at once.** `MIND_BACKGROUND_SLOTS`, one by default. 0 lifts the
  limit, for a house whose models are hosted and so share no card.
- **Who goes next.** Work you asked for or she promised you (`user:` and
  `promise:` goals, a document you handed her) before work of her own, and her
  own before DREAM and maintenance. Within one rank the character served least
  recently goes first, then arrival order: a character that thinks a lot cannot
  starve one that thinks rarely. Strict between ranks; a mind ticks one
  intention at a time, so each character has at most one place in the queue.
- **Whether to start at all.** The host can hold the lane with a reason (the
  data disk running out). A held lane starts nothing new; a slot already
  running finishes its step. DECIDE reads the hold first, so a held character
  still says, greets, answers signals and reaches out: only her thinking waits.
- **What you can take back.** A queued job can be set aside from the
  switchboard. That one piece of work stays out of DECIDE for
  `SET_ASIDE_S`, then comes back; nothing she was doing is interrupted.

What it is not: a scheduler of conversation. Chat turns never pass through it,
and a slot holder still gives way to you at the model's door (§17.4).

Time comes from the caller. The lane is process-wide and minds each carry
their injected clock, so every timestamp here is the asking mind's `clock.now()`
and the lane itself reads no clock: the VirtualClock battery stays deterministic.
"""
from __future__ import annotations

import asyncio
import itertools
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from yurios.kernel.clock import Clock
from yurios.kernel.hub import EventHub

log = logging.getLogger("mind.lane")

#: The ranks, best first (see the module docstring).
REQUESTED, OWN, MAINTENANCE = 0, 1, 2
RANK_NAMES = {REQUESTED: "asked for", OWN: "her own", MAINTENANCE: "maintenance"}
#: How long a job set aside from the switchboard stays out of DECIDE.
SET_ASIDE_S = 3600.0


class LaneHeld(Exception):
    """The lane starts nothing new right now; `reason` says why."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class LaneCancelled(Exception):
    """The owner set this queued job aside before it started."""


class LaneDeferred(Exception):
    """A queued waiter left the queue early because a newer event woke its mind."""


@dataclass(eq=False)
class Job:
    id: str
    character: str
    name: str
    key: str
    what: str
    rank: int
    seq: int
    queued_at: float
    clock: Clock = field(repr=False)
    future: asyncio.Future[None] = field(repr=False)
    ready: Callable[[], bool] | None = field(default=None, repr=False)
    started_at: float | None = None

    def waiting(self) -> bool:
        return not self.future.done() and not self.future.get_loop().is_closed()

    def view(self) -> dict[str, Any]:
        return {"id": self.id, "character": self.character, "name": self.name,
                "what": self.what, "rank": RANK_NAMES.get(self.rank, str(self.rank)),
                "queued_at": self.queued_at, "started_at": self.started_at}


class BackgroundLane:
    """See the module docstring. One per process: `shared_lane()`."""

    def __init__(self, slots: int = 1):
        self.slots = max(0, int(slots))
        self.hub = EventHub()
        self._hold: Callable[[], str] | None = None
        self._reason = ""
        self._queued: list[Job] = []
        self._running: list[Job] = []
        self._served: dict[str, int] = {}          # character → grant number
        self._grants = itertools.count(1)
        self._seq = itertools.count(1)
        self._set_aside: dict[tuple[str, str], float] = {}

    # ---- configuration ---------------------------------------------------------

    def configure(self, *, slots: int | None = None,
                  hold: Callable[[], str] | None = None) -> None:
        """The host's settings. `hold` answers a reason to start nothing, or ''."""
        if slots is not None:
            self.slots = max(0, int(slots))
        self._hold = hold
        self._dispatch()
        self._publish()

    def held(self) -> str:
        """Refresh the hold and release waiters to finish their ticks if it starts."""
        try:
            reason = self._hold() if self._hold else ""
        except Exception:                      # noqa: BLE001 — a broken probe holds nothing
            log.warning("the lane's hold check failed", exc_info=True)
            reason = ""
        if reason != self._reason:
            self._reason = reason
            if reason:
                for job in self._queued:
                    if job.waiting():
                        job.future.set_exception(LaneHeld(reason))
                self._queued.clear()
            self._publish()
        return reason

    def set_aside_until(self, character: str, key: str, now: float) -> float | None:
        """When work set aside for this character comes back, if it is still out."""
        until = self._set_aside.get((character, key))
        if until is None:
            return None
        if now >= until:
            del self._set_aside[(character, key)]
            return None
        return until

    # ---- the slot --------------------------------------------------------------

    @asynccontextmanager
    async def slot(self, *, character: str, name: str, key: str, what: str,
                   rank: int, clock: Clock,
                   ready: Callable[[], bool] | None = None,
                   interrupt: asyncio.Event | None = None) -> AsyncIterator[Job]:
        """Wait for a slot, hold it for the body, give it back however it ends.

        Raises `LaneHeld` without queueing when the lane is held,
        `LaneCancelled` if the owner sets the job aside while it waits, and
        `LaneDeferred` if *interrupt* fires while waiting. A cancelled waiter
        (her mind stopped) leaves the queue as it goes."""
        reason = self.held()
        if reason:
            raise LaneHeld(reason)
        seq = next(self._seq)
        job = Job(id=f"bg{seq}", character=character, name=name or character,
                  key=key, what=what, rank=rank, seq=seq, queued_at=clock.now(), clock=clock,
                  future=asyncio.get_running_loop().create_future(), ready=ready)
        self._queued.append(job)
        self._dispatch()
        if job.waiting():
            log.info("background: %s queued %r (%s)", job.name, job.what,
                     self._behind(job) or "waiting for a slot")
        self._publish()
        try:
            if job.waiting() and interrupt is not None:
                if interrupt.is_set():
                    raise LaneDeferred("woken by a newer event")
                wake_task: asyncio.Future[Any] = asyncio.create_task(interrupt.wait())
                waiters: set[asyncio.Future[Any]] = {job.future, wake_task}
                try:
                    await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    if not wake_task.done():
                        wake_task.cancel()
                    await asyncio.gather(wake_task, return_exceptions=True)
                if not job.future.done():
                    raise LaneDeferred("woken by a newer event")
            await job.future
            yield job
        finally:
            # A hold or owner cancellation already removed the waiter. A
            # task cancellation can race a grant, so check both lists.
            if job in self._queued or job in self._running:
                self._forget(job)
                self._dispatch()
                self._publish()

    def poke(self) -> None:
        """Re-check queued jobs whose readiness may have changed (e.g. chat ended)."""
        if self._queued and self._free():
            self._dispatch()
            self._publish()

    def cancel(self, job_id: str) -> bool:
        """Set a queued job aside. A running one is not stopped: False."""
        for job in self._queued:
            if job.id == job_id and job.waiting():
                self._queued.remove(job)
                self._set_aside[(job.character, job.key)] = job.clock.now() + SET_ASIDE_S
                job.future.set_exception(LaneCancelled("set aside by the owner"))
                self._publish()
                log.info("background: %s's %r set aside by the owner", job.name, job.what)
                return True
        return False

    # ---- what the switchboard shows -----------------------------------------------

    def snapshot(self) -> dict[str, Any]:
        self.held()
        return self._view()

    def _view(self) -> dict[str, Any]:
        queued = sorted(self._queued, key=self._order)
        return {
            "slots": self.slots,
            "held": self._reason,
            "running": [job.view() for job in self._running],
            "queued": [{**job.view(), "position": i + 1,
                        "reason": self._behind(job) or "waiting for a slot"}
                       for i, job in enumerate(queued)],
        }

    # ---- internals ---------------------------------------------------------------

    def _order(self, job: Job) -> tuple[int, int, int]:
        return (job.rank, self._served.get(job.character, 0), job.seq)

    def _free(self) -> bool:
        return self.slots == 0 or len(self._running) < self.slots

    def _dispatch(self) -> None:
        # The disk may have filled while the previous slot was running.
        if self.held():
            return
        # A future left by a loop that has closed (a test's, a restarted
        # server's) can never be awaited again: drop it rather than wake it.
        self._queued = [job for job in self._queued if job.waiting()]
        while self._queued and self._free():
            eligible = [job for job in self._queued
                        if job.ready is None or job.ready()]
            if not eligible:
                break
            job = min(eligible, key=self._order)
            self._queued.remove(job)
            job.started_at = job.clock.now()
            self._running.append(job)
            self._served[job.character] = next(self._grants)
            job.future.set_result(None)

    def _forget(self, job: Job) -> None:
        if job in self._queued:
            self._queued.remove(job)
        if job in self._running:
            self._running.remove(job)

    def _behind(self, job: Job) -> str:
        if self._running:
            first = self._running[0]
            return f"behind {first.name}: {first.what}"
        return ""

    def _publish(self) -> None:
        # A grant attempt can itself discover and publish a new hold.
        view = self._view()
        if self.hub.sticky.get("background") != {"type": "background", **view}:
            self.hub.publish("background", view, sticky="background")


_SHARED: BackgroundLane | None = None


def shared_lane() -> BackgroundLane:
    """The process-wide lane. Module-global for the reason `dreamjobs._NIGHT_LOCK`
    and `vram.shared_gate()` are: every character builds her own mind, and none
    of them should have to know they share one machine."""
    global _SHARED
    if _SHARED is None:
        _SHARED = BackgroundLane()
    return _SHARED
