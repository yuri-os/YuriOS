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


async def test_unnormalised_embeddings_still_measure_cosine():
    """LM Studio / Ollama embeddings may not be L2-normalised — TopicHeat must
    normalise them itself so SAME=0.75 remains a cosine threshold."""
    class ScaledEmbedder(Embedder):
        def embed(self, texts):
            return [[v * 10.0 for v in vec] for vec in super().embed(texts)]

    clock = Clock()
    topics = TopicHeat(clock, ScaledEmbedder())
    topics.note("The plant is still on the sill.")
    topics.note("The plant on the sill again.")
    assert await topics.heat("the plant on the sill") > 1.5
    assert await topics.heat("The image generator is still broken.") < 0.2


async def test_hottest_origin_filter_ignores_ordinary_chat():
    """Ordinary conversation (origin='') must not make origin='murmur' look warm."""
    clock = Clock()
    topics = TopicHeat(clock, Embedder())
    topics.note("The plant is still on the sill.", role="user", origin="")
    topics.note("Yes, the plant on the sill is thriving.", role="assistant", origin="")
    assert (await topics.hottest(window_s=3600))[1] > 1.5
    assert (await topics.hottest(window_s=3600, origin="murmur")) == ("", 0.0)

    topics.note("The plant on the sill again.", role="assistant", origin="murmur")
    topics.note("The rain and the plant on the sill.", role="assistant", origin="murmur")
    text, warmth = await topics.hottest(window_s=3600, origin="murmur")
    assert "plant" in text.lower()
    assert warmth > 1.5


def test_topics_log_is_gitignored_in_the_vault(tmp_path):
    """state/topics.jsonl is derived rolling state and must never be committed
    to Vault git history (SPEC §15.5)."""
    import subprocess
    from yurios.app import vaultgit

    vault = tmp_path / "vault"
    vault.mkdir()
    vaultgit.ensure_repo(vault)
    (vault / "seed.txt").write_text("hi\n", encoding="utf-8")
    vaultgit.commit(vault, "seed", now=True)

    clock = Clock()
    log_path = vault / "state" / "topics.jsonl"
    topics = TopicHeat(clock, Embedder(), log_path)
    topics.note("The plant is still on the sill.", origin="murmur")
    assert log_path.is_file()

    vaultgit.commit(vault, "after topic note", now=True)
    tracked = subprocess.check_output(
        ["git", "-C", str(vault), "ls-files"], text=True).splitlines()
    assert "state/topics.jsonl" not in tracked


def test_topics_log_compacts_on_disk(tmp_path):
    """Writing beyond COMPACT_AT compacts state/topics.jsonl back to the live window."""
    from yurios.mind.topics import COMPACT_AT, MAX_RECORDS

    clock = Clock()
    log_path = tmp_path / "state" / "topics.jsonl"
    topics = TopicHeat(clock, Embedder(), log_path)
    for i in range(COMPACT_AT + 5):
        clock.advance(5)
        topics.note(f"distinct line number {i} about something new")
    disk_lines = log_path.read_text(encoding="utf-8").splitlines()
    assert len(disk_lines) <= MAX_RECORDS + 10


assert SAME == pytest.approx(0.75)
