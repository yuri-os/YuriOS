"""What you ask to be reminded of, at the time you said (SPEC §22.1a, §7.5).

25 Dec, live: "remind me at 9 tomorrow evening to ring the vet" got a refused
`set_timer`, then "So I've filed it instead" — and nothing had been filed. Only
"remind me to…" was ever read as a reminder.
"""
from __future__ import annotations

import datetime
import json

import pytest

from yurios.mind import remindwhen
from yurios.mind.goals import discover_promise_candidates, remind_due

from .conftest import make_mind

NOW = datetime.datetime(2026, 12, 25, 4, 38)                   # a Friday


def _at(phrase: str) -> str | None:
    due = remindwhen.due(phrase, NOW.timestamp())
    return due and datetime.datetime.fromtimestamp(due).strftime("%d %H:%M")


@pytest.mark.parametrize("phrase, when", [
    ("at 9 tomorrow evening", "26 21:00"), ("tomorrow at 9:15 pm", "26 21:15"),
    ("tomorrow", "26 09:00"), ("at 9 tomorrow", "26 09:00"), ("at 9", "25 09:00"),
    ("at 5pm", "25 17:00"), ("at 15:30", "25 15:30"), ("tonight", "25 21:00"),
    ("at 3am", "26 03:00"), ("at 7 in the morning", "25 07:00"),
    ("in 20 minutes", "25 04:58"), ("in half an hour", "25 05:08"),
    ("on monday", "28 09:00"), ("friday at 3pm", "25 15:00"),
    ("at midnight", "26 00:00"), ("at 12 tonight", "26 00:00"), ("tonight at midnight", "26 00:00"),
    ("at 1 tonight", "26 01:00"), ("at noon", "25 12:00"),
    ("at 25", None), ("today", None), ("at 3am today", None), ("", None), ("the vet", None)])
def test_the_ordinary_ways_of_saying_when(phrase, when):
    assert _at(phrase) == when


@pytest.mark.parametrize("said, what, when", [
    ("remind me at 9 tomorrow evening to ring the vet, would you?", "ring the vet", "26 21:00"),
    ("remind me at 9 p.m. to ring the vet.", "ring the vet", "25 21:00"),
    ("remind me to call mom tomorrow", "call mom tomorrow", "26 09:00"),
    ("remind me to call mom at 9 p.m. please", "call mom at 9 p.m", "25 21:00"),
    ("Remind me in 20 minutes to turn the oven off", "turn the oven off", "25 04:58"),
    ("remind me to buy rice", "buy rice", None),
    ("remind me to book the table for tomorrow", "book the table for tomorrow", None)])
def test_a_reminder_is_heard_with_its_time(said, what, when):
    [found] = discover_promise_candidates("", said)
    due = remind_due(found.source, NOW.timestamp())
    assert (found.text, found.confidence) == (what, "explicit")
    assert (due and datetime.datetime.fromtimestamp(due).strftime("%d %H:%M")) == when


async def test_it_is_said_at_that_time_even_past_the_timers_ceiling(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)                         # Monday 09:00
    rig.say("remind me at 9 tomorrow evening to ring the vet, would you?",
            reply="I'll set the nine o'clock for the vet. It's filed.",
            tool_outcomes=[{"tool": "set_timer", "verdict": "error", "args": {"minutes": 2160},
                            "result": "a timer runs at most 1440 minutes"}])
    await rig.mind.tick()
    [goal] = rig.mind.goals.open_goals()
    [timer] = rig.timers.pending()
    due = datetime.datetime(2026, 7, 7, 21, 0).timestamp()
    assert (goal.text, timer.due, goal.meta["timer_id"]) == ("ring the vet", due, timer.id)

    rig.clock.advance(due - rig.clock.now() - 60)
    rig.timers.poll()
    await rig.mind.tick()
    assert rig.mind.goals.get(goal.id).state != "done"
    rig.clock.advance(61)
    rig.timers.poll()
    for _ in range(4):
        await rig.mind.tick()
        rig.clock.advance(20)
    assert rig.mind.goals.get(goal.id).state == "done"


async def test_her_own_wrong_countdown_is_replaced(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    hers = rig.timers.add(id="t-1", label="ring the vet", seconds=3 * 3600)
    rig.say("remind me at 5pm to ring the vet", reply="Five o'clock.", tool_outcomes=[
        {"tool": "set_timer", "verdict": "ok", "args": {"label": "ring the vet"},
         "result": json.dumps({"id": "t-1", "label": "ring the vet", "due": hers.due})}])
    await rig.mind.tick()
    [timer] = rig.timers.pending()
    assert timer.due == datetime.datetime(2026, 7, 6, 17, 0).timestamp()
    assert len(rig.mind.goals.open_goals()) == 1


async def test_a_right_one_is_left_alone(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    hers = rig.timers.add(id="t-1", label="oven", seconds=1200)
    rig.clock.advance(50)
    rig.say("remind me in 20 minutes to turn the oven off", reply="Set.", tool_outcomes=[
        {"tool": "set_timer", "verdict": "ok", "args": {"label": "oven"},
         "result": json.dumps({"id": "t-1", "label": "oven", "due": hers.due})}])
    await rig.mind.tick()
    assert [t.id for t in rig.timers.pending()] == ["t-1"]


async def test_the_goal_she_filed_for_it_takes_the_time(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("Remind Sam at 9pm to ring the vet", kind="reach_out",
                              provenance="user:chat")
    rig.say("remind me at 9pm to ring the vet", reply="Filed.", tool_outcomes=[
        {"tool": "create_goal", "verdict": "ok", "args": {"text": goal.text, "kind": "reach_out"},
         "result": json.dumps({"status": "created", "id": goal.id})}])
    await rig.mind.tick()
    [only] = rig.mind.goals.open_goals()
    [timer] = rig.timers.pending()
    assert only.id == goal.id and only.meta["timer_id"] == timer.id

    rig.mind.bus.post("goal_decision", {"id": goal.id, "abandon": True}, source="user")
    await rig.mind.tick()
    assert rig.timers.pending() == []
