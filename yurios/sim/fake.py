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
        self.units: list[str] = [
            "unit-20a", "unit-20b", "unit-20c", "unit-20d",
            "unit-21a", "unit-21b", "unit-21c", "unit-21d",
        ]
        #: Every resident body in the world, including ones restored from the
        #: autosave that nobody has re-added — as the real engine restores them.
        self.residents: list[str] = []
        #: The ones added this session: the real host-yurios map, which is all a
        #: `welcome` can report, since a save does not mark who is a resident.
        self.session_residents: set[str] = set()
        self.resident_meta: dict[str, dict[str, Any]] = {}
        self.resident_drivers: dict[str, str] = {}
        self.resident_locations: dict[str, dict[str, Any]] = {}
        self.intents: list[dict[str, Any]] = []
        self.blocked_targets: set[str] = set()
        self.presentations: list[dict[str, Any]] = []
        self.speeches: list[dict[str, Any]] = []
        self.arrivals: list[dict[str, Any]] = []
        self.focused_actor: str | None = None
        self.active_views: int = 0
        self.freecam: bool = False
        self.user_unit: str | None = None
        self.near: list[str] = []
        self.received: list[dict[str, Any]] = []
        self.clock_syncs: list[dict[str, Any]] = []
        self.scene_reloads = 0
        #: Re-read on `scene.reload`, when a test wires it to the project on disk.
        self.scene_units: Callable[[], list[str]] | None = None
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
                if isinstance(saved, dict) and isinstance(saved.get("residents"), list):
                    self.residents = [str(r) for r in saved["residents"]]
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
            "residents": [r for r in self.residents if r in self.session_residents],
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
            if message.get("mode") != "sim":
                self.time_of_day = float(message["hourOfDay"]) % 24.0
        elif msg_type == "scene.reload":
            self.scene_reloads += 1
            if self.scene_units is not None:
                self.units = [str(u) for u in self.scene_units()]
            self._emit({"type": "lifecycle", "kind": "scene_changed", "detail": "live edit applied"})
        elif msg_type == "resident.add":
            actor_id = str(message["actorId"])
            if actor_id not in self.residents:
                self.residents.append(actor_id)
            self.session_residents.add(actor_id)
            self.resident_meta[actor_id] = dict(message)
            self.resident_drivers[actor_id] = str(message.get("driver") or "external")
            unit_id = str(message.get("unitId") or "")
            loc: dict[str, Any] = {"building": self.record.scene}
            if unit_id:
                loc["unit"] = unit_id
                loc["room"] = unit_id
                digits = "".join(ch for ch in unit_id if ch.isdigit())
                if digits:
                    loc["floor"] = int(digits)
            self.resident_locations[actor_id] = loc
            self._emit({"type": "lifecycle", "kind": "body_ready", "actorId": actor_id})
            self._emit_perception(actor_id)
        elif msg_type == "resident.remove":
            actor_id = str(message["actorId"])
            if actor_id in self.residents:
                self.residents.remove(actor_id)
            self.session_residents.discard(actor_id)
            self.resident_meta.pop(actor_id, None)
            self.resident_drivers.pop(actor_id, None)
            self.resident_locations.pop(actor_id, None)
            if actor_id in self.near:
                self.near.remove(actor_id)
        elif msg_type == "resident.driver":
            actor_id = str(message["actorId"])
            self.resident_drivers[actor_id] = str(message["driver"])
        elif msg_type == "intent":
            self.intents.append(dict(message))
            self._handle_intent(message)
        elif msg_type == "presentation":
            self.presentations.append(dict(message))
        elif msg_type == "speech":
            self.speeches.append(dict(message))
            self._handle_speech(message)
        elif msg_type == "user.focus":
            raw_actor = message.get("actorId")
            self.focused_actor = str(raw_actor) if isinstance(raw_actor, str) else None
        elif msg_type == "user.arrive":
            self.arrivals.append(dict(message))
            arrive_actor = message.get("actorId")
            arrive_unit = message.get("unitId")
            if isinstance(arrive_unit, str):
                self.user_unit = arrive_unit
            elif isinstance(arrive_actor, str) and arrive_actor in self.resident_meta:
                raw_unit = self.resident_meta[arrive_actor].get("unitId")
                self.user_unit = str(raw_unit) if isinstance(raw_unit, str) else None
            if self.active_views > 0 and not self.freecam and isinstance(arrive_actor, str) and arrive_actor in self.residents:
                if arrive_actor not in self.near:
                    self.near.append(arrive_actor)
                self._emit_user()
        elif msg_type == "save.now":
            self._write_autosave()
            self._emit({
                "type": "lifecycle",
                "kind": "saved",
                "requestId": str(message["requestId"]),
            })

    def _handle_intent(self, message: dict[str, Any]) -> None:
        intent_id = str(message["id"])
        actor_id = str(message["actorId"])
        kind = str(message["kind"])
        target = message.get("target")
        if kind == "stop":
            self._emit({"type": "outcome", "intent_id": intent_id, "actorId": actor_id, "status": "done"})
            return
        target_str = str(target) if isinstance(target, str) else ""
        if target_str and target_str in self.blocked_targets:
            self._emit({
                "type": "outcome",
                "intent_id": intent_id,
                "actorId": actor_id,
                "status": "blocked",
                "reason": f"way to {target_str} is blocked",
            })
            return
        if kind == "moveTo" and target_str:
            known_anchors = {"window", "bed", "desk", "seat", "door", "lobby", "roof", "home"}
            if target_str not in self.units and target_str.lower() not in known_anchors:
                self._emit({
                    "type": "outcome",
                    "intent_id": intent_id,
                    "actorId": actor_id,
                    "status": "unreachable",
                    "reason": f"unknown place: {target_str}",
                })
                return
            if target_str in self.units:
                digits = "".join(ch for ch in target_str if ch.isdigit())
                loc: dict[str, Any] = {"building": self.record.scene, "unit": target_str, "room": target_str}
                if digits:
                    loc["floor"] = int(digits)
                self.resident_locations[actor_id] = loc
            elif target_str.lower() == "lobby":
                self.resident_locations[actor_id] = {"building": self.record.scene, "floor": "G", "room": "lobby"}
            self._emit_perception(actor_id)
        elif kind == "goHome":
            home_unit = str(self.resident_meta.get(actor_id, {}).get("unitId") or "")
            if home_unit:
                digits = "".join(ch for ch in home_unit if ch.isdigit())
                loc = {"building": self.record.scene, "unit": home_unit, "room": home_unit}
                if digits:
                    loc["floor"] = int(digits)
                self.resident_locations[actor_id] = loc
            self._emit_perception(actor_id)
        self._emit({"type": "outcome", "intent_id": intent_id, "actorId": actor_id, "status": "done"})

    def _same_earshot(self, loc_a: dict[str, Any], loc_b: dict[str, Any]) -> bool:
        unit_a = str(loc_a.get("unit") or "")
        unit_b = str(loc_b.get("unit") or "")
        if unit_a and unit_b:
            return unit_a == unit_b
        room_a = str(loc_a.get("room") or "")
        room_b = str(loc_b.get("room") or "")
        floor_a = loc_a.get("floor")
        floor_b = loc_b.get("floor")
        return bool(room_a and room_a == room_b and floor_a == floor_b)

    def _handle_speech(self, message: dict[str, Any]) -> None:
        """Route `speech` to residents within earshot via `perception.heard` (SPEC §40.9)."""
        if not message.get("active"):
            return
        spoken = str(message.get("text") or "").strip()
        if not spoken:
            return
        speaker_id = str(message["actorId"])
        if speaker_id == "user":
            hearers = [
                cid for cid in self.residents
                if cid in self.near
                or (self.user_unit and self.resident_locations.get(cid, {}).get("unit") == self.user_unit)
            ]
        else:
            speaker_loc = self.resident_locations.get(speaker_id) or {}
            hearers = [
                cid for cid in self.residents
                if cid != speaker_id
                and self._same_earshot(speaker_loc, self.resident_locations.get(cid) or {})
            ]
        for hearer_id in hearers:
            self._emit_perception(
                hearer_id,
                heard=[{"speaker": speaker_id, "text": spoken, "distance": 2.0}],
            )

    def emit_perception(
        self,
        actor_id: str,
        *,
        location: dict[str, Any] | None = None,
        nearby_actors: list[dict[str, Any]] | None = None,
        nearby_objects: list[dict[str, Any]] | None = None,
        actions: list[str] | None = None,
        heard: list[dict[str, Any]] | None = None,
    ) -> None:
        """Emit a structured `perception` message for `actor_id` in offline tests (SPEC §40.8–§40.9)."""
        if location is not None:
            self.resident_locations[actor_id] = dict(location)
        self._emit_perception(
            actor_id,
            nearby_actors=nearby_actors,
            nearby_objects=nearby_objects,
            actions=actions,
            heard=heard,
        )

    def _emit_perception(
        self,
        actor_id: str,
        *,
        nearby_actors: list[dict[str, Any]] | None = None,
        nearby_objects: list[dict[str, Any]] | None = None,
        actions: list[str] | None = None,
        heard: list[dict[str, Any]] | None = None,
    ) -> None:
        loc = dict(self.resident_locations.get(actor_id) or {"building": self.record.scene})
        unit = str(loc.get("unit") or "")
        if nearby_actors is None:
            computed_nearby: list[dict[str, Any]] = []
            for other_id in self.residents:
                if other_id == actor_id:
                    continue
                if self._same_earshot(loc, self.resident_locations.get(other_id) or {}):
                    other_name = str(self.resident_meta.get(other_id, {}).get("name") or other_id)
                    computed_nearby.append({"id": other_id, "name": other_name, "distance": 2.0})
        else:
            computed_nearby = list(nearby_actors)
        default_objects = (
            [
                {"id": f"{unit}.window", "label": "window", "distance": 2.0, "verbs": ["go_to", "look_at"]},
                {"id": f"{unit}.desk", "label": "desk", "distance": 1.5, "verbs": ["go_to", "look_at"]},
                {"id": f"{unit}.bed", "label": "bed", "distance": 2.4, "verbs": ["go_to", "look_at"]},
            ]
            if unit
            else []
        )
        self._emit({
            "type": "perception",
            "actorId": actor_id,
            "tick": self.tick,
            "location": loc,
            "nearby_actors": computed_nearby,
            "nearby_objects": list(nearby_objects) if nearby_objects is not None else default_objects,
            "actions": list(actions) if actions is not None else ["moveTo", "approach", "interact", "goHome", "stop"],
            "heard": list(heard) if heard is not None else [],
        })

    def set_weather(self, weather: str) -> None:
        """Update simulated World weather and broadcast on `user` (SPEC §40.8)."""
        self.weather = weather
        self._emit_user()

    def set_user_state(
        self,
        *,
        near: list[str] | None = None,
        unit: str | None = None,
        freecam: bool | None = None,
        active_views: int | None = None,
    ) -> None:
        """Drive spatial presence directly in offline tests (SPEC §40.7)."""
        if active_views is not None:
            self.active_views = active_views
        if freecam is not None:
            self.freecam = freecam
        if unit is not None:
            self.user_unit = unit
        if near is not None:
            self.near = list(near)
        self._emit_user()

    def _emit_user(self) -> None:
        effective_near = list(self.near) if (self.active_views > 0 and not self.freecam) else []
        self._emit({
            "type": "user",
            "position": [0.0, 0.0, 0.0],
            "unit": self.user_unit,
            "near": effective_near,
            "freecam": self.freecam,
            "active_views": self.active_views,
            "tick": self.tick,
            "timeOfDay": self.time_of_day,
            "weather": self.weather,
        })

    async def set_clock(self, mode: str, fixed_hour: float) -> None:
        """What a real connector does on a live clock edit: adopt it, sync now."""
        self.record.clock_mode = mode  # type: ignore[assignment]
        self.record.fixed_hour = float(fixed_hour) % 24.0
        self.clock_syncs.append({"mode": mode, "fixed_hour": float(fixed_hour)})
        if mode == "fixed":
            self.time_of_day = float(fixed_hour) % 24.0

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
                json.dumps({"tick": self.tick, "scene": self.record.scene,
                            "residents": list(self.residents)}),
                encoding="utf-8",
            )

    def _emit(self, message: dict[str, Any]) -> None:
        if self._on_message is not None:
            self._on_message(message)
