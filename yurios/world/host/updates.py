"""Updates from House settings (SPEC §45.8; the machinery is yurios/update.py).

The Program panel checks for a newer version, installs it and rolls it back
without a terminal. Installing stops this very server, so the server never does
the work itself: it starts `yurios update install --yes` (or `rollback`) as a
process of its own, which writes each step to `.yurios/updates/state.json`. The
page follows that file through `/api/house/update/events`; an EventSource
reconnects by itself while the house restarts, and the new house serves the
same stream.

Owner-or-loopback, like the rest of House settings: these replace the program.
"""
from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse

from yurios import daemon, datalayout, paths, proc, update
from yurios.security import owner_or_loopback

from .hosting import CharacterHost

log = logging.getLogger("world.host")

#: How often the stream looks at the state file.
POLL_S = 0.5


def _require_local(request: Request) -> None:
    if not owner_or_loopback(request):
        raise HTTPException(status_code=403, detail="owner authentication required")


def _root() -> Path:
    return daemon.install_root()


def describe(root: Path) -> dict[str, Any]:
    """What the Program panel shows."""
    info = paths.build_info() or {}
    state = update.read_state(root)
    program = update.running_program()
    found = update.previous_program(root, program)
    previous = found.name if found else None
    try:
        layout = datalayout.read(root)["layout"]
    except ValueError:
        layout = None
    from_layout = int((state or {}).get("from_layout") or 1)
    snapshots = sorted((update.updates_dir(root) / "snapshots").glob("*.tar"))
    return {
        "version": paths.program_version(),
        "commit": str(info.get("commit") or "")[:12],
        "packaged": paths.packaged(),
        "target": update.target(),
        "program": str(program or "") or None,
        "can_update": program is not None,
        "state": state,
        "busy": update.in_progress(state),
        "previous": previous,
        "previous_version": update.version_of(previous) if previous else None,
        "rollback_needs_data": bool(previous and layout is not None and layout > from_layout),
        "snapshots": [{"name": s.name, "size": s.stat().st_size} for s in snapshots],
    }


def _spawn(root: Path, args: list[str]) -> None:
    program = update.running_program()
    if program is None:
        raise HTTPException(409, "this program isn't running from its AppImage file or the "
                                 "Windows installer's folder, so it can't replace itself")
    log_file = update.updates_dir(root) / "update.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    with open(log_file, "ab") as out:
        # Detached: it outlives this server, which it stops (proc.py).
        proc.spawn_detached([*update.program_argv(program), "update", *args], cwd=root,
                            stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)


def register(app: FastAPI, host: CharacterHost, require) -> None:  # noqa: ARG001
    @app.get("/api/house/update")
    async def update_info(request: Request):
        _require_local(request)
        return await asyncio.to_thread(describe, _root())

    @app.post("/api/house/update/check")
    async def update_check(request: Request):
        """Fetch and verify the release manifest. Says what's offered; installs nothing."""
        _require_local(request)
        if not paths.packaged():
            raise HTTPException(409, "a source checkout updates with git: git pull, then "
                                     "./install.sh")
        try:
            release = await asyncio.to_thread(update.fetch)
        except update.UpdateError as exc:
            raise HTTPException(502, str(exc)) from exc
        return update.offer(release).to_dict()

    @app.post("/api/house/update/install")
    async def update_install(request: Request):
        _require_local(request)
        root = _root()
        if update.in_progress(update.read_state(root)):
            raise HTTPException(409, "an update is already running")
        _spawn(root, ["install", "--yes"])
        return {"started": True}

    @app.post("/api/house/update/rollback")
    async def update_rollback(request: Request):
        _require_local(request)
        try:
            body = await request.json()
        except ValueError:
            body = {}
        root = _root()
        if update.in_progress(update.read_state(root)):
            raise HTTPException(409, "an update is running; wait for it to finish")
        args = ["rollback", "--yes"]
        if isinstance(body, dict) and body.get("restore_data"):
            args.append("--restore-data")
        _spawn(root, args)
        return {"started": True}

    @app.get("/api/house/update/events")
    async def update_events(request: Request):
        """`state.json` as it changes: one `data:` line per change, and the first at once."""
        _require_local(request)
        root = _root()
        server = getattr(request.app.state, "server", None)

        async def stream():
            last: str | None = None
            idle = 0
            while not (server and server.should_exit):
                if await request.is_disconnected():
                    break
                state = await asyncio.to_thread(update.read_state, root)
                text = json.dumps({"type": "update", "state": state,
                                   "busy": update.in_progress(state)})
                if text != last:
                    last, idle = text, 0
                    yield "data: " + text + "\n\n"
                else:
                    idle += 1
                    if idle >= 20:
                        idle = 0
                        yield ": ping\n\n"
                await asyncio.sleep(POLL_S)

        return StreamingResponse(stream(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
