"""Bounded coalescing view queue and single-avatar input lease (SPEC §40.4).

Every browser view connects to YuriOS's ``/ws/worlds/{wid}/view`` proxy rather
than directly to Node. Two invariants protect the shared host event loop and
concurrent tabs:

1. **Snapshot coalescing (``CoalescingViewQueue``):** a slow, mobile, or
   Tailscale tab never blocks the event loop or builds an unbounded backlog.
   Stale ``snapshot`` frames are replaced by the newest one while ``welcome``
   and control frames are preserved in order.
2. **Single-avatar input lease (``InputLeaseManager``):** when multiple tabs
   open the same World, only the active/focused tab holds movement/look/action
   input control over the user's walking avatar; other tabs spectate cleanly
   until they claim the lease.
"""
from __future__ import annotations

import asyncio
import json
from collections import deque
from collections.abc import Callable
from typing import Any

#: Tight client -> world frame ceiling (SPEC §40.4). Never Node's 64 MB capture limit.
MAX_CLIENT_VIEW_FRAME_BYTES = 256 * 1024

#: Client message types gated by the single-avatar input lease (including authoring edits — HIGH-10).
_LEASE_GATED_TYPES = frozenset({"input", "command", "stats", "edit.request", "save.request"})


def is_lease_gated(message: dict[str, Any]) -> bool:
    return str(message.get("type", "")) in _LEASE_GATED_TYPES


class CoalescingViewQueue:
    """Per-viewer outbound queue that coalesces stale ``snapshot`` frames.

    Control frames (``welcome``, ``lease``, ``error``, ``edit.result``, etc.) go
    into a bounded FIFO deque and are always sent ahead of the single latest
    ``snapshot`` slot. Putting is non-blocking so a stalled client can never
    stall the shared FastAPI event loop.
    """

    def __init__(self, *, max_control: int = 128) -> None:
        self._max_control = max_control
        self._control: deque[str] = deque()
        self._latest_snapshot: str | None = None
        self._event = asyncio.Event()
        self._closed = False
        self.dropped_snapshots = 0
        self.dropped_control = 0

    def put_frame(self, text: str, *, is_snapshot: bool | None = None) -> None:
        if self._closed:
            return
        if is_snapshot is None:
            # Fast-path check without full JSON parse when possible.
            is_snapshot = '"type":"snapshot"' in text[:48] or '"type": "snapshot"' in text[:48]
        if is_snapshot:
            if self._latest_snapshot is not None:
                self.dropped_snapshots += 1
            self._latest_snapshot = text
        else:
            if len(self._control) >= self._max_control:
                self._control.popleft()
                self.dropped_control += 1
            self._control.append(text)
        self._event.set()

    def close(self) -> None:
        self._closed = True
        self._event.set()

    async def get(self) -> str | None:
        """Return the next frame to send, or ``None`` once closed and drained."""
        while True:
            if self._control:
                return self._control.popleft()
            if self._latest_snapshot is not None:
                frame = self._latest_snapshot
                self._latest_snapshot = None
                return frame
            if self._closed:
                return None
            self._event.clear()
            await self._event.wait()


class InputLeaseManager:
    """Single-avatar input lease across concurrent browser tabs viewing one World."""

    def __init__(self) -> None:
        self._viewers: dict[str, Callable[[str], None]] = {}
        self._order: list[str] = []
        self._holder: str | None = None

    @property
    def holder(self) -> str | None:
        return self._holder

    @property
    def viewer_count(self) -> int:
        return len(self._viewers)

    def is_holder(self, tab_id: str) -> bool:
        return self._holder == tab_id

    def register(self, tab_id: str, notify: Callable[[str], None]) -> bool:
        """Register a viewer tab. Returns True if it received the initial lease."""
        self._viewers[tab_id] = notify
        if tab_id not in self._order:
            self._order.append(tab_id)
        if self._holder is None:
            self._holder = tab_id
        self._broadcast_lease()
        return self._holder == tab_id

    def claim(self, tab_id: str) -> tuple[bool, str | None]:
        """Transfer the lease to ``tab_id``.

        Returns ``(changed, previous_holder)`` so the proxy can release any
        held movement keys when the holder switches.
        """
        if tab_id not in self._viewers:
            return False, None
        previous = self._holder
        if previous == tab_id:
            self._send_lease(tab_id)
            return False, previous
        self._holder = tab_id
        self._broadcast_lease()
        return True, previous

    def unregister(self, tab_id: str) -> bool:
        """Remove a viewer tab. Returns True if the disconnecting tab held the lease."""
        was_holder = self._holder == tab_id
        self._viewers.pop(tab_id, None)
        if tab_id in self._order:
            self._order.remove(tab_id)
        if was_holder:
            self._holder = self._order[0] if self._order else None
        if self._viewers:
            self._broadcast_lease()
        return was_holder

    def _lease_payload(self, tab_id: str) -> str:
        return json.dumps({
            "type": "lease",
            "active": self._holder == tab_id,
            "holder": self._holder,
            "viewers": len(self._viewers),
        })

    def _send_lease(self, tab_id: str) -> None:
        cb = self._viewers.get(tab_id)
        if cb is not None:
            cb(self._lease_payload(tab_id))

    def _broadcast_lease(self) -> None:
        for tid in list(self._viewers):
            self._send_lease(tid)
