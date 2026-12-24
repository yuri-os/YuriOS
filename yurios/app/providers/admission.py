"""Process-wide admission control for model inference.

Every provider on an event loop shares one gate.  Keeping gates loop-local avoids
binding asyncio primitives to a loop other than the one using them while still
making independently constructed chat and utility providers contend globally.

Waiters are admitted by priority (lowest number first, FIFO within a priority)
so an interactive chat turn jumps ahead of queued background mind/utility calls
on a single-slot local model.

Priority only orders the queue: a call already holding the slot keeps it. So the
gate also knows when a person is waiting for a reply anywhere on the node
(`person_waiting`), and background work that opts in (`gives_way`) stands down
for them instead of holding the model in front of them (SPEC §2.6). Reading her
prompt ahead (SPEC §2.4) stands down for any chat call at all, her own greeting
included: it is only worth doing while the model has nothing better to do.
"""
from __future__ import annotations

import asyncio
import heapq
import threading
import weakref
from contextlib import asynccontextmanager
from contextvars import ContextVar
from typing import AsyncIterator, Awaitable, Callable, TypeVar


DEFAULT_ACTIVE = 1
DEFAULT_QUEUE = 8

CHAT_PRIORITY = 0
DEFAULT_PRIORITY = 5
UTILITY_PRIORITY = 10
IDLE_PRIORITY = 20       # reading her prompt ahead: behind everything (SPEC §2.4)

T = TypeVar("T")


class InferenceBusy(RuntimeError):
    """Raised when inference is active and its bounded waiting queue is full."""


class GaveWay(Exception):
    """A background model call stood down because a person is waiting for a
    reply (SPEC §2.6). Not a failure: the work is owed, and its caller does it
    again once nobody is waiting."""


class _Waiting:
    """One person waiting for her reply, somewhere on this node."""

    __slots__ = ("_gate", "_open", "handed_off")

    def __init__(self, gate: InferenceAdmission):
        self._gate = gate
        self._open = True
        self.handed_off = False

    @property
    def open(self) -> bool:
        return self._open

    def follow(self, task: asyncio.Task) -> None:
        """Transfer the mark to a voice pump created in this context.

        The task inherited the mark for reply_given(). Its callback also
        covers cancellation before the pump even starts.
        """
        task.add_done_callback(lambda _: self.release())
        self.handed_off = True

    def release(self) -> None:
        """They have their reply, or never will. Idempotent."""
        if self._open:
            self._open = False
            self._gate._left()


class InferenceAdmission:
    """An asyncio inference gate with bounded active and waiting populations."""

    def __init__(self, active: int = DEFAULT_ACTIVE, queue: int = DEFAULT_QUEUE):
        if active < 1:
            raise ValueError("active must be at least 1")
        if queue < 0:
            raise ValueError("queue must not be negative")
        self._limit = active
        self._active = 0
        self._queue_limit = queue
        self._waiters: list[tuple[int, int, asyncio.Future[None]]] = []
        self._seq = 0
        self._waiting = 0
        self._persons = 0
        self._quiet = asyncio.Event()
        self._quiet.set()
        self._giving_way: set[asyncio.Task] = set()
        self._gave_way: set[asyncio.Task] = set()
        self._idle_work: set[asyncio.Task] = set()

    @property
    def waiting(self) -> int:
        return self._waiting

    @property
    def persons_waiting(self) -> int:
        """People waiting for a reply on this node right now (SPEC §2.6)."""
        return self._persons

    def person_arrived(self) -> _Waiting:
        """A person is waiting for her reply: every call that gives way stands
        down now, queued or mid-generation, and none starts until they have it.
        Release the returned mark when the reply is done (`reply_given`)."""
        self._persons += 1
        self._quiet.clear()
        self._stand_down(self._giving_way)
        return _Waiting(self)

    def _stand_down(self, tasks: set[asyncio.Task]) -> None:
        for task in list(tasks):
            if not task.done():
                self._gave_way.add(task)
                task.cancel()

    def _left(self) -> None:
        self._persons = max(0, self._persons - 1)
        if not self._persons:
            self._quiet.set()

    async def quiet(self) -> None:
        """Return once nobody on the node is waiting for a reply."""
        while self._persons:
            await self._quiet.wait()

    async def gives_way(self, call: Callable[[], Awaitable[T]], *,
                        idle: bool = False) -> T:
        """Run one background model call that a person's turn may take back.

        `idle` is work with nothing owed behind it: any chat call takes the
        model back from it, not only one a person is waiting on.

        Raises `GaveWay` without starting it while someone is waiting, and
        cancels it — in the queue or mid-generation — when someone arrives:
        cancelling is what makes a local model stop generating and frees the
        slot for their reply. A cancel from outside (shutdown) stays a cancel.
        """
        if self._persons:
            raise GaveWay("a person is waiting for a reply")
        task = asyncio.ensure_future(call())
        self._giving_way.add(task)
        if idle:
            self._idle_work.add(task)
        try:
            return await task
        except asyncio.CancelledError:
            current = asyncio.current_task()
            if task in self._gave_way and not (current and current.cancelling()):
                raise GaveWay("a person is waiting for a reply") from None
            raise
        finally:
            self._giving_way.discard(task)
            self._idle_work.discard(task)
            self._gave_way.discard(task)

    @property
    def active(self) -> int:
        """Calls holding a slot right now — whether the model is in use."""
        return self._active

    def _prune_waiters(self) -> None:
        while self._waiters and self._waiters[0][2].done():
            heapq.heappop(self._waiters)

    def _wake_next(self) -> None:
        while self._waiters and self._active < self._limit:
            _prio, _seq, fut = heapq.heappop(self._waiters)
            if not fut.done():
                self._active += 1
                fut.set_result(None)
                return

    async def acquire(self, *, priority: int = DEFAULT_PRIORITY) -> None:
        if priority <= CHAT_PRIORITY:
            self._stand_down(self._idle_work)
        self._prune_waiters()
        if self._active < self._limit and not self._waiters:
            self._active += 1
            return
        if self._waiting >= self._queue_limit:
            raise InferenceBusy("inference queue is full")
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[None] = loop.create_future()
        self._seq += 1
        self._waiting += 1
        heapq.heappush(self._waiters, (priority, self._seq, fut))
        try:
            await fut
        except BaseException:
            # If the future was resolved right as cancellation landed, give the
            # slot back so it is never leaked.
            if fut.done() and not fut.cancelled():
                self.release()
            raise
        finally:
            self._waiting -= 1

    def release(self) -> None:
        self._active = max(0, self._active - 1)
        self._wake_next()

    @asynccontextmanager
    async def slot(self, priority: int = DEFAULT_PRIORITY) -> AsyncIterator[InferenceAdmission]:
        await self.acquire(priority=priority)
        try:
            yield self
        finally:
            self.release()

    async def __aenter__(self) -> InferenceAdmission:
        await self.acquire(priority=DEFAULT_PRIORITY)
        return self

    async def __aexit__(self, exc_type, exc, traceback) -> None:
        self.release()


_gates: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, InferenceAdmission]
_gates = weakref.WeakKeyDictionary()
_gates_lock = threading.Lock()


def inference_admission() -> InferenceAdmission:
    """Return the shared inference gate for the running event loop."""
    loop = asyncio.get_running_loop()
    with _gates_lock:
        gate = _gates.get(loop)
        if gate is None:
            gate = InferenceAdmission()
            _gates[loop] = gate
        return gate


#: The mark of the person whose turn this context is running, if any.
_WAITING: ContextVar[_Waiting | None] = ContextVar("yurios_person_waiting",
                                                  default=None)


@asynccontextmanager
async def person_waiting(waiting: bool = True) -> AsyncIterator[_Waiting | None]:
    """Mark the turn this context runs as a person waiting for her reply
    (SPEC §2.6), from the moment their line arrives — before the character's
    turn lock, which the last turn's memory write may still be holding.

    The mark lifts when the post-turn pipeline starts (`reply_given`): from
    there her reply is drawn, and her own memory write must not give way to
    the very turn it is writing down. It lifts on the way out regardless.
    `waiting=False` marks nothing (her own greeting, another resident)."""
    if not waiting:
        yield None
        return
    mark = inference_admission().person_arrived()
    token = _WAITING.set(mark)
    try:
        yield mark
    finally:
        if not mark.handed_off:
            mark.release()
        _WAITING.reset(token)


def waited_on() -> bool:
    """Is a person waiting for the reply this context is making?"""
    mark = _WAITING.get()
    return mark is not None and mark.open


def reply_given() -> None:
    """The reply this context's person was waiting for is done (SPEC §2.6)."""
    mark = _WAITING.get()
    if mark is not None:
        mark.release()
