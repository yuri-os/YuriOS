"""Process-wide admission control for model inference.

Every provider on an event loop shares one gate.  Keeping gates loop-local avoids
binding asyncio primitives to a loop other than the one using them while still
making independently constructed chat and utility providers contend globally.

Waiters are admitted by priority (lowest number first, FIFO within a priority)
so an interactive chat turn jumps ahead of queued background mind/utility calls
on a single-slot local model.
"""
from __future__ import annotations

import asyncio
import heapq
import threading
import weakref
from contextlib import asynccontextmanager
from typing import AsyncIterator


DEFAULT_ACTIVE = 1
DEFAULT_QUEUE = 8

CHAT_PRIORITY = 0
DEFAULT_PRIORITY = 5
UTILITY_PRIORITY = 10


class InferenceBusy(RuntimeError):
    """Raised when inference is active and its bounded waiting queue is full."""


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

    @property
    def waiting(self) -> int:
        return self._waiting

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
