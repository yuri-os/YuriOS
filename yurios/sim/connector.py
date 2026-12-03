"""Async ``host-v1`` WebSocket connector from YuriOS to a Node world-host (SPEC §40.2, §40.4).

This module and ``engine/packages/adapters/host-yurios`` are the only two places
that speak both sides of the simulation boundary.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import secrets
from collections.abc import Callable
from typing import Any

import aiohttp

from yurios.kernel.clock import Clock

from .models import ClockMode
from .protocol import (
    make_clock_sync,
    make_hello,
    make_save_now,
    validate_engine_to_host,
    validate_host_to_engine,
)

log = logging.getLogger("sim.connector")


class HostConnector:
    """One persistent ``host-v1`` WebSocket client targeting ``ws://127.0.0.1:<port>/host``."""

    def __init__(
        self,
        world_id: str,
        port: int,
        host_token: str,
        *,
        clock: Clock,
        clock_mode: ClockMode = "realtime",
        fixed_hour: float = 18.0,
        persona_bound: bool = True,
        on_message: Callable[[dict[str, Any]], None] | None = None,
        on_disconnect: Callable[[], None] | None = None,
        clock_sync_interval_s: float = 30.0,
    ) -> None:
        self.world_id = world_id
        self.port = port
        self._host_token = host_token
        self._clock = clock
        self._clock_mode: ClockMode = clock_mode
        self._fixed_hour = fixed_hour
        self._persona_bound = persona_bound
        self._on_message = on_message
        self._on_disconnect = on_disconnect
        self._clock_sync_interval_s = clock_sync_interval_s

        self._session: aiohttp.ClientSession | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._clock_task: asyncio.Task[None] | None = None
        self._welcome_event = asyncio.Event()
        self._pending_saves: dict[str, asyncio.Future[bool]] = {}
        self.welcome: dict[str, Any] | None = None
        self.diagnostics: list[dict[str, Any]] = []
        self._closed = False

    @property
    def connected(self) -> bool:
        return self._ws is not None and not self._ws.closed

    async def connect(self, *, timeout_s: float = 10.0) -> dict[str, Any]:
        """Open ``/host``, send ``hello`` + initial ``clock.sync``, and await ``welcome``."""
        url = f"ws://127.0.0.1:{self.port}/host"
        self._session = aiohttp.ClientSession()
        try:
            self._ws = await self._session.ws_connect(
                url,
                headers={"X-Host-Token": self._host_token},
                heartbeat=20.0,
                timeout=aiohttp.ClientWSTimeout(ws_close=5.0),
            )
            self._reader_task = asyncio.create_task(
                self._read_loop(), name=f"sim-connector-{self.world_id}"
            )
            await self.send(make_hello(self.world_id, persona_bound=self._persona_bound))
            await self.sync_clock()
            await asyncio.wait_for(self._welcome_event.wait(), timeout=timeout_s)
            if self._clock_sync_interval_s > 0:
                self._clock_task = asyncio.create_task(
                    self._clock_loop(), name=f"sim-clock-{self.world_id}"
                )
            return self.welcome or {}
        except Exception:
            await self.close()
            raise

    async def send(self, message: dict[str, Any]) -> None:
        ok, err = validate_host_to_engine(message)
        if not ok:
            log.warning("world %s: refusing invalid host->engine message: %s", self.world_id, err)
            return
        if self._ws is None or self._ws.closed:
            return
        await self._ws.send_str(json.dumps(message))

    async def sync_clock(self) -> None:
        """Push the house's injected Clock into the simulation (SPEC §40.5)."""
        now_s = self._clock.now()
        if self._clock_mode == "fixed":
            hour = self._fixed_hour % 24.0
        else:
            dt = datetime.datetime.fromtimestamp(now_s).astimezone()
            hour = dt.hour + dt.minute / 60.0 + dt.second / 3600.0
        await self.send(make_clock_sync(self._clock_mode, now_s * 1000.0, hour))

    async def set_clock(self, mode: ClockMode, fixed_hour: float) -> None:
        """Adopt a World's edited clock settings and push them now (SPEC §40.5)."""
        self._clock_mode = mode
        self._fixed_hour = float(fixed_hour)
        await self.sync_clock()

    async def save_now(self, *, timeout_s: float = 5.0) -> bool:
        """Ask the world-host to flush an atomic autosave immediately."""
        if not self.connected:
            return False
        req_id = f"save-{secrets.token_hex(4)}"
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[bool] = loop.create_future()
        self._pending_saves[req_id] = fut
        try:
            await self.send(make_save_now(req_id))
            return await asyncio.wait_for(fut, timeout=timeout_s)
        except (asyncio.TimeoutError, Exception):
            return False
        finally:
            self._pending_saves.pop(req_id, None)

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task in (self._clock_task, self._reader_task):
            if task is not None and not task.done():
                task.cancel()
        for task in (self._clock_task, self._reader_task):
            if task is not None:
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    pass
        for fut in self._pending_saves.values():
            if not fut.done():
                fut.set_result(False)
        self._pending_saves.clear()
        if self._ws is not None and not self._ws.closed:
            try:
                await self._ws.close()
            except Exception:
                pass
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._ws = None
        self._session = None

    async def _clock_loop(self) -> None:
        while not self._closed and self.connected:
            await self._clock.sleep(self._clock_sync_interval_s)
            if self._closed or not self.connected:
                break
            try:
                await self.sync_clock()
            except Exception:
                log.debug("world %s: clock.sync failed", self.world_id, exc_info=True)

    async def _read_loop(self) -> None:
        assert self._ws is not None
        try:
            async for msg in self._ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    self._handle_raw(msg.data)
                elif msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            log.debug("world %s: host connector read error", self.world_id, exc_info=True)
        finally:
            if not self._closed and self._on_disconnect is not None:
                self._on_disconnect()

    def _handle_raw(self, text: str) -> None:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            log.warning("world %s: non-JSON frame on /host", self.world_id)
            return
        ok, err = validate_engine_to_host(parsed)
        if not ok:
            diag = {"code": "INVALID_ENGINE_MESSAGE", "message": err or "invalid message"}
            self.diagnostics.append(diag)
            if len(self.diagnostics) > 50:
                self.diagnostics.pop(0)
            log.warning("world %s: ignoring invalid engine->host message: %s", self.world_id, err)
            return
        msg_type = parsed["type"]
        if msg_type == "welcome":
            self.welcome = parsed
            self._welcome_event.set()
        elif msg_type == "diagnostic":
            self.diagnostics.append(parsed)
            if len(self.diagnostics) > 50:
                self.diagnostics.pop(0)
            log.warning("world %s diagnostic [%s]: %s", self.world_id, parsed["code"], parsed["message"])
        elif msg_type == "lifecycle" and parsed.get("kind") == "saved":
            req_id = parsed.get("requestId")
            fut = self._pending_saves.get(req_id) if isinstance(req_id, str) else None
            if fut is not None and not fut.done():
                fut.set_result(True)
        if self._on_message is not None:
            try:
                self._on_message(parsed)
            except Exception:
                log.warning("world %s: host message callback raised", self.world_id, exc_info=True)
