"""Worlds API, house SSE bus, HTTP asset proxy, and bounded view WS proxy (SPEC §40.4, §40.6).

Registered on the host app ahead of `/api/characters` so explicit world and
character-residence routes are never swallowed by the character runtime
dispatcher. Every endpoint sits behind `OwnerAccessMiddleware` (§11.1).
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
from pathlib import Path
from typing import Any
from urllib.parse import quote

import aiohttp
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from yurios.characters import CharacterRecord, ResidenceBinding
from yurios.sim import (
    CLOCK_MODES,
    HOME_PRESET,
    MAX_CLIENT_VIEW_FRAME_BYTES,
    WORLD_PRESETS,
    CoalescingViewQueue,
    WorldCapacityError,
    WorldSupervisor,
    is_lease_gated,
    validate_world_id,
)

from .hosting import CharacterHost
from .world_assets import WorldAssetService
from .world_audio import WorldAudioHub
from .world_bridge import WorldBridge

log = logging.getLogger("world.host.worlds")

#: Only lightweight metadata/thumbnails may be read off disk when a World is STOPPED (SPEC §40.4).
_STOPPED_ALLOWED_SUFFIXES = frozenset({".png", ".jpg", ".jpeg", ".webp", ".svg"})
_STOPPED_ALLOWED_EXACT = frozenset({"project.json"})
#: Maximum response body buffered by the HTTP asset proxy (MED-10).
MAX_WORLD_ASSET_PROXY_BYTES = 128 * 1024 * 1024


def _safe_proxy_asset_path(raw: str) -> str | None:
    """Validate and percent-encode a relative `/world/*` asset path (MED-10).

    Refuses empty paths, leading slashes, NUL/backslash/query/fragment characters,
    and `.` or `..` traversal segments so upstream URL normalization can never
    escape `/world/` onto `/health` or inject query parameters.
    """
    if not raw or raw.startswith("/") or any(ch in raw for ch in ("\x00", "\\", "?", "#", "\r", "\n")):
        return None
    segments = raw.split("/")
    encoded: list[str] = []
    for seg in segments:
        if not seg or seg in (".", ".."):
            return None
        encoded.append(quote(seg, safe=""))
    return "/".join(encoded)


def _safe_stopped_file(project_dir: Path, rel_path: str) -> Path | None:
    if "\x00" in rel_path:
        return None
    cleaned = rel_path.lstrip("/")
    if not cleaned:
        return None
    root = project_dir.resolve()
    try:
        candidate = (root / cleaned).resolve()
        candidate.relative_to(root)
    except ValueError:
        return None
    if not candidate.is_file():
        return None
    if cleaned in _STOPPED_ALLOWED_EXACT or candidate.suffix.lower() in _STOPPED_ALLOWED_SUFFIXES:
        return candidate
    return None


def _optional_int(body: dict[str, Any], key: str) -> int | None:
    """An optional whole-number field of a JSON body; anything else is the client's 400."""
    raw = body.get(key)
    if raw is None or raw == "":
        return None
    if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
        raise HTTPException(400, f"{key} must be a whole number")
    try:
        value = float(raw)
    except ValueError as exc:
        raise HTTPException(400, f"{key} must be a whole number") from exc
    if not value.is_integer():
        raise HTTPException(400, f"{key} must be a whole number")
    return int(value)


def _residents_for_world(host: CharacterHost, world_id: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for rec in host.registry.list():
        if rec.residence.world == world_id:
            out.append({
                "id": rec.id,
                "name": rec.display.name,
                "unit": rec.residence.unit,
                "portrait_url": f"/api/characters/{rec.id}/portrait",
            })
    return out


def _enrich_world(
    host: CharacterHost,
    worlds: WorldSupervisor,
    bridge: WorldBridge | None,
    status_dict: dict[str, Any],
) -> dict[str, Any]:
    wid = str(status_dict["id"])
    assigned = _residents_for_world(host, wid)
    status_dict["assigned_residents"] = assigned
    if not status_dict.get("residents"):
        status_dict["residents"] = [item["id"] for item in assigned]
    units = list(status_dict.get("units") or []) or worlds.units_for_world(wid)
    status_dict["units"] = units
    occupied_units = {item["unit"] for item in assigned if item.get("unit")}
    status_dict["free_units"] = [u for u in units if u not in occupied_units]
    if bridge is not None:
        active_ids, dormant_ids = bridge.active_and_dormant(wid)
        status_dict["active_residents"] = active_ids
        status_dict["dormant_residents"] = dormant_ids
        status_dict["near_residents"] = bridge.near_residents(wid)
    else:
        status_dict["active_residents"] = [item["id"] for item in assigned]
        status_dict["dormant_residents"] = []
        status_dict["near_residents"] = []
    return status_dict


def register(
    app: FastAPI,
    host: CharacterHost,
    worlds: WorldSupervisor,
    require,
    *,
    bridge: WorldBridge | None = None,
    audio_hub: WorldAudioHub | None = None,
    asset_service: WorldAssetService | None = None,
) -> None:
    """Declare every `/api/worlds*`, `/worlds/{wid}/world/*`, `/ws/worlds/{wid}/view`,
    `/ws/worlds/{wid}/audio`, and `/api/worlds/{wid}/assets/*` route (SPEC §40.4, §40.6, §40.9, §40.10)."""

    def _enrich(status_dict: dict[str, Any]) -> dict[str, Any]:
        return _enrich_world(host, worlds, bridge, status_dict)

    def _require_world(wid: str):
        try:
            validate_world_id(wid)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        rec = worlds.registry.get(wid)
        if rec is None:
            raise HTTPException(404, "no such world")
        return rec

    def _proxy_session() -> aiohttp.ClientSession:
        session: aiohttp.ClientSession | None = getattr(app.state, "world_proxy_session", None)
        if session is None or session.closed:
            # auto_decompress=False keeps Node's gzipped chunks.bundle.json and .bin
            # compressed end-to-end without re-compressing on the FastAPI event loop.
            session = aiohttp.ClientSession(auto_decompress=False)
            app.state.world_proxy_session = session
        return session

    @app.get("/api/worlds")
    async def list_worlds():
        items = [_enrich(st.to_dict()) for st in worlds.list_statuses()]
        presets = [
            {
                "id": p.id,
                "label": p.label,
                "kind": p.kind,
                "scene": p.scene,
                "description": p.description,
            }
            for p in WORLD_PRESETS
        ]
        return {
            "worlds": items,
            "presets": presets,
            "max_running_worlds": worlds.max_running_worlds,
            "running_count": worlds.active_count(),
        }

    @app.post("/api/worlds")
    async def create_world(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        name = str(body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "world name is required")
        preset = str(body.get("preset") or "new-york").strip()
        clock_mode = str(body.get("clock_mode") or "realtime").strip()
        if clock_mode not in CLOCK_MODES:
            raise HTTPException(400, f"clock_mode must be one of {', '.join(CLOCK_MODES)}")
        fixed_hour = float(body.get("fixed_hour", 18.0))
        autostart = bool(body.get("autostart", False))
        start_now = bool(body.get("start", False))
        max_active = int(body.get("max_active_residents", 8))
        raw_id = body.get("id")
        world_id = str(raw_id).strip() if isinstance(raw_id, str) and raw_id.strip() else None
        floors = _optional_int(body, "floors")
        units_per_floor = _optional_int(body, "units_per_floor")
        try:
            record = await asyncio.to_thread(
                worlds.create_world_from_preset,
                name=name,
                preset=preset,
                world_id=world_id,
                clock_mode=clock_mode,
                fixed_hour=fixed_hour,
                autostart=autostart,
                max_active_residents=max_active,
                floors=floors,
                units_per_floor=units_per_floor,
            )
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if start_now:
            try:
                worlds.start_world(record.id)
            except WorldCapacityError as exc:
                return JSONResponse(
                    {
                        "world": _enrich(worlds.status(record.id).to_dict()),
                        "warning": str(exc),
                    },
                    status_code=201,
                )
        return JSONResponse(
            {"world": _enrich(worlds.status(record.id).to_dict())},
            status_code=201,
        )

    @app.get("/api/worlds/events")
    async def world_events(request: Request):
        """House-level world SSE bus (SPEC §40.4). Never blocks shutdown."""
        q = worlds.hub.subscribe(viewer=False, body=False)
        server = getattr(request.app.state, "server", None)

        async def stream():
            try:
                snapshot = [_enrich(st.to_dict()) for st in worlds.list_statuses()]
                yield "data: " + json.dumps(
                    {
                        "type": "hello",
                        "worlds": snapshot,
                        "max_running_worlds": worlds.max_running_worlds,
                    },
                    ensure_ascii=False,
                ) + "\n\n"
                while not q.empty():
                    item = q.get_nowait()
                    if item.get("type") == "world" and isinstance(item.get("world"), dict):
                        item = {**item, "world": _enrich(dict(item["world"]))}
                    yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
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
                    if item.get("type") == "world" and isinstance(item.get("world"), dict):
                        item = {**item, "world": _enrich(dict(item["world"]))}
                    yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"
            finally:
                worlds.hub.unsubscribe(q)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        )

    @app.post("/api/worlds/jobs")
    async def create_world_job(request: Request):
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        kind = str(body.get("kind") or "city").strip()
        name = str(body.get("name") or "").strip()
        if not name:
            raise HTTPException(400, "world name is required")
        preset = str(body.get("preset") or "new-york").strip()
        clock_mode = str(body.get("clock_mode") or "realtime").strip()
        if clock_mode not in CLOCK_MODES:
            raise HTTPException(400, f"clock_mode must be one of {', '.join(CLOCK_MODES)}")
        lat = float(body["lat"]) if body.get("lat") is not None else None
        lon = float(body["lon"]) if body.get("lon") is not None else None
        radius = int(body["radius"]) if body.get("radius") is not None else None
        floors = _optional_int(body, "floors")
        units_per_floor = _optional_int(body, "units_per_floor")
        job = worlds.submit_create_job(
            kind=kind,
            name=name,
            preset=preset,
            lat=lat,
            lon=lon,
            radius=radius,
            floors=floors,
            units_per_floor=units_per_floor,
            clock_mode=clock_mode,
            fixed_hour=float(body.get("fixed_hour", 18.0)),
            autostart=bool(body.get("autostart", False)),
            start_after=bool(body.get("start", False)),
        )
        return JSONResponse({"job": job.to_dict()}, status_code=202)

    @app.get("/api/worlds/jobs/{job_id}")
    async def get_world_job(job_id: str):
        job = worlds.get_job(job_id)
        if job is None:
            raise HTTPException(404, "no such world job")
        return {"job": job.to_dict()}

    @app.get("/api/worlds/{wid}")
    async def get_world(wid: str):
        _require_world(wid)
        return {"world": _enrich(worlds.status(wid).to_dict())}

    @app.patch("/api/worlds/{wid}")
    async def patch_world(wid: str, request: Request):
        record = _require_world(wid)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        if "name" in body:
            name = str(body["name"]).strip()
            if not name:
                raise HTTPException(400, "name must not be empty")
            record.name = name
        if "clock_mode" in body:
            mode = str(body["clock_mode"]).strip()
            if mode not in CLOCK_MODES:
                raise HTTPException(400, f"clock_mode must be one of {', '.join(CLOCK_MODES)}")
            record.clock_mode = mode
        if "fixed_hour" in body:
            record.fixed_hour = float(body["fixed_hour"]) % 24.0
        if "max_active_residents" in body:
            val = int(body["max_active_residents"])
            if val < 1 or val > 64:
                raise HTTPException(400, "max_active_residents must be between 1 and 64")
            record.max_active_residents = val
        if isinstance(body.get("lifecycle"), dict):
            lc = body["lifecycle"]
            if "enabled" in lc:
                record.lifecycle.enabled = bool(lc["enabled"])
            if "autostart" in lc:
                record.lifecycle.autostart = bool(lc["autostart"])
        if "autostart" in body:
            record.lifecycle.autostart = bool(body["autostart"])
        if "enabled" in body:
            record.lifecycle.enabled = bool(body["enabled"])
        if isinstance(body.get("budget"), dict):
            # The World's own social budget (SPEC §40.9); the arbiter reads it per call.
            budget = body["budget"]
            if "max_unattended_turns_per_hour" in budget:
                turns = int(budget["max_unattended_turns_per_hour"])
                if turns < 0 or turns > 3600:
                    raise HTTPException(400, "max_unattended_turns_per_hour must be between 0 and 3600")
                record.budget.max_unattended_turns_per_hour = turns
        worlds.registry.upsert(record)
        if "clock_mode" in body or "fixed_hour" in body:
            # A running World takes it now rather than at its next start (SPEC §40.5).
            await worlds.apply_clock(wid)
        worlds.hub.publish(
            "world",
            {"world": _enrich(worlds.status(wid).to_dict())},
            sticky=("world", wid),
        )
        return {"world": _enrich(worlds.status(wid).to_dict())}

    @app.delete("/api/worlds/{wid}")
    async def delete_world(wid: str):
        _require_world(wid)
        # Clear residence bindings for any character who lived in this world.
        for rec in host.registry.list():
            if rec.residence.world == wid:
                rec.residence = ResidenceBinding()
                host.registry.upsert(rec)
        if bridge is not None:
            # Running or not, her runtime forgets the residence and its hands (§40.8).
            await bridge.sync_world_residents(wid)
        await worlds.remove_world(wid)
        return {"deleted": wid}

    @app.post("/api/worlds/{wid}/start")
    async def start_world(wid: str):
        _require_world(wid)
        try:
            st = worlds.start_world(wid)
        except WorldCapacityError as exc:
            raise HTTPException(409, str(exc)) from exc
        return JSONResponse({"world": _enrich(st.to_dict())}, status_code=202)

    @app.post("/api/worlds/{wid}/stop")
    async def stop_world(wid: str):
        _require_world(wid)
        st = await worlds.stop_world(wid)
        return {"world": _enrich(st.to_dict())}

    @app.post("/api/worlds/{wid}/restart")
    async def restart_world(wid: str):
        _require_world(wid)
        try:
            st = await worlds.restart_world(wid)
        except WorldCapacityError as exc:
            raise HTTPException(409, str(exc)) from exc
        return JSONResponse({"world": _enrich(st.to_dict())}, status_code=202)

    @app.post("/api/worlds/{wid}/arrive")
    async def arrive_in_world(wid: str, request: Request):
        """Place the user's walking avatar at a resident's unit arrival spot (SPEC §40.7)."""
        _require_world(wid)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        actor_id = str(body.get("actor_id") or "").strip() or None
        unit_id = str(body.get("unit_id") or "").strip() or None
        if not actor_id and not unit_id:
            raise HTTPException(400, "actor_id or unit_id is required")
        if bridge is None:
            return {"ok": False, "detail": "world bridge unavailable"}
        ok = await bridge.arrive(wid, actor_id=actor_id, unit_id=unit_id)
        return {"ok": ok, "world_id": wid, "actor_id": actor_id, "unit_id": unit_id}

    @app.post("/api/worlds/{wid}/focus")
    async def focus_in_world(wid: str, request: Request):
        """Focus a resident in the running World (SPEC §40.7)."""
        _require_world(wid)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        raw = body.get("actor_id")
        actor_id = str(raw).strip() if isinstance(raw, str) and raw.strip() else None
        if bridge is None:
            return {"ok": False}
        ok = await bridge.focus(wid, actor_id)
        return {"ok": ok, "world_id": wid, "actor_id": actor_id}

    @app.get("/api/worlds/{wid}/residents")
    async def get_world_residents(wid: str):
        _require_world(wid)
        units = worlds.units_for_world(wid)
        residents = _residents_for_world(host, wid)
        occupied = {r["unit"] for r in residents if r.get("unit")}
        return {
            "world_id": wid,
            "residents": residents,
            "units": units,
            "free_units": [u for u in units if u not in occupied],
        }

    @app.put("/api/worlds/{wid}/residents")
    async def put_world_residents(wid: str, request: Request):
        _require_world(wid)
        body = await request.json()
        entries = body.get("residents") if isinstance(body, dict) else None
        if not isinstance(entries, list):
            raise HTTPException(400, "'residents' must be a list")
        wanted: dict[str, str] = {}
        for item in entries:
            if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                raise HTTPException(400, "each resident entry needs string 'id'")
            cid = item["id"]
            require(cid)
            wanted[cid] = str(item.get("unit") or "").strip()
        # Plan every unit assignment before mutating the registry: a full world must
        # fail cleanly with 409 rather than leaving half-updated residences behind,
        # and units freed by residents removed in this PUT are available to incoming ones.
        claimed: set[str] = {u for u in wanted.values() if u}
        planned: dict[str, str] = {}
        for cid, req_unit in wanted.items():
            if req_unit and bridge is None:
                planned[cid] = req_unit
            elif bridge is not None:
                try:
                    unit = await asyncio.to_thread(
                        bridge.assign_unit_for, wid, cid, req_unit, occupied=set(claimed)
                    )
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
                claimed.add(unit)
                planned[cid] = unit
            else:
                planned[cid] = ""
        # A resident moved in from another World leaves that one too (§40.7).
        left: set[str] = set()
        for rec in host.registry.list():
            if rec.id in planned:
                if rec.residence.world and rec.residence.world != wid:
                    left.add(rec.residence.world)
                rec.residence = ResidenceBinding(world=wid, unit=planned[rec.id])
                host.registry.upsert(rec)
            elif rec.residence.world == wid:
                rec.residence = ResidenceBinding()
                host.registry.upsert(rec)
        if bridge is not None:
            for other in sorted(left):
                if worlds.registry.get(other) is not None:
                    await bridge.sync_world_residents(other)
            await bridge.sync_world_residents(wid)
        worlds.hub.publish(
            "world",
            {"world": _enrich(worlds.status(wid).to_dict())},
            sticky=("world", wid),
        )
        return {
            "world_id": wid,
            "residents": _residents_for_world(host, wid),
            "units": worlds.units_for_world(wid),
        }

    async def _move_in(record: CharacterRecord, world_id: str, unit: str) -> None:
        """Bind her to `world_id` ("" for none), then tell the World she left and the one she joined."""
        prev_world = record.residence.world
        if world_id:
            _require_world(world_id)
            if bridge is not None:
                try:
                    unit = await asyncio.to_thread(bridge.assign_unit_for, world_id, record.id, unit)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
        record.residence = ResidenceBinding(world=world_id, unit=unit if world_id else "")
        host.registry.upsert(record)
        for affected in dict.fromkeys(w for w in (prev_world, world_id) if w):
            if worlds.registry.get(affected) is not None:
                if bridge is not None:
                    await bridge.sync_world_residents(affected)
                worlds.hub.publish(
                    "world",
                    {"world": _enrich(worlds.status(affected).to_dict())},
                    sticky=("world", affected),
                )

    @app.put("/api/characters/{character_id}/residence")
    async def set_character_residence(character_id: str, request: Request):
        record: CharacterRecord = require(character_id)
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        await _move_in(record, str(body.get("world") or "").strip(), str(body.get("unit") or "").strip())
        return {
            "character_id": character_id,
            "residence": {"world": record.residence.world, "unit": record.residence.unit},
        }

    home_lock = asyncio.Lock()

    async def home_for(record: CharacterRecord) -> str:
        """The World her sanctuary opens on, giving her the default home first if she has none (SPEC §40.7).

        Where somebody has put her stands. Otherwise she moves into a Lakeside Cottage nobody lives
        in, or, when every one is taken, a new one, as the switchboard's residence picker would
        offer: the first is "Lakeside Cottage", a later one is named for her. One lock over the
        whole of it, so two tabs opened on her at once make her one home and not two. Raises
        ValueError when a cottage cannot be made, HTTPException when she cannot move in.
        """
        async with home_lock:
            record = host.registry.get(record.id) or record
            current = record.residence.world
            if current and worlds.registry.get(current) is not None:
                return current
            lived_in = {rec.residence.world for rec in host.registry.list() if rec.residence.world}
            cottages = [w for w in worlds.registry.list() if w.preset == HOME_PRESET]
            free = next((w for w in cottages if w.id not in lived_in), None)
            if free is not None:
                world_id = free.id
            else:
                name = f"{record.display.name or record.id}'s Cottage" if cottages else "Lakeside Cottage"
                made = await asyncio.to_thread(worlds.create_world_from_preset, name=name, preset=HOME_PRESET)
                world_id = made.id
                log.info("made %s (%s) as %s's home", name, world_id, record.id)
            await _move_in(record, world_id, "")
            return world_id

    # The sanctuary page route (pages.py) is registered after this module and asks for her home here.
    app.state.world_home = home_for

    @app.post("/api/characters/{character_id}/home")
    async def ensure_character_home(character_id: str):
        """Explicit POST route to create/assign a character's default home world (MED-07)."""
        record: CharacterRecord = require(character_id)
        try:
            wid = await home_for(record)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        return {"character_id": character_id, "world": wid}

    # --- World HTTP asset proxy (/worlds/{wid}/world/*) (SPEC §40.4) ---

    @app.api_route("/worlds/{wid}/world/{asset_path:path}", methods=["GET", "HEAD"])
    async def proxy_world_asset(wid: str, asset_path: str, request: Request):
        _require_world(wid)
        target = worlds.running_target(wid)
        if target is None or target.port <= 0:
            # Stopped world: serve only lightweight metadata/thumbnails off disk with escape checks.
            safe = _safe_stopped_file(worlds.registry.project_dir(wid), asset_path)
            if safe is None:
                raise HTTPException(404, "world is not running")
            stopped_headers = {
                "Cache-Control": "no-cache",
                "X-Content-Type-Options": "nosniff",
                "Content-Security-Policy": "default-src 'none'; sandbox",
            }
            if safe.suffix.lower() == ".svg":
                stopped_headers["Content-Disposition"] = "attachment"
            return FileResponse(safe, headers=stopped_headers)

        safe_encoded = _safe_proxy_asset_path(asset_path)
        if safe_encoded is None:
            raise HTTPException(400, "invalid world asset path")
        upstream_url = f"http://127.0.0.1:{target.port}/world/{safe_encoded}"
        if request.url.query:
            upstream_url += f"?{request.url.query}"
        headers: dict[str, str] = {"X-View-Token": target.view_token}
        accept_enc = request.headers.get("accept-encoding")
        if accept_enc:
            headers["accept-encoding"] = accept_enc
        session = _proxy_session()
        try:
            async with session.request(
                request.method,
                upstream_url,
                headers=headers,
                allow_redirects=False,
                timeout=aiohttp.ClientTimeout(total=30.0),
            ) as resp:
                if request.method == "HEAD":
                    body = b""
                else:
                    chunks: list[bytes] = []
                    total = 0
                    async for chunk in resp.content.iter_chunked(65536):
                        total += len(chunk)
                        if total > MAX_WORLD_ASSET_PROXY_BYTES:
                            raise HTTPException(502, "world asset response exceeds size limit")
                        chunks.append(chunk)
                    body = b"".join(chunks)
                media_type = resp.headers.get("Content-Type")
                out_headers: dict[str, str] = {
                    "Cache-Control": resp.headers.get("Cache-Control", "no-cache"),
                    "X-Content-Type-Options": "nosniff",
                    "Content-Security-Policy": "default-src 'none'; sandbox",
                }
                if (media_type or "").split(";", 1)[0].strip().lower() == "image/svg+xml" or asset_path.lower().endswith(".svg"):
                    out_headers["Content-Disposition"] = "attachment"
                for key in ("Content-Encoding", "Vary"):
                    val = resp.headers.get(key)
                    if val:
                        out_headers[key] = val
                return Response(
                    content=body,
                    status_code=resp.status,
                    media_type=media_type,
                    headers=out_headers,
                )
        except aiohttp.ClientError as exc:
            log.debug("world %s asset proxy error for %s: %s", wid, asset_path, exc)
            raise HTTPException(502, "world host unreachable") from exc

    # --- Bounded coalescing view WebSocket proxy (/ws/worlds/{wid}/view) (SPEC §40.4) ---
    view_ws_counts: dict[str, int] = {}
    max_view_ws_per_world = 16

    @app.websocket("/ws/worlds/{wid}/view")
    async def proxy_world_view(websocket: WebSocket, wid: str):
        try:
            validate_world_id(wid)
        except ValueError:
            await websocket.close(code=1008, reason="invalid world id")
            return
        target = worlds.running_target(wid)
        if target is None or target.port <= 0:
            await websocket.close(code=1013, reason="world is not running")
            return
        if view_ws_counts.get(wid, 0) >= max_view_ws_per_world:
            await websocket.close(code=4429, reason="too many world view connections")
            return
        view_ws_counts[wid] = view_ws_counts.get(wid, 0) + 1
        try:
            await _serve_world_view(websocket, wid, target)
        finally:
            remaining = view_ws_counts.get(wid, 1) - 1
            if remaining <= 0:
                view_ws_counts.pop(wid, None)
            else:
                view_ws_counts[wid] = remaining

    async def _serve_world_view(websocket: WebSocket, wid: str, target) -> None:
        await websocket.accept()
        tab_id = f"tab-{secrets.token_hex(6)}"
        queue = CoalescingViewQueue()
        upstream_url = f"ws://127.0.0.1:{target.port}/view"
        session = _proxy_session()

        try:
            upstream = await session.ws_connect(
                upstream_url,
                headers={"X-View-Token": target.view_token},
                max_msg_size=64 * 1024 * 1024,
                heartbeat=20.0,
            )
        except Exception as exc:
            log.warning("world %s view WS upstream failed: %s", wid, exc)
            await websocket.close(code=1013, reason="world view unavailable")
            return

        target.lease.register(tab_id, lambda payload: queue.put_frame(payload, is_snapshot=False))

        async def _pump_upstream_to_queue() -> None:
            try:
                async for msg in upstream:
                    if msg.type == aiohttp.WSMsgType.TEXT:
                        queue.put_frame(msg.data)
                    elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                        break
            finally:
                queue.close()

        async def _pump_queue_to_browser() -> None:
            while True:
                frame = await queue.get()
                if frame is None:
                    break
                await websocket.send_text(frame)

        async def _pump_browser_to_upstream() -> None:
            while True:
                text = await websocket.receive_text()
                if len(text.encode("utf-8")) > MAX_CLIENT_VIEW_FRAME_BYTES:
                    await websocket.close(code=1009, reason="frame exceeds 256 KB limit")
                    return
                try:
                    parsed = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if not isinstance(parsed, dict):
                    continue
                if parsed.get("type") == "lease.claim":
                    changed, _prev = target.lease.claim(tab_id)
                    if changed and not upstream.closed:
                        await upstream.send_str(json.dumps({"type": "input", "keys": []}))
                    continue
                if is_lease_gated(parsed) and not target.lease.is_holder(tab_id):
                    # Spectators never fight the active holder for WASD/mouse control.
                    continue
                if not upstream.closed:
                    await upstream.send_str(text)

        tasks = [
            asyncio.create_task(_pump_upstream_to_queue(), name=f"world-up-{tab_id}"),
            asyncio.create_task(_pump_queue_to_browser(), name=f"world-dn-{tab_id}"),
            asyncio.create_task(_pump_browser_to_upstream(), name=f"world-in-{tab_id}"),
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            for task in done:
                task_exc = task.exception()
                if task_exc is not None and not isinstance(task_exc, (WebSocketDisconnect, asyncio.CancelledError)):
                    log.debug("world %s view proxy task ended: %s", wid, task_exc)
        finally:
            was_holder = target.lease.unregister(tab_id)
            if was_holder and not upstream.closed:
                try:
                    await upstream.send_str(json.dumps({"type": "input", "keys": []}))
                except Exception:
                    pass
            queue.close()
            if not upstream.closed:
                await upstream.close()
            try:
                await websocket.close()
            except Exception:
                pass

    # --- Multiplexed world audio WebSocket (/ws/worlds/{wid}/audio) (SPEC §40.9) ---

    @app.websocket("/ws/worlds/{wid}/audio")
    async def world_audio_ws(websocket: WebSocket, wid: str):
        if audio_hub is None:
            await websocket.close(code=1013, reason="world audio unavailable")
            return
        await audio_hub.handle_socket(websocket, wid)

    # --- P5 World asset generation (/api/worlds/{wid}/assets/*) (SPEC §40.10) ---

    @app.get("/api/worlds/{wid}/assets/providers")
    async def get_world_asset_providers(wid: str):
        _require_world(wid)
        if asset_service is None:
            raise HTTPException(503, "asset generation service unavailable")
        return {"world_id": wid, "providers": asset_service.provider_status()}

    @app.get("/api/worlds/{wid}/assets/jobs")
    async def list_world_asset_jobs(wid: str):
        _require_world(wid)
        if asset_service is None:
            return {"world_id": wid, "jobs": []}
        return {"world_id": wid, "jobs": asset_service.list_jobs(wid)}

    @app.post("/api/worlds/{wid}/assets/generate")
    async def generate_world_asset(wid: str, request: Request):
        _require_world(wid)
        if asset_service is None:
            raise HTTPException(503, "asset generation service unavailable")
        body = await request.json()
        if not isinstance(body, dict):
            raise HTTPException(400, "body must be a JSON object")
        from yurios.sim.assets import AssetGenerationError

        asset_id = str(body.get("assetId") or body.get("asset_id") or "").strip()
        category = str(body.get("category") or "image").strip().lower()
        provider = str(body.get("provider") or "auto").strip().lower()
        prompt = str(body.get("prompt") or "").strip()
        seed = int(body["seed"]) if body.get("seed") is not None else None
        raw_refs = body.get("references")
        refs = [str(r) for r in raw_refs] if isinstance(raw_refs, list) else None
        size = int(body.get("size") or 512)
        try:
            job = asset_service.submit(
                world_id=wid,
                asset_id=asset_id,
                category=category,  # type: ignore[arg-type]
                provider=provider,
                prompt=prompt,
                seed=seed,
                references=refs,
                size=size,
            )
        except AssetGenerationError as exc:
            raise HTTPException(400, f"{exc.code}: {exc.message}") from exc
        return JSONResponse({"job": job.to_dict()}, status_code=202)

    @app.get("/api/worlds/{wid}/assets/jobs/{job_id}")
    async def get_world_asset_job(wid: str, job_id: str):
        _require_world(wid)
        if asset_service is None:
            raise HTTPException(404, "no such asset job")
        job = asset_service.get_job(job_id)
        if job is None or job.world_id != wid:
            raise HTTPException(404, "no such asset job")
        return {"job": job.to_dict()}

    @app.post("/api/worlds/{wid}/assets/jobs/{job_id}/cancel")
    async def cancel_world_asset_job(wid: str, job_id: str):
        _require_world(wid)
        if asset_service is None:
            raise HTTPException(404, "no such asset job")
        job = asset_service.get_job(job_id)
        if job is None or job.world_id != wid:
            raise HTTPException(404, "no such asset job")
        cancelled = asset_service.cancel_job(job_id)
        assert cancelled is not None
        return {"job": cancelled.to_dict()}
