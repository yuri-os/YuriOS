"""The HTML entry points (SPEC §29.3).

Eight routes that return a page rather than JSON: the switchboard at `/` and at
its own `/dashboard/`, the studio, House settings, and the four ways into one
character — her sanctuary, her Live2D body, the text client, and the mind debug
page. Each hands off to a Vite bundle mounted further down `create_host_app`.
"""
from __future__ import annotations

import logging

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from .. import raw_assets
from ..main import DIST_DIR, WEB_DIR
from .hosting import (CharacterHost)

log = logging.getLogger("world.host")


def _html(path, *, frame_self: bool = False):
    """Vite entry HTML keeps a stable URL while hashed `/assets/*` names move.

    `Cache-Control: no-cache` (SPEC §32.1, revalidate every load) so a rebuild is not stuck
    behind yesterday's index until a hard refresh — the same rule as unhashed
    `/js/` and `/shared/` on the character app (`world/main.py`) — and those
    unhashed scripts are stamped with their content on the way out
    (`raw_assets`), so a copy a browser already held cannot outlive an edit.
    """
    return raw_assets.page(path, WEB_DIR, frame_self=frame_self)


def _entry(*parts: str):
    """One Vite entry's `index.html` — no-cache (SPEC §32.1), or "not built".

    The switchboard and the studio live *under* their own `StaticFiles` mounts,
    which serve their unhashed siblings and send no `Cache-Control` at all —
    which is how `/studio/` kept handing back yesterday's index after a rebuild
    while `/` had already been fixed. Declaring the directory URL here, ahead of
    those mounts, makes the entry HTML a route and leaves everything beside it
    on the mount.
    """
    path = DIST_DIR.joinpath(*parts, "index.html")
    if not path.is_file():
        return JSONResponse({"detail": "frontend not built; run npm run build in web"}, 503)
    return _html(path)


def register(app: FastAPI, host: CharacterHost, require) -> None:
    """Declare this module's routes on the host app.

    A plain closure rather than an `APIRouter` because these routes read the
    host and the registry out of the enclosing scope the way they always did,
    and rebinding them here keeps the bodies byte-identical to the single
    function they were extracted from. Declaration order is the order these
    `register` calls run in, which matters: every explicit route has to be on
    the app before `create_host_app` mounts the runtime dispatcher over
    `/api/characters`.
    """
    @app.get("/")
    async def dashboard(request: Request):
        if "desktop" in request.query_params and host.primary_id:
            query = request.url.query
            return RedirectResponse(
                f"/characters/{host.primary_id}/sanctuary/" + (f"?{query}" if query else ""))
        return _entry("dashboard")

    # The same board by its own URL (the tray's "Switchboard" opens `/dashboard/`)
    # and the studio the switchboard links to as `/studio/?character=…`. The
    # studio selects its character by query parameter, so this is the whole path
    # and it shadows none of the mount's assets.
    @app.get("/dashboard/")
    @app.get("/dashboard/index.html")
    async def dashboard_page():
        return _entry("dashboard")

    @app.get("/studio/")
    @app.get("/studio/index.html")
    async def studio_page():
        return _entry("studio")

    # House settings (SPEC §11.2): the `.env` under every character, as a page.
    # The house's, not anybody's — no character in the path, and it reads the
    # board's own /api/settings, which answers with nobody running (§11).
    @app.get("/settings")
    @app.get("/settings/")
    @app.get("/settings/index.html")
    async def house_settings_page():
        return _entry("settings")

    @app.get("/characters/{character_id}/sanctuary")
    @app.get("/characters/{character_id}/sanctuary/")
    async def sanctuary(character_id: str, request: Request):
        record = require(character_id)
        # Desktop Pet (?desktop=1, SPEC §6.5) is the one way in left on the VrmStage page: her
        # body alone, with the desktop for a room.
        if "desktop" in request.query_params:
            return _html(DIST_DIR / "index.html")
        # Every other way in is her World (SPEC §40.6–§40.7): the one she lives in, or the home
        # she is given now. The procedural room it replaced is retired.
        home = getattr(app.state, "world_home", None)
        if home is None:
            return RedirectResponse(f"/characters/{character_id}/text/")
        # Prevent SameSite=Lax cross-site top-level GET navigations from creating
        # a new world or mutating characters.json (MED-07).
        worlds = getattr(app.state, "worlds", None)
        existing_wid = record.residence.world
        has_home = bool(
            existing_wid and worlds is not None
            and worlds.registry.get(existing_wid) is not None
        )
        if not has_home and request.headers.get("sec-fetch-site", "").lower() == "cross-site":
            raise HTTPException(403, "cross-site navigation may not create a character home")
        try:
            wid = await home(record)
        except (ValueError, HTTPException) as exc:
            # No World to show (the engine library is missing, say): the room that needs no
            # body (§6.7) rather than an error page.
            log.warning("sanctuary: no home World for %s (%s); opening her text room",
                        character_id, getattr(exc, "detail", exc))
            return RedirectResponse(f"/characters/{character_id}/text/")
        return RedirectResponse(f"/worlds/{wid}/?resident={character_id}")

    # The studio's Live2D body preview (SPEC §6.8): the Live2D room's runtime
    # on a bare page the studio frames, so Pixi's `unsafe-eval` stays on a
    # page under /live2d/ and off the studio's own policy.
    @app.get("/live2d/preview/")
    @app.get("/live2d/preview.html")
    async def live2d_preview_page():
        return raw_assets.page(WEB_DIR / "live2d" / "preview.html", WEB_DIR, frame_self=True)

    @app.get("/characters/{character_id}/live2d")
    async def character_live2d(character_id: str):
        require(character_id)
        return RedirectResponse(f"/live2d/?character={character_id}")

    # The bodyless client (SPEC §6.7): the transcript, the composer and the voice
    # loop with no renderer behind them. Same bundle root, so /assets/* below
    # serves it; shared/runtime.js reads the character out of this path. The
    # world page frames it as the focused resident's panel (`?embed=world`,
    # SPEC §40.7), so this origin — and only this origin — may frame it.
    @app.get("/characters/{character_id}/text")
    @app.get("/characters/{character_id}/text/")
    async def character_text(character_id: str):
        require(character_id)
        return _html(DIST_DIR / "text" / "index.html", frame_self=True)

    # The mind debug page (SPEC §24.3): not a room — it never speaks to her, it
    # reads her files. Character-scoped by path like the rooms above, so
    # shared/runtime.js can aim its /api/characters/{id}/debug/* calls.
    @app.get("/characters/{character_id}/mind")
    @app.get("/characters/{character_id}/mind/")
    async def character_mind(character_id: str):
        require(character_id)
        return _html(DIST_DIR / "mind" / "index.html")

    # The 3D world page (SPEC §40.6): serves the web/world/ Vite entry with
    # Cache-Control: no-cache and existing CSP. If the world is STOPPED, the
    # page renders a clean "Start & Enter" gate rather than failing.
    @app.get("/worlds/{wid}")
    @app.get("/worlds/{wid}/")
    async def world_page(wid: str):
        worlds = getattr(app.state, "worlds", None)
        if worlds is not None and worlds.registry.get(wid) is None:
            return JSONResponse({"detail": "no such world"}, 404)
        return _entry("world")
