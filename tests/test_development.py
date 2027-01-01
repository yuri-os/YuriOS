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


async def test_uncertain_status_and_missing_gap_reach_owner_reply_without_leaking_view(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    await rig.mind.knowledge.ingest("log-1.md", "Greenhouse log July 7. Specimen A17 is in pot P4.")
    await rig.mind.knowledge.ingest("log-2.md", "Greenhouse log July 14. Pot P4 rotated. No tags recorded.")
    packet = dev.prepare(cfg, "2099-07-16", drives(cfg))
    assert packet and packet.curiosity
    change = dict(CHANGE, area="curiosity", sources=["R1", "R2"],
                  status="uncertain", missing="July 14 log omitted specimen tags",
                  question="Where is original specimen A17 now?",
                  view="P4 was only last known; private hunch says it moved.",
                  trial="Re-read both logs for any other tag number.")
    assert dev.commit(rig.mind.vault, cfg, packet, change)
    reply = dev.recall(cfg, drives(cfg), "Which pot has original specimen A17?", reply=True)
    assert '"status": "uncertain"' in reply
    assert "July 14 log omitted specimen tags" in reply
    assert "private hunch" not in reply and "Re-read both logs" not in reply


def test_non_curiosity_instruction_avoids_companion_anchor_and_offers_craft_note(ready):
    vault = MindVault(ready.vault_dir)
    vault.write("workspace/notes/portrait-plan.md",
                "# Portrait plan\n\nCandid reflection in wet window glass, warm lamp.\n")
    packet = dev.prepare(ready, DAY, drives(ready))
    assert packet and not packet.curiosity
    inst = packet.instruction()
    assert '"area":"companion or craft"' in inst
    assert '"drive":"<drive ID>"' in inst
    assert "even if earlier instructions asked for a final next:" in inst
    assert "WORKING NOTE ON DESK" in packet.prompt()
    assert "notes/portrait-plan.md" in packet.prompt()


async def test_commit_preserves_other_areas_when_one_slot_is_temporarily_disabled(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    await rig.mind.knowledge.ingest("notes.md", "The lantern flickers at dusk.")
    reading = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert reading and reading.curiosity
    assert dev.commit(rig.mind.vault, cfg, reading, dict(
        CHANGE, area="curiosity", sources=["R1"],
        question="Why does the lantern flicker?",
        view="It flickers right at dusk.", trial="Check the wick note."))
    assert "curiosity" in dev.current(cfg, drives(cfg))
    # Temporarily disable shelf retrieval, then commit an owner feedback update.
    cfg.knowledge_k = 0
    source(cfg, "I prefer warm light in portraits.", "2099-07-08")
    feedback = dev.prepare(cfg, "2099-07-08", drives(cfg))
    assert feedback and not feedback.curiosity
    assert dev.commit(rig.mind.vault, cfg, feedback, dict(
        CHANGE, area="companion", sources=["U1"],
        question="What light feels right?",
        view="Warm light feels better to them.", trial="Keep warm light in mind."))
    cfg.knowledge_k = 3
    restored = dev.current(cfg, drives(cfg))
    assert set(restored) == {"curiosity", "companion"}


async def test_shelf_spans_survive_crlf_triple_newlines_and_large_books(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    docs = rig.mind.knowledge
    body = "\r\n\r\nOpening paragraph about amber glass.\r\n\r\n\r\nSecond paragraph about frost."
    await docs.ingest("crlf.md", body)
    # Add 40 summarized chunks from a book after crlf.md so a naive 32-row tail
    # scan would miss crlf.md completely.
    index = cfg.vault_dir / "knowledge/index/chunks.jsonl"
    with index.open("a", encoding="utf-8") as handle:
        for i in range(40):
            handle.write(json.dumps({
                "id": f"k-book-{i}", "doc": "bigbook.md", "span": f"chars {i*100}-{(i+1)*100}",
                "text": f"Summary {i}", "context": "Notes", "summary": True,
                "embedding": [0.0], "ingested_at": "2026-07-01T00:00:00",
            }) + "\n")
    packet = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert packet and packet.curiosity and "R1" in packet.sources
    assert "Opening paragraph about amber glass." in packet.sources["R1"].quote


async def test_observations_work_with_old_shelf_multi_sentence_short_nouns_and_reject_homework(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    await rig.mind.knowledge.ingest("old.md", "An old shelf note about rain.")
    first = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert first and first.curiosity
    assert dev.commit(rig.mind.vault, cfg, first,
                      dict(area="rest", sources=[], drive="D1", question="", view="", trial=""))
    # Even with an old consumed shelf doc present, a new multi-sentence owner
    # observation about a 3-letter noun ("fox") and 5-letter plural ("trees") works.
    source(cfg, "Good morning. I saw a red fox near the trees.", "2099-07-08")
    obs = dev.prepare(cfg, "2099-07-08", drives(cfg))
    assert obs and obs.curiosity and list(obs.sources) == ["O1"]
    homework = dict(CHANGE, area="curiosity", sources=["O1"],
                    question="Why was the fox by the tree?",
                    view="They saw a fox by the tree.",
                    trial="Ask Sol to tell me where the fox went.")
    assert not dev.commit(rig.mind.vault, cfg, obs, homework)
    self_test = dict(homework, trial="Note the tree line in my journal for next time.")
    assert dev.commit(rig.mind.vault, cfg, obs, self_test)


async def test_same_phrasing_reversal_is_fresh_and_shelf_digests_survive_used_ring(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    vault = rig.mind.vault
    await rig.mind.knowledge.ingest("shelf.md", "The tide turns early in winter.")
    r1 = dev.prepare(cfg, "2099-07-06", drives(cfg))
    assert r1 and r1.curiosity
    assert dev.commit(vault, cfg, r1, dict(area="rest", sources=[], drive="D1",
                                           question="", view="", trial=""))
    # Fill used to the 48-item cap; committing more owner digests must retain
    # the active shelf digest rather than evicting it and resurrecting shelf.md.
    saved = json.loads(vault.read(dev.STATE))
    shelf_digest = saved["used"][0]
    saved["used"] = [shelf_digest] + [f"owner-{i}" for i in range(47)]
    vault.write_json(dev.STATE, saved)
    source(cfg, "I prefer brief replies.", "2099-07-07")
    p1 = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert p1 and not p1.curiosity
    assert dev.commit(vault, cfg, p1, dict(CHANGE, area="companion", sources=["U1"],
                                           question="How long should replies be?",
                                           view="They want brief replies.",
                                           trial="Keep replies to two sentences."))
    assert shelf_digest in json.loads(vault.read(dev.STATE))["used"]
    # Repeating the identical phrase while it's already active is skipped.
    source(cfg, "I prefer brief replies.", "2099-07-08")
    assert dev.prepare(cfg, "2099-07-08", drives(cfg)) is None
    # Changing to B, then reversing back to A with the exact original wording IS fresh.
    source(cfg, "I prefer detailed replies.", "2099-07-09")
    p2 = dev.prepare(cfg, "2099-07-09", drives(cfg))
    assert p2 and dev.commit(vault, cfg, p2, dict(CHANGE, area="companion", sources=["U1"],
                                                  question="How long should replies be?",
                                                  view="They now prefer detailed replies.",
                                                  trial="Give fuller explanations."))
    source(cfg, "I prefer brief replies.", "2099-07-10")
    p3 = dev.prepare(cfg, "2099-07-10", drives(cfg))
    assert p3 and not p3.curiosity and "U1" in p3.fresh


async def test_recall_avoids_view_bleed_and_surfaces_both_reading_and_preference(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    vault = rig.mind.vault
    await rig.mind.knowledge.ingest("arch.md", "The archive tracks specimen A17 in greenhouse bay.")
    p_read = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert p_read and dev.commit(vault, cfg, p_read, dict(
        CHANGE, area="curiosity", sources=["R1"],
        question="Where is specimen A17 tracked?",
        view="A17 is listed in the greenhouse archive.", trial="Re-check archive entry."))
    source(cfg, "I love warm copper lighting in portraits.", "2099-07-08")
    p_fb = dev.prepare(cfg, "2099-07-08", drives(cfg))
    assert p_fb and dev.commit(vault, cfg, p_fb, dict(
        CHANGE, area="companion", sources=["U1"],
        question="What portrait lighting works best?",
        view="Warm copper lighting—unrelated greenhouse mention inside private view only.",
        trial="Frame a warm portrait."))
    # Word "greenhouse" appears only in companion's private view, so it must NOT match companion.
    only_read = dev.recall(cfg, drives(cfg), "Tell me about the greenhouse.", reply=True)
    assert "specimen A17" in only_read and "copper lighting" not in only_read
    # A query touching both topics receives both blocks.
    both = dev.recall(cfg, drives(cfg), "Greenhouse specimen portrait lighting?", reply=True)
    assert "specimen A17" in both and "copper lighting" in both


async def test_seeded_strategy_uses_stock_take_and_rejects_empty_reflection(ready):
    from yurios.mind.dreamjobs.builtins import STRATEGY_SYSTEM, parse_strategy_decision

    assert parse_strategy_decision('{"reflection": "   ", "next": null}').unreadable
    job = StrategyJob()
    job.prompt_override = STRATEGY_SYSTEM
    prompts_seen = []

    async def model(messages, **_kw):
        prompts_seen.append(messages[0]["content"])
        return json.dumps(dict(**CHANGE, status="established", missing="",
                               reflection="Noting the reflection preference.", next=None))

    vault = MindVault(ready.vault_dir)
    ctx = DreamContext(vault, object(), VirtualClock(start=SIM_START.timestamp()),
                       cfg=ready, utility=model, drives=drives(ready), soul="full")
    cost_with = job.cost(ctx, DAY)
    await job.work(ctx, DAY)
    assert prompts_seen and "propose one action in the separate next field" not in prompts_seen[0]
    # After evidence is consumed, cost() no longer charges MAX_CONTEXT.
    cost_without = job.cost(ctx, "2026-07-07")
    assert cost_without < cost_with


async def test_active_inquiries_do_not_starve_self_talk_and_revised_id_matches_penalty(ready):
    cfg = ready
    rig = make_mind(cfg, cfg.vault_dir)
    vault = rig.mind.vault
    # Seed all three inquiry areas at once.
    await rig.mind.knowledge.ingest("shelf.md", "The cedar tree blooms in April.")
    p_cur = dev.prepare(cfg, "2099-07-07", drives(cfg))
    assert p_cur and dev.commit(vault, cfg, p_cur, dict(
        CHANGE, area="curiosity", sources=["R1"],
        question="When does cedar bloom?", view="In April.", trial="Check the calendar."))
    source(cfg, "I love rain on glass.", "2099-07-08")
    p_comp = dev.prepare(cfg, "2099-07-08", drives(cfg))
    assert p_comp and dev.commit(vault, cfg, p_comp, dict(
        CHANGE, area="companion", sources=["U1"],
        question="What mood comforts them?", view="Rain on glass.", trial="Keep rain in mind."))
    source(cfg, "I prefer candid framing for sketches.", "2099-07-09")
    p_craft = dev.prepare(cfg, "2099-07-09", drives(cfg))
    assert p_craft and dev.commit(vault, cfg, p_craft, dict(
        CHANGE, area="craft", sources=["U1"],
        question="How to frame sketches?", view="Candid framing.", trial="Sketch unposed angles."))
    assert len(dev.current(cfg, drives(cfg))) == 3
    # Non-inquiry subjects for self_talk remain available even with 3 active inquiries.
    non_inq = rig.mind.interests.refresh(include_inquiries=False)
    assert non_inq and all(r["source"] != "Inquiry" for r in non_inq)
    # Revising an inquiry keeps its original ID; penalty() must still match topic history by ID.
    orig_id = dev.current(cfg, drives(cfg))["craft"]["id"]
    source(cfg, "I prefer loose pencil lines for sketches.", "2099-07-10")
    p_craft2 = dev.prepare(cfg, "2099-07-10", drives(cfg))
    assert p_craft2 and dev.commit(vault, cfg, p_craft2, dict(
        CHANGE, area="craft", sources=["U1"],
        question="Completely different revised title?",
        view="Loose pencil lines.", trial="Try looser strokes."))
    assert dev.current(cfg, drives(cfg))["craft"]["id"] == orig_id
    from yurios.mind.topics import murmur_subject
    token = murmur_subject.set(orig_id)
    try:
        rig.mind.topics.note("completely unrelated words", origin="murmur")
    finally:
        murmur_subject.reset(token)
    assert rig.mind.interests.penalty("Completely different revised title?", key=orig_id) > 0
