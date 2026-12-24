"""Her next prompt, read while nobody waits (SPEC §2.4, world/readahead.py)."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

from yurios.app.providers.admission import GaveWay
from yurios.world.readahead import ReadAhead
from yurios.world.vram import ParkGate


class Chat:
    async def read_ahead(self, messages, *, cache_points=(), spare=False, **params):
        return True


class Brain:
    def __init__(self, rows=(), chat=None):
        self.state = SimpleNamespace(
            chat=chat or Chat(),
            sessions=SimpleNamespace(log=SimpleNamespace(entries=lambda: list(rows))))
        self.reads: list[tuple] = []
        self.fails: list[Exception] = []
        self.during = None

    async def read_ahead(self, session_id, *, channel="web", spare=False):
        self.reads.append((session_id, channel, spare))
        if self.during is not None:
            await self.during()
        if self.fails:
            raise self.fails.pop(0)
        return True


def room(brain, *, present=True, on=True):
    rt = SimpleNamespace(
        brain=brain, stopping=asyncio.Event(), autonomous=True, _tasks=[],
        cfg=SimpleNamespace(gguf_read_ahead=on), tools_settled=asyncio.Event(),
        park_gate=ParkGate(), effective_present=present, model_waking=lambda: None)
    rt._forget_task = lambda task: rt._tasks.remove(task)
    rt.tools_settled.set()
    return rt, ReadAhead(rt, settle_s=0)


async def done(ahead):
    await asyncio.wait_for(ahead._task, 5)
    await asyncio.sleep(0)


async def test_it_reads_for_the_conversation_and_the_channel_you_last_used():
    brain = Brain([{"role": "user", "session_id": "old", "channel": "web"},
                   {"role": "user", "session_id": "s1", "channel": "voice"},
                   {"role": "assistant", "session_id": "s2", "channel": "web"}])
    rt, ahead = room(brain)
    ahead.nudge()
    ahead.nudge()                                   # one read, however many nudges
    await done(ahead)
    assert brain.reads == [("s1", "voice", False)]
    assert rt._tasks == []


async def test_with_nobody_here_it_only_reads_onto_a_context_with_nothing_kept():
    brain = Brain()
    _rt, ahead = room(brain, present=False)
    ahead.nudge()
    await done(ahead)
    assert brain.reads == [("", "web", True)]


async def test_it_waits_for_the_memory_write_that_changes_what_it_reads():
    brain = Brain()
    rt, ahead = room(brain)
    rt.park_gate.enter()                            # her memory extractor
    ahead.nudge()
    await asyncio.sleep(0.02)
    assert brain.reads == []
    rt.park_gate.leave()
    await done(ahead)
    assert len(brain.reads) == 1 and rt.park_gate._holders == 0


async def test_a_change_while_it_reads_is_read_after_and_giving_way_is_not():
    brain = Brain()
    _rt, ahead = room(brain)

    async def her_desk_changed():
        brain.during = None
        ahead.nudge()

    brain.during = her_desk_changed
    ahead.nudge()
    await done(ahead)
    assert len(brain.reads) == 2

    brain.fails = [GaveWay("a person is waiting for a reply")]
    ahead.nudge()
    await done(ahead)
    assert len(brain.reads) == 3                    # their turn's end nudges again


async def test_it_does_nothing_when_off_or_when_her_model_keeps_no_prompt():
    for brain, on in ((Brain(), False), (Brain(chat=object()), True)):
        _rt, ahead = room(brain, on=on)
        ahead.nudge()
        assert ahead._task is None


async def test_a_tick_that_heard_something_says_so_and_a_resting_one_does_not(cfg, seeded_vault):
    from tests.conftest import make_mind

    rig = make_mind(cfg, seeded_vault)
    told = []
    rig.mind.set_tick_callback(lambda: told.append(1))
    rig.mind.bus.post("user_present", {"viewers": 1}, source="frontend")
    await rig.mind.tick()
    assert told == [1]
    for _ in range(3):                              # let what that stirred settle
        told.clear()
        trace = await rig.mind.tick()
        assert bool(told) == (bool(trace["sensed"]) or trace["decided"]["intention"] != "REST")
