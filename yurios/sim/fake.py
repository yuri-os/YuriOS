"""In-process ``FakeWorld`` speaking ``host-v1`` for offline pytest runs (SPEC §40.3, §40.13).

Tests never need a Node binary or Rapier WASM to exercise ``WorldSupervisor``,
``WorldRegistry``, the ``/api/worlds*`` routes, SSE, or lifecycle recovery.
"""
from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .models import WorldRecord
from .protocol import HOST_PROTOCOL_VERSION, validate_host_to_engine


class FakeWorld:
    """In-process stand-in for one supervised Node world-host child."""

    def __init__(
        self,
        record: WorldRecord,
        *,
        port: int = 0,
        view_token: str = "fake-view-token",
        host_token: str = "fake-host-token",
        fail_on_start: str | None = None,
        autosave_path: Path | None = None,
        on_message: Callable[[dict[str, Any]], None] | None = None,
    ) -> None:
        self.record = record
        self.port = port
        self.view_token = view_token
        self.host_token = host_token
        self.fail_on_start = fail_on_start
        self.autosave_path = autosave_path
        self._on_message = on_message
        self.session = f"fake-{record.id}"
        self.tick = 0
        self.time_of_day = record.fixed_hour if record.clock_mode == "fixed" else 12.0
        self.weather = "clear"
        self.units: list[str] = ["unit_1a", "unit_1b"]
        self.residents: list[str] = []
        self.received: list[dict[str, Any]] = []
        self.started = False
        self.stopped = False
        self.save_count = 0
        self._exit_future: asyncio.Future[int] | None = None

    async def start(self) -> dict[str, Any]:
        if self.fail_on_start is not None:
            raise RuntimeError(self.fail_on_start)
        if self.autosave_path is not None and self.autosave_path.is_file():
            try:
                saved = json.loads(self.autosave_path.read_text(encoding="utf-8"))
                if isinstance(saved, dict) and isinstance(saved.get("tick"), int):
                    self.tick = saved["tick"]
            except (OSError, json.JSONDecodeError):
                pass
        self.started = True
        self.stopped = False
        loop = asyncio.get_running_loop()
        self._exit_future = loop.create_future()
        welcome = {
            "type": "welcome",
            "protocol": HOST_PROTOCOL_VERSION,
            "session": self.session,
            "tick": self.tick,
            "sceneId": self.record.scene,
            "units": list(self.units),
            "residents": list(self.residents),
            "timeOfDay": self.time_of_day,
            "weather": self.weather,
        }
        self._emit(welcome)
        return welcome

    async def send(self, message: dict[str, Any]) -> None:
        self.received.append(message)
        ok, err = validate_host_to_engine(message)
        if not ok:
            self._emit({
                "type": "diagnostic",
                "code": "INVALID_MESSAGE",
                "message": err or "invalid host-v1 message",
                "rawType": str(message.get("type", "")),
            })
            return
        msg_type = message["type"]
        if msg_type == "clock.sync":
            self.time_of_day = float(message["hourOfDay"]) % 24.0
        elif msg_type == "resident.add":
            actor_id = str(message["actorId"])
            if actor_id not in self.residents:
                self.residents.append(actor_id)
            self._emit({"type": "lifecycle", "kind": "body_ready", "actorId": actor_id})
        elif msg_type == "resident.remove":
            actor_id = str(message["actorId"])
            if actor_id in self.residents:
                self.residents.remove(actor_id)
        elif msg_type == "save.now":
            self._write_autosave()
            self._emit({
                "type": "lifecycle",
                "kind": "saved",
                "requestId": str(message["requestId"]),
            })

    async def save_now(self, *, timeout_s: float = 5.0) -> bool:
        del timeout_s
        if not self.started or self.stopped:
            return False
        self._write_autosave()
        return True

    def advance(self, ticks: int = 1) -> None:
        self.tick += ticks
        self._emit({
            "type": "user",
            "position": [0.0, 0.0, 0.0],
            "unit": None,
            "near": [],
            "freecam": False,
            "active_views": 0,
            "tick": self.tick,
            "timeOfDay": self.time_of_day,
            "weather": self.weather,
        })

    def crash(self, exit_code: int = 1) -> None:
        """Simulate an unexpected child exit so supervisor backoff/restart can be tested."""
        self.stopped = True
        if self._exit_future is not None and not self._exit_future.done():
            self._exit_future.set_result(exit_code)

    async def wait_exit(self) -> int:
        if self._exit_future is None:
            return 0
        return await self._exit_future

    async def stop(self) -> None:
        if not self.stopped:
            self._write_autosave()
            self._emit({"type": "lifecycle", "kind": "world_closing", "detail": "shutdown"})
            self.stopped = True
        if self._exit_future is not None and not self._exit_future.done():
            self._exit_future.set_result(0)

    def _write_autosave(self) -> None:
        self.save_count += 1
        if self.autosave_path is not None:
            self.autosave_path.parent.mkdir(parents=True, exist_ok=True)
            self.autosave_path.write_text(
                json.dumps({"tick": self.tick, "scene": self.record.scene}),
                encoding="utf-8",
            )

    def _emit(self, message: dict[str, Any]) -> None:
        if self._on_message is not None:
            self._on_message(message)
