"""Optional display copy of a reply's reasoning (SPEC §2.6).

Only a room answering a user installs an observer. The same model can be
streaming for the mind in another task. Never put this on the model itself.
"""
from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

CURRENT: ContextVar[Thoughts | None] = ContextVar("reply_thoughts", default=None)
MAX_CHARS = 128 * 1024


class Thoughts:
    """Accumulate observed intervals, stopping between model calls for tools."""

    def __init__(self, now: Callable[[], float], send: Callable[[dict], None]):
        self.now = now
        self.send = send
        self.id = uuid.uuid4().hex
        self._parts: list[str] = []
        self._length = 0
        self.elapsed = 0.0
        self.started: float | None = None
        self.sent = 0
        self.last_update = 0.0
        self.truncated = False
        self.tokens = 0
        self.counted = 0
        self.passes = 0
        self.summary = False

    @property
    def text(self) -> str:
        return "".join(self._parts)

    @contextmanager
    def observe(self) -> Iterator[None]:
        token = CURRENT.set(self)
        try:
            yield
        finally:
            CURRENT.reset(token)
            if self.sent:
                self.send({"id": self.id, "clear": True})

    def push(self, part: str, *, summary: bool = False) -> None:
        first = self.started is None
        if first and not part.strip():
            return
        now = self.now()
        if first:
            self.started = now
            self.passes += 1
            if self._length:
                part = "\n\n" + part
        self.summary |= summary
        space = MAX_CHARS - self._length
        self.truncated |= len(part) > space
        if space and part:
            self._parts.append(part[:space])
            self._length += len(self._parts[-1])
        if first or (space and now - self.last_update >= 0.12):
            self._emit(now)

    def _emit(self, now: float) -> None:
        # Only the delta goes over the shared, bounded SSE queue. The complete
        # copy is fetched on expansion after commit, even if a delta was lost.
        self.send({**self.metadata(now), "delta": "".join(self._parts[self.sent:]),
                   "active": self.started is not None})
        self.sent = len(self._parts)
        self.last_update = now

    def stop(self) -> None:
        if self.started is not None:
            now = self.now()
            self.elapsed += max(0, now - self.started)
            self.started = None
            self._emit(now)

    def metadata(self, now: float) -> dict:
        seconds = self.elapsed
        if self.started is not None:
            seconds += max(0, now - self.started)
        data: dict = {"id": self.id, "ms": round(seconds * 1000)}
        if self.truncated:
            data["truncated"] = True
        if self.summary:
            data["summary"] = True
        if self.tokens and self.counted == self.passes:
            data["tokens"] = self.tokens
        return data
