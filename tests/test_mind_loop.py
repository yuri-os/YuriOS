"""The tick loop's mechanics (SPEC §15) — one intention per tick, the trace,
the ENGAGED preempt, the goal store, and the strings it inherited from the
idle machine it replaced.
"""
from __future__ import annotations

import asyncio
import json
import subprocess

import pytest

from yurios.app.core.untrusted import frame_untrusted
from yurios.mind.goals import (PromiseReviewError, discover_promise_candidates,
                               extract_promises, parse_promise_review,
                               promise_decision_grounded, promise_kind)
from yurios.mind.util import iso_of

from .conftest import FakeUtility, make_mind, run_mind


class ReviewUtility(FakeUtility):
    def __init__(self, *reviews: str):
        self.reviews = list(reviews)
        self.review_calls = 0
        self.review_params = []
        self.review_messages = []

    async def complete(self, messages, **params):
        system = messages[0].get("content", "") if messages else ""
        if "reviewing possible commitments" in system.lower():
            self.review_calls += 1
            self.review_params.append(params)
            self.review_messages.append([dict(message) for message in messages])
            return self.reviews.pop(0)
        return await super().complete(messages, **params)


def review_goal(text: str, *, candidates=(0,), kind="task") -> str:
    return json.dumps({"goal": {
        "text": text, "kind": kind,
        "rationale": "the reply ended before this was completed",
        "success": "an authoritative answer is reported to the user",
        "candidates": list(candidates),
    }})


async def test_one_intention_per_tick_and_the_trace_shape(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    trace = await rig.mind.tick()
    for key in ("tick_id", "activity_state", "sensed", "appraised",
                "decided", "acted", "interrupt"):
        assert key in trace
    assert trace["decided"]["intention"] == "REST"         # a quiet room rests
    # the trace file is the same record
    assert rig.mind.trace.tail(1)[0]["tick_id"] == trace["tick_id"]


async def test_user_message_preempts_to_engaged(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.activity.state = "DORMANT"
    rig.say("hey")
    trace = await rig.mind.tick()
    assert rig.mind.activity.state == "ENGAGED"
    assert any(s["type"] == "user_message" for s in trace["sensed"])


async def test_proactive_turn_does_not_preempt_to_engaged(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.activity.state = "IDLE"
    rig.mind.turn_started(proactive=True)
    assert rig.mind.activity.state == "IDLE"        # her own murmur doesn't force ENGAGED
    assert rig.mind._turns_in_flight == 1            # bookkeeping still happens


async def test_real_turn_still_preempts_to_engaged(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.activity.state = "IDLE"
    rig.mind.turn_started()
    assert rig.mind.activity.state == "ENGAGED"


async def test_new_document_gets_read_and_journaled(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    ref = seeded_vault / "knowledge" / "reference"
    ref.mkdir(parents=True, exist_ok=True)
    (ref / "manual.md").write_text("The kettle whistles at 93 degrees.\n")
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "ingest"
    assert rig.mind.knowledge.search("kettle degrees", k=1)
    # journaled — the act is visible in her day file
    day_files = list((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("read and shelved manual.md" in p.read_text() for p in day_files)


async def test_ingest_does_not_fire_while_a_read_holds_the_shelf(cfg, seeded_vault):
    """Found live: 320 ticks scored 'new document' then ingested 0 docs
    because research already held the lock."""
    rig = make_mind(cfg, seeded_vault)
    ref = seeded_vault / "knowledge" / "reference"
    ref.mkdir(parents=True, exist_ok=True)
    (ref / "manual.md").write_text("The kettle whistles at 93 degrees.\n")
    async with rig.mind.knowledge._busy:
        trace = await rig.mind.tick()
    assert trace["decided"]["intention"] != "ingest"
    assert "ingested 0" not in str(trace.get("acted") or "")
    assert rig.mind.knowledge.pending_docs() == ["manual.md"]


async def test_every_dirty_tick_is_one_commit(cfg, seeded_vault, open_vault_window):
    rig = make_mind(cfg, seeded_vault)

    def commits():
        out = subprocess.run(["git", "-C", str(seeded_vault), "log", "--oneline"],
                             capture_output=True, text=True).stdout
        return out.strip().splitlines()

    before = len(commits())
    await rig.mind.tick()                                  # a REST tick: no commit
    assert len(commits()) == before
    rig.say("hi")                                          # observe() dirties state
    await rig.mind.tick()
    after = commits()
    assert len(after) == before + 1
    assert after[0].split(" ", 1)[1].startswith("tick ")


async def test_self_talk_needs_company_and_a_long_quiet(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = True
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    rig.mind.activity.state = "IDLE"
    rig.mind._last_turn_end = rig.clock.now() - 600        # long past settle
    rig.clock.advance(400)                                 # past the talk window
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "self_talk"
    assert any("yourself" in c["cue"] for c in rig.speak.calls)

    # …and never into an empty room: with the user absent it doesn't even appraise
    rig.mind.bus.post("user_absent", {}, source="frontend")
    rig.mind._next_self_talk = rig.clock.now()
    rig.clock.advance(1)
    trace2 = await rig.mind.tick()
    assert trace2["decided"]["intention"] != "self_talk"


async def test_self_talk_backs_off_and_resets_on_user_turn(cfg, seeded_vault):
    """SPEC §15.5: each murmur doubles the wait up to 6 * idle_talk_max_s,
    tags origin='murmur', ignores proactive turns, and resets on a real user turn."""
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = True
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    rig.mind.activity.state = "IDLE"
    rig.mind._last_turn_end = rig.clock.now() - 600

    waits: list[float] = []
    for _ in range(5):
        rig.clock.advance(max(1.0, rig.mind._next_self_talk - rig.clock.now() + 1.0))
        rig.mind.activity.state = "IDLE"
        before = rig.clock.now()
        trace = await rig.mind.tick()
        assert trace["decided"]["intention"] == "self_talk"
        waits.append(rig.mind._next_self_talk - before)

    base = rig.mind.cfg.idle_talk_min_s
    ceiling = rig.mind.cfg.idle_talk_max_s * 6
    assert waits == [
        min(ceiling, base * 1),
        min(ceiling, base * 2),
        min(ceiling, base * 4),
        min(ceiling, base * 8),
        min(ceiling, base * 16),
    ]
    assert all(c["origin"] == "murmur" for c in rig.speak.calls)

    # Proactive turns must not reset the ladder; a real user turn must.
    rig.mind.turn_started(proactive=True)
    assert rig.mind._murmurs_since_user == 5
    rig.mind.turn_ended()

    rig.mind.turn_started(proactive=False)
    assert rig.mind._murmurs_since_user == 0
    rig.mind.turn_ended()


async def test_self_talk_heat_suppression_does_not_spin_or_silence_after_chat(
        cfg, seeded_vault):
    """Ordinary chat must not silence murmurs; two warm murmurs suppress the next
    one AND advance _next_self_talk so idle ticks never spin-loop (SPEC §15.5)."""
    class PlantEmbedder:
        def embed(self, texts):
            return [[1.0, 0.0] if "plant" in t.lower() else [0.0, 1.0] for t in texts]

    rig = make_mind(cfg, seeded_vault)
    rig.mind.topics.embedder = PlantEmbedder()
    rig.speak.connected = True
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    rig.mind.activity.state = "IDLE"
    rig.mind._last_turn_end = rig.clock.now() - 600

    # Normal chat on the same subject does NOT block murmurs.
    rig.mind.topics.note("The plant on the sill looks dry.", role="user", origin="")
    rig.mind.topics.note("I watered the plant on the sill.", role="assistant", origin="")
    rig.clock.advance(max(1.0, rig.mind._next_self_talk - rig.clock.now() + 1.0))
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "self_talk"
    assert len(rig.speak.calls) == 1

    # Two warm murmurs on the same subject DO suppress the next murmur...
    rig.mind.topics.note("The plant on the sill again.", role="assistant", origin="murmur")
    rig.mind.topics.note("Still staring at the plant on the sill.", role="assistant", origin="murmur")
    rig.clock.advance(max(1.0, rig.mind._next_self_talk - rig.clock.now() + 1.0))
    rig.mind.activity.state = "IDLE"
    before = rig.clock.now()
    trace2 = await rig.mind.tick()
    assert trace2["decided"]["intention"] == "self_talk"
    assert "been over this already" in trace2["acted"]["result"]
    assert len(rig.speak.calls) == 1                  # did not speak again
    # ...and advance _next_self_talk so the next tick does not spin-loop.
    assert rig.mind._next_self_talk > before
    rig.clock.advance(5)
    rig.mind.activity.state = "IDLE"
    trace3 = await rig.mind.tick()
    assert trace3["decided"]["intention"] != "self_talk"


async def test_timer_announcement_is_not_tagged_as_a_murmur(cfg, seeded_vault):
    """Only self_talk passes origin='murmur'; timers stay addressed to you."""
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = True
    rig.mind._last_turn_end = rig.clock.now() - 600
    rig.mind.bus.post("timer", {"id": "t1", "label": "tea"}, source="timers")
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"] == "announce"
    assert rig.speak.calls
    assert rig.speak.calls[-1]["origin"] is None


def test_a_murmur_does_not_name_the_house_room():
    """The cues named the shipped companion's room, so an imported character
    was told to murmur about a lamp and a window seat she doesn't have. Her
    place comes from the situation block the ambient prompt already carries."""
    from yurios.mind.acts import SELF_TALK_CUES
    for cue in SELF_TALK_CUES:
        for fixture in ("rain", "lamp", "plant", "window seat", "this room"):
            assert fixture not in cue.lower(), f"{fixture!r} in {cue!r}"


def test_every_murmur_cue_pins_the_voice_and_the_length():
    """The murmurs were a prop inventory — the plant, the window, the plant —
    every one of them a note about being alone, two of them in the third person
    ("for him"). Each cue now fixes what a murmur may be: one short line, no
    narration, second person (SPEC §15.5)."""
    from yurios.mind.acts import SELF_TALK_CUES
    for cue in SELF_TALK_CUES:
        low = cue.lower()
        assert "twelve words at most" in low
        assert "no narration" in low
        assert "never he or she" in low
    # and they are different kinds of thing, not four phrasings of one
    stems = {cue.split(" Twelve words")[0].lower() for cue in SELF_TALK_CUES}
    assert len(stems) == len(SELF_TALK_CUES)


def test_no_unprompted_cue_prescribes_a_temperament():
    """Every greeting, announcement and reach-out said "short, warm", and the
    cue is what the model obeys over the card — so a reserved or a blunt
    character opened like a greeting card. Length may be fixed; the voice is
    hers (SPEC §8)."""
    from yurios.app.core.assemble import OWN_VOICE
    from yurios.app.routes import greeting
    from yurios.desktop import brain
    from yurios.mind import acts
    from yurios.world import selfies
    spoken = {"timer": acts.ANNOUNCE_CUE, "late timer": acts.LATE_ANNOUNCE_CUE,
              "reach-out": acts.REACH_OUT_CUE,
              "reach-out with a picture": acts.REACH_OUT_WITH_SHOT_CUE,
              "picture ready": selfies.ANNOUNCE_CUE,
              "greeting": greeting.GREET_CUE, "voice greeting": brain.GREET_CUE}
    for name, cue in spoken.items():
        assert OWN_VOICE in cue, f"the {name} cue does not ask for her voice"
    for name, cue in {**spoken, **{f"murmur {i}": c for i, c in
                                   enumerate(acts.SELF_TALK_CUES)}}.items():
        rest = cue.replace(OWN_VOICE, "").lower()
        for word in ("warm", "gentle", "tender", "sweet"):
            assert word not in rest, f"the {name} cue tells her to be {word}"


async def test_goal_work_is_silent_and_journaled(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.goals.add("sort my notes on the rain sounds", kind="maintenance",
                       priority=0.8, provenance="maintenance:dream")
    trace = await rig.mind.tick()
    assert trace["decided"]["intention"].startswith("goal:")
    assert trace["acted"]["what"] == "goal_work"
    assert rig.post.proactive() == []                      # never a message
    day_files = list((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("worked on: sort my notes" in p.read_text() for p in day_files)


async def test_a_journal_line_does_not_wait_on_a_loading_embedder(cfg, seeded_vault):
    """REFLECT runs on the tick's own coroutine, so a synchronous `embed()`
    there would hold the event loop for whatever is left of a cold torch load
    — and a host is one process holding every character's room (SPEC §2.4).
    The day file is still written; only the index row is dropped."""
    rig = make_mind(cfg, seeded_vault)
    store = rig.mind.brain.state.store

    waited = []

    class Loading:
        """What `SentenceTFEmbedder(wait=False)` is until the weights land:
        `embed()` blocks on the load. Counted rather than raised — the index
        write is wrapped in `except Exception`, which would swallow a raise
        and leave the freeze invisible."""
        dim = store.embedder.dim
        ready = False

        def embed(self, texts):
            waited.append(texts)
            return [[0.0] * self.dim for _ in texts]

    store.embedder = Loading()
    rig.mind.goals.add("sort my notes on the rain sounds", kind="maintenance",
                       priority=0.8, provenance="maintenance:dream")
    trace = await rig.mind.tick()

    assert waited == []
    assert trace["acted"]["what"] == "goal_work"
    day_files = list((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("worked on: sort my notes" in p.read_text() for p in day_files)


async def test_budget_is_debited_by_her_own_words(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    before = rig.mind.budget.snapshot()["spent_tokens"]
    await rig.mind._compose("((say one line))")
    assert rig.mind.budget.snapshot()["spent_tokens"] > before


async def test_rest_majority_over_a_quiet_day(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    traces = await run_mind(rig, hours=12)
    rests = [t for t in traces if t["decided"]["intention"] == "REST"]
    assert len(rests) > len(traces) * 0.8


# --- the goal store ----------------------------------------------------------

async def test_goals_roundtrip_and_dedupe(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    g = rig.mind.goals.add("water the plant", kind="maintenance", priority=0.7,
                           commitment="open-minded", provenance="user")
    same = rig.mind.goals.add("water the plant")
    assert same.id == g.id                                 # near-duplicates merge
    await asyncio.to_thread(rig.mind.goals._file.flush)    # written off the loop (§15.4)
    text = (seeded_vault / "goals.md").read_text()
    assert "water the plant" in text and "open-minded" in text
    parsed = rig.mind.goals.get(g.id)
    assert parsed.priority == 0.7 and parsed.commitment == "open-minded"


async def test_reconsider_drops_stale_open_minded_only(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    from yurios.mind.util import iso_of
    past = iso_of(rig.clock.now() - 3600)
    rig.mind.goals.add("share that article", commitment="open-minded", due=past)
    rig.mind.goals.add("birthday reminder", commitment="blind", due=past)
    rig.mind.goals.reconsider()
    states = {g.text: g.state for g in rig.mind.goals.all()}
    assert states["share that article"] == "abandoned"     # impulse, dropped
    assert states["birthday reminder"] == "pending"        # promise, defended


async def test_reconsider_reports_only_what_it_just_let_go_of(cfg, seeded_vault):
    """The return value is what the day rollover journals, so it has to be
    *this* pass's work. Returning every abandoned goal re-announced "let go of:
    X (the moment for it passed)" every morning, forever — including goals you
    had let go of yourself, by hand, hours earlier."""
    rig = make_mind(cfg, seeded_vault)
    from yurios.mind.util import iso_of
    past = iso_of(rig.clock.now() - 3600)
    old = rig.mind.goals.add("last week's idea", commitment="open-minded",
                             due=past)
    rig.mind.goals.set_state(old.id, "abandoned")          # already let go of
    rig.mind.goals.add("share that article", commitment="open-minded", due=past)

    dropped = [g.text for g in rig.mind.goals.reconsider()]
    assert dropped == ["share that article"]

    # …and a second pass with nothing newly stale says nothing at all
    assert rig.mind.goals.reconsider() == []


def test_promise_scan_shapes():
    out = extract_promises("I'll look into VRM springbones tonight.",
                           "also remind me to buy rice")
    texts = [t for t, _ in out]
    assert any("look into VRM springbones" in t for t in texts)
    assert any("buy rice" in t for t in texts)
    provs = [p for _, p in out]
    assert "promise:her-own-words" in provs and "user:remind-me" in provs
    # negations are not promises
    assert extract_promises("I'll never leave.", "") == []


def test_promise_candidates_keep_source_order_across_openers():
    reply = ("I need to be careful because the brief says Wednesday. "
             "Let me check the release calendar. "
             "I need to convert it to Seoul time accurately.")
    candidates = discover_promise_candidates(reply, "when is the release?")
    assert [candidate.text for candidate in candidates] == [
        "be careful because the brief says Wednesday",
        "check the release calendar",
        "convert it to Seoul time accurately",
    ]


def test_promise_candidates_ignore_quoted_examples():
    reply = ('None of the "I\'ll get to it" routine. '
             '“I will read it” is exactly what I said before. '
             "I'll check the real file now.")
    candidates = discover_promise_candidates(reply, "review it")
    assert [candidate.text for candidate in candidates] == [
        "check the real file now"]


def test_promise_review_parser_is_strict():
    valid = review_goal("verify the release calendar")
    decision = parse_promise_review(valid, candidate_count=1)
    assert decision and decision.text == "verify the release calendar"
    assert parse_promise_review('{"goal":null}', candidate_count=1) is None
    with pytest.raises(PromiseReviewError):
        parse_promise_review("The answer is " + valid, candidate_count=1)
    with pytest.raises(PromiseReviewError):
        parse_promise_review(review_goal("bad", candidates=(1,)), candidate_count=1)
    with pytest.raises(PromiseReviewError):
        parse_promise_review('{"goal":null,"extra":true}', candidate_count=1)


def test_an_empty_review_says_it_was_empty():
    """Not "was not JSON": 39 of 85 reviews on one installation came back empty
    because the route would not serve the schema (§2.4), and calling that a
    malformed answer sent every reader to the parser instead of the seam."""
    for silence in ("", "   \n ", "<think>hm</think>"):
        with pytest.raises(PromiseReviewError, match="empty"):
            parse_promise_review(silence, candidate_count=1)
    with pytest.raises(PromiseReviewError, match="not JSON"):
        parse_promise_review("she answered in her own voice instead",
                             candidate_count=1)


def test_promise_review_cannot_copy_an_unrelated_open_goal():
    decision = parse_promise_review(
        review_goal("check this week's economic calendar"), candidate_count=1)
    candidates = [{"text": "be honest because good can mean different things",
                   "source": "I want to be honest because good can mean different things."}]
    assert decision is not None
    assert not promise_decision_grounded(decision, candidates, "explain this framing")


async def test_yuriquant_fragments_become_one_canonical_goal(cfg, seeded_vault):
    utility = ReviewUtility(review_goal(
        "verify the next BTC-moving US economic release and report its exact "
        "date and time in Seoul time", candidates=(0, 1, 2)))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.say(
        "when is the next market event? give me the exact Seoul time",
        reply=("I need to be careful here because my brief mentioned Wednesday. "
               "Let me check the exact dates and times. "
               "I need to convert them to Seoul time accurately."))

    trace = await rig.mind.tick()

    assert trace["acted"]["what"] == "promise_review"
    goals = rig.mind.goals.open_goals()
    assert len(goals) == 1
    assert goals[0].text.startswith("verify the next BTC-moving")
    assert goals[0].state == "pending", "review is the tick's one intention"
    assert goals[0].meta["success"] == "an authoritative answer is reported to the user"
    assert len(goals[0].meta["candidate_sources"]) == 3
    assert utility.review_params[0]["thinking"] is True
    assert utility.review_params[0]["reasoning_effort"] == "low"
    assert utility.review_params[0]["response_format"]["type"] == "json_schema"
    assert "max_tokens" not in utility.review_params[0], \
        "a thinking call takes the configured budget, not a cap of its own"


async def test_promise_review_receives_the_calls_that_actually_ran(
        cfg, seeded_vault):
    utility = ReviewUtility(review_goal("read every goal file"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    outcome = {"tool": "list_notes", "args": {"folder": "goals"},
               "verdict": "ok", "result": '{"count":24,"files":[]}'}
    rig.say("review every goal file",
            reply="I'll read them all. I read every one.",
            tool_outcomes=[outcome])

    await rig.mind.tick()

    payload = json.loads(utility.review_messages[0][-1]["content"])
    assert payload["tool_outcomes"] == [outcome]
    assert "list_notes` proves an index" in utility.review_messages[0][0]["content"]


async def test_a_reviewed_timer_promise_keeps_the_timer_contract(
        cfg, seeded_vault):
    due = 1_800_000_300.0
    utility = ReviewUtility(review_goal(
        "say hi when the five-minute timer fires", kind="reach_out"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    outcome = {
        "tool": "set_timer", "args": {"minutes": 5, "label": "say hi"},
        "verdict": "ok",
        "result": json.dumps({"id": "timer-hi", "label": "say hi",
                              "seconds": 300, "due": due}),
    }
    rig.say("say hi to me in five minutes", reply="Five minutes. I'll find you.",
            tool_outcomes=[outcome])

    await rig.mind.tick()

    goal = rig.mind.goals.open_goals()[0]
    assert goal.meta["timer_id"] == "timer-hi"
    assert goal.due == iso_of(due)


async def test_a_promise_whose_timer_was_cancelled_is_filed_let_go(
        cfg, seeded_vault):
    """§7.5: cancelled before REFLECT got to it — the same turn, or the room's
    button while the review ran — so the promise is not left owed."""
    utility = ReviewUtility(review_goal(
        "say hi when the five-minute timer fires", kind="reach_out"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.mind.timers.add(id="timer-hi", label="say hi", seconds=300)
    rig.mind.timers.cancel("timer-hi")
    outcome = {
        "tool": "set_timer", "args": {"minutes": 5, "label": "say hi"},
        "verdict": "ok",
        "result": json.dumps({"id": "timer-hi", "label": "say hi",
                              "seconds": 300, "due": 1_800_000_300.0}),
    }
    rig.say("say hi to me in five minutes", reply="Five minutes. I'll find you.",
            tool_outcomes=[outcome])

    await rig.mind.tick()

    assert rig.mind.goals.open_goals() == []
    filed = [g for g in rig.mind.goals.all() if g.meta.get("timer_id") == "timer-hi"]
    assert [g.state for g in filed] == ["abandoned"]


async def test_a_review_does_not_refile_what_her_create_goal_just_filed(
        cfg, seeded_vault):
    """Live: "remind me at 9pm to call my mom" got her `create_goal` and then a
    second reach-out from the review, worded differently enough that `echoes`
    kept both — two reminders for one promise."""
    utility = ReviewUtility(review_goal(
        "At 9pm tonight, come find Grant and nudge him toward calling his mom.",
        kind="reach_out"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    outcome = {"tool": "create_goal", "verdict": "ok",
               "args": {"text": "Remind Grant at 9pm (21:00) to call his mom",
                        "kind": "reach_out"},
               "result": '{"status": "created", "id": "g-1"}'}
    rig.say("remind me at 9pm tonight to call my mom",
            reply="Nine o'clock tonight, then. I'll come find you.",
            tool_outcomes=[outcome])

    trace = await rig.mind.tick()

    assert trace["acted"]["what"] == "promise_review"
    assert trace["acted"]["result"].startswith("already kept")
    assert rig.mind.goals.open_goals() == []


async def test_a_review_does_not_turn_a_queued_soul_edit_into_a_task(
        cfg, seeded_vault):
    utility = ReviewUtility(review_goal(
        "Apply the persona edit so Yuri hums quietly when concentrating"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    outcome = {"tool": "propose_edit", "verdict": "ok",
               "args": {"surface": "PERSONA.md", "find": "she never judges",
                        "replace": "she never judges. She hums when concentrating.",
                        "reason": "Grant asked for a quiet hum"},
               "result": '{"status": "proposed", "queued": true}'}
    rig.say("make it part of you that you hum when you concentrate",
            reply="It's proposed — I'll redo it cleanly if it needs it.",
            tool_outcomes=[outcome])

    await rig.mind.tick()

    assert rig.mind.goals.open_goals() == []


def test_a_picture_she_started_this_turn_is_not_a_goal():
    """25 Dec: "Complete the selfie … status started" was filed, and an hour
    later she wrote to them about a picture they already had."""
    from yurios.mind.goals import settled_by_her_hands
    shot = [{"tool": "take_selfie", "verdict": "ok", "args": {"look": "a snowy street"}}]
    assert settled_by_her_hands("Complete the selfie of Yuri on the snowy street", shot)
    assert not settled_by_her_hands("send Grant another selfie tomorrow", shot)
    assert not settled_by_her_hands("write a poem about the photo", shot)
    assert not settled_by_her_hands("Complete the selfie", [{**shot[0], "verdict": "error"}])


def test_settled_by_her_hands_needs_the_same_commitment():
    from yurios.mind.goals import settled_by_her_hands
    filed = [{"tool": "create_goal", "verdict": "ok",
              "args": {"text": "Remind Grant at 9pm to call his mom"}}]
    assert settled_by_her_hands("nudge Grant toward calling his mom at 9", filed)
    assert not settled_by_her_hands("tell Grant how the interview notes read", filed)
    assert not settled_by_her_hands(
        "nudge Grant toward calling his mom at 9", [{**filed[0], "verdict": "error"}])
    proposed = [{"tool": "propose_edit", "verdict": "ok",
                 "args": {"surface": "PERSONA.md", "reason": "a quiet hum"}}]
    assert not settled_by_her_hands("look up train times to Osaka for Grant", proposed)
    # a promise that only shares words with the edit's text is not about the edit
    persona = [{"tool": "propose_edit", "verdict": "ok",
                "args": {"surface": "PERSONA.md", "reason": "she reads at night",
                         "replace": "She loves reading poetry late at night."}}]
    assert not settled_by_her_hands("read Grant some poetry tonight", persona)
    assert settled_by_her_hands("apply the persona edit about poetry", persona)


async def test_promise_reviews_are_fifo_and_survive_restart(cfg, seeded_vault):
    utility = ReviewUtility(
        review_goal("check the first source"),
        review_goal("check the second source"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.say("first", reply="I'll check the first source.")
    second_outcome = {"tool": "web_search", "args": {"query": "second"},
                      "verdict": "ok", "result": '{"results":[]}'}
    rig.say("second", reply="I'll check the second source.",
            tool_outcomes=[second_outcome])

    await rig.mind.tick()
    assert [goal.text for goal in rig.mind.goals.open_goals()] == [
        "check the first source"]
    assert len(rig.mind.promise_reviews) == 1

    restarted = make_mind(cfg, seeded_vault, clock=rig.clock, utility=utility)
    assert len(restarted.mind.promise_reviews) == 1
    assert restarted.mind.promise_reviews[0]["tool_outcomes"] == [second_outcome]
    await restarted.mind.tick()
    assert [goal.text for goal in restarted.mind.goals.open_goals()] == [
        "check the first source", "check the second source"]
    payload = json.loads(utility.review_messages[-1][-1]["content"])
    # the stored outcome is whole; the copy a model reads is labelled (§7.4)
    (shown,) = payload["tool_outcomes"]
    assert shown == {**second_outcome, "result": frame_untrusted(
        "tool web_search", second_outcome["result"])}


async def test_invalid_review_rotates_without_blocking_later_turns(cfg, seeded_vault):
    utility = ReviewUtility("not json", review_goal("check the second source"))
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.say("first", reply="I'll check the first source.")
    rig.say("second", reply="I'll check the second source.")

    first = await rig.mind.tick()
    assert first["acted"]["result"] == "invalid review retained for retry"
    assert rig.mind.promise_reviews[0]["user_text"] == "second"
    assert rig.mind.promise_reviews[1]["attempts"] == 1

    await rig.mind.tick()
    assert [goal.text for goal in rig.mind.goals.open_goals()] == [
        "check the second source"]
    assert len(rig.mind.promise_reviews) == 1


async def test_invalid_single_review_backs_off_before_calling_again(cfg, seeded_vault):
    utility = ReviewUtility("not json")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.say("first", reply="I'll check the source.")

    await rig.mind.tick()
    retry_at = rig.mind.promise_reviews[0]["retry_at"]
    await rig.mind.tick()

    assert utility.review_calls == 1
    assert retry_at == rig.clock.now() + 30


async def test_no_utility_uses_only_the_strict_fallback(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.mind.brain.state.utility = None
    rig.say("market", reply="I want to be honest with you. I'll verify the date.")

    await rig.mind.tick()

    assert [goal.text for goal in rig.mind.goals.open_goals()] == ["verify the date"]
    assert rig.mind.promise_reviews == []


def test_a_promise_is_split_into_work_and_news():
    """Which half decides everything downstream: a `task` gets a working step
    and may reach for a hand, a `reach_out` gets Gate 2 and a message. Filed as
    one kind, the other never happens."""
    def kind(reply, msg=""):
        text, prov = extract_promises(reply, msg)[0]
        return promise_kind(text, prov)

    for reply in ("I'll look into those for you.",
                  "Let me find out how they differ.",
                  "I'll write that down.",
                  "I want to think about it properly first.",
                  "I'll ask around about it."):
        assert kind(reply) == "task", reply
    for reply in ("I'll let you know once I've read it.",
                  "I'll tell you what I find.",
                  "I'll get back to you on that.",
                  "I'll remind you about the dentist.",
                  "I'll keep you posted.",
                  "I'll try to let you know before then."):
        assert kind(reply) == "reach_out", reply

    # the verb she leads with is the promise; what follows it is when
    assert kind("I'll read it and let you know.") == "task"
    assert kind("I'll let you know once I've read it.") == "reach_out"
    # an explicit ask is a reach_out however it is phrased — being told is the
    # whole of what was asked for, and doing it quietly is doing the opposite
    assert kind("", "remind me to look into the boiler") == "reach_out"


async def test_what_she_read_reaches_the_next_prompt(cfg, seeded_vault):
    """§20.2 end to end: a compiled note reaches the prompt; its raw source
    remains available on the shelf without contributing a prompt chunk."""
    rig = make_mind(cfg, seeded_vault)
    ref = seeded_vault / "knowledge" / "reference"
    ref.mkdir(parents=True, exist_ok=True)
    (ref / "web-sencha.md").write_text(
        "# Sencha\n\nSource: https://example.invalid/sencha\n\n"
        "RAW SOURCE: Sencha is steamed rather than pan-fired.\n")
    (ref / "research-sencha.md").write_text(
        "# Sencha\n\nSencha is steamed rather than pan-fired "
        "(https://example.invalid/sencha).\n")
    await rig.mind.tick()                               # SENSE → ingest

    _soul, prompt = await rig.mind.brain._assemble(
        "s1", "how is sencha made?", window=[], lore=[])
    assert "WHAT YOU'VE READ" in prompt.system
    read_block = prompt.system.split("## WHAT YOU'VE READ", 1)[1].split("\n## ", 1)[0]
    assert "steamed rather than pan-fired" in read_block
    assert "research-sencha.md (chars" in read_block
    assert "web-sencha.md" not in read_block
    assert "RAW SOURCE" not in read_block


async def test_a_turn_survives_a_broken_shelf(cfg, seeded_vault):
    """Retrieval is an enhancement, never a dependency: an index that can't be
    searched costs the block, not the reply."""
    rig = make_mind(cfg, seeded_vault)

    class Broken:
        async def asearch(self, *a, **kw):
            raise RuntimeError("index is half-written")

    rig.mind.brain.set_knowledge(Broken())
    _soul, prompt = await rig.mind.brain._assemble("s1", "hello", window=[], lore=[])
    assert "WHAT YOU'VE READ" not in prompt.system
    assert "PERSONA BACKBONE" in prompt.system          # the turn still happened


# ---- the camera's door, from this side (§7.6) -------------------------------
# Her turns wait for a parked render to give the GPU back. So must the loop's
# own model calls: the DREAM selfie job starts a render and then asks the model
# about the next day, and that request used to JIT-load the whole chat model
# back onto the card the render was still filling. Two of four dreamt selfies
# died of OOM on a night whose logs said the parking worked — because it had.

async def test_an_off_turn_model_call_waits_for_a_parked_render(cfg, seeded_vault):
    import asyncio

    rig = make_mind(cfg, seeded_vault)
    gate = rig.mind.park_gate
    gate.bind(asyncio.get_running_loop())
    gate.close()                                    # a selfie has the card
    call = asyncio.create_task(rig.mind._utility(
        [{"role": "user", "content": "which moment wants a picture?"}]))
    await asyncio.sleep(0)
    assert not call.done()                          # queued at the door
    gate.open()
    assert await asyncio.wait_for(call, 1)          # and answered after it


async def test_a_park_starting_now_waits_for_the_call_already_running(
        cfg, seeded_vault):
    """The mirror case: don't pull the weights out from under a live job."""
    import asyncio

    rig = make_mind(cfg, seeded_vault)
    gate = rig.mind.park_gate
    gate.bind(asyncio.get_running_loop())
    started, release = asyncio.Event(), asyncio.Event()

    class SlowUtility:
        async def complete(self, messages, **kw):
            started.set()
            await release.wait()
            return "a picture of the rain"

    rig.mind.brain.state.utility = SlowUtility()
    call = asyncio.create_task(rig.mind._utility([{"role": "user", "content": "?"}]))
    await asyncio.wait_for(started.wait(), 1)
    quiet = asyncio.create_task(gate.wait_idle(timeout_s=5))
    await asyncio.sleep(0)
    assert not quiet.done()                         # the park holds off
    release.set()
    await asyncio.wait_for(call, 1)
    assert await asyncio.wait_for(quiet, 1) is True


# ---- what a job asks for reaches the model (§21.2) --------------------------
# `_utility` is the one seam between every DREAM job and the provider, and it
# used to take `soul` and nothing else. A seam that accepts no parameters does
# not ignore them, it *rejects* them: the research loop asking a round for
# `thinking=False` raised TypeError inside `ctx.ask` and failed the job every
# night, and no test saw it because the job tests hand `ScriptedModel.complete`
# in as the seam and never go through this method at all.

async def test_a_jobs_call_parameters_reach_the_provider(cfg, seeded_vault):
    """`thinking`, `reasoning_effort`, `max_tokens`, `timeout` — the provider's
    knobs, passed through untouched. Nothing here reads them, which is the
    point: what a job turns is the provider's knob, and this seam's job is to
    not be in the way of it."""
    rig = make_mind(cfg, seeded_vault)
    seen: list[dict] = []

    class Recording:
        async def complete(self, messages, **params):
            seen.append(params)
            return "the brief"

    rig.mind.brain.state.utility = Recording()
    await rig.mind._utility([{"role": "user", "content": "which page next?"}],
                            thinking=False, max_tokens=600,
                            reasoning_effort="low", timeout=3600)
    assert seen == [{"thinking": False, "max_tokens": 600,
                     "reasoning_effort": "low", "timeout": 3600}]


async def test_the_soul_switch_is_this_seams_knob_and_not_the_providers(
        cfg, seeded_vault):
    """`soul` decides what goes in the messages here; a provider handed it as a
    completion parameter would send it to the server, and a server that rejects
    an unknown parameter fails the whole call."""
    rig = make_mind(cfg, seeded_vault)
    seen: list[dict] = []

    class Recording:
        async def complete(self, messages, **params):
            seen.append(params)
            return "as herself"

    rig.mind.brain.state.utility = Recording()
    await rig.mind._utility([{"role": "system", "content": "think"}], soul=True)
    assert seen == [{}]


async def test_a_restart_does_not_leave_her_deaf_to_the_next_signals(
        cfg, seeded_vault):
    """`bus_offset` is persisted; the queue it indexes is not.

    Found live: she was restarted mid-session, and the first three signals of
    the new process — a turn, its commit, and the approval of her own self-edit
    — went straight past her, because the offset she woke up with already
    pointed beyond the end of an empty queue.
    """
    rig = make_mind(cfg, seeded_vault)
    rig.mind.bus.post("user_message", {"text": "hello?"}, source="web")
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    rig.mind._persist()
    assert rig.mind.offset == 2

    fresh = make_mind(cfg, seeded_vault)          # same vault, new bus
    fresh.mind.bus.post("user_message", {"text": "still here"}, source="web")
    trace = await fresh.mind.tick()
    assert [s["type"] for s in trace["sensed"]] == ["user_message"]
    assert fresh.mind.offset == 1


async def test_a_restart_does_not_skip_signals_short_of_the_old_offset(
        cfg, seeded_vault):
    """The half the end-of-queue check could not see: an offset of 2 restored
    onto a boot that has already posted two signals points at a queue that
    looks caught up, and both go past her unread. A timer that landed at boot
    was one of them (§7.5)."""
    rig = make_mind(cfg, seeded_vault)
    rig.mind.bus.post("user_message", {"text": "hello?"}, source="web")
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    rig.mind._persist()

    fresh = make_mind(cfg, seeded_vault)          # same vault, new bus
    fresh.mind.bus.post("timer", {"id": "t1", "label": "tea"}, source="host")
    fresh.mind.bus.post("user_message", {"text": "still here"}, source="web")
    trace = await fresh.mind.tick()
    assert [s["type"] for s in trace["sensed"]] == ["timer", "user_message"]


async def test_a_loop_switched_off_and_on_does_not_re_read_the_queue(
        cfg, seeded_vault):
    """The other half of the restore: the same bus, a rebuilt mind. Here the
    offset is the only thing standing between her and every signal of the
    session arriving a second time."""
    rig = make_mind(cfg, seeded_vault)
    rig.mind.bus.post("user_message", {"text": "hello?"}, source="web")
    await rig.mind.tick()
    rig.mind._persist()

    rebuilt = make_mind(cfg, seeded_vault, bus=rig.mind.bus)   # live queue
    trace = await rebuilt.mind.tick()
    assert trace["sensed"] == [], "already read once is already read"


async def test_a_tick_acks_what_it_sensed_and_keeps_nothing_behind_it(
        cfg, seeded_vault):
    """SPEC §16.4 — the queue holds what is unread. A daemon up for months
    used to hold every turn it ever heard, because nothing released it."""
    rig = make_mind(cfg, seeded_vault)
    rig.mind.bus.post("user_message", {"text": "hello?"}, source="web")
    rig.mind.bus.post("user_present", {}, source="frontend")
    await rig.mind.tick()
    assert rig.mind.offset == 2 and len(rig.mind.bus) == 2
    assert rig.mind.bus._signals == []


# ---- a composed line is drawn like a reply (SPEC §18.3) ------------------

async def test_a_composed_line_loses_its_tags_wherever_they_fall(cfg, seeded_vault):
    """Verbatim, 24 Sep 02:31: only a *leading* tag was ever taken off."""
    from .conftest import CannedChat
    rig = make_mind(cfg, seeded_vault, chat=CannedChat(
        "[shy] It's done. [tender] The frame I wrote for you — *quietly* I took it."))
    line = await rig.mind._compose("((the timer finished))")
    assert "[" not in line
    assert line.startswith("It's done.") and "The frame I wrote for you" in line
    assert "*quietly*" in line, "narration is part of what she wrote on the page"
