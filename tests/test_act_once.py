"""What she did stays done when the record of it fails (SPEC §15.4, §16.4, §18.4.8).

The tick acts, then writes down that it acted. A write that failed in between
used to leave the signal unread, so the next tick did it again: a reply said
twice, a message sent twice. And a state file that could not be written was
logged and dropped, and the tick went on as though it had landed.
"""
from __future__ import annotations

import asyncio
import errno
from types import SimpleNamespace

import pytest

from yurios.app import vaultgit
from yurios.kernel.clock import VirtualClock
from yurios.mind.util import StateFile, read_json
from yurios.world.inbox import Inbox
from yurios.world.routes.health import _degradations

from .conftest import SIM_START, make_mind
from .test_delivery_chain import LINE, _house


def _full(*_a, **_k):
    raise OSError(errno.ENOSPC, "No space left on device")


def _heard(rig, text="hello there"):
    rig.mind.bus.post("heard_speech", {
        "speaker": {"id": "mia", "name": "Mia", "is_user": False},
        "text": text, "can_reply": True}, source="world")


def _replies(rig) -> list[str]:
    said: list[str] = []

    async def reply(speaker, text):
        said.append(text)
        return {"spoken": True, "reply": "hi"}

    rig.mind._peer_reply_cb = reply
    return said


# ---- a signal is acted on once ----------------------------------------------

async def test_a_diary_that_cannot_be_written_does_not_repeat_the_act(
        cfg, seeded_vault, monkeypatch):
    rig = make_mind(cfg, seeded_vault)
    said = _replies(rig)
    write = rig.mind.journal.write
    monkeypatch.setattr(rig.mind.journal, "write", _full)
    _heard(rig)
    await rig.mind.tick()
    await rig.mind.tick()
    assert said == ["hello there"]
    assert "No space left" in rig.mind.unsaved["journal"]

    # The line is late, not lost.
    monkeypatch.setattr(rig.mind.journal, "write", write)
    await rig.mind.tick()
    day = sorted((seeded_vault / "memory" / "episodic").glob("*.md"))[-1]
    assert day.read_text(encoding="utf-8").count("spoke with Mia") == 1
    assert not rig.mind.unsaved


async def test_a_trace_that_cannot_be_written_does_not_repeat_the_act(
        cfg, seeded_vault, monkeypatch):
    rig = make_mind(cfg, seeded_vault)
    said = _replies(rig)
    monkeypatch.setattr(rig.mind.trace, "record", _full)
    _heard(rig)
    await rig.mind.tick()
    await rig.mind.tick()
    assert said == ["hello there"]
    assert "trace" in rig.mind.unsaved


async def test_a_mind_stopped_in_the_middle_of_an_act_does_not_repeat_it(
        cfg, seeded_vault):
    """A settings change rebuilds her mind on the bus she already had."""
    rig = make_mind(cfg, seeded_vault)
    speaking = asyncio.Event()
    said = []

    async def reply(speaker, text):
        said.append(text)
        speaking.set()
        await asyncio.Event().wait()

    rig.mind._peer_reply_cb = reply
    _heard(rig)
    tick = asyncio.create_task(rig.mind.tick())
    await speaking.wait()
    tick.cancel()
    with pytest.raises(asyncio.CancelledError):
        await tick

    again = make_mind(cfg, seeded_vault, bus=rig.mind.bus)
    assert again.mind.bus is rig.mind.bus
    repeated = _replies(again)
    await again.mind.tick()
    assert said == ["hello there"] and repeated == []


async def test_a_tick_that_dies_before_it_acts_still_asks_again(
        cfg, seeded_vault, monkeypatch):
    rig = make_mind(cfg, seeded_vault)
    said = _replies(rig)
    observe = rig.mind.world.observe
    monkeypatch.setattr(rig.mind.world, "observe", _full)
    _heard(rig)
    with pytest.raises(OSError):
        await rig.mind.tick()
    monkeypatch.setattr(rig.mind.world, "observe", observe)
    await rig.mind.tick()
    assert said == ["hello there"]


# ---- a state file that cannot be written ------------------------------------

@pytest.fixture
def disk(monkeypatch):
    """A disk that can be filled and emptied under the state writer."""
    state = SimpleNamespace(full=False, only="")
    real = vaultgit.atomic_write

    def write(path, text):
        if state.full and state.only in str(path):
            _full()
        real(path, text)

    monkeypatch.setattr(vaultgit, "atomic_write", write)
    return state


def test_a_failed_save_is_kept_reported_and_tried_again(tmp_path, disk):
    file = StateFile(tmp_path / "engine.json")
    file.save({"n": 1})
    file.flush()
    disk.full = True
    file.save({"n": 2})
    with pytest.raises(vaultgit.StateWriteError, match="engine.json.*No space left"):
        file.flush()
    assert StateFile(file.path).load() == {"n": 2}, "a rebuilt owner gets the newest"
    assert read_json(file.path) == {"n": 1}
    with pytest.raises(vaultgit.StateWriteError):
        vaultgit.settle(tmp_path)
    disk.full = False
    vaultgit.settle(tmp_path)
    assert read_json(file.path) == {"n": 2}


def test_a_newer_save_replaces_the_one_that_failed(tmp_path, disk):
    file = StateFile(tmp_path / "engine.json")
    disk.full = True
    file.save({"n": 1})
    with pytest.raises(vaultgit.StateWriteError):
        file.flush()
    disk.full = False
    file.save({"n": 2})
    file.flush()
    file.flush()
    assert read_json(file.path) == {"n": 2}


async def test_the_tick_does_not_let_go_of_what_it_could_not_save(
        cfg, seeded_vault, disk):
    rig = make_mind(cfg, seeded_vault)
    said = _replies(rig)
    await rig.mind.tick()
    disk.full, disk.only = True, "engine.json"
    _heard(rig)
    await rig.mind.tick()
    assert "engine.json" in rig.mind.unsaved["state"]
    assert rig.mind.bus._signals, "released with its cursor nowhere on disk"
    await rig.mind.tick()
    assert said == ["hello there"], "held, but not read twice"

    disk.full = False
    await rig.mind.tick()
    assert not rig.mind.unsaved and not rig.mind.bus._signals
    engine = read_json(seeded_vault / "state" / "engine.json", {})
    assert engine["bus_offset"] == len(rig.mind.bus)


async def test_health_says_what_is_not_being_saved(cfg, seeded_vault, disk):
    _, rt = _house(cfg, seeded_vault, VirtualClock(start=SIM_START.timestamp()))
    await rt.mind.tick()
    assert not any("not being saved" in line for line in _degradations(rt))
    disk.full = True
    await rt.mind.tick()
    assert any("her state is not being saved" in line and "No space left" in line
               for line in _degradations(rt))


async def test_a_disk_too_full_to_tick_is_said_too(cfg, seeded_vault, disk):
    rig = make_mind(cfg, seeded_vault)
    said = _replies(rig)
    disk.full = True
    _heard(rig)
    running = asyncio.create_task(rig.mind.run())
    try:
        async with asyncio.timeout(10):
            while "tick" not in rig.mind.unsaved:
                await asyncio.sleep(0.01)
    finally:
        running.cancel()
    assert not said and "No space left" in rig.mind.unsaved["tick"]


# ---- a message is sent once, across a restart -------------------------------

def _owed(rt, **meta):
    return rt.mind.goals.add("ask how it went", kind="reach_out", priority=0.95,
                             provenance="user:asked",
                             meta={"say": LINE, "decided": True, **meta})


def _sent(rt, text=LINE) -> list[dict]:
    return [r for r in rt.chatlog.entries() if text in str(r.get("text"))]


async def test_a_message_sent_before_a_crash_is_not_sent_after_it(cfg, seeded_vault):
    """The line is in the chat; the goal on disk still says it is owed."""
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    goal = _owed(rt)
    await asyncio.to_thread(vaultgit.settle, seeded_vault)
    before = (seeded_vault / "goals.md").read_text(encoding="utf-8")
    await rt.mind.tick()
    assert len(_sent(rt)) == 1
    (seeded_vault / "goals.md").write_text(before, encoding="utf-8")

    _, back = _house(cfg, seeded_vault, clock)
    assert back.mind.goals.get(goal.id).state != "done"
    for _ in range(3):
        await back.mind.tick()
        clock.advance(3700)
    assert len(_sent(back)) == 1
    assert back.mind.goals.get(goal.id).state == "done"
    assert Inbox(seeded_vault).unread()["count"] == 1


async def test_an_act_that_fails_after_sending_does_not_send_again(
        cfg, seeded_vault, monkeypatch):
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    goal = _owed(rt)
    set_state = rt.mind.goals.set_state
    monkeypatch.setattr(rt.mind.goals, "set_state", _full)
    trace = await rt.mind.tick()
    assert trace["acted"]["what"] == "error" and len(_sent(rt)) == 1
    monkeypatch.setattr(rt.mind.goals, "set_state", set_state)
    for _ in range(3):
        clock.advance(3700)
        await rt.mind.tick()
    assert len(_sent(rt)) == 1
    assert rt.mind.goals.get(goal.id).state == "done"


async def test_a_timer_announced_before_a_crash_is_not_announced_after_it(
        cfg, seeded_vault):
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(cfg, seeded_vault, clock)
    rt.timers.add(id="tea-1", label="tea", seconds=60)
    clock.advance(61)
    board = (seeded_vault / "state" / "timers.json").read_text(encoding="utf-8")
    rt.timers.poll()
    await rt.mind.tick()
    assert len(_sent(rt)) == 1
    (seeded_vault / "state" / "timers.json").write_text(board, encoding="utf-8")

    _, back = _house(cfg, seeded_vault, clock)
    back.timers.poll()
    for _ in range(3):
        await back.mind.tick()
        clock.advance(3700)
    assert len(_sent(back)) == 1
    assert not back.mind._pending_announce


async def test_one_delivery_is_one_line_however_often_it_is_posted(cfg, seeded_vault):
    _, rt = _house(cfg, seeded_vault, VirtualClock(start=SIM_START.timestamp()))
    q = rt.hub.subscribe()
    first = rt.post_message("assistant", "hi", proactive=True, unheard=True,
                            delivery_id="goal:g-1")
    again = rt.post_message("assistant", "hi, other words", proactive=True,
                            unheard=True, delivery_id="goal:g-1")
    assert again["id"] == first["id"]
    events = [q.get_nowait() for _ in range(q.qsize())]
    assert [e["type"] for e in events].count("message") == 1
    assert rt.inbox.unread()["count"] == 1
