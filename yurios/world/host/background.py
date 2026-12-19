"""The house's background lane, from the switchboard (SPEC §44).

`mind/lane.py` is the queue every character's own thinking waits in. This is
the house's side of it: the settings it runs on (`MIND_BACKGROUND_SLOTS`, and
the data-disk floor below which it starts nothing new), and the three routes
the switchboard shows it with — what is running and waiting and why, a stream
of the same, and setting a queued job aside.

Owner-or-loopback, like House settings: the lane names what each character is
working on, which is hers.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from yurios.mind.lane import BackgroundLane, shared_lane
from yurios.security import owner_or_loopback

from .hosting import CharacterHost

log = logging.getLogger("world.host")

_GB = 1024 ** 3
HOLD_CHECK_S = 5.0


def _free_bytes(path: Path) -> int:
    return shutil.disk_usage(path).free


def disk_hold(data_dir: Path, min_free_gb: float,
              free_bytes: Callable[[Path], int] = _free_bytes) -> Callable[[], str]:
    """A hold that answers why while the data disk is below `min_free_gb`."""

    def hold() -> str:
        if min_free_gb <= 0:
            return ""
        try:
            free = free_bytes(data_dir)
        except OSError:
            return ""                     # can't tell: hold nothing rather than everything
        if free >= min_free_gb * _GB:
            return ""
        return (f"background work paused: {free / _GB:.1f} GB free on the data disk, "
                f"below MIND_BACKGROUND_MIN_FREE_GB={min_free_gb:g}")

    return hold


def configure(base, lane: BackgroundLane | None = None) -> BackgroundLane:
    """Set the process lane up from the house config; answer it."""
    lane = lane or shared_lane()
    lane.configure(slots=int(getattr(base, "mind_background_slots", 1)),
                   hold=disk_hold(Path(base.data_dir),
                                  float(getattr(base, "mind_background_min_free_gb", 0.0))))
    return lane


async def watch_hold(lane: BackgroundLane) -> None:
    """The disk can fill or recover even when no character is ticking."""
    while True:
        await asyncio.sleep(HOLD_CHECK_S)
        lane.held()


def _require_local(request: Request) -> None:
    if not owner_or_loopback(request):
        raise HTTPException(status_code=403, detail="owner authentication required")


def register(app: FastAPI, host: CharacterHost, require) -> None:  # noqa: ARG001
    lane: BackgroundLane = app.state.lane

    @app.get("/api/house/background")
    async def background(request: Request):
        _require_local(request)
        return lane.snapshot()

    @app.post("/api/house/background/{job_id}/cancel")
    async def cancel(job_id: str, request: Request):
        _require_local(request)
        if not lane.cancel(job_id):
            raise HTTPException(409, "that job is not waiting any more — it has started "
                                     "or already finished")
        return lane.snapshot()

    @app.get("/api/house/background/events")
    async def background_events(request: Request):
        """The lane as it changes: a `background` snapshot per change."""
        _require_local(request)
        server = getattr(request.app.state, "server", None)

        async def stream():
            # Refresh the sticky event before subscribing. Sending a second
            # snapshot ahead of replay could roll the strip back on connect.
            lane.held()
            q = lane.hub.subscribe(viewer=False, body=False)
            try:
                idle = 0
                while not (server and server.should_exit):
                    if await request.is_disconnected():
                        break
                    try:
                        item = await asyncio.wait_for(q.get(), timeout=1.0)
                    except asyncio.TimeoutError:
                        idle += 1
                        if idle >= 10:
                            idle = 0
                            yield ": ping\n\n"
                        continue
                    idle = 0
                    yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
            finally:
                lane.hub.unsubscribe(q)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
