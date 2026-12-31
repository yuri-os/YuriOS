"""The split brain, closed, and the goal lifecycle that follows from it.

Phase 1 of the autonomy work is one claim: the talking-self and the
intending-self are the same person. Phase 2 is what that person can then
actually do — work a goal across ticks instead of writing one paragraph about
it and marking it done. Both are asserted here against the real MindLoop on a
VirtualClock, because "she does things while you're gone" is a behaviour over
hours and nothing shorter can check it.
"""
from __future__ import annotations

import asyncio
import json
import threading

import pytest

from yurios.app.core.assemble import assemble
from yurios.app.core.soul import Soul

from .conftest import ScriptedChat, ScriptedUtility, collect, make_mind, run_mind


async def test_undated_reach_out_progresses_with_persistent_decision_history(cfg, seeded_vault):
    # a threshold that holds it: the subject is the history of holds
    cfg = cfg.model_copy(update={"dream_enabled": False,
                                 "mind_interrupt_threshold": 0.75})
    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("share an unspoken wish", kind="reach_out",
                              priority=0.7)
    for _ in range(8):
        await rig.mind.tick()
        rig.clock.advance(3600)
    saved = rig.mind.goals.get(goal.id)
    assert len(saved.meta["decisions"]) == 6
    assert all("SILENT" in line and "below threshold" in line
               for line in saved.meta["decisions"])
    assert rig.post.proactive() == []

    restarted = make_mind(cfg, seeded_vault, clock=rig.clock)
    restored = restarted.mind.goals.get(goal.id)
    context = await restarted.mind._goal_context(restored)
    assert "RECENT DECISIONS ON THIS GOAL" in context
    assert all(line in context for line in saved.meta["decisions"])
    assert "has not been delivered" in context
    # Tuesday 15:00: 30 hours old, no invented deadline and no threshold change.
    restarted.clock.advance(22 * 3600)
    for _ in range(3):     # the suspend-gap observation may take the first tick
        await restarted.mind.tick()
    assert restarted.mind.goals.get(goal.id).state == "done"
    assert len(restarted.post.proactive()) == 1
    assert restarted.mind.interrupts["count"] == 1
    assert len(restarted.mind.goals.get(goal.id).meta["decisions"]) == 6


async def test_dated_reach_out_does_not_earn_waiting_credit(cfg, seeded_vault):
    from yurios.mind import acts
    from yurios.mind.util import iso_of

    rig = make_mind(cfg.model_copy(update={"mind_interrupt_threshold": 0.75}),
                    seeded_vault)
    goal = rig.mind.goals.add("ask about the interview afterwards", kind="reach_out",
                              priority=0.7, due=iso_of(rig.clock.now() + 120 * 3600))
    rig.clock.advance(48 * 3600)
    _, interrupt, _ = await acts.reach_out(rig.mind, goal)
    assert interrupt["outcome"] == "SILENT"
    assert interrupt["factors"]["waiting_credit"] == 0


async def test_a_shelf_life_is_not_an_appointment(cfg, seeded_vault):
    # A reach-out she filed carries a three-day expiry, not a date anyone set.
    # Read as a deadline it earned no waiting credit and sat at 0.2 time
    # sensitivity, under the threshold for all but its last six hours (§18.2).
    from yurios.mind import acts
    from yurios.mind.goals import MUSE_GOAL
    from yurios.mind.util import iso_of

    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("send him the picture by the window", kind="reach_out",
                              priority=0.68, due=iso_of(rig.clock.now() + 72 * 3600),
                              commitment="open-minded",
                              provenance=MUSE_GOAL + "2026-10-03")
    assert not goal.dated
    rig.clock.advance(12 * 3600)
    _, interrupt, _ = await acts.reach_out(rig.mind, goal)
    assert interrupt["factors"]["waiting_credit"] == 0.1
    rig.clock.advance(56 * 3600)          # inside its last six hours
    _, interrupt, _ = await acts.reach_out(rig.mind, goal)
    assert interrupt["factors"]["time_sensitivity"] == 0.2


# --- the conversational prompt knows what she is already working on ------------

def _soul() -> Soul:
    return Soul(name="Yuri", voice_law="Speak plainly.", backbone="A person.",
                personality="warm", scenario="A room.", examples="",
                hard_limits="", card_version="test", return_greetings=[])


def test_assemble_carries_her_open_goals():
    prompt = assemble(_soul(), user_md="They are called Sam.", summary="",
                      memories=[], lore=[], window=[], user_msg="hey",
                      goals=["ask how the interview went",
                             "read the paddleboard thing (waiting)"])
    assert "WHAT YOU'RE WORKING ON" in prompt.system
    assert "ask how the interview went" in prompt.system
    assert "List status: COMPLETE" in prompt.system
    assert "still open" in prompt.system
    assert "working notes" in prompt.system
    # the state is in the line, because "waiting" and "not started" are
    # different things to bring up
    assert "(waiting)" in prompt.system
    assert prompt.dropped_goals == 0


def test_a_capped_goal_snapshot_says_it_is_partial():
    prompt = assemble(_soul(), user_md="They are called Sam.", summary="",
                      memories=[], lore=[], window=[], user_msg="review these",
                      goals=["newer goal", "newest goal"], goals_complete=False)
    assert "List status: PARTIAL" in prompt.system
    assert "Do not present this as a complete review" in prompt.system


def test_goal_review_repeats_the_standing_list_after_a_misleading_window():
    old_bad_review = {
        "role": "assistant",
        "content": "I reviewed every file under workspace/goals. I'll do that again.",
    }
    prompt = assemble(
        _soul(), user_md="They are called Sam.", summary="", memories=[], lore=[],
        window=[old_bad_review], user_msg="Review your goals again",
        goals=["send the promised frame (waiting)",
               "write the bold concept (waiting)"], goals_complete=True)

    final = prompt.messages[-1]["content"]
    assert "goal status, read after conversation history" in final
    assert "COMPLETE list of open goals" in final
    assert "Do not call list_notes or read_note" in final
    assert "send the promised frame (waiting)" in final
    assert "write the bold concept (waiting)" in final
    assert prompt.messages[-2] == old_bad_review


def test_a_goal_file_request_is_not_rewritten_as_a_status_review():
    prompt = assemble(
        _soul(), user_md="", summary="", memories=[], lore=[], window=[],
        user_msg="Read my goal file", goals=["one open goal"])
    assert "goal status, read after conversation history" not in \
        prompt.messages[-1]["content"]


def test_a_goal_completion_request_is_not_rewritten_as_a_status_review():
    prompt = assemble(
        _soul(), user_md="", summary="", memories=[], lore=[], window=[],
        user_msg="Why don’t you complete one of your open goals right now?",
        goals=["[g-123] send the promised frame (waiting)"])

    assert "goal status, read after conversation history" not in \
        prompt.messages[-1]["content"]


def test_a_goal_completion_status_question_uses_the_authoritative_list():
    prompt = assemble(
        _soul(), user_md="", summary="", memories=[], lore=[], window=[],
        user_msg="Have you completed those two goals?",
        goals=["[g-123] send the promised frame (waiting)"])

    assert "goal status, read after conversation history" in \
        prompt.messages[-1]["content"]


def test_goal_mutation_is_distinct_from_goal_creation_history():
    from yurios.app.core.assemble import is_goal_mutation_request

    assert is_goal_mutation_request("List my goals and add a goal to call Sam")
    assert is_goal_mutation_request("Set a new goal for making coffee")
    assert not is_goal_mutation_request("Did you create a goal for making coffee?")


def test_goal_creation_correction_follows_misleading_history():
    prompt = assemble(
        _soul(), user_md="", summary="", memories=[], lore=[],
        window=[{"role": "assistant",
                 "content": "I made goals by writing workspace notes."}],
        user_msg="Set a goal for making coffee",
        goal_creation_available=True)

    final = prompt.messages[-1]["content"]
    assert "goal creation, read after conversation history" in final
    assert "Call create_goal" in final
    assert "Do not substitute write_note" in final


def test_goal_status_and_hard_limits_both_survive_after_history():
    soul = _soul()
    soul.hard_limits = "- Stay in character."
    prompt = assemble(
        soul, user_md="", summary="", memories=[], lore=[], window=[],
        user_msg="Review your goals", goals=["one waiting goal"])

    final = prompt.messages[-1]["content"]
    assert "goal status, read after conversation history" in final
    assert "system note — hard limits, read last" in final
    assert final.index("goal status") < final.index("hard limits")


def test_goals_are_dropped_before_user_md_on_overflow():
    """The §7.2 ladder, extended: goals are a luxury; USER.md never is."""
    prompt = assemble(_soul(), user_md="They are called Sam.", summary="",
                      memories=[], lore=[], window=[], user_msg="hey",
                      goals=[f"a standing goal number {i}" for i in range(80)],
                      system_budget_tokens=180)
    assert prompt.dropped_goals > 0
    assert "They are called Sam." in prompt.system, "USER.md is never dropped"
    assert "THE HONESTY CONSTRAINT" in prompt.system


async def test_the_prompt_she_talks_through_carries_the_goal_store(cfg, seeded_vault):
    """End to end on the real brain: a goal in `goals.md` reaches the system
    block of the very next turn she assembles."""
    rig = make_mind(cfg, seeded_vault)
    rig.mind.goals.add("find out what happened with the landlord",
                       kind="task", provenance="promise:her-own-words")
    session = rig.mind.brain.resolve_session(None)
    _soul_, prompt = await rig.mind.brain._assemble(session, "hi", window=[], lore=[])
    system = prompt.messages[0]["content"]
    assert "WHAT YOU'RE WORKING ON" in system
    assert "find out what happened with the landlord" in system


async def test_goals_in_prompt_cap_marks_the_snapshot_partial(cfg, seeded_vault):
    cfg = cfg.model_copy(update={"goals_in_prompt": 1})
    rig = make_mind(cfg, seeded_vault)
    rig.mind.goals.add("the older open goal", kind="task")
    rig.mind.goals.add("the newest open goal", kind="task")
    session = rig.mind.brain.resolve_session(None)

    _soul_, prompt = await rig.mind.brain._assemble(session, "review your goals",
                                               window=[], lore=[])

    system = prompt.messages[0]["content"]
    assert "the newest open goal" in system
    assert "the older open goal" not in system
    assert "List status: PARTIAL" in system


async def test_open_goal_ids_reach_the_conversational_prompt(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("send the promised picture", kind="task")
    session = rig.mind.brain.resolve_session(None)

    _soul_, prompt = await rig.mind.brain._assemble(
        session, "finish one of your goals", window=[], lore=[])

    assert f"[{goal.id}] send the promised picture" in prompt.messages[0]["content"]


async def test_goal_completion_action_keeps_the_conversational_tools(
        cfg, seeded_vault):
    from yurios.world.tools.fakes import FakeToolRunner

    chat = ScriptedChat([["I will do it now."]])
    rig = make_mind(cfg, seeded_vault, chat=chat, tools=FakeToolRunner())
    rig.mind.goals.add("send the promised picture", kind="task")
    session = rig.mind.brain.resolve_session(None)

    await collect(rig.mind.brain.stream_reply(
        session, "Why don’t you complete one of your open goals right now?"))

    assert "## TOOLS" in chat.calls[0][0]["content"]
    assert "goal status, read after conversation history" not in \
        chat.calls[0][-1]["content"]


async def test_a_mixed_goal_status_and_creation_request_keeps_tools(
        cfg, seeded_vault):
    from yurios.world.tools.fakes import FakeToolRunner

    chat = ScriptedChat([["I can list them and add that."]])
    rig = make_mind(cfg, seeded_vault, chat=chat, tools=FakeToolRunner())
    rig.mind.goals.add("one existing goal")
    session = rig.mind.brain.resolve_session(None)

    await collect(rig.mind.brain.stream_reply(
        session, "List my goals and add a goal to call Sam"))

    assert "## TOOLS" in chat.calls[0][0]["content"]
    assert "goal status, read after conversation history" in \
        chat.calls[0][-1]["content"]
    assert "goal creation, read after conversation history" in \
        chat.calls[0][-1]["content"]


# --- the promise scan, in the register she actually promises in ----------------

async def test_a_soft_offer_is_a_promise_too(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.say("do you know what a springbone is?",
            reply="Let me look that up properly tonight.")
    await rig.mind.tick()
    assert any("look that up" in g.text for g in rig.mind.goals.open_goals())


async def test_an_offer_waiting_on_an_answer_is_not_a_promise(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.say("the landlord thing",
            reply="I can read up on tenancy law, if you want.")
    await rig.mind.tick()
    assert not [g for g in rig.mind.goals.open_goals()
                if "tenancy" in g.text]


# --- the bootstrap handoff (SPEC §9.8) ------------------------------------------

async def test_bootstrap_retirement_files_one_standing_goal(cfg, seeded_vault):
    """`BOOTSTRAP.md` says the runtime should be left holding one standing
    reach-out. It was prose; now it is a goal."""
    soul = seeded_vault / "soul"
    (soul / "onboarded").mkdir(parents=True, exist_ok=True)
    (soul / "BOOTSTRAP.md").rename(soul / "onboarded" / "BOOTSTRAP.done.md")
    (soul / "USER.md").write_text(
        "# User model\n\n## Ongoing\n\n- Waiting to hear about a job interview.\n")

    rig = make_mind(cfg, seeded_vault)
    await rig.mind.tick()
    filed = [g for g in rig.mind.goals.all()
             if g.provenance == "bootstrap:first-session"]
    assert len(filed) == 1
    assert filed[0].kind == "reach_out"
    assert "job interview" in filed[0].text

    # …once. A day of ticking does not file it again.
    for _ in range(5):
        rig.clock.advance(3600)
        await rig.mind.tick()
    assert len([g for g in rig.mind.goals.all()
                if g.provenance == "bootstrap:first-session"]) == 1


async def test_no_bootstrap_no_handoff(cfg, seeded_vault):
    """A vault that never had one (an imported card) files nothing, and stops
    looking rather than checking the same absent file forever."""
    (seeded_vault / "soul" / "BOOTSTRAP.md").unlink()
    rig = make_mind(cfg, seeded_vault)
    await rig.mind.tick()
    assert not [g for g in rig.mind.goals.all()
                if g.provenance == "bootstrap:first-session"]
    assert rig.mind.bootstrapped_on


# --- the lifecycle (SPEC §22) ---------------------------------------------------

async def test_a_goal_stays_active_across_ticks_and_reads_its_own_desk(
        cfg, seeded_vault):
    utility = ScriptedUtility(
        "think the tiles come off with a heat gun, not a chisel.",
        "think and the grout needs replacing after.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    goal = rig.mind.goals.add("work out how to take the bathroom tiles off",
                              kind="task", priority=0.9)
    events = rig.mind.hub.subscribe()

    await rig.mind.tick()
    after_one = rig.mind.goals.get(goal.id)
    assert after_one.state == "active", "one step is not the whole goal"
    assert after_one.steps == 1
    # the working note went to her desk, not only the journal
    desk = rig.mind.workspace.read(f"goals/{goal.id}.md", default="")
    assert "heat gun" in desk
    published = []
    while not events.empty():
        published.append(events.get_nowait())
    rig.mind.hub.unsubscribe(events)
    assert {"type": "workspace", "action": "append",
            "path": f"goals/{goal.id}.md"} in published

    # the next step reads it back — which is the whole point of the desk
    rig.clock.advance(rig.mind.cfg.mind_consider_cooldown_s + 60)
    await rig.mind.tick()
    context = utility.calls[-1][-1]["content"]
    assert "heat gun" in context
    assert "WHAT YOU HAVE ALREADY WORKED OUT ON THIS" in context


async def test_goal_work_gets_the_same_context_as_conversation(cfg, seeded_vault):
    """She was measurably dumber alone than she is talking to you. The private
    step now carries the desk, the skills, the situation and the facts."""
    utility = ScriptedUtility("think noted.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.mind.workspace.write("notes/paddleboards.md", "the wide one is stabler")
    rig.mind.goals.add("pick a paddleboard", kind="task", priority=0.9)
    await rig.mind.tick()

    context = utility.calls[-1][-1]["content"]
    for block in ("THE GOAL", "ABOUT IT", "THE SITUATION RIGHT NOW", "YOUR DESK"):
        assert block in context, f"{block} missing from the private prompt"
    assert "notes/paddleboards.md" in context


@pytest.mark.parametrize("present", [False, True])
async def test_goal_file_availability_comes_from_disk_not_step_count(
        cfg, seeded_vault, present):
    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("study the image model", kind="task")
    # A resumed goal can have lost its file; a new one can already have an
    # empty file. Neither step count nor nonempty text proves existence.
    rig.mind.goals.update(goal.id, meta={"steps": 3 if not present else 0})
    path = f"goals/{goal.id}.md"
    if present:
        rig.mind.workspace.write(path, "")
    context = await rig.mind._goal_context(rig.mind.goals.get(goal.id))
    if present:
        assert f"its desk file: {path} — exists;" in context
        assert "no progress file exists yet" not in context
        assert rig.mind.workspace.read(path) == ""
    else:
        assert f"its desk file: {path} — no progress file exists yet" in context
        assert "do not read it; this step's conclusion will create it" in context
        assert not rig.mind.workspace.exists(path), "context created a placeholder"


@pytest.mark.parametrize("latest", [None, "2026-07-01", "today"])
async def test_goal_context_names_the_diary_that_actually_exists(
        cfg, seeded_vault, latest):
    from yurios.mind.util import day_of

    rig = make_mind(cfg, seeded_vault)
    today = day_of(rig.clock.now())
    if latest == "today":
        latest = today
    if latest:
        rig.mind.workspace.write(f"diary/{latest}.md", "private diary contents")
        # A later write of an older entry or a README must not win by mtime
        # or lexicographic order across nondated files.
        rig.mind.workspace.write("diary/2026-06-01.md", "older entry")
    rig.mind.workspace.write("diary/README.md", "instructions")
    goal = rig.mind.goals.add("study the image model", kind="task")
    context = await rig.mind._goal_context(goal)
    assert "DREAM writes diary entries for finished days" in context
    assert "today's date does not mean today's entry exists" in context
    assert "private diary contents" not in context
    if latest:
        assert f"Latest diary: diary/{latest}.md." in context
    else:
        assert "No dated diary entry exists on your desk." in context
    if latest != today:
        assert f"diary/{today}.md" not in context
        assert not rig.mind.workspace.exists(f"diary/{today}.md")


async def test_goal_work_is_handed_the_plan_she_filed_it_with(cfg, seeded_vault):
    """Strategy asks for a first step, the evidence and an observable finish,
    and files them on the goal — a step given only the title reconsiders the
    objective from scratch instead of doing what she had decided to do first."""
    utility = ScriptedUtility("think noted.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.mind.goals.add(
        "work out which tide app to recommend", kind="task", priority=0.9,
        provenance="strategy:2026-07-01",
        meta={"rationale": "they keep checking the tides by hand",
              "evidence": "asked about low tide twice this week",
              "first_action": "compare the two apps they named on one note",
              "success": "a note naming one app and why",
              "capability": "desk"})
    await rig.mind.tick()

    context = utility.calls[-1][-1]["content"]
    assert "YOUR PLAN FOR THIS" in context
    for said in ("checking the tides by hand", "low tide twice",
                 "compare the two apps", "naming one app and why"):
        assert said in context, f"{said!r} never reached the step"


async def test_a_goal_filed_without_a_plan_is_not_shown_an_empty_one(
        cfg, seeded_vault):
    """A plain goal gets no heading, and a field that only restates the goal's
    own text is not a plan — it is the title printed twice."""
    utility = ScriptedUtility("think noted.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    rig.mind.goals.add("pick a paddleboard", kind="task", priority=0.9,
                       meta={"first_action": "Pick a  paddleboard",
                             "rationale": ""})
    await rig.mind.tick()

    assert "YOUR PLAN FOR THIS" not in utility.calls[-1][-1]["content"]


async def test_the_horizon_parks_a_goal_instead_of_looping_forever(
        cfg, seeded_vault):
    cfg = cfg.model_copy(update={"mind_goal_max_steps": 2})
    utility = ScriptedUtility("think one.", "think two.", "think three.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    goal = rig.mind.goals.add("think about the shed", kind="task", priority=0.9)

    for _ in range(3):
        await rig.mind.tick()
        rig.clock.advance(rig.mind.cfg.mind_consider_cooldown_s + 60)

    parked = rig.mind.goals.get(goal.id)
    assert parked.state == "waiting", "the step budget has to end somewhere"
    assert parked.steps == 2
    assert goal.id in rig.mind.wakeups, "…and it must be woken again, not lost"


async def test_a_goal_can_say_it_is_finished(cfg, seeded_vault):
    utility = ScriptedUtility("think it's the heat gun. goal complete.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    goal = rig.mind.goals.add("work out the tiles", kind="task", priority=0.9)
    await rig.mind.tick()
    assert rig.mind.goals.get(goal.id).state == "done"


async def test_open_minded_stale_goals_still_abandon_on_a_suspend_gap(
        cfg, seeded_vault):
    """The Phase 2 lifecycle must not have cost the §22.2 behaviour that
    already worked."""
    rig = make_mind(cfg, seeded_vault)
    from yurios.mind.util import iso_of
    goal = rig.mind.goals.add(
        "mention the weather", kind="task", commitment="open-minded",
        due=iso_of(rig.clock.now() + 60))
    rig.clock.advance(10 * 3600)
    await rig.mind.tick()
    assert rig.mind.goals.get(goal.id).state == "abandoned"


async def test_reconsider_runs_on_the_day_rollover_not_only_after_a_sleep(
        cfg, seeded_vault):
    """It used to run on `suspend_gap` alone — i.e. only when the machine had
    slept two hours — so a goal that went stale while she was awake was
    defended by a strategy nobody ever asked."""
    rig = make_mind(cfg, seeded_vault)
    await rig.mind.tick()                       # today's rollover happens here
    from yurios.mind.util import iso_of
    goal = rig.mind.goals.add(
        "catch the post", kind="task", commitment="open-minded",
        due=iso_of(rig.clock.now() + 3600))

    # tick across local midnight in steps too small to be a suspend gap
    for _ in range(40):
        rig.clock.advance(1800)
        await rig.mind.tick()
        if rig.mind.goals.get(goal.id).state == "abandoned":
            break
    assert rig.mind.goals.get(goal.id).state == "abandoned"


# --- maintenance provenance (SPEC §22) -------------------------------------------

async def test_a_shelf_goal_left_standing_a_day_does_the_reading_itself(
        cfg, seeded_vault):
    """The due time is what makes it a plan rather than a record: once it is
    due it outranks the ingest impulse, and the goal that stands for the
    leftover is the thing that clears it."""
    rig = make_mind(cfg, seeded_vault)
    await rig.mind.tick()                       # today's rollover files nothing

    drop = seeded_vault / "knowledge" / "reference"
    drop.mkdir(parents=True, exist_ok=True)
    (drop / "tides.md").write_text("The tide comes in twice a day.\n")
    rig.clock.advance(25 * 3600)
    await rig.mind.tick()                       # tomorrow's rollover files it
    goal = next(g for g in rig.mind.goals.open_goals()
                if g.meta.get("auto") == "shelf")
    assert goal.due, "a leftover with no due time can never outrank the impulse"

    # …and once it comes due, the goal itself is the winning intention
    rig.clock.advance(25 * 3600)
    (drop / "moon.md").write_text("The moon pulls the water.\n")
    seen = []
    for _ in range(4):
        trace = await rig.mind.tick()
        seen.append(trace["decided"]["intention"])
        rig.clock.advance(3600)
    assert any(i.startswith("goal:read what's still sitting") for i in seen), seen
    assert not rig.mind.knowledge.pending_docs()


async def test_the_dream_backlog_goal_never_starts_a_night_off_schedule(
        cfg, seeded_vault):
    """The night IS the schedule. A goal that outranked the dream window would
    be one half of the system arguing with the other."""
    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("catch up on the nights", kind="maintenance",
                              priority=0.95, provenance="maintenance:dream",
                              meta={"auto": "dream"})
    rig.mind.activity.state = "IDLE"
    acted, _interrupt, notes = await rig.mind._act_goal_work(goal)
    assert acted["what"] is None
    assert "tonight" in acted["result"]
    assert rig.mind.goals.get(goal.id).state != "done"
    assert notes


async def test_a_night_that_clears_the_backlog_closes_the_goal_that_recorded_it(
        cfg, seeded_vault):
    """The direct DREAM impulse outranks the standing goal (0.6 over 0.24, by
    design — the night IS the schedule), so the goal that stands for the
    backlog can only be closed by the act that clears it. The day rollover
    cannot: it runs at local midnight, the exact tick yesterday's journal
    becomes new backlog, so it never sees the leftover cleared. The goal used
    to sit `pending` forever in that gap — a month in one live vault while
    every night succeeded."""
    rig = make_mind(cfg, seeded_vault)
    # a Monday exchange lands in the episodic journal, as the real brain writes it
    from yurios.app.memory.store import Record
    import datetime
    await rig.mind.brain.state.store.remember(Record(
        session_id="s1", turn_index=0,
        user_msg="remember I hate mondays. see you next week",
        reply="Noted, and survived. Go.",
        ts=datetime.datetime(2026, 7, 6, 9, 0)))
    rig.say("remember I hate mondays. see you next week",
            reply="Noted, and survived. Go.")
    await rig.mind.tick()                      # Monday's exchange is journalled
    rig.mind.bus.post("user_absent", {}, source="frontend")

    traces = await run_mind(rig, hours=30)     # one rollover, one night

    # the night ran, and finished Monday…
    progress = seeded_vault / "state" / "dream_progress.json"
    assert progress.exists() and "2026-07-06" in progress.read_text()
    assert any(t["activity_state"] == "DREAM" for t in traces)
    # …so the goal the rollover filed for that backlog is closed, not still
    # pending on the goals page
    dream_goals = [g for g in rig.mind.goals.all()
                   if g.meta.get("auto") == "dream"]
    assert dream_goals, "the midnight rollover filed the standing goal"
    assert all(g.state == "done" for g in dream_goals), \
        [(g.id, g.state) for g in dream_goals]


async def test_a_standing_shelf_leftover_becomes_a_goal_and_closes_itself(
        cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    drop = seeded_vault / "knowledge" / "reference"
    drop.mkdir(parents=True, exist_ok=True)
    (drop / "tides.md").write_text("The tide comes in twice a day.\n")

    await rig.mind.tick()
    filed = [g for g in rig.mind.goals.open_goals()
             if g.meta.get("auto") == "shelf"]
    assert len(filed) == 1
    assert filed[0].provenance == "maintenance:shelf"

    # the goal stands for the leftover, so working it does the reading — and
    # once the shelf is clear the goal closes rather than lingering as a to-do
    # nobody can finish by reading it
    for _ in range(4):
        rig.clock.advance(25 * 3600)
        await rig.mind.tick()
        if not rig.mind.knowledge.pending_docs():
            break
    rig.clock.advance(25 * 3600)
    await rig.mind.tick()
    assert not [g for g in rig.mind.goals.open_goals()
                if g.meta.get("auto") == "shelf"]


# --- `propose_edit` (SPEC §23) ---------------------------------------------------

#: A rewrite shaped the way a soul file has to be: `soul.yaml` points at four
#: headings and at the frontmatter key, and all five survive.
PERSONA_V2 = """---
soul: persona
mutable: true
personality: "quiet, careful"
---
# Persona

## Appearance

Softer now.

## Manner

Quieter than she was.

## Inner life

Her music.

## Growth

Keep practising.
"""


async def test_propose_edit_queues_persona_and_refuses_the_constitution(
        cfg, seeded_vault, clock, controller):
    from yurios.world.tools.fakes import FakeToolRunner
    from yurios.world.tooltags import ToolCall

    rig = make_mind(cfg, seeded_vault)
    runner = FakeToolRunner()
    rig.mind.brain.set_tools(runner, [])
    rig.mind.brain.guard.allow("propose_edit", 6)

    result = await rig.mind.brain._execute(
        ToolCall("propose_edit", {"surface": "soul/PERSONA.md",
                                  "content": PERSONA_V2,
                                  "reason": "I have got quieter this year."}))
    assert "proposed" in result
    pending = rig.mind.selfedit.pending()
    assert len(pending) == 1
    assert pending[0]["surface"] == "soul/PERSONA.md"
    assert "quieter" in pending[0]["reason"]
    # queued, never applied: the file on disk is untouched until a person rules
    assert "Softer now." not in (seeded_vault / "soul" / "PERSONA.md").read_text()

    denied = await rig.mind.brain._execute(
        ToolCall("propose_edit", {"surface": "soul/CONSTITUTION.md",
                                  "content": "anything", "reason": "no"}))
    assert "error" in denied
    assert len(rig.mind.selfedit.pending()) == 1, "not even a queued proposal"


def test_the_server_contract_names_only_the_editable_surfaces():
    from yurios.world.tools.server import PROPOSABLE
    assert "CONSTITUTION.md" not in PROPOSABLE
    assert "PERSONA.md" in PROPOSABLE
    # USER.md and MEMORY.md are the runtime's to write, not hers to redraft
    assert "USER.md" not in PROPOSABLE and "MEMORY.md" not in PROPOSABLE


# --- the return path (SPEC §16) ---------------------------------------------------

async def test_a_finished_selfie_posts_task_completion_and_the_tick_journals_it(
        cfg, seeded_vault, clock):
    """`task_completion` was declared, scored, handled, folded into the world
    model — and posted by nothing."""
    from yurios.world.selfies import SelfieLab

    rig = make_mind(cfg, seeded_vault, clock=clock)
    posted: list[tuple] = []
    lab = SelfieLab.__new__(SelfieLab)
    lab.signal = lambda t, p, source="host": posted.append((t, p, source))
    SelfieLab._completed(
        lab, {"id": "s1", "_goal_id": "g-1", "_complete_goal": True},
        {"noun": "selfie"})
    assert posted and posted[0][0] == "task_completion"
    assert posted[0][1]["goal_id"] == "g-1"
    assert posted[0][1]["complete_goal"] is True

    rig.mind.bus.post("task_completion", {"task": "a selfie she took",
                                          "kind": "selfie"}, source="selfies")
    trace = await rig.mind.tick()
    assert trace["acted"]["what"] == "noted"
    day_files = list((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("finished something I'd started" in p.read_text()
               for p in day_files)


async def test_a_conversational_selfie_closes_its_explicit_goal_when_it_lands(
        cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("send the promised picture", kind="task")
    rig.mind.goals.set_state(goal.id, "waiting")
    rig.mind.bus.post("task_completion", {
        "task": "a selfie she took", "kind": "selfie", "id": "shot-1",
        "goal_id": goal.id, "complete_goal": True, "deliver": "chat",
        "image_url": "/selfies/shot-1.png"}, source="selfies")

    await rig.mind.tick()

    completed = rig.mind.goals.get(goal.id)
    assert completed.state == "done"
    assert completed.meta["completion_id"] == "shot-1"
    assert completed.product["image_url"] == "/selfies/shot-1.png"


async def test_a_conversational_timer_closes_its_explicit_goal_after_realisation(
        cfg, seeded_vault):
    from yurios.world.tools.fakes import FakeToolRunner, SPECS
    from yurios.world.tooltags import ToolCall

    rig = make_mind(cfg, seeded_vault)
    goal = rig.mind.goals.add("set the promised timer", kind="task")
    rig.mind.goals.set_state(goal.id, "waiting")
    rig.mind.brain.set_tools(FakeToolRunner(), list(SPECS))
    rig.mind.brain.guard.allow("set_timer", 6)

    result = await rig.mind.brain._execute(ToolCall("set_timer", {
        "minutes": 3, "label": "the promised timer", "goal_id": goal.id,
        "completes_goal": True}))

    assert "seconds" in result
    assert rig.mind.goals.get(goal.id).state == "done"
    assert rig.mind.timers.pending()[0].label == "the promised timer"


async def test_an_explicit_chat_goal_enters_the_standing_store(
        cfg, seeded_vault, monkeypatch):
    from yurios.world.tools.fakes import FakeToolRunner, SPECS
    from yurios.world.tooltags import ToolCall

    rig = make_mind(cfg, seeded_vault)
    events = []
    monkeypatch.setattr(rig.mind.hub, "publish",
                        lambda type_, payload: events.append((type_, payload)))
    rig.mind.brain.set_tools(FakeToolRunner(), list(SPECS))
    rig.mind.brain.guard.allow("create_goal", 6)

    result = json.loads(await rig.mind.brain._execute(ToolCall(
        "create_goal", {"text": "make Grant a cup of coffee", "kind": "task"}),
        goal_about="set a goal for making me a cup of coffee"))

    assert result["status"] == "created" and result["id"].startswith("g-")
    goal = rig.mind.goals.get(result["id"])
    assert goal is not None
    assert goal.text == "make Grant a cup of coffee"
    assert goal.provenance == "user:chat" and goal.state == "pending"
    assert goal.meta["about"] == "set a goal for making me a cup of coffee"
    assert events == [("mind", {"state": rig.mind.activity.state,
                                  "intention": "goal_created", "goal": goal.id})]

    again = json.loads(await rig.mind.brain._execute(ToolCall(
        "create_goal", {"text": "make Grant a cup of coffee"})))
    assert again["status"] == "existing" and again["id"] == goal.id
    assert len([g for g in rig.mind.goals.all() if g.text == goal.text]) == 1


async def test_goal_creation_is_audited_before_cancellation_can_land(
        cfg, seeded_vault, monkeypatch):
    from yurios.world.tools.fakes import FakeToolRunner, SPECS
    from yurios.world.tooltags import ToolCall

    rig = make_mind(cfg, seeded_vault)
    rig.mind.brain.set_tools(FakeToolRunner(), list(SPECS))
    rig.mind.brain.guard.allow("create_goal", 6)
    started = threading.Event()
    release = threading.Event()

    def slow_commit(*_args, **_kwargs):
        started.set()
        release.wait(timeout=5)

    monkeypatch.setattr(rig.mind.goals.vault, "commit_if_dirty", slow_commit)
    task = asyncio.create_task(rig.mind.brain._execute(ToolCall(
        "create_goal", {"text": "make coffee"}), goal_about="set that goal"))
    assert await asyncio.to_thread(started.wait, 5)
    task.cancel()
    release.set()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert any(goal.text == "make coffee" for goal in rig.mind.goals.all())
    audits = [json.loads(line) for line in
              (rig.mind.cfg.tool_log_dir / "calls.jsonl").read_text().splitlines()]
    assert audits[-1]["tool"] == "create_goal"
    assert audits[-1]["verdict"] == "ok"


def test_a_research_run_the_mind_started_posts_nothing_into_the_chat(cfg, clock):
    """The landing rule (SPEC §18, principle 8): a tool product is not a
    delivery. `_say` is the only way a run reaches the chat, so this is the
    whole of it."""
    from yurios.world.research import Researcher

    posted: list = []
    r = Researcher.__new__(Researcher)
    r.post = lambda *a, **kw: posted.append((a, kw))
    Researcher._say(r, {"topic": "tides"}, "read up on tides: …")
    assert len(posted) == 1, "an ordinary run still answers the person who asked"

    posted.clear()
    Researcher._say(r, {"topic": "tides", "_deliver": "vault"},
                    "read up on tides: …")
    assert posted == [], "work she started for herself lands in the vault"


def test_the_contract_stamp_names_the_goal_that_wanted_it():
    from yurios.mind.hands import stamp_contract
    stamped = stamp_contract({"topic": "tides"}, goal_id="g-1")
    assert stamped["_deliver"] == "vault"      # principle 8
    assert stamped["_goal_id"] == "g-1"        # principle 7
    assert stamped["_by"] == "mind"            # §18.2a: hers, goal or none
    assert json.loads(json.dumps(stamped)) == stamped


# --- she works with her memory in the room (SPEC §22.4) -----------------------
#
# The facts block above is the *semantic* residue — what DREAM kept because it
# would still be true in a month, with the evening it came from burned off.
# Working alone she had only that, so she knew a thing about you and not the
# night you said it. These pin the episodic half.

def _remember(rig, text: str, *, when: float | None = None) -> None:
    """Put one episode in the index the conversation recalls from.

    `utc_iso_of`, not `iso_of`: the index is read back by `_recency`,
    which subtracts an aware `now` — the journal writes it aware for the
    same reason.
    """
    from yurios.mind.util import utc_iso_of
    store = rig.mind.store
    store.index.upsert(
        id=f"ep-{abs(hash(text))}", kind="turn", text=text,
        source_path="memory/episodic/test.md", source_span="",
        created_at=utc_iso_of(when if when is not None
                              else rig.clock.now()),
        embedding=store.embedder.embed([text])[0])


async def test_goal_work_recalls_what_she_remembers(cfg, seeded_vault):
    """The private step asks the same index the conversation asks."""
    utility = ScriptedUtility("think noted.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    _remember(rig, "they want a wide paddleboard, it felt stabler")
    rig.mind.goals.add("pick a paddleboard for them", kind="task",
                       priority=0.9)
    await rig.mind.tick()

    context = utility.calls[-1][-1]["content"]
    assert "THINGS THAT MAY BE RELEVANT" in context
    assert "it felt stabler" in context, \
        "she worked the goal without the evening it came from"


async def test_a_cold_index_is_not_a_reason_to_skip_the_step(cfg, seeded_vault):
    """Recall is context, not a precondition. A store that cannot answer must
    cost her the block and nothing else."""
    utility = ScriptedUtility("think noted.")
    rig = make_mind(cfg, seeded_vault, utility=utility)

    async def boom(*a, **k):
        raise RuntimeError("index is cold")

    rig.mind.store.arecall = boom
    goal = rig.mind.goals.add("work out the tiles", kind="task", priority=0.9)
    await rig.mind.tick()

    context = utility.calls[-1][-1]["content"]
    assert "THE GOAL" in context and "THINGS THAT MAY BE RELEVANT" not in context
    assert rig.mind.goals.get(goal.id).steps == 1, "the step still happened"


async def test_the_same_sentence_is_not_served_under_two_headings(
        cfg, seeded_vault):
    """A fact DREAM already distilled is in the facts block. Recalling it again
    reads as two pieces of evidence for one thing."""
    utility = ScriptedUtility("think noted.")
    rig = make_mind(cfg, seeded_vault, utility=utility)
    fact = "they keep the good knives in the second drawer"
    rig.mind.vault.write("memory/semantic/facts.md", f"- (2026-08-01) {fact}\n")
    _remember(rig, fact)
    # a second, distinct episode, so the block is present either way and this
    # cannot pass by recalling nothing at all
    _remember(rig, "the good knives want sharpening before the knives blunt")
    rig.mind.goals.add("sharpen the knives", kind="task", priority=0.9)
    await rig.mind.tick()

    context = utility.calls[-1][-1]["content"]
    assert "THINGS THAT MAY BE RELEVANT" in context
    assert "want sharpening" in context
    assert context.count(fact) == 1, "the same sentence under two headings"


# --- the news half survives being filed (§22.1) --------------------------------
#
# A promise splits into work and news. The news is filed as a `followup:<id>`
# goal whose text quotes its parent so it can say what it is about — and that
# quotation scored a 1.0 overlap against the parent, which was still open, so
# `add()` handed the follow-up back as a duplicate and it never existed. Four
# of the first seven promises she kept were never mentioned to anybody.

def _goals(rig):
    return rig.mind.goals


async def test_a_follow_up_is_not_absorbed_by_the_goal_it_reports_on(
        cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    parent = _goals(rig).add("write down her research findings properly",
                             kind="task", provenance="promise:her-own-words")
    news = _goals(rig).add(
        f"tell them what came of “{parent.text}” — it's in "
        f"goals/{parent.id}.md",
        kind="reach_out", provenance=f"followup:{parent.id}")

    assert news.id != parent.id, \
        "the news was merged back into the work it was reporting on"
    assert news.kind == "reach_out"
    assert len(_goals(rig).all()) == 2


async def test_news_of_a_kept_promise_carries_what_came_of_it(cfg, seeded_vault):
    """The follow-up names the desk file; the cue has to carry the words in it.

    A compose call has no hands, so told only "it's in goals/…md" she reached
    for `read_note` in DeepSeek's own markup — and the markup was the message
    she sent (24 Sep). A clipped call left on the desk stays off the cue."""
    from yurios.mind import acts
    from yurios.mind.util import iso_of

    rig = make_mind(cfg, seeded_vault)
    parent = _goals(rig).add("pick the frame for the window-seat picture",
                             kind="task", provenance="promise:her-own-words")
    rig.mind.workspace.append(
        f"goals/{parent.id}.md",
        "\n## 2026-09-23T15:27:47\n\nreached for read_note → "
        '<｜DSML｜ calls>\n<｜DSML｜ invoke name="read_note">\n'
        "\n## 2026-09-23T17:43:52\n\ngoal complete — the lamplight one, "
        "rain behind me, knees up.\n")
    news = _goals(rig).add(
        f"tell them what came of “{parent.text}” — it's in "
        f"goals/{parent.id}.md", kind="reach_out", priority=1.0,
        due=iso_of(rig.clock.now() + 60), provenance=f"followup:{parent.id}")
    rig.speak.connected = True

    trace, interrupt, _ = await acts.reach_out(rig.mind, news)

    assert interrupt["outcome"] == "SPEAK", interrupt
    cue = rig.speak.calls[-1]["cue"]
    assert "the lamplight one, rain behind me, knees up." in cue
    assert "DSML" not in cue and "15:27" not in cue, cue


async def test_news_of_a_kept_promise_says_her_words_not_her_call_list(
        cfg, seeded_vault):
    """A step's desk entry lists its calls under her words (§22.3); the
    message about it carries the words — "read notes/a.md" is not news."""
    from yurios.mind import acts
    from yurios.mind.util import iso_of

    rig = make_mind(cfg, seeded_vault)
    parent = _goals(rig).add("pick the frame for the window-seat picture",
                             kind="task", provenance="promise:her-own-words")
    rig.mind.workspace.append(
        f"goals/{parent.id}.md",
        "\n## 2026-10-04T10:29:18 — step 2\n\nthe lamplight one, rain behind "
        "me, knees up.\n\ndone in this step:\n- read notes/frames.md\n"
        "- wrote notes/frame.md (settle it)\n")
    news = _goals(rig).add(
        f"tell them what came of “{parent.text}” — it's in "
        f"goals/{parent.id}.md", kind="reach_out", priority=1.0,
        due=iso_of(rig.clock.now() + 60), provenance=f"followup:{parent.id}")
    rig.speak.connected = True

    trace, interrupt, _ = await acts.reach_out(rig.mind, news)

    assert interrupt["outcome"] == "SPEAK", interrupt
    cue = rig.speak.calls[-1]["cue"]
    assert "the lamplight one, rain behind me, knees up." in cue
    assert "done in this step" not in cue and "notes/frames.md" not in cue, cue


async def test_two_promises_kept_at_once_are_both_told(cfg, seeded_vault):
    """Unrelated follow-ups share only "tell", "came" and "goals" — three
    content words, 0.38 overlap, enough to merge on boilerplate alone."""
    rig = make_mind(cfg, seeded_vault)
    first = _goals(rig).add("write down her research findings properly",
                            kind="task", provenance="promise:her-own-words")
    second = _goals(rig).add("remind the user about tea after two minutes",
                             kind="task", provenance="promise:her-own-words")
    a = _goals(rig).add(f"tell them what came of “{first.text}” — it's "
                        f"in goals/{first.id}.md",
                        kind="reach_out", provenance=f"followup:{first.id}")
    b = _goals(rig).add(f"tell them what came of “{second.text}” — it's "
                        f"in goals/{second.id}.md",
                        kind="reach_out", provenance=f"followup:{second.id}")

    ids = {first.id, second.id}
    assert a.id not in ids and b.id not in ids, \
        "a follow-up was absorbed by a parent before it could collide"
    assert a.id != b.id, "the second promise kept lost its news to the first"


async def test_the_same_promise_is_not_queued_for_telling_twice(cfg, seeded_vault):
    """Filing on provenance is an exact test, so it is also idempotent."""
    rig = make_mind(cfg, seeded_vault)
    parent = _goals(rig).add("write down her research findings properly",
                             kind="task", provenance="promise:her-own-words")
    one = _goals(rig).add("tell them how it went", kind="reach_out",
                          provenance=f"followup:{parent.id}")
    two = _goals(rig).add("tell them how it turned out in the end",
                          kind="reach_out", provenance=f"followup:{parent.id}")

    assert one.id == two.id


async def test_a_goal_she_is_already_carrying_is_still_not_filed_twice(
        cfg, seeded_vault):
    """The original question `echoes` exists to ask, unchanged."""
    rig = make_mind(cfg, seeded_vault)
    first = _goals(rig).add("write down her research findings properly",
                            kind="task", provenance="promise:her-own-words")
    again = _goals(rig).add("properly write down the research findings",
                            kind="task", provenance="promise:her-own-words")

    assert again.id == first.id


async def test_a_promise_she_keeps_is_a_promise_they_hear_about(cfg, seeded_vault):
    """End to end, on the path that lost them: a long-texted promise finishes,
    and the news goal it files is still there afterwards."""
    utility = ScriptedUtility(*["think goal complete — written up properly."] * 6)
    rig = make_mind(cfg, seeded_vault, utility=utility)
    parent = rig.mind.goals.add("write down her research findings properly",
                                kind="task", priority=0.95,
                                provenance="promise:her-own-words")

    for _ in range(3):
        await rig.mind.tick()
        rig.clock.advance(rig.mind.cfg.mind_consider_cooldown_s + 60)

    assert rig.mind.goals.get(parent.id).state == "done"
    news = [g for g in rig.mind.goals.all()
            if g.provenance == f"followup:{parent.id}"]
    assert news, "she kept the promise and filed nothing to tell them about it"
    assert news[0].kind == "reach_out"
    # Filed inside the tick working the parent, and it says so (§24.4).
    filed = news[0].meta["filed_by"]
    assert filed["goal_id"] == parent.id
    assert filed["tick_id"] and filed["corr_id"]


def test_gate_1_does_not_read_a_shelf_life_as_due_soon(cfg, seeded_vault):
    # The same three-day expiry, on the act gate's side: a self-filed goal in
    # its last twelve hours must not jump the list as "due soon" (§18.2).
    from yurios.mind.goals import STEP_GOAL
    from yurios.mind.policy import appraise_goal
    from yurios.mind.util import iso_of

    rig = make_mind(cfg, seeded_vault)
    due = iso_of(rig.clock.now() + 6 * 3600)
    shelf = rig.mind.goals.add("tidy the shed notes", priority=0.68, due=due,
                               provenance=STEP_GOAL + "g-1")
    real = rig.mind.goals.add("ask about the interview", priority=0.68, due=due,
                              provenance="user:chat")
    assert "due soon" not in appraise_goal(shelf, rig.clock).why
    assert "due soon" in appraise_goal(real, rig.clock).why


def test_a_goal_keeps_the_work_it_was_filed_in(tmp_path):
    # SPEC §24.4: the scope in view at filing is what joins a goal to the
    # calls that filed it — only the fields it set, and nothing without one.
    from yurios.kernel import correlate
    from yurios.kernel.clock import VirtualClock
    from yurios.mind.goals import GoalStore
    from yurios.mind.vaultio import MindVault

    goals = GoalStore(MindVault(tmp_path / "vault"), VirtualClock(start=0.0))
    loose = goals.add("water the basil", meta={"about": "the windowsill"})
    assert loose.meta == {"about": "the windowsill"}

    with correlate.scope(kind=correlate.MUSE, tick_id="t-1") as origin:
        filed = goals.add("read about cold frames")
        again = goals.add("water the basil")
    stored = goals.get(filed.id)
    assert stored.meta["filed_by"] == {"corr_id": origin.corr_id, "origin": "muse",
                                       "tick_id": "t-1"}
    # An echo of a goal she already carries is not a new filing.
    assert again.id == loose.id and "filed_by" not in goals.get(loose.id).meta
