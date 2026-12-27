"""A call she was asked for is made, not described (SPEC §7.4, §7.2)."""
from __future__ import annotations

import asyncio

import pytest

from yurios.app.core.asked import Asked, read
from yurios.world.tools.fakes import FakeToolRunner

from .conftest import ScriptedChat, collect, make_toolbrain

TWO = "Set a 30 minute timer for the bread and a 35 minute one for the soup."
BREAD = '[[set_timer {"minutes": 30, "label": "bread"}]]'
SOUP = '[[set_timer {"minutes": 35, "label": "soup"}]]'
#: Verbatim from the local 9B, 25 Dec: the whole reply, shown in the chat.
LIVE_9B = ('<｜DSML｜ calls>\n<｜DSML｜ invoke name="set_timer">\n'
           '<｜DSML｜ parameter name="minutes" string="true">1</｜DSML｜ parameter>\n'
           '<｜DSML｜ parameter name="label" string="true">oven</｜DSML｜ parameter>\n'
           '</｜DSML｜ invoke>\n<｜DSML｜ invoke name="set_timer">\n'
           '<｜DSML｜ parameter name="minutes" string="true">1</｜DSML｜ parameter>\n'
           '<｜DSML｜ parameter name="label" string="true">laundry</｜DSML｜ parameter>\n'
           '</｜DSML｜ invoke>\n</｜DSML｜ calls>')


@pytest.mark.parametrize("text, timers", [
    ("Set a 40 minute timer for the oven.", 1),
    ("And a 50 minute timer for the laundry.", 1),
    (TWO, 2),
    ("set a timer for an hour and 20 minutes", 1),
    ("set a timer for an hour and a half", 1),
    ("Set timers for 5, 10 and 15 minutes", 3),
    ("Timer for 10 min please", 1),
    ("cancel the 5 minute timer", 0),
    ("how long is left on the 10 minute timer?", 0),
    ("did you set the 5 minute timer?", 0),
    ("set a timer for the pasta", 0),             # she has to ask how long
    ("I set a 5 minute timer already", 0),
    ("My 10 minute timer went off", 0),
    ("Mika, a 5 minute timer please", 1),
    ("Set a 10 minute timer so I don't burn the pasta", 1),
])
def test_how_many_timers_a_message_asks_for(text, timers):
    assert read(text) == Asked(timers=timers)


@pytest.mark.parametrize("text, wanted", [
    ("Take a selfie for me?", True),
    ("I would really like to see you in a sexy selfie", True),
    ("Could I get one more selfie? A simple portrait", True),
    ("send me a picture of you", True),
    ("selfie please", True),
    ("Take a selfie, don't be shy", True),
    ("I loved that dress, take a selfie in it", True),
    ("That's a lovely picture, thank you.", False),
    ("I love that selfie", False),
    ("did you take a selfie?", False),
    ("don’t take a selfie", False),
    ("send me a picture of a cat", False),
    ("do you like taking selfies?", False),
])
def test_whether_a_message_asks_for_a_picture_of_her(text, wanted):
    assert read(text).selfie is wanted


async def _run(cfg, guard, timers, controller, passes, text, **kw):
    chat, runner = ScriptedChat(passes), FakeToolRunner()
    tb = make_toolbrain(cfg, guard, timers, controller, chat, runner=runner)
    raw: list[str] = []
    said: list[str] = []
    spoken = "".join(await collect(tb._stream_with_tools(
        [{"role": "user", "content": text}], raw, [], said=said,
        asks=read(text), **kw)))
    return spoken, [c[1].get("label") or c[0] for c in runner.calls], "".join(raw), chat


async def test_the_second_timer_is_made_not_claimed(cfg, guard, timers, controller):
    spoken, calls, raw, chat = await _run(
        cfg, guard, timers, controller,
        [["On it. ", BREAD], ["Both are ticking."], ["Sure! ", SOUP], [" There."]], TWO)
    assert calls == ["bread", "soup"]
    assert spoken == "On it. Both are ticking. There."      # the ask's words aren't said
    assert "2 timers and 1 has been set" in chat.calls[1][-1]["content"]
    assert "Not finished" in chat.calls[2][-1]["content"]
    assert not any("Not finished" in m["content"] for m in chat.calls[3])
    assert len(chat.calls) == 4                              # nothing owed: it ends


async def test_an_ask_that_gets_no_call_leaves_no_trace(cfg, guard, timers, controller):
    spoken, calls, raw, chat = await _run(
        cfg, guard, timers, controller,
        [["What should I wear?"], ["NONE"], ["never reached"]], "Take a selfie for me?")
    assert (spoken, raw, calls) == ("What should I wear?", "What should I wear?", [])
    assert len(chat.calls) == 2


async def test_a_turn_that_asked_for_nothing_gets_no_further_pass(
        cfg, guard, timers, controller):
    _s, _c, _r, chat = await _run(cfg, guard, timers, controller, [["Hi."]], "hello you")
    assert len(chat.calls) == 1


async def test_an_answer_to_a_pending_choice_is_not_asked_again(
        cfg, guard, timers, controller):
    _s, _c, _r, chat = await _run(cfg, guard, timers, controller, [["Noted."]], TWO,
                                  pending_choice=True)
    assert len(chat.calls) == 1


async def test_another_models_markup_is_never_shown_and_is_written_again(
        cfg, guard, timers, controller):
    cfg = cfg.model_copy(update={"chat_model": "gguf/some/local-9b"})
    text = ("Set a one minute timer to check the oven, and another one minute timer "
            "to move the laundry.")
    spoken, calls, _raw, _chat = await _run(
        cfg, guard, timers, controller,
        [[LIVE_9B[:30], LIVE_9B[30:]],
         ['[[set_timer {"minutes": 1, "label": "oven"}]]'],
         ['[[set_timer {"minutes": 1, "label": "laundry"}]]'], ["Both on."]], text)
    assert calls == ["oven", "laundry"] and spoken == "Both on."


async def test_quoted_markup_does_not_earn_a_second_go(cfg, guard, timers, controller):
    cfg = cfg.model_copy(update={"chat_model": "gguf/some/local-9b"})
    spoken, calls, raw, chat = await _run(
        cfg, guard, timers, controller, [["It says: ", LIVE_9B]], "Read me this: " + LIVE_9B)
    assert calls == [] and spoken == "It says: " and len(chat.calls) == 1
    assert "nothing ran" in raw


async def test_a_reply_waits_for_hands_that_are_starting(
        cfg, guard, timers, controller, monkeypatch):
    from yurios.world import brain
    tb = make_toolbrain(cfg, guard, timers, controller, ScriptedChat([]))
    settled = asyncio.Event()
    tb.set_hands_boot(settled)
    waiting = asyncio.create_task(tb._await_hands())
    await asyncio.sleep(0)
    assert tb.hands_starting and not waiting.done()
    settled.set()
    await asyncio.wait_for(waiting, 1)
    assert not tb.hands_starting

    monkeypatch.setattr(brain, "HANDS_WAIT_S", 0.01)
    tb.set_hands_boot(asyncio.Event())
    await asyncio.wait_for(tb._await_hands(), 1)             # bounded, never raises


def test_the_note_names_the_hand_only_when_she_has_it():
    assert "once for each" in read(TWO).note({"set_timer"})
    selfie_note = read("selfie please").note({"take_selfie"})
    assert "Call take_selfie" in selfie_note
    assert "Leave `style` empty" in selfie_note
    assert "`avoid`" in selfie_note
    assert "nude" not in selfie_note and "underwear" not in selfie_note
    assert read(TWO).note(()) == ""
    assert "still waking up" in read(TWO).note((), starting=True)


async def test_a_broken_marker_in_a_failed_nudge_pass_leaves_no_trace(
        cfg, guard, timers, controller):
    """If the silent nudge pass emits a broken marker, triggers one retry, and
    the retry gives up, neither pass may leak into the saved reply record."""
    spoken, calls, raw, _chat = await _run(
        cfg, guard, timers, controller,
        [["What should I wear?"], ["[[set_timer {bad json]]"], ["NONE"]],
        "Take a selfie for me?")
    assert (spoken, raw, calls) == ("What should I wear?", "What should I wear?", [])
