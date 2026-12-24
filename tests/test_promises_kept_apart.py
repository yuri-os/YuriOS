"""Two promises are two goals, and one promise is one (SPEC §22.1)."""
from __future__ import annotations

import pytest

from yurios.kernel.clock import VirtualClock
from yurios.mind.goals import GoalStore, echoes, same_reminder, settled_by_her_hands
from yurios.mind.vaultio import MindVault

from .conftest import SIM_START

NAMES = ("Sam", "Yuri")


@pytest.fixture
def store(tmp_path):
    return GoalStore(MindVault(tmp_path / "vault"), VirtualClock(SIM_START.timestamp()))


@pytest.mark.parametrize("first, second", [
    ("tell Sam the photo is ready when he is on his way home, and ask if he wants it",
     "ask Sam about Mika on the way"),
    ("send Sam the photo of the harbour tomorrow", "send Sam the photo of the lighthouse tomorrow"),
    ("call the bank about the loan on Monday", "call the bank about the loan on Friday"),
    ("read chapter 3 of the ferry book", "read chapter 4 of the ferry book"),
    ("read chapter two of the ferry book", "read chapter three of the ferry book"),
    ("ask Mika about the exam results", "ask Jun about the exam results"),
    ("don't water the garden plants tonight", "water the garden plants tonight"),
    ("write the ferry note", "write the ferry note and look up train times to Busan"),
    ("tell Sam how to book a table at Nobu without queueing", "book a table at Nobu"),
])
@pytest.mark.parametrize("swap", [False, True])
def test_a_promise_is_not_folded_into_another(store, first, second, swap):
    if swap:
        first, second = second, first
    a = store.add(first, provenance="promise:her-own-words")
    b = store.add(second, provenance="promise:her-own-words")
    assert a.id != b.id
    assert [g.text for g in store.open_goals()] == [first, second]


@pytest.mark.parametrize("again", [
    "look into the ferry timetable for Busan",
    "Look into the ferry timetable for Busan.",
    "look into this ferry's timetable for Busan",
    "look into ferry timetables for Busan, please",
])
def test_the_same_promise_twice_is_one_goal(store, again):
    a = store.add("look into the ferry timetable for Busan", provenance="promise:her-own-words")
    assert store.add(again, provenance="promise:her-own-words").id == a.id


def test_two_countdowns_are_two_goals(store):
    def pills(timer):
        return store.add("take the blue pills", kind="reach_out", provenance="user:remind-me",
                         meta={"timer_id": timer})
    morning, night = pills("remind-a"), pills("remind-b")
    assert morning.id != night.id
    assert pills("remind-a").id == morning.id


def test_her_own_ideas_are_not_one_because_they_share_common_words():
    class G:
        def __init__(self, text): self.text, self.id = text, text[:6]
    waiting = "Write about waiting in notes/yuri.md: what it feels like to miss one person"
    quiet = "Write a first entry in notes/yuri.md: what this quiet feels like at 6am"
    assert echoes(quiet, [G(waiting)], NAMES) is None
    assert echoes("ask Sam about Mika on the way",
                  [G("tell Sam on the way home and ask him what he wants")], NAMES) is None


def test_a_shared_name_does_not_make_her_promise_the_reminder():
    assert not same_reminder("find Sam a recipe for the soup", ["call Sam's mum"], NAMES)
    assert same_reminder("set nine o'clock for the vet", ["ring the vet"], NAMES)


def test_a_shared_name_does_not_make_it_already_filed():
    filed = [{"tool": "create_goal", "verdict": "ok",
              "args": {"text": "Remind Sam to call Mika"}}]
    assert not settled_by_her_hands("show Sam and Mika the harbour", filed, (*NAMES, "Mika"))
    assert settled_by_her_hands("nudge Sam to call Mika", filed, NAMES)
