"""Resident sync, §4 presentation relay, arrival, and spatial presence bridge (SPEC §40.7).

Connects ``CharacterHost`` (characters, ``VrmController`` / ``EventHub``, ``BodyLibrary``)
to ``WorldSupervisor`` (running ``host-v1`` Worlds) without introducing any import cycle:
this module sits in ``yurios/world/host/`` and calls downward into ``yurios/sim/`` and
``yurios/characters/``.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from yurios.characters.bodylib import BodyLibrary
from yurios.sim import (
    WorldState,
    WorldSupervisor,
    make_presentation,
    make_resident_add,
    make_resident_remove,
    make_user_arrive,
    make_user_focus,
)

from .hosting import CharacterHost

log = logging.getLogger("world.host.bridge")

#: Avatar ops forwarded from `rt.hub` to the engine's `host-v1` `presentation` channel (SPEC §4, §40.7).
_FORWARDED_AVATAR_OPS = frozenset({
    "expression",
    "expression_raw",
    "look_at",
    "bone",
    "bone_reset",
    "mouth",
    "material_color",
    "animation",
    "load_model",
})


class WorldBridge:
    """Bridges live character runtimes with running simulated 3D Worlds (SPEC §40.7)."""

    def __init__(
        self,
        host: CharacterHost,
        worlds: WorldSupervisor,
        bodies: BodyLibrary,
    ) -> None:
        self.host = host
        self.worlds = worlds
        self.bodies = bodies
        # world_id -> set of currently spawned active resident character_ids
        self._spawned: dict[str, set[str]] = {}
        # world_id -> list of dormant resident character_ids beyond max_active_residents
        self._dormant: dict[str, list[str]] = {}
        # world_id -> latest spatial presence set from engine `user` message
        self._near_by_world: dict[str, set[str]] = {}
        # character_id -> (world_id, relay_task, hub_queue)
        self._relays: dict[str, tuple[str, asyncio.Task[None], asyncio.Queue[dict[str, Any]]]] = {}
        self._unsub_msg = worlds.add_message_listener(self._on_engine_message)
        self._unsub_state = worlds.add_state_listener(self._on_world_state)
        self._pending_tasks: set[asyncio.Task[None]] = set()

    def active_and_dormant(self, world_id: str) -> tuple[list[str], list[str]]:
        """Return `(active_ids, dormant_ids)` for `world_id` respecting `max_active_residents`."""
        record = self.worlds.registry.get(world_id)
        cap = record.max_active_residents if record is not None else 8
        residents = sorted(
            (rec for rec in self.host.registry.list() if rec.residence.world == world_id),
            key=lambda r: (0 if self.host.runtime(r.id) is not None else 1, r.id),
        )
        ids = [r.id for r in residents]
        return ids[:cap], ids[cap:]

    def assign_unit_for(self, world_id: str, character_id: str, requested_unit: str = "") -> str:
        """Resolve or auto-assign a free unit in `world_id`, expanding tower units if full (SPEC §40.7)."""
        requested = requested_unit.strip()
        if requested:
            return requested
        occupied = {
            rec.residence.unit
            for rec in self.host.registry.list()
            if rec.residence.world == world_id and rec.id != character_id and rec.residence.unit
        }
        units = self.worlds.units_for_world(world_id)
        for uid in units:
            if uid not in occupied:
                return uid
        # Every unit is taken (e.g. >8 residents in the house tower): auto-expand residential floors!
        needed = len(occupied) + 1
        expanded = self.worlds.ensure_unit_capacity(world_id, needed)
        for uid in expanded:
            if uid not in occupied:
                return uid
        return f"unit-{needed}"

    async def sync_world_residents(self, world_id: str) -> None:
        """Synchronise spawned resident bodies and presentation relays for one running World."""
        st = self.worlds.status(world_id)
        if st.state != "RUNNING":
            return
        active_ids, dormant_ids = self.active_and_dormant(world_id)
        self._dormant[world_id] = dormant_ids
        wanted = set(active_ids)
        current = self._spawned.setdefault(world_id, set())

        # Despawn residents who moved out or became dormant.
        for gone in list(current - wanted):
            current.discard(gone)
            self._stop_relay(gone)
            self._clear_spatial_presence(gone)
            try:
                await self.worlds.send_to_world(world_id, make_resident_remove(gone))
            except Exception:
                log.warning("world %s: resident.remove failed for %s", world_id, gone, exc_info=True)

        # Spawn or update active residents (up to max_active_residents).
        for cid in active_ids:
            rec = self.host.registry.get(cid)
            if rec is None:
                continue
            vrm = await asyncio.to_thread(self.bodies.resolve, "vrm", rec.body.vrm)
            metrics: dict[str, float] = {}
            if vrm.height is not None:
                metrics["height"] = vrm.height
            if vrm.eye_height is not None:
                metrics["eyeHeight"] = vrm.eye_height
            msg = make_resident_add(
                actor_id=cid,
                character_id=cid,
                name=rec.display.name,
                unit_id=rec.residence.unit or None,
                vrm_url=vrm.url,
                metrics=metrics or None,
                driver="external" if self.host.runtime(cid) is not None else "schedule",
            )
            try:
                sent = await self.worlds.send_to_world(world_id, msg)
                if sent:
                    current.add(cid)
                    self.ensure_relay(cid, world_id)
            except Exception:
                log.warning("world %s: resident.add failed for %s", world_id, cid, exc_info=True)

    def ensure_relay(self, character_id: str, world_id: str) -> None:
        """Attach a non-presence (`viewer=False`) hub relay forwarding `avatar` ops to `world_id`."""
        rt = self.host.runtime(character_id)
        if rt is None:
            return
        existing = self._relays.get(character_id)
        if existing is not None and existing[0] == world_id and not existing[1].done():
            return
        self._stop_relay(character_id)
        # viewer=False, body=False: the bridge never counts as human presence (SPEC §40.7).
        queue = rt.hub.subscribe(viewer=False, body=False)

        async def _pump() -> None:
            try:
                while True:
                    event = await queue.get()
                    if event.get("type") != "avatar":
                        continue
                    op = event.get("op")
                    if not isinstance(op, str) or op not in _FORWARDED_AVATAR_OPS:
                        continue
                    params = {k: v for k, v in event.items() if k not in ("type", "op")}
                    try:
                        await self.worlds.send_to_world(
                            world_id,
                            make_presentation(character_id, op, params),
                        )
                    except Exception:
                        log.debug("world %s: presentation relay drop for %s", world_id, character_id)
            except asyncio.CancelledError:
                raise
            finally:
                rt.hub.unsubscribe(queue)

        task = asyncio.create_task(_pump(), name=f"world-pres-{character_id}")
        self._relays[character_id] = (world_id, task, queue)

    def _stop_relay(self, character_id: str) -> None:
        entry = self._relays.pop(character_id, None)
        if entry is None:
            return
        _, task, _ = entry
        if not task.done():
            task.cancel()

    async def on_body_changed(self, character_id: str, vrm_url: str) -> None:
        """Hot-swap a resident's 3D body in her running World when changed in Studio (SPEC §40.7)."""
        rec = self.host.registry.get(character_id)
        if rec is None or not rec.residence.world:
            return
        wid = rec.residence.world
        if self.worlds.status(wid).state != "RUNNING":
            return
        await self.worlds.send_to_world(
            wid,
            make_presentation(character_id, "load_model", {"url": vrm_url}),
        )

    async def arrive(self, world_id: str, *, actor_id: str | None = None, unit_id: str | None = None) -> bool:
        """Place the user's walking avatar at a resident's unit arrival spot (SPEC §40.7)."""
        resolved_unit = unit_id
        if resolved_unit is None and actor_id:
            rec = self.host.registry.get(actor_id)
            if rec is not None and rec.residence.world == world_id and rec.residence.unit:
                resolved_unit = rec.residence.unit
        sent = await self.worlds.send_to_world(
            world_id,
            make_user_arrive(unit_id=resolved_unit, actor_id=actor_id),
        )
        if sent and actor_id:
            self.ensure_relay(actor_id, world_id)
            await self.worlds.send_to_world(world_id, make_user_focus(actor_id))
        return sent

    async def focus(self, world_id: str, actor_id: str | None) -> bool:
        """Update the user's focused resident inside `world_id`."""
        if actor_id:
            self.ensure_relay(actor_id, world_id)
        return await self.worlds.send_to_world(world_id, make_user_focus(actor_id))

    def near_residents(self, world_id: str) -> list[str]:
        """Residents currently within spatial earshot/unit of the user in `world_id`."""
        return sorted(self._near_by_world.get(world_id, set()))

    def _clear_spatial_presence(self, character_id: str) -> None:
        rt = self.host.runtime(character_id)
        if rt is not None:
            rt.set_spatial_presence(False, source="world")

    def _clear_world_presence(self, world_id: str) -> None:
        self._near_by_world.pop(world_id, None)
        for rec in self.host.registry.list():
            if rec.residence.world == world_id:
                self._clear_spatial_presence(rec.id)

    def _on_world_state(self, world_id: str, state: WorldState) -> None:
        if state == "RUNNING":
            self._schedule(self.sync_world_residents(world_id))
        elif state in ("STOPPED", "CRASHED"):
            for cid in list(self._spawned.pop(world_id, set())):
                self._stop_relay(cid)
            self._clear_world_presence(world_id)

    def _on_engine_message(self, world_id: str, msg: dict[str, Any]) -> None:
        msg_type = msg.get("type")
        if msg_type == "user":
            active_views = int(msg.get("active_views", 0) or 0)
            freecam = bool(msg.get("freecam", False))
            raw_near = msg.get("near")
            near_set = (
                {str(a) for a in raw_near}
                if (active_views > 0 and not freecam and isinstance(raw_near, list))
                else set()
            )
            self._near_by_world[world_id] = near_set
            for rec in self.host.registry.list():
                if rec.residence.world != world_id:
                    continue
                rt = self.host.runtime(rec.id)
                if rt is not None:
                    self.ensure_relay(rec.id, world_id)
                    rt.set_spatial_presence(rec.id in near_set, source="world")
        elif msg_type == "lifecycle" and msg.get("kind") == "world_closing":
            self._clear_world_presence(world_id)

    def _schedule(self, coro: Any) -> None:
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            coro.close()
            return
        task = loop.create_task(coro)
        self._pending_tasks.add(task)
        task.add_done_callback(self._pending_tasks.discard)

    async def close(self) -> None:
        """Tear down relays and listeners cleanly on host shutdown."""
        self._unsub_msg()
        self._unsub_state()
        for cid in list(self._relays):
            self._stop_relay(cid)
        for task in list(self._pending_tasks):
            if not task.done():
                task.cancel()
        if self._pending_tasks:
            await asyncio.gather(*self._pending_tasks, return_exceptions=True)
        self._pending_tasks.clear()
