"""What she says and keeps is true now, not when it was first written.

Reminders by their time (SPEC §2.5), held messages that kept too long or came
together (§18.2, §18.2b), a picture that has arrived (§7.6), and the machinery's
own journal lines kept out of what she knows (§21).
"""
from __future__ import annotations

import datetime

import pytest

from yurios.kernel.clock import VirtualClock
from yurios.mind import acts
from yurios.mind.dream import for_facts, keep_fact
from yurios.mind.goals import about_picture, awaits_picture, same_words
from yurios.mind.policy import REACH_OUT_GAP_S
from yurios.mind.signals import Signal
from yurios.world.situation import timers_note, when_due
from yurios.world.tools.timers import TimerBoard

from .conftest import make_mind
from .test_tell_them import _cfg, _journal, _tick_until

START = datetime.datetime(2026, 7, 6, 10, 0).timestamp()


def _told(rig, say: str, *, text: str = "plan the evening"):
    """A goal of hers, waiting on a message she has decided to send."""
    parent = rig.mind.goals.add(text, kind="task", priority=0.9)
    _v, _r, told = acts.queue_telling(rig.mind, {"text": say}, goal_id=parent.id)
    rig.mind.goals.update(parent.id, state="waiting",
                          meta={"telling": {"goal": told, "completes": True}})
    return parent.id, told


# ---- 8: reminders by their time ----------------------------------------------

def test_a_reminder_says_the_day_and_hour_it_goes_off():
    assert when_due(START + 3600, START) == "today at 11:00"
    assert when_due(START + 86400, START) == "tomorrow at 10:00"
    assert when_due(START + 3 * 86400, START) == "Thursday, 2026-07-09 at 10:00"


@pytest.mark.parametrize("text, asks", [
    ("Quick check: what did I ask you to remind me about tomorrow, and when?", True),
    ("What reminders do I have?", True),
    ("Any timers running?", True),
    ("How long is left on the oven timer?", True),
    ("Remind me tomorrow at nine to ring the vet", False),
    ("Can you set a 5 minute timer?", False),
    ("You remind me of the sea", False),
])
def test_a_question_about_reminders_gets_the_board_beside_it(text, asks):
    clock = VirtualClock(start=START)
    board = TimerBoard(clock)
    board.add(id="oven", label="check the oven", seconds=60)
    board.add(id="vet", label="ring the vet", seconds=35 * 3600)
    clock.advance(90)
    board.poll()
    note = timers_note(text, board, clock)
    assert bool(note) is asks
    if asks:
        assert '"ring the vet" (tomorrow at 21:00' in note and "oven" not in note


# ---- 13: held messages --------------------------------------------------------

async def test_two_held_messages_do_not_arrive_together(cfg, seeded_vault):
    rig = make_mind(_cfg(cfg), seeded_vault, clock=VirtualClock(start=START))
    _told(rig, "Which evening suits you for the film?")
    _told(rig, "The basil has put out four new leaves.", text="look at the basil")
    assert await _tick_until(rig, lambda: rig.post.proactive())
    # Within the default 300 s burst guard, the second message waits.
    await _tick_until(rig, lambda: len(rig.post.proactive()) > 1, ticks=4)
    assert len(rig.post.proactive()) == 1
    assert "I only just wrote to them" in _journal(seeded_vault)
    rig.clock.advance(REACH_OUT_GAP_S)
    assert await _tick_until(rig, lambda: len(rig.post.proactive()) == 2)


async def test_reach_out_gap_can_be_disabled(cfg, seeded_vault):
    rig = make_mind(_cfg(cfg).model_copy(update={"mind_reach_out_gap_s": 0.0}),
                    seeded_vault, clock=VirtualClock(start=START))
    _told(rig, "First message right now.")
    _told(rig, "Second distinct message right after.", text="second topic")
    assert await _tick_until(rig, lambda: len(rig.post.proactive()) == 2, ticks=6)


async def test_stale_decided_words_are_refreshed_not_abandoned(
        cfg, seeded_vault):
    rig = make_mind(_cfg(cfg), seeded_vault, clock=VirtualClock(start=START))
    _parent, told = _told(rig, "I want to show you the lights. Right now.")
    rig.clock.advance(73 * 3600)
    cues = []

    async def capture(cue):
        cues.append(cue)
        return "Hey — I still wanted to show you those lights whenever you're around."

    rig.mind._compose = capture
    await acts.reach_out(rig.mind, rig.mind.goals.get(told))
    sent = rig.post.proactive()
    assert len(sent) == 1
    assert sent[0]["text"] != "I want to show you the lights. Right now."
    assert cues and "I want to show you the lights. Right now." in cues[0]
    assert rig.mind.goals.get(told).state == "done"


async def test_a_picture_outlives_the_words_she_chose_for_it(cfg, seeded_vault):
    rig = make_mind(_cfg(cfg), seeded_vault, clock=VirtualClock(start=START))
    _parent, told = _told(rig, "Right now, just for you.")
    rig.mind.goals.update(told, meta={"product": {
        "image_url": "/selfies/a.png", "kind": "selfie", "deliver": "vault"}})
    rig.clock.advance(73 * 3600)
    await acts.reach_out(rig.mind, rig.mind.goals.get(told))
    sent = rig.post.proactive()
    assert all(m["text"] != "Right now, just for you." for m in sent)
    assert rig.mind.goals.get(told).state != "abandoned"


async def test_the_same_thing_is_not_told_twice(cfg, seeded_vault):
    rig = make_mind(_cfg(cfg), seeded_vault, clock=VirtualClock(start=START))
    _p, first = _told(rig, "The snowy street picture is yours, coat buttoned and scarf up.")
    assert await _tick_until(rig, lambda: rig.post.proactive())
    parent, again = _told(rig, "That snowy street picture is yours: scarf up, coat buttoned.",
                          text="hand over the photo")
    rig.clock.advance(REACH_OUT_GAP_S + 60)
    _a, _i, notes = await acts.reach_out(rig.mind, rig.mind.goals.get(again))
    assert "already told" in notes[0] and len(rig.post.proactive()) == 1
    assert rig.mind.goals.get(parent).state == "done"


def test_same_words_needs_most_of_them():
    assert not same_words("Which film shall we watch on Friday evening?",
                          "Friday's film was lovely, and so was the popcorn you burnt.")
    assert not same_words("Goodnight", "Goodnight")          # too little to judge


# ---- 15: a picture that has arrived --------------------------------------------

@pytest.mark.parametrize("text, waits", [
    ("Complete the selfie of Yuri on the snowy street", True),
    ("Confirm the snowy street selfie landed", True),
    ("Make sure Sam sees the selfie", True),
    ("Follow up on the selfie once it has rendered", True),
    ("Ask Sam what they think of the selfie", False),
    ("Take another selfie tomorrow", False),
    ("Tell Sam about the lighthouse", False),
])
def test_a_goal_that_only_waits_for_a_picture(text, waits):
    assert awaits_picture(text) is waits


async def test_a_picture_in_the_chat_closes_the_goal_that_waited_for_it(
        cfg, seeded_vault):
    rig = make_mind(_cfg(cfg), seeded_vault, clock=VirtualClock(start=START))
    add = rig.mind.goals.add
    street = add("Complete the selfie on the snowy street", kind="task",
                 provenance="promise:her-own-words")
    beach = add("Send the beach selfie", kind="task", provenance="promise:her-own-words")
    payload = {"task": "a selfie she took", "kind": "selfie", "id": "s1", "deliver": "vault",
               "detail": "Yuri on a quiet snowy street at night"}
    signal = Signal(id="1", ts=START, type="task_completion", source="selfies",
                    payload=payload)
    assert acts.close_arrived(rig.mind, signal) == []             # not shown to anyone yet
    payload["deliver"] = "chat"
    assert len(acts.close_arrived(rig.mind, signal)) == 1
    assert rig.mind.goals.get(street.id).state == "done"
    assert rig.mind.goals.get(beach.id).state == "pending"        # a different picture

    rig.mind.bus.post("task_completion", payload, source="selfies")
    await rig.mind.tick()
    assert "(in the chat; Sam has it)" in _journal(seeded_vault)


def test_a_goal_that_names_no_subject_means_whichever_arrived():
    assert about_picture("Finish the selfie", "a window seat in the rain")


# ---- 14: the machinery is not a memory ------------------------------------------

def test_the_summariser_never_sees_the_machinery():
    day = ("# Journal — 2026-12-22\n\n"
           "### 02:21  [she] the machine slept ~1941.2h; I caught up on what expired\n"
           "### 02:21  [she] what I decided to tell Sam waits until 09:00 — it's quiet hours\n"
           "### 02:22  [she] edited a note: notes/yuri.md\n"
           "### 02:25  Sam: my sister Ines moved to Lisbon  ⇄  yuri: Lisbon!\n"
           "### 02:30  [she] what I took from today: Sam misses Ines\n")
    kept = for_facts(day)
    assert "Ines moved to Lisbon" in kept and "Sam misses Ines" in kept
    assert "machine" not in kept and "09:00" not in kept and ".md" not in kept


@pytest.mark.parametrize("fact", [
    "The machine slept about 1941.2 hours.",
    "yuri spent ~46.3 hours offline and consolidated the notes on 2026-12-24.",
    "Yuri revised notes/yuri.md to be honest about what she felt.",
    "Yuri has no skills installed yet.",
])
def test_a_line_about_the_machinery_is_not_a_fact(fact):
    assert not keep_fact(fact)


def test_a_line_about_them_still_is():
    assert keep_fact("Sam's sister Ines lives in Lisbon.")
    assert keep_fact("Sam works on a slot machine museum.")
