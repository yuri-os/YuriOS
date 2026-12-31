"""SOUL-directed private comparisons, through the real strategy job and reply."""
import json

import pytest

from yurios.app.core.assemble import assemble
from yurios.app.core.soul import SoulLoader
from yurios.mind import development as dev
from yurios.mind.dreamjobs.builtins import StrategyJob
from yurios.mind.dreamjobs.context import DreamContext
from yurios.mind.vaultio import MindVault

from .conftest import SIM_START, VirtualClock, make_mind


def drives(cfg):
    def load():
        return dev.motives(SoulLoader(cfg.vault_dir / "soul", cfg.user_name).load())
    return load

DAY = "2026-07-06"
LINE = "I love reflections in candid portraits."
CHANGE = dict(area="craft", drive="D1", sources=["U1"],
              question="Which portraits feel personal?",
              view="Reflections make a candid portrait feel personal to them.",
              trial="Frame the next portrait through a shop window.")


def source(cfg, text=LINE, day=DAY):
    vault = MindVault(cfg.vault_dir)
    vault.write(f"memory/episodic/{day}.md",
                f"### 09:15  {cfg.user_name}: {text}  ⇄  Iris: The reply must stay out.\n"
                "### 09:16  [she] I've already taken a portrait.\n"
                "### 09:17  A peer: I hate portraits.  ⇄  Iris: OK.\n")
    return vault


@pytest.fixture
def ready(cfg, seeded_vault):
    cfg.mind_development = True
    cfg.user_name = "Sol"
    source(cfg)
    return cfg


async def test_review_is_an_optional_part_of_one_call_and_private(ready):
    calls = []

    async def model(messages, **_kw):
        calls.append(messages)
        schema = _kw["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["sources"]["items"]["enum"] == ["U1"]
        assert "rest" in schema["properties"]["area"]["enum"]
        assert "flat JSON" in messages[0]["content"]
        assert "Use both keys" not in messages[0]["content"]
        return json.dumps(dict(**CHANGE, reflection="Consider the lighting.", next=None))

    cfg = ready
    vault = MindVault(cfg.vault_dir)
    ctx = DreamContext(vault, object(), VirtualClock(start=SIM_START.timestamp()),
                       cfg=cfg, utility=model, drives=drives(cfg), soul="full", dry_run=True)
    await StrategyJob().work(ctx, DAY)
    assert not (cfg.vault_dir / dev.STATE).exists()
    ctx.dry_run = False
    out = await StrategyJob().work(ctx, DAY)
    assert len(calls) == 2 and not ctx.filed and "shop window" not in out.note
    assert dev.STATE in ctx.writes
    item = dev.current(cfg, drives(cfg))["craft"]
    assert item["view"] == CHANGE["view"] and item["refs"][0]["day"] == DAY
    assert LINE not in vault.read(dev.STATE)
    assert dev.prepare(cfg, DAY, drives(cfg)) is None
    assert dev.prepare(cfg, "2026-07-07", drives(cfg)) is None
    assert dev.recall(cfg, drives(cfg), "What is your favourite soup?") == ""
    rig = make_mind(cfg, cfg.vault_dir)
    brain = rig.mind.brain
    for owner, speaker, expected in [(True, None, True), (False, None, False),
                                     (True, {"is_user": False, "name": "Max"}, False)]:
        _, prompt = await brain._assemble("chat", "A portrait today?", window=[], lore=[],
                                          owner_reply=owner, speaker=speaker)
        assert (CHANGE["question"] in str(prompt.messages)) == expected
        assert "shop window" not in str(prompt.messages)
        assert CHANGE["view"] not in str(prompt.messages)
    rows = rig.mind.interests.view()
    row = next(r for r in rows if r["source"] == "Inquiry")
    assert row["title"] == CHANGE["question"]
    assert rig.mind.interests.set_aside(row["id"])
    assert not dev.current(cfg, drives(cfg))
    assert dev.prepare(cfg, DAY, drives(cfg)) is None


async def test_a_private_trial_cannot_file_a_delivery_even_if_schema_is_ignored(ready):
    async def model(messages, **kwargs):
        assert kwargs["response_format"]["json_schema"]["schema"]["properties"]["next"] == {"type": "null"}
        plan = dict(objective="Send the picture that was only described",
                    why="I assumed they wanted a picture", evidence=LINE,
                    success="Delivery", first_action="Send it", capability="tell_them")
        return json.dumps(dict(**CHANGE, reflection="A description is enough.", next=plan))

    rig = make_mind(ready, ready.vault_dir)
    ctx = DreamContext(rig.mind.vault, object(), rig.clock, cfg=ready, utility=model,
                       drives=drives(ready), goals=rig.mind.goals, soul="full")
    out = await StrategyJob().work(ctx, DAY)
    assert dev.STATE in ctx.writes and not ctx.filed
    assert not list(rig.mind.goals.open_goals())
    assert "A description is enough." in out.note


def test_an_explicit_rest_retires_the_evidence_without_creating_an_interest(ready):
    packet = dev.prepare(ready, DAY, drives(ready))
    change = dict(area="rest", sources=[], drive="D1", view="", question="", trial="")
    vault = MindVault(ready.vault_dir)
    assert dev.commit(vault, ready, packet, change)
    assert not dev.current(ready, drives(ready))
    assert not dev.prepare(ready, "2026-07-07", drives(ready))
    assert not dev.recall(ready, drives(ready), "portraits")


def test_recall_and_learning_require_explicit_feedback_and_active_retrieval(ready):
    vault = source(ready, "I just came home with a cracked umbrella.")
    assert not dev.prepare(ready, DAY, drives(ready))
    source(ready, "A line about the shot only. How would you frame it?")
    assert not dev.prepare(ready, DAY, drives(ready))
    source(ready)
    packet = dev.prepare(ready, DAY, drives(ready))
    assert dev.commit(vault, ready, packet, CHANGE)
    assert LINE in dev.recall(ready, drives(ready), "portrait")
    ready.retrieval_k = 0
    assert not dev.current(ready, drives(ready))
    assert not dev.prepare(ready, DAY, drives(ready))


@pytest.mark.parametrize("update", [
    {"sources": ["R1"]}, {"sources": ["U1", "U1"]}, {"sources": ["U2"]},
    {"drive": "D43"}, {"question": ""}, {"area": "hidden"}, {"view": []},
    {"sources": "U1"}, {"sources": []},
])
def test_proposals_are_bound_to_the_offered_material(ready, update):
    packet = dev.prepare(ready, DAY, drives(ready))
    assert packet and LINE in packet.prompt()
    assert "I hate" not in packet.prompt() and "reply must" not in packet.prompt()
    assert "already taken" not in packet.prompt()
    assert not dev.commit(MindVault(ready.vault_dir), ready, packet, CHANGE | update)
    assert not dev.current(ready, drives(ready))


def test_disabled_toggle_edit_and_forget_are_rechecked_after_generation(ready):
    cfg = ready
    packet = dev.prepare(cfg, DAY, drives(cfg))
    vault = MindVault(cfg.vault_dir)
    cfg.mind_development = False
    assert not dev.prepare(cfg, DAY, drives(cfg)) and not dev.commit(vault, cfg, packet, CHANGE)
    cfg.mind_development = True
    source(cfg, "A portrait? No.")
    assert not dev.commit(vault, cfg, packet, CHANGE)
    source(cfg)
    assert dev.commit(vault, cfg, packet, CHANGE)
    cfg.mind_development = False
    assert not dev.current(cfg, drives(cfg))
    cfg.mind_development = True
    vault.write("memory/semantic/forgotten.md", "### 2026-07-08 forgot: reflections\n")
    assert not dev.current(cfg, drives(cfg))
    assert not dev.prepare(cfg, DAY, drives(cfg))


def test_correction_replaces_one_area_and_preserves_its_identity(ready):
    cfg = ready
    vault = MindVault(cfg.vault_dir)
    assert dev.commit(vault, cfg, dev.prepare(cfg, DAY, drives(cfg)), CHANGE)
    original = dev.current(cfg, drives(cfg))["craft"]
    tomorrow = "2026-07-07"
    source(cfg, "No more portraits through glass, please.", tomorrow)
    packet = dev.prepare(cfg, tomorrow, drives(cfg))
    assert packet.fresh == {"U1"} and original["view"] in packet.prompt()
    correction = dict(CHANGE, question="How should I frame portraits?",
                      view="They now dislike glass.", trial="Try a different frame.")
    assert not dev.commit(vault, cfg, packet, dict(correction, sources=["U2"]))
    assert dev.commit(vault, cfg, packet, correction)
    assert not dev.commit(vault, cfg, packet, CHANGE)
    new = dev.current(cfg, drives(cfg))["craft"]
    assert new["id"] == original["id"] and new["view"] == correction["view"]
    assert "shop window" not in dev.recall(cfg, drives(cfg), "portraits")
    assert dev.prepare(cfg, "2026-07-08", drives(cfg)) is None


async def test_shelf_comparison_checks_the_actual_files_and_dates(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    docs = rig.mind.knowledge
    await docs.ingest("original.md", "The log places A17 in P4.")
    await docs.ingest("transfer.md", "A17 has moved to P9.")
    await docs.ingest("web-untrusted.md", "A17 is at home.")
    packet = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert set(packet.sources) == {"R1", "R2"}
    assert "web-untrusted" not in packet.prompt()
    change = dict(CHANGE, area="curiosity", sources=["R1", "R2"],
                  view="Moving from P4 to P9, A17 keeps its tag.",
                  question="How do we track A17?", trial="Look for the tag.")
    assert not dev.commit(rig.mind.vault, cfg, packet, dict(change, area="companion"))
    assert dev.commit(rig.mind.vault, cfg, packet, change)
    assert "P9" in dev.recall(cfg, drives(cfg))
    cfg.knowledge_k = 0
    assert not dev.current(cfg, drives(cfg))
    cfg.knowledge_k = 3
    (docs.reference / "transfer.md").write_text("Correction. No transfer.")
    assert not dev.current(cfg, drives(cfg))
    assert not dev.prepare(cfg, "2099-07-08", drives(cfg))
    await docs.ingest("new.md", "The gardener left a label.")
    assert "transfer.md" not in dev.prepare(cfg, "2099-07-08", drives(cfg)).prompt()
    docs.forget("new.md")
    docs.forget("original.md")
    assert not dev.prepare(cfg, "2099-07-08", drives(cfg))


async def test_a_new_reading_and_owner_feedback_have_separate_reviews(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    shelf = rig.mind.knowledge
    future = "2099-07-07"
    source(cfg, "I prefer a warm light, please.", future)
    await shelf.ingest("pad.md", "The archive identifies a robin by its ring.")
    await shelf.ingest("update.md", "The archive records an empty ring.")
    packet = dev.prepare(cfg, future, drives(cfg))
    assert packet.curiosity and set(packet.sources) == {"R1", "R2"}
    assert "warm light" not in packet.prompt()
    assert packet.prompt().index("identifies") < packet.prompt().index("empty ring")
    change = dict(CHANGE, sources=["R1", "R2"], question="Where did the bird go?",
                  view="The loose ring leaves its fate unknown.", trial="Check for a date.")
    assert not dev.commit(rig.mind.vault, cfg, packet, change)
    assert dev.commit(rig.mind.vault, cfg, packet, dict(change, area="curiosity"))
    for query in ("Tell me about the robin.", "Anything on your shelf?"):
        note = dev.recall(cfg, drives(cfg), query)
        assert "unknown" in note and "empty ring" in note and "identifies" in note
    feedback = dev.prepare(cfg, "2099-07-08", drives(cfg))
    assert not feedback.curiosity and set(feedback.sources) == {"U1"}
    assert "warm light" in feedback.prompt() and "loose ring" not in feedback.prompt()
    assert not dev.commit(rig.mind.vault, cfg, feedback, dict(CHANGE, area="curiosity"))


def test_an_observation_is_evidence_for_curiosity_alone(ready):
    vault = source(ready, "I noticed swallows under the bridge. Any ideas?")
    packet = dev.prepare(ready, DAY, drives(ready))
    assert packet.curiosity and list(packet.sources) == ["O1"]
    change = dict(CHANGE, sources=["O1"], question="Why use the bridge?",
                  view="They saw swallows in shelter.", trial="Compare with a roof.")
    assert not dev.commit(vault, ready, packet, change)
    unrelated = dict(change, area="curiosity", view="They noticed a flower.")
    assert not dev.commit(vault, ready, packet, unrelated)
    assert dev.commit(vault, ready, packet, dict(change, area="curiosity"))
    text = dev.recall(ready, drives(ready), "Your own question?", reply=True)
    assert "swallows" in text and "Owner" in text and "shelter" not in text
    assert "roof" not in text and not dev.prepare(ready, DAY, drives(ready))


def test_the_optional_block_yields_before_any_other_context(ready):
    soul = SoulLoader(ready.vault_dir / "soul").load()
    kwargs = dict(user_md="", summary="", memories=[], lore=[], window=[], user_msg="Hi",
                  system_budget_tokens=200)
    assert assemble(soul, **kwargs).messages == assemble(soul, inquiry="a" * 1000, **kwargs).messages
