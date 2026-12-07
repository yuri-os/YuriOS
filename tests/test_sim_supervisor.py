"""Offline tests for ``WorldSupervisor`` using ``FakeWorld`` and ``VirtualClock`` (SPEC §40.4)."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from yurios.kernel.clock import VirtualClock
from yurios.sim import (
    FakeWorld,
    WorldCapacityError,
    WorldRecord,
    WorldRegistry,
    WorldSupervisor,
)

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def _make_record(wid: str, name: str | None = None, *, autostart: bool = False) -> WorldRecord:
    rec = WorldRecord(
        id=wid,
        name=name or wid.title(),
        project=f"worlds/{wid}/project",
        scene="new-york",
        preset="new-york",
    )
    rec.lifecycle.autostart = autostart
    return rec


async def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while not predicate():
        if asyncio.get_running_loop().time() >= deadline:
            raise AssertionError("condition not met before timeout")
        await asyncio.sleep(0.005)


@pytest.mark.asyncio
async def test_supervisor_start_stop_and_capacity_limit(tmp_path):
    reg = WorldRegistry(tmp_path)
    reg.add(_make_record("ny", "New York"))
    reg.add(_make_record("hk", "Hong Kong"))
    reg.add(_make_record("alps", "Hallstatt"))

    fakes: dict[str, FakeWorld] = {}

    def factory(rec, _proj, autosave, on_msg):
        fw = FakeWorld(rec, port=41000 + len(fakes), autosave_path=autosave, on_message=on_msg)
        fakes[rec.id] = fw
        return fw

    sup = WorldSupervisor(
        reg,
        engine_dir=ENGINE_DIR,
        max_running_worlds=2,
        clock=VirtualClock(),
        runner_factory=factory,
    )

    # Non-blocking start returns STARTING immediately.
    st1 = sup.start_world("ny")
    assert st1.state == "STARTING"
    st2 = sup.start_world("hk")
    assert st2.state == "STARTING"

    # Third world hits MAX_RUNNING_WORLDS=2.
    with pytest.raises(WorldCapacityError):
        sup.start_world("alps")

    await _wait_until(lambda: sup.status("ny").state == "RUNNING" and sup.status("hk").state == "RUNNING")
    assert sup.active_count() == 2

    # Advance ticks and verify live status & sticky hub update.
    fakes["ny"].advance(42)
    assert sup.status("ny").tick == 42

    # Stop frees a slot and flushes autosave.
    await sup.stop_world("ny")
    assert sup.status("ny").state == "STOPPED"
    assert (tmp_path / "worlds" / "ny" / "saves" / "autosave.json").is_file()

    # Restart restores saved tick from autosave.
    sup.start_world("ny")
    await _wait_until(lambda: sup.status("ny").state == "RUNNING")
    assert sup.status("ny").tick == 42

    await sup.stop_all()
    assert sup.active_count() == 0


@pytest.mark.asyncio
async def test_supervisor_restarts_after_crash_and_halts_on_crash_loop(tmp_path):
    reg = WorldRegistry(tmp_path)
    reg.add(_make_record("ny", "New York"))

    spawned: list[FakeWorld] = []
    clock = VirtualClock()

    def factory(rec, _proj, autosave, on_msg):
        fw = FakeWorld(rec, port=42000 + len(spawned), autosave_path=autosave, on_message=on_msg)
        spawned.append(fw)
        return fw

    sup = WorldSupervisor(
        reg,
        engine_dir=ENGINE_DIR,
        clock=clock,
        runner_factory=factory,
        backoff_steps_s=(0.01, 0.02, 0.05),
        max_rapid_crashes=3,
        crash_window_s=60.0,
    )

    sup.start_world("ny")
    await _wait_until(lambda: len(spawned) == 1 and sup.status("ny").state == "RUNNING")

    # First crash triggers restart.
    spawned[0].advance(15)
    await spawned[0].save_now()
    spawned[0].crash(1)
    await _wait_until(lambda: len(spawned) == 2 and sup.status("ny").state == "RUNNING")
    assert sup.status("ny").tick == 15

    # Two more rapid crashes hit the crash-loop ceiling -> CRASHED.
    spawned[1].crash(1)
    await _wait_until(lambda: len(spawned) == 3 and sup.status("ny").state == "RUNNING")
    spawned[2].crash(1)
    await _wait_until(lambda: sup.status("ny").state == "CRASHED")
    assert "exited unexpectedly" in (sup.status("ny").error or "")

    await sup.stop_all()
