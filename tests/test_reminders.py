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


# ---- the other ways of asking, and the ones that repeat ----------------------

@pytest.mark.parametrize("said, heard", [
    ("remind me about the meeting at 3pm", [("the meeting at 3pm", "25 15:00", "")]),
    ("remind me that the gas man comes tomorrow at 3",
     [("the gas man comes tomorrow at 3", "26 15:00", "")]),
    ("set a reminder for 9pm to lock the door", [("lock the door", "25 21:00", "")]),
    ("wake me up at 7", [("wake up", "25 07:00", "")]),
    ("wake me in 20 minutes", [("wake up", "25 04:58", "")]),
    ("don’t let me forget to call the bank", [("call the bank", None, "")]),
    ("remind me on the 3rd to pay rent", [("pay rent", "03 09:00", "")]),
    ("remind me January 5th to file taxes", [("file taxes", "05 09:00", "")]),
    ("remind me on the 31st to pay", [("pay", "31 09:00", "")]),
    ("remind me next week to book flights", [("book flights", "01 09:00", "")]),
    ("remind me at half past eight to eat", [("eat", "25 08:30", "")]),
    ("remind me at quarter to 9 to go", [("go", "25 08:45", "")]),
    ("remind me in an hour and a half to stir it", [("stir it", "25 06:08", "")]),
    ("remind me in 1.5 hours to stir it", [("stir it", "25 06:08", "")]),
    ("remind me when I get home to take the bins out",
     [("take the bins out when I get home", None, "")]),
    ("remind me to call Dr. Smith at 3pm. Thanks!", [("call Dr. Smith at 3pm", "25 15:00", "")]),
    ("remind me to call mom at 5 and to buy milk at 6",
     [("call mom at 5", "25 05:00", ""), ("buy milk at 6", "25 06:00", "")]),
    ("remind me at 5pm to call mom and at 6pm to buy milk",
     [("call mom", "25 17:00", ""), ("buy milk", "25 18:00", "")]),
    ("remind me to buy rice and beans", [("buy rice and beans", None, "")]),
    ("remind me every day at 9am to take my pills",
     [("take my pills", "25 09:00", "days:0123456")]),
    ("every day at 9 remind me to stretch", [("stretch", "25 09:00", "days:0123456")]),
    ("remind me to take my pills every morning",
     [("take my pills every morning", "25 09:00", "days:0123456")]),
    ("remind me every monday and thursday at 6 to put the bins out",
     [("put the bins out", "28 18:00", "days:03")]),
    ("remind me on weekdays at 7:30 to leave", [("leave", "25 07:30", "days:01234")]),
    ("remind me every two hours to stretch", [("stretch", "25 06:38", "every:7200")]),
    ("remind me every other day to water it", [("water it", "25 09:00", "every:172800")]),
    # talk about reminding, and being asked to tell them now
    ("do you remember when you said you'd remind me to smile?", []),
    ("you remind me that life is good at 5pm", []), ("she reminds me of home", []),
    ("don't remind me to eat", []), ("can you remind me about our plan?", []),
    ("wake me gently", []),
    ("Tomorrow, remind me at 9pm to call mom",
     [("call mom", "26 21:00", "")]),
    ("Tomorrow, wake me up at 7am",
     [("wake up", "26 07:00", "")]),
    ("On Friday, remind me at 3pm to send the report",
     [("send the report", "25 15:00", "")]),
    ("Wake me up to check the roast at 7pm",
     [("check the roast at 7pm", "25 19:00", "")]),
    ("Tomorrow, remind me every day at 9am to stretch",
     [("stretch", "26 09:00", "days:0123456")])])
def test_it_is_heard_however_they_ask(said, heard):
    found = remindwhen.reminders(said)
    assert [(r.what, _at(r.when), remindwhen.every(r.when)) for r in found] == heard
    for r in found:                     # kept as `source`, and read again from it
        [again] = remindwhen.reminders(r.source)
        assert (again.what, _at(again.when)) == (r.what, _at(r.when))


async def _run_until(rig, due):
    rig.clock.advance(due + 1 - rig.clock.now())
    rig.timers.poll()
    for _ in range(4):
        await rig.mind.tick()
        rig.clock.advance(20)


async def test_one_that_repeats_is_said_each_time_until_it_is_cancelled(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)                         # Monday 09:00
    goal = rig.mind.goals.add("Remind Sam every day at 6pm to take his pills",
                              kind="reach_out", provenance="user:chat")
    rig.say("remind me every day at 6pm to take my pills", reply="It's set.", tool_outcomes=[
        {"tool": "create_goal", "verdict": "ok", "args": {"text": goal.text, "kind": "reach_out"},
         "result": json.dumps({"status": "created", "id": goal.id})}])
    await rig.mind.tick()
    for day in (6, 7, 8):
        [timer] = rig.timers.pending()
        assert timer.due == datetime.datetime(2026, 7, day, 18, 0).timestamp()
        await _run_until(rig, timer.due)
        assert rig.mind.goals.get(goal.id).state != "done"
    said = [line for day in (rig.mind.vault.vault / "memory/episodic").glob("*.md")
            for line in day.read_text().splitlines() if "take my pills” timer" in line]
    assert len(said) == 3

    rig.mind.bus.post("goal_decision", {"id": goal.id, "abandon": True}, source="user")
    await rig.mind.tick()
    assert rig.timers.pending() == []


async def test_asking_twice_does_not_double_a_repeat(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    for _ in range(2):
        rig.say("remind me every day at 6pm to take my pills", reply="Set.")
        await rig.mind.tick()
    assert len(rig.timers.pending()) == 1


async def test_a_reminder_is_not_called_done(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.say("remind me at 5pm to ring the vet", reply="Five.")
    await rig.mind.tick()
    cues = []

    async def heard(cue):
        cues.append(cue)
        return True

    rig.mind.say_aloud = heard
    await _run_until(rig, rig.timers.pending()[0].due)
    [cue] = [c for c in cues if "ring the vet" in c]
    assert "have not done it yet" in cue and "finished" not in cue and "late" not in cue
