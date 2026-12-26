"""The situation block (SPEC §2.5) — time, body, weather, timers, in sim time.

The two failures this block exists to prevent are pinned here as law: she can
state the clock (it is the injected clock, never the wall clock), and the
embodiment truth is present verbatim — she never answers "I have no body."
"""
from __future__ import annotations

import ast
import datetime
from pathlib import Path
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


_REPO_ROOT = Path(__file__).resolve().parent.parent

#: Paternalistic / safety-hedging cues previously injected into blocks, soul
#: files, and mind prompts (commit b500d95, removed in 254068b and 7c4d760).
#: A model reads these as safety-refusal cues and turns stiff on any character.
_HEDGING_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bas\s+fiction\b", re.I),
    re.compile(r"\breal\s+friends\b", re.I),
    re.compile(r"\breplacing\b[^.\n]{0,40}\bagency\b", re.I),
    re.compile(r"\bpretend\s+to\s+be\s+human\b", re.I),
    re.compile(r"\breason\s+to\s+stay\b", re.I),
    re.compile(r"\bnever\s+a\s+note\s+about\s+them\s+being\s+away\b", re.I),
    re.compile(r"\bno\s+pressure\s+or\s+unsolicited\s+check-?ins\b", re.I),
    re.compile(
        r"\b(?:no\s+counting\s+of\s+days\s+missed"
        r"|days\s+you\s+were\s+away\s+are\s+not\s+counted)\b",
        re.I,
    ),
    re.compile(r"\bmissed\s+day\s+is\s+never\s+held\s+against\b", re.I),
    re.compile(r"\bhonest\s+about\s+what\s+she\s+(?:is|can\s+and\s+cannot\s+do)\b", re.I),
)


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """Object ids of AST Constant nodes that serve as module/class/def docstrings."""
    ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (node.body and isinstance(node.body[0], ast.Expr)
                    and isinstance(node.body[0].value, ast.Constant)
                    and isinstance(node.body[0].value.value, str)):
                ids.add(id(node.body[0].value))
    return ids


def _runtime_strings(path: Path) -> list[tuple[int, str]]:
    """Every non-docstring string literal in a Python file, as (lineno, text)."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    docs = _docstring_nodes(tree)
    out: list[tuple[int, str]] = []
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docs):
            out.append((node.lineno, node.value))
    return out


def test_blocks_library_and_soul_carry_no_paternalistic_hedging():
    """Shipped block presets, overlays, and SOUL files must not re-introduce
    the anti-attachment or 'as fiction' hedging removed in 254068b / 7c4d760."""
    roots = (_REPO_ROOT / "yurios" / "blocks" / "library", _REPO_ROOT / "soul-src")
    hits: list[str] = []
    for root in roots:
        for path in sorted(root.rglob("*")):
            if path.suffix not in (".md", ".yaml") or not path.is_file():
                continue
            text = path.read_text(encoding="utf-8")
            rel = path.relative_to(_REPO_ROOT)
            for pattern in _HEDGING_PATTERNS:
                if m := pattern.search(text):
                    hits.append(f"{rel}: matched {m.group(0)!r}")
    assert not hits, "unauthorized hedging in blocks/soul:\n" + "\n".join(hits)


def test_mind_prompts_carry_no_paternalistic_hedging():
    """Runtime string literals and prompt constants under yurios/mind/ must not
    carry safety-hedging or anti-attachment limits (254068b)."""
    mind_dir = _REPO_ROOT / "yurios" / "mind"
    hits: list[str] = []
    for path in sorted(mind_dir.rglob("*.py")):
        rel = path.relative_to(_REPO_ROOT)
        for lineno, value in _runtime_strings(path):
            for pattern in _HEDGING_PATTERNS:
                if m := pattern.search(value):
                    hits.append(f"{rel}:{lineno}: matched {m.group(0)!r}")
    assert not hits, "unauthorized hedging in yurios/mind/:\n" + "\n".join(hits)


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
