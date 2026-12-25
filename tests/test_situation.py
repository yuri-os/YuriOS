"""The situation block (SPEC §2.5) — time, body, weather, timers, in sim time.

The two failures this block exists to prevent are pinned here as law: she can
state the clock (it is the injected clock, never the wall clock), and the
embodiment truth is present verbatim — she never answers "I have no body."
"""
from __future__ import annotations

import datetime
import re

from yurios.world.avatar.controller import VrmController
from yurios.kernel.clock import VirtualClock
from yurios.world.situation import (EMBODIMENT, NO_TIMERS, TEXT_EMBODIMENT, refer_user,
                                    render_situation)
from yurios.world.tools.timers import TimerBoard


def _render(clock, controller=None, timers=None, user="you"):
    return render_situation(clock, controller=controller or VrmController(),
                            timers=timers or TimerBoard(clock), user_name=user)


def test_clock_line_is_the_injected_clock():
    clock = VirtualClock(start=1_000_000.0)
    now = datetime.datetime.fromtimestamp(clock.now())
    text = _render(clock)
    assert now.strftime("%A") in text
    assert now.strftime("%Y-%m-%d") in text
    assert now.strftime("%H:%M") in text
    # advancing the virtual clock moves the stated time — no wall-clock reads
    clock.advance(3600)
    later = datetime.datetime.fromtimestamp(clock.now())
    assert later.strftime("%H:%M") in _render(clock)


def test_embodiment_truth_is_present_and_names_the_user():
    text = _render(VirtualClock(), user="Sam")
    assert EMBODIMENT.replace("{user}", "Sam") in text
    # the law itself, not a paraphrase
    assert "Never say you have no body" in text
    # and the answer-shaped law: "can you blink?" is answered yes, not denied
    assert "the answer is always yes" in text
    assert "never call it pretending" in text


def test_no_fixed_law_tells_her_she_is_an_ai():
    """What she is belongs to her card: these ride in every prompt of every
    character, one written as human included, and the reminder alone turns a
    model into an assistant (SPEC §2.5)."""
    from yurios.app.core.assemble import HONESTY
    for law in (EMBODIMENT, TEXT_EMBODIMENT, HONESTY):
        assert not re.search(r"\bAI\b|artificial|language model|assistant", law)


def test_the_fixed_laws_say_what_to_answer_not_how_to_feel():
    """The embodiment truth and the honesty constraint ride in every prompt of
    every character, so a temperament in either is the house companion's
    leaking into all of them — "yes and warm … plainly and warmly" and "say so
    warmly and plainly" did, for a reserved card as much as for Yuri (SPEC
    §2.5, §7.4)."""
    from yurios.app.core.assemble import HONESTY
    for name, law in (("embodiment", EMBODIMENT), ("text", TEXT_EMBODIMENT),
                      ("honesty", HONESTY)):
        for word in ("warm", "gentle", "tender", "sweet"):
            assert word not in law.lower(), f"{word!r} in the {name} law"
    # …nor a sentence to say: the one it quoted came back word for word from
    # three of four characters on the first live check (SPEC §7.4).
    assert "told me that yet" not in HONESTY


def test_scene_state_follows_the_sticky_commands():
    clock = VirtualClock()
    c = VrmController()
    # nothing set yet → no weather status line
    text = _render(clock, controller=c)
    assert "is falling" not in text and "The window is dry" not in text
    c.set_rain(0.6)
    assert "A steady rain is falling" in _render(clock, controller=c)
    c.set_rain(0.9)
    assert "A heavy rain is falling" in _render(clock, controller=c)
    c.set_rain(0.0)
    assert "The window is dry" in _render(clock, controller=c)
    assert "ambience" not in _render(clock, controller=c)


def test_timers_are_listed_with_time_left():
    clock = VirtualClock()
    board = TimerBoard(clock)
    board.add(id="t1", label="tea", seconds=600)
    board.add(id="t2", label="laundry", seconds=7200)
    text = _render(clock, timers=board)
    assert re.search(r'"tea" \(\w+.* at \d\d:\d\d, about 10 minutes left\)', text)
    assert re.search(r'"laundry" \(\w+.* at \d\d:\d\d, about 2 hours left\)', text)
    # an elapsed timer leaves the board and the block
    clock.advance(700)
    board.poll()
    text = _render(clock, timers=board)
    assert "tea" not in text
    assert "laundry" in text


def test_no_timers_says_so():
    """An empty board is stated, not left out — the window still holds the
    turn that set the timer, and silence let her keep counting down to one
    that landed days ago."""
    text = _render(VirtualClock())
    assert "reminders you have running" not in text
    assert NO_TIMERS in text
    clock = VirtualClock()
    board = TimerBoard(clock)
    board.add(id="t1", label="kiss", seconds=180)
    assert NO_TIMERS not in _render(clock, timers=board)
    clock.advance(200)
    board.poll()
    assert NO_TIMERS in _render(clock, timers=board)


def test_default_you_is_the_user_not_her():
    """USER_NAME defaults to you for the card. In the system prompt You is
    already her — `you is here` was ungrammatical and named the wrong person."""
    assert refer_user("you") == "the user"
    assert refer_user("you", sentence=True) == "The user"
    assert refer_user("Sam") == "Sam"
    assert refer_user("Sam", sentence=True) == "Sam"
    text = _render(VirtualClock(), user="you")
    assert "you is" not in text
    assert "you's" not in text
    assert "the user's local time" in text
    assert "on the user's screen" in text
    assert "When the user asks" in text
    named = _render(VirtualClock(), user="Sam")
    assert "Sam's local time" in named
    assert "on Sam's screen" in named


def test_no_body_on_screen_is_said_plainly():
    """Nobody has a page with her body open (SPEC §2.5): the block says she is
    reaching the user as text, and shows no window for the rain to fall on."""
    clock = VirtualClock()
    c = VrmController()
    c.set_rain(0.6)
    text = render_situation(clock, controller=c, timers=TimerBoard(clock),
                            user_name="Sam", body=False)
    assert TEXT_EMBODIMENT.replace("{user}", "Sam") in text
    assert "in your body right now" not in text
    assert "Never say you have no body" not in text
    assert "rain" not in text
    # the default is unchanged: a body on screen is the body truth
    assert "in your body right now" in render_situation(
        clock, controller=c, timers=TimerBoard(clock), user_name="Sam")
