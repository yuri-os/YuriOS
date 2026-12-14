"""The event hub (SPEC §4, §10) — the single outbound bus to the frontends.

This is YuriOS's `EventHub` (host/http_api.py), ported: every host→frontend
event — chat messages, drafts, puppet commands, scene changes — is one typed
JSON dict fanned out to every subscriber, drained by the `/api/events` SSE
route. One bus, many event types, instead of one socket per concern; the shape
Build #4 converges on as it grows toward the YuriOS runtime (SPEC §28).

Two rules carried over from the pieces it replaces:

  - **A stalled client loses events; it never blocks the publisher** (the
    YuriOS EventHub rule, previously enforced per-viewer in `VrmController`):
    puts are non-blocking, a full queue drops.
  - **Sticky replay** (previously `VrmController._sticky`): current state —
    rain, material tints, pending timers — is remembered under a key and
    replayed to every new subscriber, so a reload starts from the live truth.

Publishes are safe from the event loop *or* a worker thread (the TTS synth
thread, a demo script): off-loop calls hop in via `call_soon_threadsafe`.
Before any subscriber has ever attached there is no loop to hop to — sticky
state is still recorded, live fan-out is skipped (nobody is listening).
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict, Hashable, List, Optional

log = logging.getLogger("kernel.hub")


class EventHub:
    """Fan-out of typed host events to every attached frontend."""

    def __init__(self, max_queue: int = 256):
        self._max_queue = max_queue
        self._queues: List[asyncio.Queue] = []
        # Chat rooms and the live CLI. Channel adapters and the mind debug
        # page drain `_queues` too, but they are not company — presence uses
        # this list (SPEC §10, §16.2, §24.3).
        self._viewers: List[asyncio.Queue] = []
        # The viewers that draw her: the sanctuary and the Live2D room. The
        # text room is company with no face on screen, and the situation block
        # says which is true right now (SPEC §2.5).
        self._body_viewers: List[asyncio.Queue] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        # sticky state, replayed on subscribe (SPEC §4): key → last event
        self.sticky: Dict[Hashable, Dict[str, Any]] = {}

    # ---- publish (any thread) ----

    def publish(self, type_: str, payload: Dict[str, Any],
                sticky: Optional[Hashable] = None) -> None:
        """Fan one event out to every subscriber. `sticky` keys the event for
        replay to future subscribers (the last event per key wins)."""
        event = {"type": type_, **payload}
        if sticky is not None:
            self.sticky[sticky] = event
        loop = self._loop
        if loop is None or loop.is_closed():
            return                                # no subscriber has ever attached
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._fan(event)
        else:                                     # a worker thread (TTS, a script)
            loop.call_soon_threadsafe(self._fan, event)

    def clear_sticky(self, key: Hashable) -> None:
        """Remove a sticky replay entry once its state is terminal (HIGH-15)."""
        self.sticky.pop(key, None)

    def _fan(self, event: Dict[str, Any]) -> None:
        for q in list(self._queues):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                # a stalled client loses events; it never blocks the publisher
                log.debug("subscriber queue full; dropping %s", event.get("type"))

    # ---- subscribe (on the loop; called by the /api/events route) ----

    def subscribe(self, *, viewer: bool = False, body: bool = True) -> asyncio.Queue:
        """Register a subscriber; returns its queue, pre-loaded with sticky state.

        `viewer=True` is a chat room (or the live CLI) on `/api/events` — that
        is presence. Channel adapters and the mind debug page (`presence=0`)
        drain the same bus with the default: they are not company
        (SPEC §10, §16.2, §24.3). `body=False` is a viewer that draws no body
        — the text room — so it never counts toward `body_viewers` (§2.5).
        """
        self._loop = asyncio.get_running_loop()
        sticky_snapshot = list(self.sticky.values())
        q: asyncio.Queue = asyncio.Queue(
            maxsize=max(self._max_queue, len(sticky_snapshot)))
        for event in sticky_snapshot:
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                log.debug("subscriber queue full during sticky replay; dropping %s",
                          event.get("type"))
                break
        self._queues.append(q)
        if viewer:
            self._viewers.append(q)
            if body:
                self._body_viewers.append(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        if q in self._queues:
            self._queues.remove(q)
        if q in self._viewers:
            self._viewers.remove(q)
        if q in self._body_viewers:
            self._body_viewers.remove(q)

    @property
    def subscribers(self) -> int:
        return len(self._queues)

    @property
    def viewers(self) -> int:
        """Chat rooms and the live CLI. Not adapters, not the mind debug page."""
        return len(self._viewers)

    @property
    def body_viewers(self) -> int:
        """Rooms with her body on screen right now (SPEC §2.5)."""
        return len(self._body_viewers)
