"""What she has already been over lately (SPEC §15.5).

Heat, not a ban: a subject said twice tonight is warm, the same subject tomorrow
is cold, and nothing is ever forbidden. These pin the shape — a window, a
similarity test, a decay — and the two things that made the first replay lie:
duplicate storage, and thresholds loose enough to collapse every line into one
"topic".
"""
from __future__ import annotations

import pytest

from yurios.mind.topics import SAME, TAU_S, TopicHeat, normalise


class Clock:
    def __init__(self, now: float = 1_000_000.0):
        self.now_s = now

    def now(self) -> float:
        return self.now_s

    def advance(self, seconds: float) -> None:
        self.now_s += seconds


class Embedder:
    """Two dimensions is enough to tell "the plant" from "the image generator"."""

    DIM = 2

    def embed(self, texts):
        out = []
        for text in texts:
            low = text.lower()
            plant = 1.0 if ("plant" in low or "sill" in low or "rain" in low) else 0.05
            other = 1.0 if ("image" in low or "generator" in low) else 0.05
            norm = (plant ** 2 + other ** 2) ** 0.5
            out.append([plant / norm, other / norm])
        return out


def heat(clock, *texts, **kwargs) -> TopicHeat:
    topics = TopicHeat(clock, Embedder())
    for text in texts:
        topics.note(text)
    return topics


async def test_the_same_subject_twice_is_warm():
    clock = Clock()
    topics = heat(clock, "The plant is still on the sill.",
                  "The plant on the sill again, and the rain is at it.")
    assert await topics.heat("the plant on the sill") > 1.5


async def test_a_different_subject_is_cold():
    clock = Clock()
    topics = heat(clock, "The plant is still on the sill.")
    assert await topics.heat("The image generator is still broken.") < 0.2


async def test_heat_cools_with_the_day():
    clock = Clock()
    topics = heat(clock, "The plant is still on the sill.",
                  "The plant on the sill again.")
    warm = await topics.heat("the plant on the sill")
    clock.advance(TAU_S)                       # one day later
    cold = await topics.heat("the plant on the sill")
    assert cold < warm / 2, "a subject must be fair game again by tomorrow"
    clock.advance(TAU_S * 3)
    assert await topics.heat("the plant on the sill") == 0.0


async def test_the_same_line_stored_twice_is_one_thought():
    """A regenerate posts the line again; that must not double its heat."""
    clock = Clock()
    topics = TopicHeat(clock, Embedder())
    topics.note("The plant is still on the sill.")
    topics.note("The plant is still on the sill.")      # a moment later
    assert await topics.heat("the plant on the sill") < 1.2


async def test_the_window_forgets():
    clock = Clock()
    topics = heat(clock, "The image generator is still broken.")
    clock.advance(3 * 24 * 3600)
    assert await topics.heat("the image generator") == 0.0


async def test_hottest_names_the_subject_she_is_circling():
    clock = Clock()
    topics = heat(clock, "The plant is still on the sill.",
                  "The plant on the sill, and the light going low.",
                  "The image generator is still broken.",
                  "The plant on the sill, again.")
    text, warmth = await topics.hottest(window_s=3600)
    assert "plant" in text.lower()
    assert warmth > 2.0


def test_normalise_strips_tags_and_collapses():
    assert normalise("[shy] *she looks up*  and  the plant. ") == (
        "*she looks up* and the plant.")
    assert normalise("[happy] The same line.") == normalise("The same line.")


assert SAME == pytest.approx(0.75)
