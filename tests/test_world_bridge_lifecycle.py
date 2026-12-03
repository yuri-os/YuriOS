"""The WorldBridge across lifecycles it does not start (SPEC §40.5, §40.7, §40.8).

A World stopping or crashing, a resident's character restarting under a running
World, and a residence given or taken while she runs. Each of these used to
leave her mind wired to a World that was not there, or not wired to one that was.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from tests.test_worlds_p3 import _resident_host
from yurios.characters.models import ResidenceBinding
from yurios.kernel.clock import VirtualClock
from yurios.mind.hands import Hands, build_guard, permits
from yurios.world.runtime import WORLD_TOOLS, tool_rates
from yurios.world.tools.spawn_env import ToolServerEnv


async def _until(predicate, *, tries: int = 100) -> bool:
    for _ in range(tries):
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return bool(predicate())


async def _run_world(supervisor, bridge, world_id: str = "house") -> None:
    supervisor.start_world(world_id)
    assert await _until(lambda: supervisor.status(world_id).state == "RUNNING")
    await bridge.sync_world_residents(world_id)


def _signals(rt, kind: str, since: int = 0) -> list:
    """Signals of `kind` posted at or after offset `since` (reading consumes nothing)."""
    batch, _ = rt.signals.next(since, limit=10_000)
    return [s for s in batch if s.type == kind]


def _mark(rt) -> int:
    return rt.signals.next(0, limit=10_000)[1]


@pytest.mark.asyncio
async def test_world_closing_reaches_her_once_on_stop_and_crash(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """A stop tells her once even though engine and state both report it; a crash,
    where the engine says nothing, still tells her — and takes her world hands."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        await host.start("yuri")
        rt = host.runtime("yuri")
        await _run_world(supervisor, bridge)
        assert rt.cfg.world_embodied is True
        assert permits(rt.cfg, "world_go_to")

        # 1. Stop: FakeWorld sends lifecycle.world_closing, then the state goes STOPPED.
        await supervisor.stop_world("house")
        closing = _signals(rt, "world_closing")
        assert len(closing) == 1
        assert rt.cfg.world_embodied is False
        assert not permits(rt.cfg, "world_go_to")
        assert rt.world_residence is not None          # she still lives there
        assert "yuri" not in bridge._relays

        # 2. Crash: the engine never gets to speak; RUNNING -> STARTING (backoff).
        await _run_world(supervisor, bridge)
        assert rt.cfg.world_embodied is True
        mark = _mark(rt)
        crashed = fakes["house"]
        crashed.crash(3)
        assert await _until(lambda: bool(_signals(rt, "world_closing", mark)))
        closing = _signals(rt, "world_closing", mark)
        assert [s.payload.get("detail") for s in closing] == ["crashed"]
        # The supervisor brings it back (the virtual clock's backoff is instant),
        # and the RUNNING that follows wires her into the new session.
        assert await _until(lambda: fakes["house"] is not crashed
                            and supervisor.status("house").state == "RUNNING")
        assert await _until(lambda: rt.cfg.world_embodied)
        assert "yuri" in fakes["house"].resident_drivers
        await supervisor.stop_world("house")
        assert rt.cfg.world_embodied is False

        # 3. A heartbeat or perception trailing the close does not put her body back.
        mark = _mark(rt)
        bridge._on_engine_message("house", {
            "type": "perception", "actorId": "yuri", "tick": 9,
            "location": {"unit": "unit-20a", "room": "Apt 20A"},
        })
        bridge._on_engine_message("house", {"type": "user", "active_views": 1, "near": ["yuri"]})
        assert "yuri" not in bridge._perceptions
        assert "yuri" not in bridge._relays
        assert not _signals(rt, "world_arrived", mark)
        assert rt.spatial_present is False
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_an_intent_her_world_cannot_take_comes_back_unreachable(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """The tool said `queued`; a World that has gone must not swallow the intent."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        await host.start("yuri")
        rt = host.runtime("yuri")
        await _run_world(supervisor, bridge)
        dispatch = rt.brain._world_dispatch
        look_around = rt.brain._world_look_around
        assert dispatch is not None and look_around is not None

        await supervisor.stop_world("house")
        # A call already past the gate when the World went (the race the gate cannot close).
        dispatch({"status": "queued", "intent_id": "w-late", "kind": "moveTo", "target": "unit-21a"})
        assert await _until(lambda: bool(_signals(rt, "intent_outcome")))
        [outcome] = _signals(rt, "intent_outcome")
        assert outcome.payload["status"] == "unreachable"
        assert outcome.payload["intent_id"] == "w-late"
        assert outcome.payload["target"] == "unit-21a"
        assert "w-late" not in bridge._pending_intents
        assert look_around()["status"] == "unavailable"
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_a_restarted_resident_is_wired_to_her_running_world(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """A character restart is a new Runtime: it gets her world seams and a relay on
    its own hub; while she is down her body keeps to its schedule."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        # World first, character after: the start alone must wire her.
        supervisor.start_world("house")
        assert await _until(lambda: supervisor.status("house").state == "RUNNING")
        await host.start("yuri")
        first = host.runtime("yuri")
        assert await _until(lambda: first.cfg.world_embodied)
        assert first.world_residence == ("house", "House Tower", "unit-20a")
        fw = fakes["house"]

        await host.stop("yuri")
        assert "yuri" not in bridge._relays
        assert await _until(lambda: fw.resident_drivers.get("yuri") == "schedule")

        await host.start("yuri")
        second = host.runtime("yuri")
        assert second is not first
        assert await _until(lambda: second.cfg.world_embodied)
        assert second.world_residence == ("house", "House Tower", "unit-20a")
        assert bridge._relays["yuri"][3] is second

        # Her new hub's avatar ops reach the World; the dead one's relay is gone.
        before = len(fw.presentations)
        second.hub.publish("avatar", {"op": "expression", "name": "happy", "weight": 1.0})
        assert await _until(lambda: len(fw.presentations) > before)
        assert fw.presentations[-1]["actorId"] == "yuri"
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_a_residence_given_and_taken_while_she_runs_moves_her_world_hands(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """No restart: the tool server and both Guards already hold the world hands;
    whether they are offered follows her body into and out of a running World."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        rec = reg.require("yuri")
        rec.residence = ResidenceBinding()
        reg.upsert(rec)
        await host.start("yuri")
        rt = host.runtime("yuri")
        await _run_world(supervisor, bridge)

        # Built with no residence, and still able to take one.
        assert rt.cfg.world_resident is False
        assert ToolServerEnv.from_config(rt.cfg).world is True
        assert set(WORLD_TOOLS) <= set(tool_rates(rt.cfg))
        mind_guard = build_guard(rt.cfg.model_copy(update={"mind_tools_enabled": True}), clock)
        assert mind_guard is not None
        for tool in WORLD_TOOLS:
            assert mind_guard.check(tool, {})[0], tool
        assert not permits(rt.cfg, "world_go_to")
        assert "world_go_to" not in Hands(cfg=rt.cfg, clock=clock).allowlist
        assert "yuri" not in fakes["house"].resident_drivers

        # Move in (what PUT /api/characters/{id}/residence does).
        rec.residence = ResidenceBinding(world="house", unit="unit-20a")
        reg.upsert(rec)
        await bridge.sync_world_residents("house")
        assert rt.cfg.world_embodied is True
        assert permits(rt.cfg, "world_go_to")
        assert "world_go_to" in Hands(cfg=rt.cfg, clock=clock).allowlist
        assert rt.world_residence == ("house", "House Tower", "unit-20a")
        assert "yuri" in fakes["house"].resident_drivers

        # Move out: hands, residence and body go; the World keeps running.
        rec.residence = ResidenceBinding()
        reg.upsert(rec)
        await bridge.sync_world_residents("house")
        assert rt.cfg.world_embodied is False
        assert not permits(rt.cfg, "world_go_to")
        assert rt.world_residence is None
        assert "yuri" not in fakes["house"].resident_drivers

        # Moved out of a World that is not running: the residence still goes.
        rec.residence = ResidenceBinding(world="house", unit="unit-20a")
        reg.upsert(rec)
        await bridge.sync_world_residents("house")
        await supervisor.stop_world("house")
        assert rt.world_residence is not None
        rec.residence = ResidenceBinding()
        reg.upsert(rec)
        await bridge.sync_world_residents("house")
        assert rt.world_residence is None
        assert rt.cfg.world_embodied is False
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_inflight_intent_when_world_closes_returns_unreachable(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """An intent already accepted by the World before a stop/crash must come back
    as `intent_outcome {status: 'unreachable'}` rather than vanish (SPEC §40.5)."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        await host.start("yuri")
        rt = host.runtime("yuri")
        await _run_world(supervisor, bridge)
        dispatch = rt.brain._world_dispatch
        assert dispatch is not None

        # Prevent FakeWorld from immediately answering with an outcome so the
        # intent stays genuinely in-flight when the World stops.
        fw = fakes["house"]
        orig_send = fw.send

        async def swallow_intent(message):
            if message.get("type") == "intent":
                return
            await orig_send(message)

        fw.send = swallow_intent  # type: ignore[method-assign]
        dispatch({"status": "queued", "intent_id": "w-inflight", "kind": "moveTo", "target": "unit-21a"})
        assert "w-inflight" in bridge._pending_intents
        await asyncio.sleep(0.02)
        assert not _signals(rt, "intent_outcome")

        await supervisor.stop_world("house")
        outcomes = [s for s in _signals(rt, "intent_outcome")
                    if s.payload.get("intent_id") == "w-inflight"]
        assert len(outcomes) == 1
        assert outcomes[0].payload["status"] == "unreachable"
        assert outcomes[0].payload["target"] == "unit-21a"
        assert "w-inflight" not in bridge._pending_intents
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_sync_during_shutdown_does_not_reopen_closing_world(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """A resident sync racing between `lifecycle.world_closing` and `STOPPED` must
    not re-wire her into the dying World or cause a duplicate `world_closing`."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        await host.start("yuri")
        rt = host.runtime("yuri")
        await _run_world(supervisor, bridge)
        assert rt.cfg.world_embodied is True

        # Engine announces shutdown while supervisor still reports RUNNING.
        bridge._on_engine_message("house", {
            "type": "lifecycle", "kind": "world_closing", "detail": "shutdown",
        })
        assert supervisor.status("house").state == "RUNNING"
        assert rt.cfg.world_embodied is False
        assert len(_signals(rt, "world_closing")) == 1

        await bridge.sync_world_residents("house")
        assert rt.cfg.world_embodied is False
        assert "yuri" not in bridge._relays

        await supervisor.stop_world("house")
        assert len(_signals(rt, "world_closing")) == 1
        assert rt.cfg.world_embodied is False
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_cross_world_move_out_of_order_sync_keeps_destination_relay_and_body(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """Syncing the destination World before the source World after a move must not
    tear down the new World's relay, spatial presence, or perception."""
    from yurios.sim.models import WorldRecord

    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    supervisor.max_running_worlds = 2
    second_proj = cfg.data_dir / "worlds" / "second" / "project"
    second_proj.mkdir(parents=True, exist_ok=True)
    supervisor.registry.add(WorldRecord(
        id="second", name="Second Tower", project="worlds/second/project",
        scene="house-tower", preset="house-tower",
    ))
    try:
        await host.start("yuri")
        rt = host.runtime("yuri")
        await _run_world(supervisor, bridge, "house")
        await _run_world(supervisor, bridge, "second")

        # Move her from `house` to `second`, then sync `second` FIRST and `house` SECOND.
        rec = reg.require("yuri")
        rec.residence = ResidenceBinding(world="second", unit="unit-20a")
        reg.upsert(rec)
        await bridge.sync_world_residents("second")
        bridge._on_engine_message("second", {
            "type": "perception", "actorId": "yuri", "tick": 5,
            "location": {"unit": "unit-20a", "room": "Apt 20A"},
        })
        bridge._on_engine_message("second", {
            "type": "user", "active_views": 1, "near": ["yuri"],
        })
        assert rt.spatial_present is True
        assert bridge._relays["yuri"][0] == "second"

        # Now sync the source world (`house`): must despawn from `house` without touching `second`.
        await bridge.sync_world_residents("house")
        assert rt.world_residence == ("second", "Second Tower", "unit-20a")
        assert rt.cfg.world_embodied is True
        assert bridge._relays["yuri"][0] == "second"
        assert not bridge._relays["yuri"][1].done()
        assert bridge._perceptions["yuri"]["location"]["unit"] == "unit-20a"
        assert rt.spatial_present is True
        assert "yuri" not in fakes["house"].resident_drivers
        assert "yuri" in fakes["second"].resident_drivers
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_a_deleted_world_s_save_is_archived_not_inherited(tmp_path: Path) -> None:
    """SPEC §40.5: a new World with a deleted one's name must not boot its save."""
    from yurios.sim import FakeWorld, WorldRegistry, WorldSupervisor

    reg = WorldRegistry(tmp_path)
    sup = WorldSupervisor(
        reg, engine_dir=Path(__file__).resolve().parent.parent / "engine",
        clock=VirtualClock(1_700_000_000.0),
        runner_factory=lambda wrec, _p, autosave, on_msg: FakeWorld(
            wrec, autosave_path=autosave, on_message=on_msg))
    first = await asyncio.to_thread(sup.create_world_from_preset, name="Probe", preset="house-tower")
    reg.autosave_path(first.id).write_text('{"tick": 490}', encoding="utf-8")
    with pytest.raises(ValueError):
        await asyncio.to_thread(sup.create_world_from_preset, name="X", preset="house-tower",
                                world_id=first.id)
    await sup.remove_world(first.id)
    assert not reg.world_dir(first.id).exists()
    archived = list((tmp_path / "world-archives").iterdir())
    assert [a.name.startswith(f"{first.id}-") for a in archived] == [True]
    assert (archived[0] / "saves" / "autosave.json").is_file()

    second = await asyncio.to_thread(sup.create_world_from_preset, name="Probe", preset="house-tower")
    assert not reg.autosave_path(second.id).exists()

    # An orphan folder left by an older build is not handed to a new World either.
    (reg.world_dir("orphan") / "saves").mkdir(parents=True)
    third = await asyncio.to_thread(sup.create_world_from_preset, name="Orphan", preset="house-tower")
    assert third.id != "orphan"
    await sup.stop_all()


@pytest.mark.asyncio
async def test_bodies_the_save_brings_back_that_the_house_does_not_want_are_removed(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """SPEC §40.5, §40.7: a World restarts from its autosave with every body that was
    in it. One whose character has since left the house is taken out — found by the
    house's own ledger, since the engine's welcome cannot say who is a resident."""
    import json

    from yurios.characters.models import (
        CharacterPaths, CharacterRecord, DisplayMetadata, LifecycleFlags,
    )

    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        reg.add(CharacterRecord(
            id="mina",
            display=DisplayMetadata(name="Mina", description="resident"),
            paths=CharacterPaths.under(cfg.data_dir / "characters" / "mina"),
            lifecycle=LifecycleFlags(enabled=True, autostart=False, review_required=False),
            residence=ResidenceBinding(world="house", unit="unit-20b"),
        ))
        await host.start("yuri")
        await _run_world(supervisor, bridge)
        assert set(fakes["house"].residents) == {"yuri", "mina"}
        ledger = supervisor.registry.world_dir("house") / "residents.json"
        assert set(json.loads(ledger.read_text())["residents"]) == {"yuri", "mina"}

        await supervisor.stop_world("house")
        reg.remove("mina")                       # archived while her World was down

        saved = json.loads(supervisor.registry.autosave_path("house").read_text())
        assert "mina" in saved["residents"]      # her body is in the save

        supervisor.start_world("house")
        assert await _until(lambda: supervisor.status("house").state == "RUNNING")
        restarted = fakes["house"]
        assert supervisor.status("house").residents == []   # and the welcome cannot say so
        await bridge.sync_world_residents("house")          # the one RUNNING scheduled, or this
        assert restarted.residents == ["yuri"]
        assert any(m.get("type") == "resident.remove" and m.get("actorId") == "mina"
                   for m in restarted.received)
        assert json.loads(ledger.read_text())["residents"] == ["yuri"]

        # Only once a session: a later sync does not remove her again.
        removes = sum(1 for m in restarted.received if m.get("type") == "resident.remove")
        await bridge.sync_world_residents("house")
        assert sum(1 for m in restarted.received if m.get("type") == "resident.remove") == removes
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_ledger_retains_stale_actor_if_resident_remove_fails_to_send(
    tmp_path: Path, seeded_vault, clock: VirtualClock, monkeypatch
) -> None:
    """If resident.remove fails to reach the engine during reconciliation, the ledger
    must keep the stale actor so a later sync retries instead of leaking her body."""
    import json

    from yurios.characters.models import (
        CharacterPaths, CharacterRecord, DisplayMetadata, LifecycleFlags,
    )

    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        reg.add(CharacterRecord(
            id="mina",
            display=DisplayMetadata(name="Mina", description="resident"),
            paths=CharacterPaths.under(cfg.data_dir / "characters" / "mina"),
            lifecycle=LifecycleFlags(enabled=True, autostart=False, review_required=False),
            residence=ResidenceBinding(world="house", unit="unit-20b"),
        ))
        await host.start("yuri")
        await _run_world(supervisor, bridge)
        await supervisor.stop_world("house")
        reg.remove("mina")

        # Simulate a transient send failure on the first remove attempt for mina.
        real_send = supervisor.send_to_world
        fail_once = {"mina": True}

        async def flaky_send(world_id: str, message: dict) -> bool:
            if message.get("type") == "resident.remove" and message.get("actorId") == "mina" and fail_once["mina"]:
                fail_once["mina"] = False
                return False
            return await real_send(world_id, message)

        monkeypatch.setattr(supervisor, "send_to_world", flaky_send)

        supervisor.start_world("house")
        assert await _until(lambda: supervisor.status("house").state == "RUNNING")
        await asyncio.sleep(0.05)  # let RUNNING-triggered sync hit the flaky failure
        ledger = supervisor.registry.world_dir("house") / "residents.json"
        assert "mina" in json.loads(ledger.read_text())["residents"]
        assert "house" not in bridge._reconciled

        # Next sync succeeds, removes mina from the engine and clears her from the ledger.
        await bridge.sync_world_residents("house")
        assert "mina" not in fakes["house"].residents
        assert json.loads(ledger.read_text())["residents"] == ["yuri"]
        assert "house" in bridge._reconciled
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()
