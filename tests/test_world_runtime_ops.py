"""Operating a World while it runs (SPEC §40.4, §40.5, §40.7).

A `/host` connection lost with the process still alive, a clock edit, and new
tower units for a running World — each used to leave the World running on what
it had before, with nothing to say so.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from tests.test_worlds_api import ENGINE_DIR, _character, _fake_char_app
from tests.test_worlds_p3 import _resident_host
from yurios.characters.registry import CharacterRegistry
from yurios.kernel.clock import VirtualClock
from yurios.sim import FakeWorld, WorldRecord, WorldRegistry, WorldSupervisor
from yurios.sim.registry import expand_tower_units
from yurios.sim.supervisor import NodeWorldRunner
from yurios.world.config import Config
from yurios.world.host import create_host_app


async def _until(predicate, *, tries: int = 200) -> bool:
    for _ in range(tries):
        if predicate():
            return True
        await asyncio.sleep(0.01)
    return bool(predicate())


class _Proc:
    """A child process that runs until told to exit."""

    def __init__(self) -> None:
        self.returncode: int | None = None
        self._exit = asyncio.Event()

    async def wait(self) -> int:
        await self._exit.wait()
        return self.returncode or 0

    def exit(self, code: int) -> None:
        self.returncode = code
        self._exit.set()


def _runner(tmp_path: Path) -> NodeWorldRunner:
    record = WorldRecord(id="w", name="W", project="worlds/w/project", scene="house-tower")
    return NodeWorldRunner(record, project_dir=tmp_path, autosave_path=tmp_path / "a.json",
                           engine_dir=tmp_path, library_dir=tmp_path, node_bin="node",
                           clock=VirtualClock(), on_message=lambda _m: None)


@pytest.mark.asyncio
async def test_a_lost_host_connection_ends_the_wait_like_an_exit(tmp_path: Path) -> None:
    """SPEC §40.4: the process can outlive its `/host` socket; the supervisor must
    not keep waiting on a World nobody can talk to."""
    runner = _runner(tmp_path)
    runner._proc = _Proc()  # type: ignore[assignment]
    waiting = asyncio.create_task(runner.wait_exit())
    await asyncio.sleep(0.01)
    assert not waiting.done()
    runner._lost.set()                       # what the connector's on_disconnect does
    assert await asyncio.wait_for(waiting, 1.0) == -1
    assert runner.exit_reason == "lost its /host connection"

    exited = _runner(tmp_path)
    proc = _Proc()
    exited._proc = proc  # type: ignore[assignment]
    waiting = asyncio.create_task(exited.wait_exit())
    proc.exit(7)
    assert await asyncio.wait_for(waiting, 1.0) == 7
    assert exited.exit_reason is None


@pytest.mark.asyncio
async def test_the_supervisor_restarts_a_world_that_lost_its_connection(tmp_path: Path) -> None:
    clock = VirtualClock(1_760_000_000.0)
    reg = WorldRegistry(tmp_path)
    reg.add(WorldRecord(id="w", name="W", project="worlds/w/project", scene="house-tower"))
    fakes: list[FakeWorld] = []

    def _spawn(rec, _p, autosave, on_msg):
        fakes.append(FakeWorld(rec, autosave_path=autosave, on_message=on_msg))
        return fakes[-1]

    sup = WorldSupervisor(reg, engine_dir=ENGINE_DIR, clock=clock, runner_factory=_spawn)
    errors: list[str | None] = []
    sup.add_state_listener(lambda wid, st: errors.append(sup.status(wid).error) if st == "STARTING" else None)
    try:
        sup.start_world("w")
        assert await _until(lambda: sup.status("w").state == "RUNNING")
        first = fakes[-1]
        first.exit_reason = "lost its /host connection"  # type: ignore[attr-defined]
        first.crash(-1)
        assert await _until(lambda: len(fakes) == 2 and sup.status("w").state == "RUNNING")
        assert "lost its /host connection" in errors
    finally:
        await sup.stop_all()


def test_a_clock_edit_reaches_a_running_world_and_its_budget_can_be_edited(tmp_path, monkeypatch) -> None:
    """SPEC §40.5, §40.9: PATCH used to save the record and leave the running World
    on the old clock until its next start."""
    monkeypatch.setattr("yurios.world.host.hosting.create_app", _fake_char_app)
    char_reg = CharacterRegistry(tmp_path)
    char_reg.add(_character(tmp_path, "yuri"))
    fakes: dict[str, FakeWorld] = {}

    def _spawn(rec, _p, autosave, on_msg):
        fakes[rec.id] = FakeWorld(rec, autosave_path=autosave, on_message=on_msg)
        return fakes[rec.id]

    sup = WorldSupervisor(WorldRegistry(tmp_path), engine_dir=ENGINE_DIR,
                          clock=VirtualClock(), runner_factory=_spawn)
    app = create_host_app(Config(data_dir=tmp_path), char_reg, worlds=sup)
    with TestClient(app) as client:
        made = client.post("/api/worlds", json={"name": "Tower", "preset": "house-tower", "start": True})
        assert made.status_code == 201
        wid = made.json()["world"]["id"]
        for _ in range(50):
            if client.get(f"/api/worlds/{wid}").json()["world"]["state"] == "RUNNING":
                break
        res = client.patch(f"/api/worlds/{wid}", json={"clock_mode": "fixed", "fixed_hour": 21.0})
        assert res.status_code == 200
        assert fakes[wid].clock_syncs[-1] == {"mode": "fixed", "fixed_hour": 21.0}

        res = client.patch(f"/api/worlds/{wid}", json={"budget": {"max_unattended_turns_per_hour": 0}})
        assert res.status_code == 200
        assert sup.registry.require(wid).budget.max_unattended_turns_per_hour == 0
        bad = client.patch(f"/api/worlds/{wid}", json={"budget": {"max_unattended_turns_per_hour": -1}})
        assert bad.status_code == 400


@pytest.mark.asyncio
async def test_new_units_are_in_the_running_world_before_anyone_moves_in(
    tmp_path: Path, seeded_vault, clock: VirtualClock, monkeypatch
) -> None:
    """SPEC §40.7: units written to the scene while the World runs reach it, as a
    live edit, before the resident given one is added."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    grown = ["unit-20a", "unit-20b", "unit-20c", "unit-20d",
             "unit-21a", "unit-21b", "unit-21c", "unit-21d", "unit-22a"]
    monkeypatch.setattr("yurios.sim.supervisor.expand_tower_units", lambda *_a, **_k: list(grown))
    try:
        await host.start("yuri")
        supervisor.start_world("house")
        assert await _until(lambda: supervisor.status("house").state == "RUNNING")
        await bridge.sync_world_residents("house")
        fw = fakes["house"]
        fw.received.clear()

        units = await asyncio.to_thread(supervisor.ensure_unit_capacity, "house", 9)
        assert "unit-22a" in units
        rec = reg.require("yuri")
        rec.residence.unit = "unit-22a"
        reg.upsert(rec)
        await bridge.sync_world_residents("house")
        kinds = [m.get("type") for m in fw.received]
        assert "scene.reload" in kinds
        assert kinds.index("scene.reload") < kinds.index("resident.add")
        assert fw.scene_reloads == 1

        # Once: a later sync does not reload again.
        await bridge.sync_world_residents("house")
        assert fw.scene_reloads == 1
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_a_full_world_says_so_rather_than_inventing_a_unit(
    tmp_path: Path, seeded_vault, clock: VirtualClock, monkeypatch
) -> None:
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    monkeypatch.setattr(supervisor, "units_for_world", lambda _wid: ["unit-20a"])
    monkeypatch.setattr(supervisor, "ensure_unit_capacity", lambda _wid, _n: ["unit-20a"])
    try:
        with pytest.raises(ValueError, match="no free unit"):
            bridge.assign_unit_for("house", "someone-else")
    finally:
        await bridge.close()
        await supervisor.stop_all()


def test_a_tower_that_cannot_grow_is_left_as_it_was(tmp_path: Path) -> None:
    """SPEC §40.7: no offline approximation of a floor — unit entries with no
    building behind them put residents in mid-air."""
    project = tmp_path / "project"
    (project / "scenes").mkdir(parents=True)
    scene = {"id": "house-tower", "units": [{"id": "unit-20a", "floor": 20}]}
    (project / "scenes" / "house-tower.scene.json").write_text(json.dumps(scene), encoding="utf-8")
    (project / "project.json").write_text(
        json.dumps({"scenes": {"house-tower": "scenes/house-tower.scene.json"}}), encoding="utf-8")
    before = (project / "scenes" / "house-tower.scene.json").read_text(encoding="utf-8")
    with pytest.raises(ValueError, match="could not be expanded"):
        expand_tower_units(project, scene_id="house-tower", min_units=9,
                           engine_dir=tmp_path / "no-engine", node_bin="")
    assert (project / "scenes" / "house-tower.scene.json").read_text(encoding="utf-8") == before


@pytest.mark.asyncio
async def test_host_disconnect_followed_by_process_exit_reports_exit_code(tmp_path: Path) -> None:
    """When a child crashes, its TCP socket often closes milliseconds before SIGCHLD;
    wait_exit must still report the true exit code instead of 'lost its /host connection'."""
    runner = _runner(tmp_path)
    proc = _Proc()
    runner._proc = proc  # type: ignore[assignment]
    waiting = asyncio.create_task(runner.wait_exit())
    await asyncio.sleep(0.01)
    runner._lost.set()
    await asyncio.sleep(0.01)
    proc.exit(137)
    assert await asyncio.wait_for(waiting, 1.0) == 137
    assert runner.exit_reason is None


@pytest.mark.asyncio
async def test_stop_world_aborts_pending_scene_reload_and_restart_clears_stale(
    tmp_path: Path, seeded_vault, clock: VirtualClock, monkeypatch
) -> None:
    """Stopping a World mid-reload must wake reload_scene immediately instead of hanging
    for 30s, and restarting a World from disk clears any stale-scene flag."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        await host.start("yuri")
        supervisor.start_world("house")
        assert await _until(lambda: supervisor.status("house").state == "RUNNING")
        fw = fakes["house"]

        # Drop scene.reload so the engine never answers with scene_changed.
        async def swallow_reload(message):
            if message.get("type") == "scene.reload":
                return
            await FakeWorld.send(fw, message)

        fw.send = swallow_reload  # type: ignore[method-assign]
        reloading = asyncio.create_task(supervisor.reload_scene("house", timeout_s=30.0))
        await asyncio.sleep(0.02)
        await supervisor.stop_world("house")
        assert await asyncio.wait_for(reloading, 1.0) is False

        # Restarting loads the updated scene from disk, so scene_stale must clear.
        supervisor._slots["house"].scene_stale = True
        supervisor.start_world("house")
        assert await _until(lambda: supervisor.status("house").state == "RUNNING")
        await bridge.sync_world_residents("house")
        assert fakes["house"].scene_reloads == 0
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


def test_put_residents_replaces_full_world_and_is_atomic_on_409(tmp_path: Path, monkeypatch) -> None:
    """PUT /api/worlds/{wid}/residents must free outgoing units before assigning incoming
    ones, and reject over-capacity lists with 409 without mutating existing residents."""
    monkeypatch.setattr("yurios.world.host.hosting.create_app", _fake_char_app)
    char_reg = CharacterRegistry(tmp_path)
    char_reg.add(_character(tmp_path, "anna"))
    char_reg.add(_character(tmp_path, "bela"))
    char_reg.add(_character(tmp_path, "zara"))

    def _spawn(rec, _p, autosave, on_msg):
        return FakeWorld(rec, autosave_path=autosave, on_message=on_msg)

    sup = WorldSupervisor(WorldRegistry(tmp_path), engine_dir=ENGINE_DIR,
                          clock=VirtualClock(), runner_factory=_spawn)
    monkeypatch.setattr(sup, "units_for_world", lambda _wid: ["unit-20a"])
    monkeypatch.setattr(sup, "ensure_unit_capacity", lambda _wid, _n: (_ for _ in ()).throw(
        ValueError("this world has no free unit")))

    app = create_host_app(Config(data_dir=tmp_path), char_reg, worlds=sup)
    with TestClient(app) as client:
        made = client.post("/api/worlds", json={"name": "OneUnit", "preset": "house-tower"})
        assert made.status_code == 201
        wid = made.json()["world"]["id"]

        # Place zara in the sole unit.
        r1 = client.put(f"/api/worlds/{wid}/residents", json={"residents": [{"id": "zara"}]})
        assert r1.status_code == 200
        assert char_reg.require("zara").residence.unit == "unit-20a"

        # Replace zara with anna (who sorts before zara in registry order): must succeed.
        r2 = client.put(f"/api/worlds/{wid}/residents", json={"residents": [{"id": "anna"}]})
        assert r2.status_code == 200
        assert char_reg.require("anna").residence.world == wid
        assert char_reg.require("anna").residence.unit == "unit-20a"
        assert char_reg.require("zara").residence.world == ""

        # Requesting two residents for a 1-unit world returns 409 and leaves anna intact.
        r3 = client.put(f"/api/worlds/{wid}/residents",
                        json={"residents": [{"id": "bela"}, {"id": "zara"}]})
        assert r3.status_code == 409
        assert char_reg.require("anna").residence.world == wid
        assert char_reg.require("anna").residence.unit == "unit-20a"
        assert char_reg.require("bela").residence.world == ""
        assert char_reg.require("zara").residence.world == ""


@pytest.mark.parametrize("outcome", [False, RuntimeError("socket gone"), True])
async def test_a_final_save_that_failed_is_said(tmp_path, caplog, outcome):
    """The connector answers False rather than raising, so a stop that lost the
    last minutes of a World looked exactly like one that kept them."""
    class Connector:
        async def save_now(self, *, timeout_s):
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        async def close(self):
            pass

    runner = _runner(tmp_path)
    runner._connector = Connector()
    with caplog.at_level("WARNING", logger="sim.supervisor"):
        await runner.stop()
    said = [r.getMessage() for r in caplog.records if "without a final save" in r.getMessage()]
    assert len(said) == (0 if outcome is True else 1)
    if isinstance(outcome, Exception):
        assert "socket gone" in said[0]


async def test_a_stop_that_wakes_the_supervisor_saves_once_and_says_nothing(tmp_path, caplog):
    """Ending the process wakes `_supervise`, which stops the runner again while
    the first stop is still going. That one found `/host` closed and warned that
    a World which had just been saved had not been."""
    saves = []

    class Connector:
        async def save_now(self, *, timeout_s):
            saves.append(len(saves))
            await asyncio.sleep(0.02)
            return len(saves) == 1               # closed by the time of a second

        async def close(self):
            pass

    runner = _runner(tmp_path)
    runner._connector = Connector()
    with caplog.at_level("WARNING", logger="sim.supervisor"):
        await asyncio.gather(runner.stop(), runner.stop())
    assert saves == [0]
    assert "without a final save" not in caplog.text


async def test_a_stop_before_the_process_exists_does_not_use_up_the_next(tmp_path):
    runner = _runner(tmp_path)
    await runner.stop()                          # nothing spawned yet
    ended = []

    class Proc:
        returncode = None

        def terminate(self):
            ended.append(True)
            self.returncode = 0

        async def wait(self):
            return 0

    runner._proc = Proc()
    await runner.stop()
    assert ended == [True]
