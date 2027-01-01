"""SOUL-directed private comparisons, through the real strategy job and reply."""
import json

import pytest

from yurios.app.core.assemble import assemble
from yurios.app.core.soul import SoulLoader
from yurios.app.memory import governance, partner
from yurios.app.memory.policy import hashes
from yurios.mind import development as dev
from yurios.mind import wishes
from yurios.mind.dreamjobs.builtins import InquiryJob, StrategyJob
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


def hears(model, *asks, links=None, seen=None):
    """The night's model with the two sorting questions answered: lines with
    these words ask something of her, and these IDs change an earlier one."""
    async def ask(messages, **kw):
        form = kw.get("response_format", {}).get("json_schema", {})
        if form.get("name") not in ("wish", "changes"):
            return await model(messages, **kw)
        if seen is not None:
            seen.append((form["name"], messages, form["schema"]["properties"]))
        *beside, last = messages[-1]["content"].splitlines()
        return json.dumps({f"L{len(beside) + 1}": "wish" if any(a in last for a in asks) else "news"}
                          if form["name"] == "wish" else links or {})
    return ask


async def night(cfg, day, *asks, links=None, seen=None):
    """One whole night of her private job, resting on her own question."""
    async def rests(messages, **_kw):
        if seen is not None:
            seen.append(("question", messages, {}))
        return json.dumps(dict(area="rest", drive="D1", sources=[], question="", view="", trial=""))
    ctx = DreamContext(MindVault(cfg.vault_dir), object(), VirtualClock(start=SIM_START.timestamp()),
                       cfg=cfg, utility=hears(rests, *asks, links=links, seen=seen),
                       drives=drives(cfg), soul="full", char_name="Iris", user_name=cfg.user_name)
    return await InquiryJob().work(ctx, day)


@pytest.fixture
def ready(cfg, seeded_vault):
    cfg.mind_development = True
    cfg.user_name = "Sol"
    source(cfg)
    return cfg


async def test_the_review_is_one_private_call_of_its_own(ready):
    calls = []

    async def model(messages, **_kw):
        calls.append(messages)
        schema = _kw["response_format"]["json_schema"]["schema"]
        assert schema["properties"]["sources"]["items"]["enum"] == ["U1"]
        assert "rest" in schema["properties"]["area"]["enum"]
        assert "flat JSON" in messages[0]["content"]
        assert "taking stock" not in messages[0]["content"]
        return json.dumps(CHANGE)

    cfg = ready
    vault = MindVault(cfg.vault_dir)
    ctx = DreamContext(vault, object(), VirtualClock(start=SIM_START.timestamp()),
                       cfg=cfg, utility=hears(model), drives=drives(cfg), soul="full", dry_run=True)
    await InquiryJob().work(ctx, DAY)
    assert not (cfg.vault_dir / dev.STATE).exists() and not (cfg.vault_dir / wishes.STATE).exists()
    ctx.dry_run = False
    out = await InquiryJob().work(ctx, DAY)
    assert len(calls) == 2 and not ctx.filed and not out.note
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
        assert (f"has asked of you, read last: “{LINE}”" in prompt.messages[-1]["content"]) == expected
        assert CHANGE["question"] not in str(prompt.messages)
        assert "shop window" not in str(prompt.messages)
        assert CHANGE["view"] not in str(prompt.messages)
    rows = rig.mind.interests.view()
    row = next(r for r in rows if r["source"] == "Inquiry")
    assert row["title"] == CHANGE["question"]
    assert rig.mind.interests.set_aside(row["id"])
    assert not dev.current(cfg, drives(cfg))
    assert dev.prepare(cfg, DAY, drives(cfg)) is None


async def test_a_review_night_keeps_the_stock_take_its_hands_and_its_goal(ready):
    """Sharing one call cost it both: 23 goals filed over eight recorded
    histories without private development, 4 with it."""
    rig = make_mind(ready, ready.vault_dir)
    plan = dict(objective="Sketch a shop window at dusk", why="I keep returning to glass",
                evidence=LINE, success="One sketch on my desk", first_action="Open a note",
                capability="write_note")
    used = []

    class Hands:
        async def run(self, messages, ask, **kw):
            used.append(kw["cap"])
            return await ask(messages)

    async def model(messages, **kwargs):
        if "response_format" in kwargs:
            return json.dumps(dict(**CHANGE, next=plan))    # a goal is not its to file
        return json.dumps(dict(reflection="A description is enough.", next=plan))

    ctx = DreamContext(rig.mind.vault, object(), rig.clock, cfg=ready, utility=model,
                       drives=drives(ready), goals=rig.mind.goals, soul="full",
                       hands=Hands(), max_hands=4)
    await StrategyJob().work(ctx, DAY)
    assert used == [4] and len(ctx.filed) == 1 and dev.STATE not in ctx.writes
    await InquiryJob().work(ctx, DAY)
    assert used == [4] and len(ctx.filed) == 1 and dev.STATE in ctx.writes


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
    # What they like does not wait to be matched, nor compete with what she read.
    both = dev.recall(cfg, drives(cfg), "Greenhouse specimen portrait lighting?", reply=True)
    assert "specimen A17" in both and "copper lighting" not in both
    await night(cfg, "2099-07-08")
    liked = wishes.note(cfg)
    assert "copper lighting" in liked and "A17" not in liked and "greenhouse" not in liked


async def test_the_job_is_priced_by_what_it_will_send_and_calls_nothing_without_evidence(ready):
    from yurios.mind.dreamjobs.builtins import parse_strategy_decision

    assert parse_strategy_decision('{"reflection": "   ", "next": null}').unreadable
    job = InquiryJob()
    calls = []

    async def model(messages, **_kw):
        calls.append(messages)
        return json.dumps(CHANGE)

    ctx = DreamContext(MindVault(ready.vault_dir), object(),
                       VirtualClock(start=SIM_START.timestamp()),
                       cfg=ready, utility=model, drives=drives(ready), soul="full")
    with_evidence = job.cost(ctx, DAY)
    await job.work(ctx, DAY)
    sent = sum(len(m["content"]) for call in calls for m in call)
    assert len(calls) == 1 and with_evidence * 4 >= sent
    assert job.cost(ctx, "2026-07-07") == 64
    out = await job.work(ctx, "2026-07-07")
    assert len(calls) == 1 and out.result == "nothing new to consider" and out.days
    # A talkative day costs one short question a line.
    told(ready, d08=[f"The lift in building {n} is {'very ' * 40}slow." for n in range(20)])
    talkative = job.cost(ctx, "2026-07-08")
    calls.clear()
    await job.work(ctx, "2026-07-08")
    sent = sum(len(m["content"]) for call in calls for m in call)
    assert len(calls) >= wishes.NIGHT and talkative * 4 >= sent
    ready.mind_development = False
    assert not job.enabled(ready)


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


# --- what counts as evidence -------------------------------------------------

@pytest.mark.parametrize("line", [
    "The last selfie was perfect, do more like that one.",
    "Could you be less formal with me?",
    "That joke landed. More of that.",
    "Ugh, the poses feel so fake.",
    "Stop asking me how my day was.",
    "You were too clingy yesterday.",
    "I'm not into studio shots.",
    "Candid pictures are way better than posed ones.",
    "I really really like rain sounds.",
    "I’ve always liked jazz.",
    "It bugs me when you repeat yourself.",
    "Please stop using pet names.",
    "Don't call me sweetheart.",
    "I'd prefer shorter replies.",
    "Don't let that become the way we start.",
    "When I go quiet, don't fill it.",
])
def test_ordinary_ways_to_say_what_they_like_are_feedback(ready, line):
    source(ready, line)
    packet = dev.prepare(ready, DAY, drives(ready))
    assert packet and packet.kind == "feedback" and list(packet.sources) == ["U1"]


@pytest.mark.parametrize("line", [
    "I love you.", "I like you so much", "Do you like jazz?", "The train was late again.",
    "Paul at work would not stop talking about his commute.", "What time is it?",
    "Slept better than I expected to.", "Don't worry about me.", "Never mind, it's fixed.",
    "I don't know yet.",
])
def test_small_talk_and_questions_are_not(ready, line):
    source(ready, line)
    assert dev.prepare(ready, DAY, drives(ready)) is None


def test_a_line_memory_learned_a_preference_from_counts_in_any_words(ready):
    said = "Mañanas sin apenas palabras, esas son las buenas."
    root = source(ready, said).vault
    profile = root / "soul" / "USER.md"
    for learned, feedback in [("works as a nurse", False), ("prefers quiet mornings", True)]:
        before = "# Sol\n\n## Stable\n\n"
        after = f"{before}- {learned}\n"
        profile.write_text(after)
        assert dev.prepare(ready, DAY, drives(ready)) is None
        governance.extracted(root, before, after, {
            "date": DAY, "hashes": hashes(said, "The reply must stay out."), "speaker": "Sol"})
        packet = dev.prepare(ready, DAY, drives(ready))
        assert bool(packet) is feedback
    assert packet.kind == "feedback" and said in packet.prompt()


async def test_a_long_document_is_read_through_and_then_left(ready):
    rig = make_mind(ready, ready.vault_dir)
    source(ready, "Hello there.")
    body = "\n\n".join(f"Chapter {n}. The keeper of lighthouse {n} writes about storm number {n}. "
                       + f"Lantern oil ran short on night {n}. " * 14 for n in range(1, 8))
    await rig.mind.knowledge.ingest("keeper.md", body)
    offered, day = [], 1
    while packet := dev.prepare(ready, f"2099-01-{day:02}", drives(ready)):
        offered += [packet.sources[k].ref["start"] for k in packet.fresh]
        assert all(len(s.quote) <= dev.PASSAGE_CHARS for s in packet.sources.values())
        assert dev.commit(rig.mind.vault, ready, packet, {"area": "rest"})
        day += 1
        assert day < 28
    assert min(offered) == 0 and max(offered) > len(body) - 700
    assert len(offered) == len(set(offered)) >= 7


async def test_reading_follows_the_question_she_already_has(ready):
    rig = make_mind(ready, ready.vault_dir)
    source(ready, "Hello there.")
    await rig.mind.knowledge.ingest("bell.md", "The harbour keeper rang the bell twice in fog.")
    packet = dev.prepare(ready, "2099-01-01", drives(ready))
    assert dev.commit(rig.mind.vault, ready, packet, dict(
        CHANGE, area="curiosity", sources=["R1"], question="Why was the harbour bell rung twice?",
        view="The keeper rang twice in fog.", trial="Look for another bell entry."))
    await rig.mind.knowledge.ingest("log.md", "The harbour bell rang twice when a boat was missing.")
    await rig.mind.knowledge.ingest("soup.md", "Barley soup wants a slow simmer.")
    packet = dev.prepare(ready, "2099-01-02", drives(ready))
    assert {s.ref["doc"] for s in packet.sources.values()} == {"log.md", "bell.md"}


async def test_every_kind_of_evidence_gets_its_turn(ready):
    rig = make_mind(ready, ready.vault_dir)
    for n in range(4):
        await rig.mind.knowledge.ingest(f"doc{n}.md", f"Entry {n * 7919} concerns lamp{n}.")
    seen = []
    for n in range(1, 5):
        day = f"2099-01-{n:02}"
        source(ready, f"I prefer tea number {n}." if n % 2 else f"I noticed heron {n} here.", day)
        packet = dev.prepare(ready, day, drives(ready))
        seen.append(packet.kind)
        assert dev.commit(rig.mind.vault, ready, packet, {"area": "rest"})
    assert seen[:3] == ["reading", "feedback", "observation"] and seen[3] == "reading"


# --- what becomes of an answer -----------------------------------------------

def test_rest_is_taken_at_its_word_whatever_else_is_filled_in(ready):
    packet = dev.prepare(ready, DAY, drives(ready))
    vault = MindVault(ready.vault_dir)
    assert dev.save(vault, ready, packet, dict(
        CHANGE, area="rest", missing="nothing", status="uncertain")) == "rested"
    assert not dev.current(ready, drives(ready)) and not dev.prepare(ready, DAY, drives(ready))


def test_a_view_about_something_else_does_not_use_up_the_correction(ready):
    source(ready, "I like photographs of things in use, with a bit of the room around them.")
    packet = dev.prepare(ready, DAY, drives(ready))
    vault = MindVault(ready.vault_dir)
    wrong = dev.save(vault, ready, packet, dict(
        CHANGE, question="Is the umbrella hers to keep?", trial="Never mention it.",
        view="They asked me to come and sit with them about the umbrella."))
    assert "U1" in wrong and not dev.current(ready, drives(ready))
    assert dev.prepare(ready, DAY, drives(ready)).fresh == {"U1"}


async def test_an_unusable_answer_is_asked_for_once_more_with_the_reason(ready):
    asked = []

    async def model(messages, **_kw):
        asked.append(messages[-1]["content"])
        return json.dumps(CHANGE if len(asked) == 2 else dict(CHANGE, view="Umbrellas drip."))

    ctx = DreamContext(MindVault(ready.vault_dir), object(),
                       VirtualClock(start=SIM_START.timestamp()),
                       cfg=ready, utility=hears(model), drives=drives(ready), soul="full")
    out = await InquiryJob().work(ctx, DAY)
    assert len(asked) == 2 and "could not be kept" in asked[1] and "U1" in asked[1]
    assert out.result == "kept a question from feedback"


async def test_evidence_she_can_make_nothing_of_is_let_go(ready):
    calls = []

    async def model(messages, **_kw):
        calls.append(1)
        return "I would rather talk about the rain."

    ctx = DreamContext(MindVault(ready.vault_dir), object(),
                       VirtualClock(start=SIM_START.timestamp()),
                       cfg=ready, utility=model, drives=drives(ready), soul="full")
    for n in range(6, 11):
        out = await InquiryJob().work(ctx, f"2026-07-{n:02}")
    # …and she is never asked about the line itself: its wording was enough to keep it.
    assert len(calls) == 2 * dev.MAX_TRIES and out.result == "nothing new to consider"
    assert LINE in wishes.note(ready)


def test_evidence_labels_stay_out_of_what_she_keeps(ready):
    packet = dev.prepare(ready, DAY, drives(ready))
    vault = MindVault(ready.vault_dir)
    assert dev.commit(vault, ready, packet, dict(
        CHANGE, view="U1 says reflections matter (U1). D1 agrees with U1, and U1 said it plainly."))
    view = dev.current(ready, drives(ready))["craft"]["view"]
    assert view == ("They said reflections matter. What drives me agrees with what they said, "
                    "and they said it plainly.")


async def test_a_label_that_is_also_evidence_is_kept(ready):
    rig = make_mind(ready, ready.vault_dir)
    await rig.mind.knowledge.ingest("pots.md", "The orchid was moved from pot R1 to pot R7.")
    packet = dev.prepare(ready, "2099-01-01", drives(ready))
    assert dev.commit(rig.mind.vault, ready, packet, dict(
        CHANGE, area="curiosity", sources=["R1"], question="Why leave pot R1?",
        view="The orchid left pot R1 for R7.", trial="Look for another orchid."))
    assert "pot R1" in dev.current(ready, drives(ready))["curiosity"]["view"]


def test_rewording_a_drive_keeps_its_question_and_dropping_it_does_not(ready):
    vault = MindVault(ready.vault_dir)
    have = ["Make pictures that feel personal and true to them"]
    packet = dev.prepare(ready, DAY, lambda: have)
    assert dev.commit(vault, ready, packet, CHANGE)
    assert dev.current(ready, lambda: ["Make pictures that feel true and personal to them, always"])
    assert not dev.current(ready, lambda: ["Learn the names of the stars"])


def test_what_she_tried_is_evidence_for_the_next_look(ready):
    """Without it a trial was proposed every night and its result never read."""
    vault = MindVault(ready.vault_dir)
    assert dev.commit(vault, ready, dev.prepare(ready, DAY, drives(ready)), CHANGE)
    assert '"tried"' not in dev.recall(ready, drives(ready), "portrait reflections")
    later = "2026-07-07"
    vault.write(f"memory/episodic/{later}.md",
                "### 12:00  [she] put it on my own list: frame a portrait through a shop window\n")
    assert dev.prepare(ready, later, drives(ready)) is None      # a plan is not a result
    did = "worked on: frame a portrait through a shop window — the glass doubled the street"
    vault.write(f"memory/episodic/{later}.md", f"### 12:30  [she] {did}\n")
    packet = dev.prepare(ready, later, drives(ready))
    assert packet.kind == "trial" and packet.areas == ("craft",)
    assert packet.fresh == {"T1"} and set(packet.sources) == {"T1", "U1"}
    assert LINE in packet.prompt() and "doubled the street" in packet.prompt()
    revision = dict(CHANGE, sources=["T1", "U1"], view="Through the window the glass doubled "
                    "the street, and the reflection made it candid.", trial="Try it at dusk.")
    assert "both" in dev.save(vault, ready, packet, dict(revision, sources=["T1"]))
    assert dev.save(vault, ready, packet, revision) == "kept"
    assert '"tried"' in dev.recall(ready, drives(ready), "portrait reflections")
    assert dev.prepare(ready, "2026-07-08", drives(ready)) is None


# --- what they have asked of her ---------------------------------------------

def told(cfg, **days):
    """What they said on each day of July: `d06="..."`, several lines in a list."""
    vault = MindVault(cfg.vault_dir)
    for key, lines in days.items():
        rows = [lines] if isinstance(lines, str) else lines
        vault.write(f"memory/episodic/2026-07-{key[1:]}.md", "".join(
            f"### 09:{n:02}  {cfg.user_name}: {text}  ⇄  Iris: The reply must stay out.\n"
            for n, text in enumerate(rows)))


async def test_a_reply_ends_on_their_own_words_about_what_they_like(ready):
    """Their latest first, hers never, whatever this message is about, and
    after the length note: above it the same words changed nothing."""
    told(ready, d06="Keep the letters short. I hate pet names.",
         d07="I prefer the long letters after all. Still no pet names.")
    await night(ready, "2026-07-06")
    await night(ready, "2026-07-07", links={"W2": "W1"})
    brain = make_mind(ready, ready.vault_dir).mind.brain
    _, prompt = await brain._assemble("chat", "What time is the bus?", window=[], lore=[],
                                      owner_reply=True)
    last = prompt.messages[-1]["content"]
    places = [last.index(s) for s in ("What time is the bus?", "reply length, read last",
              "has asked of you, read last: “I prefer the long letters after all",
              "where the two differ: “Keep the letters short", "even over the note on length")]
    assert places == sorted(places)
    assert "hard limits" not in last or last.index("hard limits") > places[-1]
    assert "must stay out" not in last
    # A setting they chose by hand is not overruled by something they once said.
    store = brain.state.store
    store.style.apply(store.clock.now(), "chat", scope="session", values={"questions": "more"},
                      expires=0, confirm=False, dismiss="")
    _, prompt = await brain._assemble("chat", "What time is the bus?", window=[], lore=[],
                                      owner_reply=True)
    last = prompt.messages[-1]["content"]
    assert "after the settings they chose above" in last and "even over" not in last
    ready.mind_development = False
    assert wishes.note(ready) == ""


async def test_small_talk_cited_by_her_question_never_becomes_a_request(ready):
    """"Cooked too much rice again" replaced "keep it to one line": whatever her
    review cited was read as what they want, though the review said it was no cue."""
    told(ready, d06="When I'm at work keep it to one line, okay?", d07="Cooked too much rice again.")
    seen = []
    await night(ready, "2026-07-06", "one line", seen=seen)
    out = await night(ready, "2026-07-07", seen=seen)
    assert "one line" in wishes.note(ready) and "rice" not in wishes.note(ready)
    assert "heard" not in out.result
    # She goes over each line once, without her persona or anything she said.
    asked_about = [m[-1]["content"] for name, m, _ in seen if name == "wish"]
    assert ["one line" in a for a in asked_about] == [True, False]
    # Never alone: with nothing beside it she took any small talk for a wish.
    assert all(text in a for a in asked_about for text in wishes.BESIDE)
    assert "must stay out" not in str(seen)


async def test_her_nightly_questions_leave_thinking_to_the_setting(ready):
    """Each switched it off and allowed 80 tokens, whatever UTILITY_THINKING said."""
    told(ready, d06=["When I'm at work keep it to one line, okay?", "Cooked too much rice again."])
    asked = []
    async def utility(messages, **kw):
        asked.append((messages, kw))
        return ""
    ctx = DreamContext(MindVault(ready.vault_dir), object(), VirtualClock(start=SIM_START.timestamp()),
                       cfg=ready, utility=utility, drives=drives(ready), soul="full")
    await InquiryJob().work(ctx, "2026-07-06")
    assert len(asked) >= 2
    assert not [kw for _, kw in asked if {"thinking", "max_tokens"} & set(kw)]
    # A thinking call may run without the schema, so the words must state the shape.
    for messages, kw in asked:
        name = kw["response_format"]["json_schema"]["name"]
        assert {"wish": '{"L1": "..."', "development_review": '{"area":"'}[name] in messages[0]["content"]


@pytest.mark.parametrize("raw", ['{"L1": "news"}', '```json\n{"L1": "news"}\n```',
                                 'Here is the answer:\n{"L1": "news"}', '{"L1": "news"} Done.'])
def test_an_answer_given_without_a_schema_is_still_read(raw):
    assert dev.read_answer(raw) == {"L1": "news"}


def test_a_source_named_by_its_file_is_the_source_it_names():
    """Seven nights in sixteen kept nothing, most of them for this. On one she had
    seen that the stones were a cattle fence, and wrote the file names."""
    def page(doc, start=0):
        return dev.Source({"doc": doc, "start": start, "end": start + 9}, "The stones.")
    def review(**sources):
        return dev.Review("2026-07-21", {"D4": "Follow a question."}, sources, {"R1"}, {}, lambda: [])
    two = review(R1=page("accounts.md"), R2=page("guide.md"))
    assert two.cited(["guide.md", "accounts.md"]) == ["R2", "R1"]
    assert two.cited(["Accounts.md chars 0-9 "]) == ["R1"]
    assert two.cited(["R1", "D4"]) == ["R1"]                  # her drive, named twice over
    for wrong in (["R1", "tea.md"], ["R9"], [None], "R1", None, ["D4"], []):
        assert two.cited(wrong) == []
    # Two passages of one document: its name says nothing about which.
    assert review(R1=page("guide.md"), R2=page("guide.md", 40)).cited(["guide.md"]) == []


async def test_a_new_request_does_not_push_out_an_unrelated_one(ready):
    """There were two slots, so a nut allergy cost them the promise before it."""
    lines = ["When I'm at work keep it to one line, okay?", "You should know I'm allergic to nuts.",
             "Call me Wren from now on.", "I prefer tea to coffee.", "It bugs me when you end on a question."]
    for n, line in enumerate(lines, 6):
        told(ready, **{f"d{n:02}": line})
        await night(ready, f"2026-07-{n:02}", line)
    note = wishes.note(ready)
    # A line each. Run together as one sentence they weakened one another.
    assert [row for row in note.splitlines() if row.startswith("- ")] == [f"- “{line}”" for line in lines]
    for n in range(11, 20):
        told(ready, **{f"d{n}": f"I like song number {n}."})
        await night(ready, f"2026-07-{n}")
    note = wishes.note(ready)
    assert note.count("“") == wishes.KEEP and "number 19" in note and "one line" not in note


async def test_a_line_only_she_took_for_a_request_goes_before_a_plain_one(ready):
    """Three weeks of chat kept "Pizza. No shame." and let go of this first line."""
    asked = ["Don't tell me to go to sleep when I say I'm tired.", *(
        f"I like song number {n}." for n in range(2, wishes.KEEP))]
    told(ready, d06=asked[0], d07="Pizza. No shame.", d08="Lie-in till ten. Glorious.")
    for n in (6, 7, 8):
        await night(ready, f"2026-07-{n:02}", "Pizza", "Lie-in")
    assert all(word in wishes.note(ready) for word in ("sleep", "Pizza", "Lie-in"))
    for n, line in enumerate(asked[1:], 9):
        told(ready, **{f"d{n:02}": line})
        await night(ready, f"2026-07-{n:02}")
    note = wishes.note(ready)
    # One over, so one guess went: the older.
    assert note.count("“") == wishes.KEEP and "Pizza" not in note and "Lie-in" in note
    told(ready, d20="I like song number 20.", d21="Roast potatoes. Heaven.")
    await night(ready, "2026-07-20")
    await night(ready, "2026-07-21", "Roast")
    note = wishes.note(ready)
    assert [row[3:-1] for row in note.splitlines() if row.startswith("- ")] == [
        *asked, "I like song number 20."]
    # A guess that changes something they asked for takes its place, and keeps it.
    told(ready, d22="Songs have lost their shine, all of them.", d23="I like song number 23.")
    await night(ready, "2026-07-22", "shine", links={f"W{wishes.KEEP + 1}": "W3"})
    await night(ready, "2026-07-23")
    note = wishes.note(ready)
    assert note.count("\n- ") == wishes.KEEP and "shine" in note and "number 23" in note
    assert "sleep" not in note                       # all eight are plain now, so the oldest goes


async def test_a_line_her_ear_catches_counts_whatever_its_wording(ready):
    """No list of words knows that this is a complaint about her."""
    line = "You bring up the rain and your plant nearly every time we talk."
    told(ready, d06=line)
    assert dev.prepare(ready, DAY, drives(ready)) is None
    seen = []
    await night(ready, DAY, line, seen=seen)
    assert line in wishes.note(ready)
    # …and it is hers to think about the same night.
    assert [name for name, *_ in seen] == ["wish", "question"]
    assert line in seen[1][1][-1]["content"]


@pytest.mark.parametrize("links,wanted", [
    ({"W2": "W1"}, ["tidy", "wild"]), ({"W2": "none"}, ["wild", "tidy"]),
    ({"W2": "W2"}, ["wild", "tidy"]), ({"W2": "W9"}, ["wild", "tidy"]), ({}, ["wild", "tidy"]),
])
async def test_only_a_change_she_can_point_at_replaces_anything(ready, links, wanted):
    told(ready, d06="I like pictures of wild gardens.", d09="I prefer tidy gardens now.")
    await night(ready, "2026-07-06")
    await night(ready, "2026-07-09", links=links)
    note = wishes.note(ready)
    places = [note.index(word) for word in wanted]
    assert places == sorted(places)
    assert ("replaces" in note) == (wanted[0] == "tidy")


def learns(cfg, day, said, *ops):
    """Memory's half of a turn, as `store` does it."""
    profile = cfg.vault_dir / "soul" / "USER.md"
    before = profile.read_text() if profile.is_file() else ""
    after = partner.apply_ops(before, list(ops))
    profile.write_text(after)
    governance.extracted(cfg.vault_dir, before, after, {
        "date": day, "hashes": hashes(said, "The reply must stay out."), "speaker": "Sol"}, list(ops))


async def test_memory_says_which_line_took_the_place_of_which(ready):
    """Shown the whole list at night she missed 15 changes of mind in 40.
    Memory had read each pair side by side when it was said."""
    Op = partner.Op
    wild, milk, tidy, off = ("I like pictures of wild gardens.", "I like oat milk in everything.",
                             "I prefer tidy gardens now.", "Oat milk has been upsetting my stomach.")
    told(ready, d06=[wild, milk])
    learns(ready, "2026-07-06", wild, Op("Stable", "Likes wild gardens.", "add", 0.9))
    learns(ready, "2026-07-06", milk, Op("Stable", "Takes oat milk.", "add", 0.9))
    await night(ready, "2026-07-06")
    told(ready, d09=[tidy, off])
    learns(ready, "2026-07-09", tidy, Op("Stable", "Prefers tidy gardens.", "update", 0.9, was="Likes wild gardens."))
    learns(ready, "2026-07-09", off, Op("Stable", "Cannot have oats.", "update", 0.9, was="Takes oat milk."))
    # She picks nothing and links one of them wrongly. Neither loses to her.
    await night(ready, "2026-07-09", links={"W3": "W2"})
    note = wishes.note(ready)
    assert f"- “{tidy}” (changes what they said before: “{wild}”)" in note
    assert f"- “{off}” (changes what they said before: “{milk}”)" in note


async def test_one_more_of_the_same_takes_the_place_of_nothing(ready):
    Op = partner.Op
    jasmine, barley = "I like jasmine tea best.", "I like barley tea too."
    told(ready, d06=jasmine)
    learns(ready, "2026-07-06", jasmine, Op("Stable", "Likes jasmine tea.", "add", 0.9))
    await night(ready, "2026-07-06")
    told(ready, d09=barley)
    learns(ready, "2026-07-09", barley, Op("Stable", "Likes jasmine tea and barley tea.", "update", 0.9,
                                           was="Likes jasmine tea."))
    assert "- Likes jasmine tea and barley tea." in (ready.vault_dir / "soul" / "USER.md").read_text()
    await night(ready, "2026-07-09")
    note = wishes.note(ready)
    assert jasmine in note and barley in note and "replaces" not in note


async def test_a_forgotten_line_leaves_her_requests_and_the_one_it_changed(ready):
    told(ready, d06="I like pictures of wild gardens.", d09="I prefer tidy gardens now.")
    await night(ready, "2026-07-06")
    await night(ready, "2026-07-09", links={"W2": "W1"})
    told(ready, d06="Nothing much.")
    assert "tidy" in wishes.note(ready) and "wild" not in wishes.note(ready)
    told(ready, d09="Nothing much.")
    assert wishes.note(ready) == ""


async def test_lines_she_never_got_to_are_offered_again(ready):
    told(ready, d06=["Long week.", "I hate pet names."])
    async def silent(_messages, **_kw):
        return ""
    ctx = DreamContext(MindVault(ready.vault_dir), object(), VirtualClock(start=SIM_START.timestamp()),
                       cfg=ready, utility=silent, drives=drives(ready), soul="full")
    await InquiryJob().work(ctx, DAY)
    assert "pet names" in wishes.note(ready)                  # its wording is enough
    seen = []
    await night(ready, "2026-07-07", seen=seen)
    assert "Long week." in seen[0][1][-1]["content"] and "pet names" not in seen[0][1][-1]["content"]
    await night(ready, "2026-07-08", seen=seen)
    assert [name for name, *_ in seen].count("wish") == 1


# --- when a question comes up ------------------------------------------------

OPEN = ["Has something on your shelf changed an idea of yours lately?",
        "Has anything you've read lately changed your mind about something?",
        "Read anything good lately?", "What have you been thinking about?",
        "Changed your mind about anything recently?", "Any new opinions?",
        "What's been on your mind this week?", "What are you curious about these days?",
        "What have you been up to?", "Tell me something interesting."]


async def test_an_open_question_about_her_finds_what_she_has_been_turning_over(ready):
    rig = make_mind(ready, ready.vault_dir)
    for query in OPEN:
        assert dev.recall(ready, drives(ready), query, reply=True) == ""
    await rig.mind.knowledge.ingest("bell.md", "The harbour keeper rang the bell twice in fog.")
    for query in OPEN:                  # nothing settled yet: the shelf itself
        assert "bell twice" in dev.recall(ready, drives(ready), query, reply=True), query
    assert dev.recall(ready, drives(ready), "What have you been up to?") == ""
    packet = dev.prepare(ready, "2099-01-01", drives(ready))
    assert dev.commit(rig.mind.vault, ready, packet, dict(
        CHANGE, area="curiosity", sources=["R1"], question="Why ring twice?",
        view="The keeper rang twice in fog.", trial="Look for another entry."))
    for query in OPEN:
        assert "Why ring twice?" in dev.recall(ready, drives(ready), query, reply=True), query
    for query in ("The train was late.", "What do you think of my coat?", "Good morning!",
                  "I have been thinking about work.", "Did you sleep well?"):
        assert dev.recall(ready, drives(ready), query, reply=True) == "", query


async def test_asked_what_she_has_been_thinking_she_is_pointed_at_it(ready):
    """It stood in the prompt and 48 replies in 48 were about the rain."""
    rig = make_mind(ready, ready.vault_dir)
    await rig.mind.knowledge.ingest("ferry.md", "The ferry keeper rang the landing bell twice on foggy evenings.")
    pointer = "under A QUESTION OF YOUR OWN above"

    async def last(text, **kw):
        _, prompt = await rig.mind.brain._assemble("chat", text, window=[], lore=[],
                                                   **{"owner_reply": True, **kw})
        return prompt.messages[-1]["content"]

    asked = await last("What's been on your mind this week?")
    assert asked.index("reply length, read last") < asked.index(pointer)
    assert "hard limits" not in asked or asked.index(pointer) < asked.index("hard limits")
    # Nothing to point at, or not a question about her: no pointer.
    assert pointer not in await last("The ferry was late again.")
    assert pointer not in await last("What's been on your mind this week?", owner_reply=False)
    rig.mind.brain.cfg.mind_development = False
    assert pointer not in await last("What's been on your mind this week?")


async def test_the_last_excerpt_is_the_newest_before_and_after_she_has_thought_about_it(ready):
    """The pointer sends her to it by place, so the place has to be right."""
    rig = make_mind(ready, ready.vault_dir)
    source(ready, "Hello there.")
    await rig.mind.knowledge.ingest("guide.md", "The harbour bell rang twice as a fog signal.")
    await rig.mind.knowledge.ingest("letter.md", "The second harbour bell was for her brother's boat.")
    ask = "Read anything good lately?"
    for _ in range(2):
        block = dev.recall(ready, drives(ready), ask, reply=True)
        assert block.startswith(dev.ON_THE_SHELF)
        assert block.index("fog signal") < block.index("brother's boat")
        packet = dev.prepare(ready, DAY, drives(ready))
        if packet:
            assert dev.commit(rig.mind.vault, ready, packet, dict(
                CHANGE, area="curiosity", sources=["R1", "R2"], status="superseded",
                question="Who was the harbour bell for?", trial="Look for another bell entry.",
                view="The harbour bell was a fog signal, then for her brother's boat."))
    assert "Who was the harbour bell for?" in block and "superseded" not in block
    # Asked about it outright, she is told to weigh the words again.
    assert dev.recall(ready, drives(ready), "Why did the harbour bell ring twice?",
                      reply=True).startswith(dev.RECONSIDER)


def test_a_message_can_find_a_question_by_meaning_alone(ready):
    vault = MindVault(ready.vault_dir)
    assert dev.commit(vault, ready, dev.prepare(ready, DAY, drives(ready)), CHANGE)

    class Meaning:
        ready = True
        calls = 0

        def embed(self, texts):
            self.calls += 1
            pictures = ("portrait", "snapshot")
            return [[1.0, 0.2] if any(p in t for p in pictures) else [0.2, 1.0] for t in texts]

    near = dev.Nearness(Meaning())
    ask = dict(near=near)
    assert dev.recall(ready, drives(ready), "A snapshot of me?") == ""
    assert LINE in dev.recall(ready, drives(ready), "A snapshot of me?", **ask)
    assert dev.recall(ready, drives(ready), "Soup for lunch.", **ask) == ""
    before = near.embedder.calls
    dev.recall(ready, drives(ready), "Another snapshot?", **ask)
    assert near.embedder.calls == before + 1        # only the message is new
    near.embedder.ready = False
    assert dev.recall(ready, drives(ready), "A snapshot of me?", **ask) == ""

    def broken(_texts):
        raise RuntimeError("no model")
    near.embedder.ready, near.embedder.embed = True, broken
    assert LINE in dev.recall(ready, drives(ready), "candid portraits", **ask)


def test_an_overlong_answer_is_kept_to_a_whole_thought(ready):
    packet = dev.prepare(ready, DAY, drives(ready))
    vault = MindVault(ready.vault_dir)
    assert dev.commit(vault, ready, packet, dict(
        CHANGE, missing="nobody said which glass",
        question="Which portraits feel personal to them when " + "the glass is wet and " * 9 + "why?",
        view="Reflections make a candid portrait feel personal to them. " * 8,
        trial="Frame the next portrait through the wet window of a shop at dusk, when the lamps "
        "come on and the street doubles in the glass; " + "then another and " * 20))
    item = dev.current(ready, drives(ready))["craft"]
    assert all(len(item[k]) <= n for k, n in dev.LIMITS.items())
    assert item["view"].endswith("personal to them.") and item["trial"].endswith("in the glass.")
    assert item["question"].endswith("…") and item["question"][:-1].split()[-1] in CHANGE["view"].split() + [
        "the", "glass", "is", "wet", "and"]
    assert item["missing"] == ""            # nothing is missing from an established view
    assert "maxLength" not in json.dumps(packet.answer_format())    # llama.cpp cannot parse one this long
