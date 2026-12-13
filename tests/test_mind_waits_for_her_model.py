"""Her own thinking, while her model is still loading, is a wait (SPEC §2.4).

On 7 Dec 2026 a restart reloaded her model for a minute, and her mind spent it
failing: a block run logged a traceback and backed off for ten minutes, a
promise review logged another and counted an attempt. Neither had failed —
the model was not there yet. These pin what a wait leaves behind: one INFO
line from the tick, and nothing in any book a failure would be written in.

The utility here raises `ModelNotReady` where the real provider's gate would
(`gguf.get_model`), on the calls under test, and answers every other call."""
from __future__ import annotations

import logging

import pytest

from yurios import blocks
from yurios.app.memory.store import FileMemoryStore
from yurios.app.providers.gguf import ModelNotReady
from yurios.kernel.clock import VirtualClock
from yurios.mind.dream import DreamConsolidator
from yurios.mind.vaultio import MindVault

from .conftest import SIM_START, FakeEmbedder, FakeUtility, ScriptedUtility, make_mind
from .test_blocks_mind import DAY, SlowBurnModel, slow_burn, talk
from .test_mind_yields_to_chat import quiet, rig_for

LOADING = "her model isn't ready yet — loading YuriCore-9B-Q8_0.gguf into memory…"


def not_ready(*_a, **_k):
    raise ModelNotReady(LOADING)


def no_traceback(caplog) -> None:
    """The tick says it once, as a wait — and nothing says it as a fault."""
    assert any(r.levelno == logging.INFO and r.getMessage() == f"ACT waiting: {LOADING}"
               for r in caplog.records)
    loud = [r for r in caplog.records
            if r.exc_info or (r.levelno >= logging.WARNING and LOADING in r.getMessage())]
    assert not loud, [r.getMessage() for r in loud]


class LoadingUtility(ScriptedUtility):
    """Not ready for the calls whose system prompt names `while_loading`."""

    def __init__(self, *lines, while_loading: str, **kw):
        super().__init__(*lines, **kw)
        self.while_loading = while_loading

    async def complete(self, messages, **params):
        system = (messages[0].get("content", "") if messages else "").lower()
        if self.while_loading in system:
            not_ready()
        return await super().complete(messages, **params)


async def test_a_goal_step_waits_and_its_goal_is_untouched(cfg, seeded_vault, caplog):
    caplog.set_level(logging.INFO)
    rig = rig_for(cfg, seeded_vault, utility=LoadingUtility(
        "think worked on it", while_loading="advancing one of your own goals"))
    quiet(rig)
    goal = rig.mind.goals.add("read about the lighthouse keepers", kind="task",
                              priority=0.9)
    trace = await rig.mind.tick()

    assert trace["decided"]["intention"].startswith("goal:")
    assert trace["acted"]["result"] == f"waiting: {LOADING}"
    after = rig.mind.goals.get(goal.id)
    assert after.steps == 0
    assert not after.meta.get("decisions"), "a wait is not an attempt to keep"
    assert goal.id not in rig.mind.considered, "and starts no cooldown"
    no_traceback(caplog)


async def test_a_promise_review_waits_without_counting_an_attempt(
        cfg, seeded_vault, caplog):
    caplog.set_level(logging.INFO)
    rig = rig_for(cfg, seeded_vault, utility=LoadingUtility(
        while_loading="reviewing possible commitments"))
    quiet(rig)
    review = {"signal_id": "sig-1", "user_text": "can you look into it?",
              "reply": "I'll look into the ferry times for you.",
              "candidates": [{"text": "look into the ferry times", "index": 0,
                              "provenance": "promise:her-own-words",
                              "source": "I'll look into the ferry times",
                              "start": 0, "confidence": "soft"}],
              "tool_outcomes": [], "attempts": 0}
    rig.mind.promise_reviews.append(dict(review))
    trace = await rig.mind.tick()

    assert trace["decided"]["intention"] == "promise_review"
    assert trace["acted"]["result"] == f"waiting: {LOADING}"
    assert rig.mind.promise_reviews == [review], "no attempt, no retry_at"
    no_traceback(caplog)


@pytest.fixture
def burning(cfg, seeded_vault):
    vault = slow_burn(seeded_vault)
    model = SlowBurnModel()
    rig = make_mind(cfg.model_copy(update={"user_name": "Sam"}), vault, utility=model)
    rig.model, rig.vault = model, vault
    return rig


async def test_a_block_run_waits_and_is_still_due(burning, caplog):
    caplog.set_level(logging.INFO)
    rig = burning
    talk(rig.vault, rig.clock, DAY * 7)
    rig.model.during = not_ready
    events = rig.mind.hub.subscribe()
    trace = await rig.mind.tick()

    assert trace["decided"]["intention"] == "block:slow-burn"
    assert trace["acted"]["result"] == f"waiting: {LOADING}"
    block = blocks.get(rig.vault, "slow-burn")
    assert blocks.read_state(rig.vault, block.spec)["ledger"] == {}
    assert rig.mind.blocks.due(block)[0], "no backoff: due the moment she can answer"
    seen = []
    while not events.empty():
        seen.append(events.get_nowait())
    assert not [e for e in seen if e["type"] == "block"], "no failed run reported"
    no_traceback(caplog)


async def test_a_night_stops_without_a_backoff_and_keeps_its_day(burning):
    rig = burning
    talk(rig.vault, rig.clock, DAY * 3)
    rig.clock.advance(86400)
    rig.model.during = not_ready
    with pytest.raises(ModelNotReady):
        await rig.mind.dreams.run(only="block-slow-burn")

    assert rig.mind.dreams.retry_at("block-slow-burn") == 0.0
    assert rig.mind.dreams.get("block-slow-burn").backlog(
        rig.mind.dreams._context(), rig.mind.dreams.ledger), "the day is still to do"


async def test_a_day_is_not_consolidated_from_a_model_that_was_not_there(tmp_path):
    """The worst of the old outcomes: an empty summary marked the day done, and
    its facts were never distilled."""
    clock = VirtualClock(start=SIM_START.timestamp())
    vault = MindVault(tmp_path / "vault")
    store = FileMemoryStore(tmp_path / "vault", FakeEmbedder(), embed_dim=FakeEmbedder.dim)
    day = tmp_path / "vault" / "memory" / "episodic" / "2026-07-05.md"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text("# Journal — 2026-07-05\n\n"
                   "### 10:00  user: remember I sail sundays  ⇄  yuri: noted\n")

    async def loading(messages, **params):
        not_ready()

    with pytest.raises(ModelNotReady):
        await DreamConsolidator(vault, store, clock, utility=loading).consolidate()
    again = DreamConsolidator(vault, store, clock, utility=FakeUtility().complete)
    assert again.backlog() == ["2026-07-05"]
    report = await again.consolidate()
    assert report.facts_added == 1


def test_a_run_by_hand_while_she_loads_answers_503_with_the_progress(burning, cfg):
    """The mind page's two buttons: a block run and a night. Neither failed,
    so neither is a 500 — the page shows how far her model has got."""
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app

    rig = burning
    talk(rig.vault, rig.clock, DAY * 7)
    rig.model.during = not_ready
    app = create_app(cfg.model_copy(update={"tools_backend": "off",
                                            "mind_enabled": False}),
                     brain=FakeBrain())
    with TestClient(app) as c:
        c.app.state.rt.mind = rig.mind
        c.app.state.rt.signals = rig.mind.bus
        block = c.post("/api/mind/blocks/slow-burn/run", json={"dry_run": True})
        assert block.status_code == 503 and block.json()["detail"] == LOADING
        rig.clock.advance(86400)
        night = c.post("/api/mind/dream/run", json={"job": "block-slow-burn"})
        assert night.status_code == 503 and night.json()["detail"] == LOADING
    assert rig.mind.dreams.retry_at("block-slow-burn") == 0.0
