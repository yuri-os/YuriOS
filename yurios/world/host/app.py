"""`create_host_app` — the switchboard app, composed (SPEC §29).

What is left here is the shape of the host app and nothing about any route it
serves: the lifespan that starts and stops every character, the owner boundary,
the five route modules in the order they must be declared, and the mounts —
which come last because the dispatcher over `/api/characters` would otherwise
swallow the explicit routes above it.

This file was 1,138 lines and 69 routes. The routes did not get smaller; they
got an address, so changing the studio no longer means reading the host's
lifecycle to find it.
"""
from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.staticfiles import StaticFiles

from yurios import winsetup
from yurios.characters import CharacterRecord, CharacterRegistry
from yurios.characters.backup import DEFAULT_LIMITS as backup_limits
from yurios.sim import WorldRegistry, WorldSupervisor

from ..config import Config
from ..desktop_windows import DesktopWindows
from ..main import DIST_DIR, WEB_DIR, _RawAssetNoCache
from . import (backups, bodies, brains, checkpoints, house, modules, pages, studio,
               switchboard)
from . import background as background_routes
from . import blocks as block_routes
from . import debug as debug_routes
from . import help as help_pages
from . import updates as update_routes
from . import worlds as worlds_routes
from .hosting import CharacterBusy, CharacterHost, _RuntimeDispatcher, _turn_away
from .world_assets import WorldAssetService
from .world_audio import WorldAudioHub
from .world_bridge import WorldBridge

ENGINE_DIR = Path(__file__).resolve().parents[3] / "engine"

log = logging.getLogger("world.host")


def create_host_app(base: Config, registry: CharacterRegistry | None = None, *,
                    embedder=None, worlds: WorldSupervisor | None = None) -> FastAPI:
    if registry is None:
        registry = CharacterRegistry(base.data_dir)
    host = CharacterHost(base, registry, embedder=embedder)
    if worlds is None:
        try:
            winsetup.link_program()          # a Windows package's engine links (SPEC §45.9)
        except OSError:
            log.warning("the engine's links could not be made; Worlds won't start",
                        exc_info=True)
        worlds = WorldSupervisor(
            WorldRegistry(base.data_dir),
            engine_dir=ENGINE_DIR,
            max_running_worlds=base.max_running_worlds,
            node_bin=base.yurios_node_bin,
        )
    # Her on the desktop from the running house (SPEC §6.5): the switchboard's
    # Desktop button and the tray's menu both spawn through this one object, so
    # either can see a window the other opened.
    windows = DesktopWindows(base.host, base.port, body_for=host.desktop_body,
                             icon_for=host.desktop_icon)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        await host.start_all()
        worlds.start_autostart()
        # After the characters, because the tray's first read should show the
        # house as it actually is rather than an empty one it corrects a beat
        # later. Never fatal: `start()` swallows a missing session bus, a
        # missing dbus-fast and a missing tray host, because none of those is a
        # reason for the daemon not to run.
        tray = None
        if base.tray_enabled:
            from yurios import launcher

            from ..tray import Tray
            # Drawn once per program version, off the loop (SPEC §45.6).
            icon = await asyncio.to_thread(launcher.notify_icon) or ""
            tray = Tray(host, base_url=launcher.origin(base.host, base.port),
                        windows=windows, icon=icon)
            try:
                log.info("tray: %s", await tray.start())
            except Exception:            # noqa: BLE001
                log.warning("tray failed to start", exc_info=True)
                tray = None
        app.state.tray = tray
        monitor = asyncio.create_task(background_routes.watch_hold(app.state.lane))
        try:
            yield
        finally:
            monitor.cancel()
            await asyncio.gather(monitor, return_exceptions=True)
        if tray is not None:
            await tray.stop()
        await asyncio.to_thread(windows.close_all)
        # a download's thread is a daemon and its .part file resumes next time;
        # this only stops it writing while the house goes down
        app.state.checkpoint_downloads.stop_all()
        world_bridge = getattr(app.state, "world_bridge", None)
        if world_bridge is not None:
            await world_bridge.close()
        await worlds.stop_all()
        proxy_session = getattr(app.state, "world_proxy_session", None)
        if proxy_session is not None and not proxy_session.closed:
            await proxy_session.close()
        await host.stop_all()

    app = FastAPI(title="YuriOS Host", docs_url=None, redoc_url=None,
                  openapi_url=None, lifespan=lifespan)
    app.state.host = host
    app.state.worlds = worlds
    app.state.desktop_windows = windows
    app.state.lifecycle_lock = asyncio.Lock()
    app.state.prompt_writes = asyncio.Lock()
    app.state.purge_challenges = {}
    # The house's background lane (SPEC §44): every character's own thinking
    # queues in it, on this node's settings.
    app.state.lane = background_routes.configure(base, policy=host.activity)

    @app.exception_handler(CharacterBusy)
    async def busy(_request: Request, exc: CharacterBusy) -> JSONResponse:
        # Every route that can start her — the profile, the loop switch,
        # a create — meets a clone in progress the same way.
        return JSONResponse({"detail": str(exc)}, status_code=409)
    from yurios.security import install_http_boundaries, install_owner_security
    # One route may carry more than the house ceiling: a character's backup
    # (SPEC §29.8), which streams to disk under a bound of its own.
    install_http_boundaries(app, larger={
        backups.UPLOAD_PATH: backup_limits.archive_bytes})
    host.owner_boundary = install_owner_security(app, base)

    # The house `.env` panel (SPEC §11), on the board as well as in every room.
    # Declared here rather than left to the primary-character fallback at the
    # bottom of this file, because the switchboard is the surface you reach for
    # when *nothing* is running — a fresh install with no character yet, or a
    # node where every one of them is parked — and a settings screen that is
    # only reachable once she is up cannot be where you go to fix her config.
    from yurios.desktop.routes import settings as env_panel
    app.include_router(env_panel.router)

    def require(character_id: str) -> CharacterRecord:
        record = registry.get(character_id)
        if record is None:
            raise HTTPException(404, "no such character")
        return record

    # The routes, in eight modules and in this order (SPEC §29). Order is not
    # cosmetic: every explicit route has to be declared before the runtime
    # dispatcher is mounted over `/api/characters` below, or the dispatcher
    # swallows them — and within `debug`, `/debug/prompts/days` has to precede
    # `/debug/prompts/{prompt_id}` or the literal never matches.
    switchboard.register(app, host, require)
    brains.register(app, host, require)
    studio.register(app, host, require)
    bodies.register(app, host, require)
    # …after `bodies`, whose library a backup carries the worn bodies out of
    backups.register(app, host, require)
    debug_routes.register(app, host, require)
    # House settings' own surfaces (SPEC §11.3, §11.4): the restart, the files
    # `.env` only names, and the files a character carries as modules.
    house.register(app, host, require)
    background_routes.register(app, host, require)
    # …and the local camera's checkpoints from Civitai (SPEC §11.5)
    checkpoints.register(app, host, require)
    modules.register(app, host, require)
    world_bridge = WorldBridge(host, worlds, app.state.bodies)
    world_audio = WorldAudioHub(host, world_bridge)
    world_assets = WorldAssetService(base, worlds, engine_dir=ENGINE_DIR)
    world_bridge.set_audio_hub(world_audio)
    app.state.world_bridge = world_bridge
    app.state.world_audio = world_audio
    app.state.world_assets = world_assets
    worlds_routes.register(
        app, host, worlds, require,
        bridge=world_bridge, audio_hub=world_audio, asset_service=world_assets,
    )
    # …and the blocks she runs on herself (SPEC §41.7), beside the night jobs
    # they mirror: editable with her stopped, as the night is.
    block_routes.register(app, host, require)
    pages.register(app, host, require)
    # …and the docs that shipped with this program, for the tray's and the
    # switchboard's Help (SPEC §45.7)
    help_pages.register(app, host, require)
    update_routes.register(app, host, require)


    # Both Vite entry points emit their hashed bundles into this shared root.
    # Keep it ahead of the primary-runtime fallback so /assets/* is not
    # dispatched to a character app that was created without its frontend.
    app.mount("/assets", StaticFiles(directory=DIST_DIR / "assets", check_dir=False),
              name="frontend-assets")
    # …and the panel's own source, for the same reason its API is here: the board
    # loads /shared/settings.{js,css} directly, and without this mount the path
    # falls through to the primary character — which, on the node this panel
    # exists to rescue, is not there.
    app.mount("/shared", StaticFiles(directory=WEB_DIR / "shared"), name="host-shared")
    # …served by its unhashed name, so it has to be revalidated the way a character
    # app's raw scripts are: without it a browser keeps yesterday's picker after
    # the file changes, and a provider added to it never appears.
    app.add_middleware(_RawAssetNoCache)
    app.mount("/dashboard", StaticFiles(directory=DIST_DIR / "dashboard", html=True,
                                         check_dir=False), name="dashboard")
    # The studio selects its character by query parameter (`/studio/?character=…`)
    # rather than by path, following `/live2d/?character=…`: a `/studio/{id}` route
    # would have to be declared before this mount and would shadow its assets.
    app.mount("/studio", StaticFiles(directory=DIST_DIR / "studio", html=True,
                                     check_dir=False), name="studio")
    app.mount("/api/characters", _RuntimeDispatcher(host, "api"), name="character-api")
    app.mount("/ws/characters", _RuntimeDispatcher(host, "ws"), name="character-ws")

    # Root compatibility APIs and shared assets continue to address the primary.
    class Primary:
        async def __call__(self, scope, receive, send):
            child = host.apps.get(host.primary_id or "")
            if child is None:
                # /ws/voice lands here on a single-character node, so this refusal
                # has to speak websocket too (see _turn_away).
                await _turn_away(scope, receive, send, "no active character",
                                 status=503)
                return
            child.state.server = getattr(app.state, "server", None)
            await child(scope, receive, send)

    app.mount("/", Primary(), name="primary-character")
    return app
