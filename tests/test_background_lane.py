"""The house's background lane (SPEC §44, mind/lane.py, world/host/background.py).

One queue for every character's own thinking: how many at once, who goes next,
when it starts nothing, and what the owner can set aside — and that a mind
waiting in it leaves the rest of its tick alone.
"""
from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from yurios.characters import CharacterRegistry
from yurios.kernel.clock import VirtualClock
from yurios.mind.lane import (MAINTENANCE, OWN, REQUESTED, SET_ASIDE_S, BackgroundLane,
                              LaneCancelled, LaneHeld)
from yurios.world.config import Config
from yurios.world.host import background as background_routes
from yurios.world.host import create_host_app

from .conftest import make_mind
from .test_host import fake_character_app, record

GB = 1024 ** 3


def _job(lane, clock, character, rank=OWN, what="", key=""):
    return lane.slot(character=character, name=character.title(), key=key or what or character,
                     what=what or f"{character}'s work", rank=rank, clock=clock)


async def _settle():
    for _ in range(5):
        await asyncio.sleep(0)


async def _until(predicate, seconds=5.0):
    """A tick reaches ACT through worker threads; give it real time, bounded."""
    for _ in range(int(seconds / 0.01)):
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("the mind never queued")


async def _wait_in(lane, clock, character, order, **kw):
    async with _job(lane, clock, character, **kw):
        order.append(character)
        await _settle()


# --- the queue ------------------------------------------------------------------

async def test_one_slot_runs_one_job_and_the_rest_wait_in_rank_order():
    lane, clock, order = BackgroundLane(slots=1), VirtualClock(start=1000.0), []
    async with _job(lane, clock, "yuri"):
        waiting = [asyncio.create_task(_wait_in(lane, clock, c, order, rank=r))
                   for c, r in (("mia", MAINTENANCE), ("ada", OWN), ("sol", REQUESTED))]
        await _settle()
        snap = lane.snapshot()
        assert [j["character"] for j in snap["running"]] == ["yuri"]
        assert [j["character"] for j in snap["queued"]] == ["sol", "ada", "mia"]
        assert [j["rank"] for j in snap["queued"]] == ["asked for", "her own", "maintenance"]
        assert snap["queued"][0]["reason"] == "behind Yuri: yuri's work"
        assert order == []
    await asyncio.gather(*waiting)
    assert order == ["sol", "ada", "mia"]
    assert lane.snapshot() == {"slots": 1, "held": "", "running": [], "queued": []}


async def test_within_a_rank_the_character_served_longest_ago_goes_first():
    """Yuri thinks often and Mia rarely: Mia is not left behind Yuri's every step."""
    lane, clock, order = BackgroundLane(slots=1), VirtualClock(start=1000.0), []
    async with _job(lane, clock, "yuri"):
        pass                                     # Yuri has just been served
    async with _job(lane, clock, "ada"):
        yuri = asyncio.create_task(_wait_in(lane, clock, "yuri", order))
        await _settle()
        mia = asyncio.create_task(_wait_in(lane, clock, "mia", order))
        await _settle()
    await asyncio.gather(yuri, mia)
    assert order == ["mia", "yuri"]               # never served beats arrived first


async def test_no_limit_admits_everyone_at_once():
    lane, clock = BackgroundLane(slots=0), VirtualClock(start=1000.0)
    async with _job(lane, clock, "yuri"), _job(lane, clock, "mia"), _job(lane, clock, "ada"):
        assert len(lane.snapshot()["running"]) == 3


async def test_a_held_lane_starts_nothing_and_queues_nothing():
    lane, clock = BackgroundLane(slots=1), VirtualClock(start=1000.0)
    lane.configure(hold=lambda: "background work paused: disk")
    with pytest.raises(LaneHeld, match="paused: disk"):
        async with _job(lane, clock, "yuri"):
            pass
    assert lane.snapshot()["queued"] == [] and lane.snapshot()["held"]


async def test_disk_filling_during_an_act_releases_waiters_without_starting_them():
    lane, clock, order = BackgroundLane(), VirtualClock(), []
    reason = ""
    lane.configure(hold=lambda: reason)
    async with _job(lane, clock, "yuri"):
        waiting = asyncio.create_task(_wait_in(lane, clock, "mia", order))
        await _settle()
        assert lane.snapshot()["queued"]
        reason = "disk low"  # the next probe is the grant itself
    with pytest.raises(LaneHeld, match="disk low"):
        await waiting
    assert order == []
    assert lane.snapshot() == {"slots": 1, "held": reason, "running": [], "queued": []}
    reason = ""
    await _wait_in(lane, clock, "mia", order)
    assert order == ["mia"]


async def test_a_job_set_aside_leaves_the_queue_and_stays_out_for_an_hour():
    lane, clock = BackgroundLane(slots=1), VirtualClock(start=1000.0)
    caught = []

    async def mia():
        try:
            async with _job(lane, clock, "mia", key="goal:g1"):
                pass
        except LaneCancelled as exc:
            caught.append(exc)

    async with _job(lane, clock, "yuri"):
        task = asyncio.create_task(mia())
        await _settle()
        queued = lane.snapshot()["queued"][0]
        assert lane.cancel(queued["id"]) is True
        # The HTTP handler answers synchronously, before the waiter resumes.
        assert lane.snapshot()["queued"] == []
        assert lane.hub.sticky["background"]["queued"] == []
        assert lane.set_aside_until("mia", "goal:g1", clock.now()) == 1000.0 + SET_ASIDE_S
        assert not lane.cancel(queued["id"])
        await task
        assert lane.snapshot()["queued"] == []
        running = lane.snapshot()["running"][0]["id"]
        assert lane.cancel(running) is False      # a running step is never stopped
    assert caught
    assert lane.set_aside_until("mia", "goal:g1", clock.now()) == 1000.0 + SET_ASIDE_S
    assert lane.set_aside_until("yuri", "goal:g1", clock.now()) is None
    clock.advance(SET_ASIDE_S)
    assert lane.set_aside_until("mia", "goal:g1", clock.now()) is None


async def test_a_mind_stopped_while_it_waits_gives_its_place_back():
    lane, clock, order = BackgroundLane(slots=1), VirtualClock(start=1000.0), []
    async with _job(lane, clock, "yuri"):
        mia = asyncio.create_task(_wait_in(lane, clock, "mia", order))
        ada = asyncio.create_task(_wait_in(lane, clock, "ada", order))
        await _settle()
        mia.cancel()
        await asyncio.gather(mia, return_exceptions=True)
        assert [j["character"] for j in lane.snapshot()["queued"]] == ["ada"]
    await ada
    assert order == ["ada"]
    assert lane.snapshot()["running"] == []


async def test_every_change_is_published_as_a_background_event():
    lane, clock = BackgroundLane(slots=1), VirtualClock(start=1000.0)
    q = lane.hub.subscribe(viewer=False, body=False)
    async with _job(lane, clock, "yuri"):
        pass
    events = [q.get_nowait() for _ in range(q.qsize())]
    assert events and all(e["type"] == "background" for e in events)
    assert events[-1]["running"] == [] and any(e["running"] for e in events)


# --- the disk hold ---------------------------------------------------------------

def test_the_disk_hold_names_the_free_space_and_the_knob(tmp_path):
    low = background_routes.disk_hold(tmp_path, 2.0, free_bytes=lambda _p: int(1.5 * GB))
    assert low() == ("background work paused: 1.5 GB free on the data disk, "
                     "below MIND_BACKGROUND_MIN_FREE_GB=2")
    assert background_routes.disk_hold(tmp_path, 2.0, free_bytes=lambda _p: 3 * GB)() == ""
    assert background_routes.disk_hold(tmp_path, 0, free_bytes=lambda _p: 0)() == ""

    def unreadable(_path):
        raise OSError("gone")
    assert background_routes.disk_hold(tmp_path, 2.0, free_bytes=unreadable)() == ""


# --- in her mind ------------------------------------------------------------------

def _goal_rig(cfg, vault, lane):
    rig = make_mind(cfg, vault)
    rig.mind.lane = lane
    goal = rig.mind.goals.add("sort the shed notes", kind="task", priority=0.95)
    return rig, goal


async def test_a_held_lane_holds_her_thinking_and_says_why(cfg, seeded_vault):
    lane = BackgroundLane(slots=1)
    lane.configure(hold=lambda: "background work paused: disk")
    rig, goal = _goal_rig(cfg, seeded_vault, lane)
    trace = await rig.mind.tick()
    assert trace["acted"].get("goal") != goal.id
    line = next(a for a in trace["appraised"] if a["what"].startswith("goal:sort"))
    assert line["score_to_act"] == 0.0 and "waits: background work paused: disk" in line["why"]

    lane.configure(hold=None)
    trace = await rig.mind.tick()
    assert trace["acted"].get("goal") == goal.id


async def test_her_step_waits_for_the_slot_and_runs_when_it_frees(cfg, seeded_vault):
    lane = BackgroundLane(slots=1)
    rig, goal = _goal_rig(cfg, seeded_vault, lane)
    other = VirtualClock(start=rig.clock.now())
    async with _job(lane, other, "mia"):
        tick = asyncio.create_task(rig.mind.tick())
        await _until(lambda: lane.snapshot()["queued"])
        queued = lane.snapshot()["queued"]
        assert [q["what"] for q in queued] == ["goal:sort the shed notes"]
        assert queued[0]["rank"] == "asked for"         # a user: goal
        assert not tick.done()
    trace = await tick
    assert trace["acted"].get("goal") == goal.id
    assert lane.snapshot()["running"] == []


@pytest.mark.parametrize("threshold", [0.4, 0.0])
async def test_a_step_set_aside_is_not_attempted_and_stays_out_of_decide(cfg, seeded_vault, threshold):
    cfg.mind_act_threshold = threshold
    lane = BackgroundLane(slots=1)
    rig, goal = _goal_rig(cfg, seeded_vault, lane)
    other = VirtualClock(start=rig.clock.now())
    async with _job(lane, other, "mia"):
        tick = asyncio.create_task(rig.mind.tick())
        await _until(lambda: lane.snapshot()["queued"])
        assert lane.cancel(lane.snapshot()["queued"][0]["id"])
        trace = await tick
    assert trace["acted"]["result"].startswith("set aside")
    assert rig.mind.goals.get(goal.id).state != "done"
    trace = await rig.mind.tick()
    line = next(a for a in trace["appraised"] if a["what"].startswith("goal:sort"))
    assert line["score_to_act"] == 0.0 and "set aside by you" in line["why"]
    assert trace["acted"].get("goal") != goal.id
    assert rig.mind.goals.get(goal.id).steps == 0
    assert goal.id not in rig.mind.considered

    rig.clock.advance(SET_ASIDE_S)
    trace = await rig.mind.tick()
    assert trace["acted"].get("goal") == goal.id


async def test_a_dated_reach_out_still_needs_a_slot_to_prepare(cfg, seeded_vault):
    lane = BackgroundLane()
    lane.configure(hold=lambda: "disk low")
    rig = make_mind(cfg, seeded_vault)
    rig.mind.lane = lane
    rig.mind.goals.add("get a report ready", kind="reach_out", priority=0.95,
                       due="2026-07-06T09:01:00")
    trace = await rig.mind.tick()
    line = next(a for a in trace["appraised"] if a["what"].startswith("goal:get"))
    assert line["score_to_act"] == 0 and "waits: disk low" in line["why"]


async def test_queued_character_does_not_start_or_burn_fairness_while_chat_has_local_model(cfg, seeded_vault):
    from yurios.mind.loop import _gate_loops
    from yurios.world.vram import ParkGate

    lane = BackgroundLane(slots=1)
    cfg.utility_model = "lm_studio/local"
    cfg.companion_name = "Mia"
    rig_b, goal_b = _goal_rig(cfg, seeded_vault, lane)
    # Give Ada a neighbour gate shared with Mia so Ada's turn pauses Mia
    rig_a = make_mind(cfg, seeded_vault)
    rig_a.mind.lane = lane
    gate = ParkGate()
    rig_a.mind.park_gate = gate
    rig_b.mind.park_gate = gate
    _gate_loops.setdefault(gate, set()).update({rig_a.mind, rig_b.mind})

    try:
        other = VirtualClock(start=rig_b.clock.now())
        async with _job(lane, other, "yuri"):
            tick = asyncio.create_task(rig_b.mind.tick())
            await _until(lambda: lane.snapshot()["queued"])
            assert lane.snapshot()["queued"][0]["character"] == "Mia"
            # User starts chatting with Ada while Mia is queued behind Yuri
            rig_a.mind.turn_started()
        await _settle()
        # Yuri released the slot, but Mia must NOT have been granted it or burned _served
        assert not tick.done()
        assert lane.snapshot()["running"] == []
        assert "Mia" not in lane._served
        # Chat ends -> lane.poke() wakes Mia and runs her goal
        rig_a.mind.turn_ended()
        trace = await tick
        assert trace["acted"].get("goal") == goal_b.id
        assert "Mia" in lane._served
    finally:
        _gate_loops.pop(gate, None)


async def test_queued_mind_leaves_lane_immediately_when_a_new_signal_arrives(cfg, seeded_vault):
    lane = BackgroundLane(slots=1)
    rig, goal = _goal_rig(cfg, seeded_vault, lane)
    other = VirtualClock(start=rig.clock.now())
    async with _job(lane, other, "mia"):
        tick = asyncio.create_task(rig.mind.tick())
        await _until(lambda: lane.snapshot()["queued"])
        # A new signal arrives while waiting behind Mia's long slot
        rig.mind.bus.post("world_event", {"summary": "doorbell"}, source="host")
        trace = await asyncio.wait_for(tick, timeout=2.0)
        assert trace["acted"]["result"].startswith("deferred")
        assert lane.snapshot()["queued"] == []
        assert rig.mind.goals.get(goal.id).steps == 0
        # The signal that woke her is still unread for the next tick
        assert rig.mind.bus.wake.is_set()


# --- the switchboard's routes --------------------------------------------------------

@pytest.fixture
def board(tmp_path, monkeypatch):
    monkeypatch.setattr("yurios.world.host.hosting.create_app", fake_character_app)
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path, "yuri", enabled=False))
    lane = BackgroundLane()
    monkeypatch.setattr(background_routes, "shared_lane", lambda: lane)
    app = create_host_app(Config(data_dir=tmp_path, mind_background_slots=2,
                                 mind_background_min_free_gb=0, _env_file=None), registry)
    with TestClient(app) as client:
        yield SimpleNamespace(client=client, app=app, lane=lane)


def test_the_host_configures_the_lane_and_shows_it(board):
    assert board.app.state.lane is board.lane
    snap = board.client.get("/api/house/background").json()
    assert snap == {"slots": 2, "held": "", "running": [], "queued": []}


def test_setting_aside_a_job_that_is_not_waiting_is_a_409(board):
    answer = board.client.post("/api/house/background/bg999/cancel")
    assert answer.status_code == 409


async def test_stream_starts_current_and_reports_idle_hold_changes(monkeypatch):
    lane = BackgroundLane()
    reason = "old hold"
    lane.configure(hold=lambda: reason)
    app = FastAPI()
    app.state.lane = lane
    monkeypatch.setattr(background_routes, "owner_or_loopback", lambda request: True)
    monkeypatch.setattr(background_routes, "HOLD_CHECK_S", 0.01)
    background_routes.register(app, None, None)
    endpoint = next(r.endpoint for r in app.routes if r.path.endswith("/background/events"))
    request = SimpleNamespace(app=app, is_disconnected=AsyncMock(return_value=False))
    reason = ""
    response = await endpoint(request)
    stream = response.body_iterator

    async def next_hold():
        event = await asyncio.wait_for(anext(stream), timeout=2)
        return json.loads(event.removeprefix("data: "))["held"]

    monitor = asyncio.create_task(background_routes.watch_hold(lane))
    try:
        assert await next_hold() == ""
        reason = "disk low"
        assert await next_hold() == reason
        reason = ""
        assert await next_hold() == ""
    finally:
        monitor.cancel()
        await asyncio.gather(monitor, return_exceptions=True)
        await stream.aclose()
    assert lane.hub.subscribers == 0
