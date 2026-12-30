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

from yurios import activity
from yurios.mind.lane import BackgroundLane, shared_lane
from yurios.security import is_direct_local, json_object, owner_or_loopback, require_json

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


def configure(base, lane: BackgroundLane | None = None, *,
              policy: activity.Policy | None = None) -> BackgroundLane:
    """Set the process lane up from the house config; answer it."""
    lane = lane or shared_lane()
    disk = disk_hold(Path(base.data_dir), float(getattr(base, "mind_background_min_free_gb", 0.0)))
    lane.configure(slots=int(getattr(base, "mind_background_slots", 1)),
                   hold=lambda: "Paused in House settings" if policy and policy.paused else disk())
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

    # Owner controls share the existing SSE connection. Tokens tie a displayed
    # choice to this boot, character generation, account and effective route.
    if host is None:  # isolated lane without a character registry
        return
    policy = host.activity

    def token(record, cfg) -> str:
        return activity.review_token(host.activity_nonce, record, cfg)

    def snapshot(request: Request) -> dict:
        rows = []
        for record in host.registry:
            if record.lifecycle.review_required:
                continue
            try:
                cfg = host.effective_config(record)
            except ValueError:
                continue
            binding = cfg._activity
            assert binding is not None
            saved = policy.data["characters"].get(binding.character)
            remote = not activity.local(cfg, cfg.chat_model)
            utility_remote = not activity.local(cfg, cfg.utility_model)
            rt = host.runtime(record.id)
            rows.append({
                "id": record.id, "name": record.display.name or record.id,
                "token": token(record, cfg), "mode": binding.mode(cfg),
                "allow": sorted(binding.grants(cfg)),
                "review": (bool(saved.get("review") or binding.lapsed(cfg))
                           if saved else activity.uses_online(cfg)),
                "chat": activity.label(cfg, cfg.chat_model),
                "utility": activity.label(cfg, cfg.utility_model),
                "inherited": not record.models.chat, "inherits_utility": not record.models.utility, "remote": remote,
                "utility_remote": utility_remote, **activity.optional_services(cfg),
                "mind": record.loops.mind, "hands": record.loops.hands and cfg.mind_tools_enabled,
                "autonomy": binding.allows(cfg, "autonomy") and record.loops.mind,
                "reply": binding.allows(cfg, "reply"),
                "summaries": record.loops.utility, "dream": record.loops.dream,
                "memory_restart": bool(rt and binding.allows(cfg, "recall")
                                       and rt.memory_needs_restart),
                "budget": rt.mind.budget.snapshot() if rt and getattr(rt, "mind", None) else None,
                "counts": {p: n for (c, p), n in policy.counts.copy().items()
                           if c == binding.character},
            })
        return {"boot_id": host.boot_id, "revision": policy.data["revision"],
                "local": is_direct_local(request), "problem": policy.problem,
                "paused": policy.paused, "characters": rows,
                "quiet_until": policy.data["quiet_until"] if policy.quiet() else 0}

    @app.get("/api/house/activity")
    async def get_activity(request: Request):
        _require_local(request)
        return snapshot(request)

    @app.post("/api/house/activity")
    async def update_activity(request: Request):
        _require_local(request)
        require_json(request)
        body = await json_object(request)
        async with host.activity_lock:
            if body.get("boot_id") != host.boot_id or body.get("revision") != policy.data["revision"]:
                raise HTTPException(409, "Refresh and review the current activity settings.")
            target = ""
            row = None
            action = body.get("action", "")
            if not action:
                record = host.registry.get(str(body.get("id", "")))
                if not record or record.lifecycle.review_required:
                    raise HTTPException(409, "Review this companion on the switchboard first.")
                cfg = host.effective_config(record)
                if body.get("token") != token(record, cfg):
                    raise HTTPException(409, "The connection or companion changed. Review it again.")
                target = activity.key(record)
                try:
                    row = activity.choice(body.get("mode"), body.get("allow"), cfg)
                except ValueError as exc:
                    raise HTTPException(400, str(exc)) from exc
            elif action not in ("pause", "resume", "quiet", "unquiet"):
                raise HTTPException(400, "Unknown activity control.")
            try:
                await asyncio.to_thread(policy.change, body["revision"], character=target,
                                        action=action, row=row)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            except OSError as exc:
                raise HTTPException(503, "Could not save activity settings.") from exc
            lane.held()
            host.publish_activity()
            for record in host.registry:
                if target and target != activity.key(record):
                    continue
                if rt := host.runtime(record.id):
                    try:
                        await rt.permissions_changed(mind=record.loops.mind)
                    except Exception:  # noqa: BLE001 — saved already, and the others are waiting
                        log.exception("%s did not catch up with the activity settings", record.id)
            return snapshot(request)
