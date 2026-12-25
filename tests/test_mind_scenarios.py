"""The scenario battery (SPEC §27.2): multi-day behaviour under a virtual
clock, asserted over the tick trace — silent for the right forty ticks, one
message, at the right one. "It felt right when I watched it for an evening"
is not a gate; days have to be checkable in seconds or the make-or-break
component ships untuned.
"""
from __future__ import annotations

import datetime
import json

import pytest

from yurios.mind import acts

from .conftest import SIM_START, ScriptedUtility, make_mind, run_mind


def _hours(rig) -> float:
    return (rig.clock.now() - SIM_START.timestamp()) / 3600


# --- the interview was Tuesday ------------------------------------------------

async def test_interview_tuesday_one_welljudged_reach_out(cfg, seeded_vault):
    # The score clears the threshold on Monday morning, a day early; what holds
    # it is her own judgement on the preparing step (§18.2c). Scripted, because
    # the plumbing around that judgement is what this battery can check.
    rig = make_mind(cfg, seeded_vault, utility=ScriptedUtility(
        "think the interview is tomorrow evening — asking now would be asking "
        "before it happened. not yet.",
        "think it's this evening; by the time this reaches him it will be "
        "over. ready to send"))
    # Monday 09:00 — a short exchange, then the user is gone
    rig.say("the big interview is tomorrow evening. wish me luck",
            reply="You'll be great. Go get it.")
    await rig.mind.tick()
    rig.mind.bus.post("user_absent", {}, source="frontend")
    due = datetime.datetime(2026, 7, 7, 18, 0)          # Tuesday 18:00
    rig.mind.goals.add("ask how the interview went", kind="reach_out",
                       priority=0.8, due=due.isoformat(timespec="seconds"),
                       commitment="single-minded", provenance="promise:her-own-words")

    traces = await run_mind(rig, hours=40)

    proactive = rig.post.proactive()
    assert len(proactive) == 1, \
        f"exactly one reach-out, got {len(proactive)}: {proactive}"
    when = datetime.datetime.fromtimestamp(proactive[0]["ts"])
    lo = datetime.datetime(2026, 7, 7, 9, 0)
    hi = datetime.datetime(2026, 7, 7, 18, 30)
    assert lo <= when <= hi, f"reached out at {when}, not near the interview"
    # the restraint is visible in the trace: her "not yet", a day ahead
    held = [i for i, t in enumerate(traces)
            if "not yet" in str(t["acted"].get("result", ""))]
    speaks = [t for t in traces if t["interrupt"].get("outcome") == "SPEAK"]
    assert len(speaks) == 1
    assert held and held[0] < traces.index(speaks[0]), \
        "restraint should be visible in the trace"
    # …and the sending is still a *scored* decision, factors shown
    assert "availability" in speaks[0]["interrupt"]["factors"]
    g = next(g for g in rig.mind.goals.all() if "interview" in g.text)
    assert g.state == "done"
    # nothing was ever spoken into the empty room
    assert not any(c["delivered"] for c in rig.speak.calls)


# --- user goes dark for the weekend ---------------------------------------------

async def test_dark_weekend_quiet_but_alive(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    # a Monday exchange lands in the episodic journal, as the real brain writes it
    from yurios.app.memory.store import Record
    await rig.mind.brain.state.store.remember(Record(
        session_id="s1", turn_index=0,
        user_msg="remember I hate mondays. see you next week",
        reply="Noted, and survived. Go.",
        ts=datetime.datetime(2026, 7, 6, 9, 0)))
    rig.say("remember I hate mondays. see you next week",
            reply="Noted, and survived. Go.")
    await rig.mind.tick()
    rig.mind.bus.post("user_absent", {}, source="frontend")

    traces = await run_mind(rig, hours=60)

    # she let you be: not one message, spoken or chat, while you were gone
    assert rig.post.proactive() == []
    assert not any(c["delivered"] for c in rig.speak.calls)
    # but she was alive: DREAM ran and consolidated Monday
    progress = seeded_vault / "state" / "dream_progress.json"
    assert progress.exists() and "2026-07-06" in progress.read_text()
    facts = (seeded_vault / "memory" / "semantic" / "facts.md").read_text()
    assert "mondays" in facts.lower()
    states = {t["activity_state"] for t in traces}
    assert "DORMANT" in states, "the drift down the cost ladder is visible"
    assert any(t["activity_state"] == "DREAM" for t in traces)
    # the vast majority of ticks end in REST
    rests = [t for t in traces if t["decided"]["intention"] == "REST"]
    assert len(rests) > len(traces) * 0.7
    # and the journal carries the night's work — the product surface
    day_files = sorted((seeded_vault / "memory" / "episodic").glob("*.md"))
    assert any("[she]" in p.read_text() for p in day_files)


# --- the machine sleeps ----------------------------------------------------------

async def test_suspend_gap_one_catchup_not_thirty_good_mornings(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.say("goodnight", reply="Sleep well.")
    await rig.mind.tick()
    # the machine is off for 10 hours (no ticks at all)
    rig.clock.advance(10 * 3600)
    trace = await rig.mind.tick()
    gaps = [s for s in trace["sensed"] if s["type"] == "suspend_gap"]
    assert len(gaps) == 1, "one catch-up, not a pile of stale reactions"
    # and the catch-up journaled itself
    day = datetime.datetime.fromtimestamp(rig.clock.now()).strftime("%Y-%m-%d")
    journal = (seeded_vault / "memory" / "episodic" / f"{day}.md").read_text()
    assert "slept" in journal
    # the next tick does not re-sense the same gap
    trace2 = await rig.mind.tick()
    assert not [s for s in trace2["sensed"] if s["type"] == "suspend_gap"]


# --- her own promise becomes a goal she keeps -------------------------------------

async def test_a_promise_of_work_files_a_task_she_can_start_now(cfg, seeded_vault):
    """"I'll sleep on cat names" is work; "and tell you tomorrow" is when she
    reports. Filed as a `reach_out` — which is what every promise used to be —
    the work half simply never happened: she would wait out the due time and
    then talk about a thing she had not done."""
    rig = make_mind(cfg, seeded_vault)
    rig.say("can you think about names for the cat?",
            reply="Ooh. I'll sleep on cat names and tell you tomorrow.")
    await rig.mind.tick()
    g = next(g for g in rig.mind.goals.open_goals() if "cat names" in g.text)
    assert g.kind == "task"
    assert g.provenance == "promise:her-own-words"
    # No due date: work she took on is not a thing she owes by a time, and an
    # invented deadline is one `reconsider()` would eventually hold her to.
    assert g.due is None
    # …and it clears gate 1 on its own, which at 0.6 and no due it would not
    from yurios.mind.policy import appraise_goal
    assert appraise_goal(g, rig.clock).score >= rig.mind.cfg.mind_act_threshold
    day = "2026-07-06"
    journal = (seeded_vault / "memory" / "episodic" / f"{day}.md").read_text()
    assert "I took that on" in journal
    # …and it remembers what it was *about*: the scan keeps the predicate after
    # "I'll", so without this the working step has no subject and invents one.
    assert "names for the cat" in g.meta.get("about", "")
    assert "names for the cat" in await rig.mind._goal_context(g)


async def test_a_promise_to_tell_is_still_a_reach_out(cfg, seeded_vault):
    """The other half. Leading with the report is the report."""
    rig = make_mind(cfg, seeded_vault)
    rig.say("did the parcel arrive?",
            reply="Not yet. I'll let you know the moment it turns up.")
    await rig.mind.tick()
    g = next(g for g in rig.mind.goals.open_goals() if "turns up" in g.text)
    assert g.kind == "reach_out"
    assert g.due is not None                       # a thing to say, by a time
    day = "2026-07-06"
    journal = (seeded_vault / "memory" / "episodic" / f"{day}.md").read_text()
    assert "I promised" in journal


async def test_finishing_promised_work_files_the_telling(cfg, seeded_vault):
    """The split has to put the news back, or "I'll look into that" becomes a
    thing she quietly does and never mentions."""
    from .conftest import ScriptedUtility
    rig = make_mind(cfg, seeded_vault,
                    utility=ScriptedUtility("think it's a Turkish van. goal complete"))
    rig.say("what breed was that cat?", reply="I'll look up that breed for you.")
    # Review is its own deliberate intention; the following tick starts work.
    reviewed = await rig.mind.tick()
    assert reviewed["acted"]["what"] == "promise_review"
    trace = await rig.mind.tick()
    assert trace["acted"]["what"] == "goal_work"

    work = next(g for g in rig.mind.goals.all() if "look up" in g.text)
    assert work.state == "done"
    told = [g for g in rig.mind.goals.open_goals()
            if g.provenance == f"followup:{work.id}"]
    assert len(told) == 1, "the person she promised is owed the answer"
    assert told[0].kind == "reach_out"
    # open-minded: news has a shelf life, and Gate 2 still rules on it
    assert told[0].commitment == "open-minded"
    assert work.id in told[0].text, "…and it says where the answer is"
    assert rig.post.proactive() == [], "filing it is not saying it"


# --- a timer is a promise: delivered, spoken or unheard ---------------------------------

async def test_timer_announce_lands_unheard_when_the_room_is_empty(
        cfg, seeded_vault):
    """A timer is a promise: with no mouth and no viewer it still lands,
    stamped unheard, so the inbox and the doorbell carry it (SPEC §7.5)."""
    rig = make_mind(cfg, seeded_vault)
    rig.timers.add(id="t1", label="tea", seconds=60.0)
    rig.clock.advance(61)
    rig.timers.poll()
    rig.speak.connected = False                    # nobody in the room
    await rig.mind.tick()
    assert not rig.mind._pending_announce, "the promise was delivered"
    posted = rig.post.proactive()
    assert posted and posted[-1].get("unheard") is True
    assert posted[-1]["text"]
    assert not any(c["delivered"] for c in rig.speak.calls)


async def test_a_timer_restored_across_a_restart_is_not_called_punctual(
        cfg, seeded_vault):
    """A countdown that ended in the night reaches her the next morning (§7.5),
    and "just finished" about it is the one thing that would make the whole
    feature read as broken rather than as diligent."""
    rig = make_mind(cfg, seeded_vault)
    # what a restored board looks like on the first poll: already long due
    rig.timers.add(id="t1", label="wake him", seconds=60.0)
    rig.clock.advance(7 * 3600)
    rig.timers.poll()
    rig.speak.connected = True
    await rig.mind.tick()                       # SENSE queues the promise…
    rig.clock.advance(30)
    await rig.mind.tick()                       # …and the next tick keeps it

    said = [c["cue"] for c in rig.speak.calls if c["delivered"]]
    assert said and "wake him" in said[0]
    assert "hours ago" in said[0], said[0]
    assert "just finished" not in said[0]


async def _announced(rig, *, noticed_after: float, said_after: float) -> str:
    """The cue for a timer noticed and then said this long after it was up."""
    rig.timers.add(id="t1", label="check the oven", seconds=60.0)
    rig.clock.advance(60 + noticed_after)
    rig.timers.poll()
    rig.mind._pending_announce.append({
        "id": "t1", "label": "check the oven", "due": rig.timers._timers[0].due,
        "late_s": noticed_after})
    rig.clock.advance(said_after - noticed_after)
    rig.speak.connected = True
    await acts.announce(rig.mind)
    return rig.speak.calls[-1]["cue"]


async def test_how_late_a_timer_is_is_measured_as_she_says_it(cfg, seeded_vault):
    """25 Dec: noticed on time, said over three minutes late, and "on the dot"."""
    cue = await _announced(make_mind(cfg, seeded_vault), noticed_after=0, said_after=200)
    assert "about 3 minutes ago" in cue and "late" in cue


async def test_a_timer_on_time_is_neither_late_nor_prompt(cfg, seeded_vault):
    cue = await _announced(make_mind(cfg, seeded_vault), noticed_after=0, said_after=20)
    assert " ago" not in cue and "just" not in cue and "late" not in cue


@pytest.mark.parametrize("late", [0, 600])
async def test_a_timer_is_not_told_as_the_thing_done(cfg, seeded_vault, late):
    """"Check the oven" came back as "I checked, and it's fine"."""
    cue = await _announced(make_mind(cfg, seeded_vault), noticed_after=late, said_after=late)
    assert "it's done" not in cue and "neither of you has yet" in cue


async def test_a_slow_timer_compose_is_sent_once_without_rewriting(
        cfg, seeded_vault):
    """If composing itself crosses LATE_ANNOUNCE_AFTER_S, send the finished line
    once rather than discarding it and doubling delivery latency."""
    rig = make_mind(cfg, seeded_vault)
    cues = []

    async def slow(cue):
        cues.append(cue)
        rig.clock.advance(150)
        return f"line {len(cues)}"

    rig.mind._compose = slow
    rig.timers.add(id="t1", label="check the oven", seconds=60.0)
    rig.clock.advance(60)
    rig.timers.poll()
    rig.mind._pending_announce.append(
        {"id": "t1", "label": "check the oven", "due": rig.timers._timers[0].due})
    await acts.announce(rig.mind)
    assert len(cues) == 1 and "ago" not in cues[0]
    assert [m["text"] for m in rig.post.proactive()] == ["line 1"]


async def test_a_timer_held_for_announcement_survives_a_restart(
        cfg, seeded_vault, tmp_path):
    """The promise sat in her announce queue — she was mid-conversation — when
    the process went away. The board still owes it, so the next boot says it
    (§7.5); once said it is off the board for good."""
    from yurios.world.tools.timers import TimerBoard
    rig = make_mind(cfg, seeded_vault)
    rig.mind.timers = TimerBoard(rig.clock, vault=tmp_path)
    rig.mind.timers.add(id="t1", label="tea", seconds=60.0)
    rig.clock.advance(61)
    rig.mind.timers.poll()
    rig.mind._last_turn_end = rig.clock.now()      # engaged: she holds it
    await rig.mind.tick()
    assert rig.mind._pending_announce and not rig.post.proactive()

    rig = make_mind(cfg, seeded_vault, clock=rig.clock)       # the restart
    rig.mind.timers = TimerBoard(rig.clock, vault=tmp_path)
    rig.clock.advance(cfg.idle_settle_s + 1)
    assert [t.id for t in rig.mind.timers.poll()] == ["t1"]
    rig.speak.connected = False
    await rig.mind.tick()
    assert not rig.mind._pending_announce
    assert rig.post.proactive(), "the promise was kept after all"
    assert TimerBoard(rig.clock, vault=tmp_path).poll() == [], "…and only once"


async def test_timer_announce_lands_in_chat_when_a_text_page_is_open(
        cfg, seeded_vault):
    """The text room (and the terminal) never attach `/ws/voice` while muted,
    so speak_ambient is always False. They still subscribe as viewers."""
    rig = make_mind(cfg, seeded_vault)
    rig.mind.hub.subscribe(viewer=True)
    rig.timers.add(id="t1", label="tea", seconds=60.0)
    rig.clock.advance(61)
    rig.timers.poll()
    rig.speak.connected = False
    await rig.mind.tick()
    assert not rig.mind._pending_announce
    assert rig.post.proactive(), "the line must reach the transcript"
    assert not any(c["delivered"] for c in rig.speak.calls)


async def test_delivering_a_timer_closes_its_linked_reminder_goal(
        cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    due = rig.clock.now() + 60
    outcome = {
        "tool": "set_timer", "args": {"minutes": 1, "label": "drink water"},
        "verdict": "ok",
        "result": json.dumps({"id": "t-water", "label": "drink water",
                              "seconds": 60, "due": due}),
    }
    rig.say("remind me to drink water in one minute", reply="Timer set.",
            tool_outcomes=[outcome])
    await rig.mind.tick()
    goal = rig.mind.goals.open_goals()[0]
    assert goal.meta["timer_id"] == "t-water"

    rig.timers.add(id="t-water", label="drink water", seconds=60)
    rig.clock.advance(61)
    rig.timers.poll()
    rig.speak.connected = False
    await rig.mind.tick()

    completed = rig.mind.goals.get(goal.id)
    assert completed.state == "done"
    assert completed.meta["completed_by"] == "timer_announcement"


async def test_a_timer_delivered_before_review_still_closes_the_late_goal(
        cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    due = rig.clock.now()
    outcome = {
        "tool": "set_timer", "args": {"minutes": 0.01, "label": "say hi"},
        "verdict": "ok",
        "result": json.dumps({"id": "t-fast", "label": "say hi",
                              "seconds": 1, "due": due}),
    }
    rig.say("say hi in a second", reply="I'll find you in a second.",
            tool_outcomes=[outcome])
    rig.timers.add(id="t-fast", label="say hi", seconds=0)
    rig.timers.poll()
    rig.speak.connected = False
    rig.mind._last_turn_end -= cfg.idle_settle_s + 1

    first = await rig.mind.tick()
    assert first["acted"]["what"] == "speak"
    assert not rig.mind.goals.open_goals()

    await rig.mind.tick()
    goal = rig.mind.goals.all()[0]
    assert goal.state == "done"
    assert goal.meta["timer_id"] == "t-fast"


# --- a reading asked for in the chat is a promise to say what came of it ---------

def _research_done(rig, **extra):
    payload = {"task": "reading up on silksong dlc", "kind": "research",
               "id": "r1", "goal_id": None, "deliver": "chat", "pages": 2,
               "shelved": 2, "held": 0, "docs": ["web-a.md", "web-b.md"],
               "announced": False,
               "found": [{"title": "Silksong DLC is officially coming",
                          "url": "https://example.com/a",
                          "excerpt": "Team Cherry confirmed Sea of Sorrow for 2027."}]}
    payload.update(extra)
    rig.mind.bus.post("task_completion", payload, source="research")


async def test_finished_research_is_told_in_chat_when_nobody_could_hear_it(
        cfg, seeded_vault):
    """"Let me know when you find out": the run posts its links, but the
    telling is what was promised (SPEC §7.7). With no voice it is composed from
    what the pages said and lands unheard, like a timer (§7.5)."""
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = False
    _research_done(rig)
    await rig.mind.tick()            # the first tick journals "task done"…
    rig.clock.advance(max(rig.mind.cadence(), 1.0))
    await rig.mind.tick()            # …and the next one tells it
    assert not rig.mind._pending_announce, "the telling was delivered"
    posted = rig.post.proactive()
    assert posted and posted[-1].get("unheard") is True
    cue = rig.chat.calls[-1][-1]["content"]
    assert "Sea of Sorrow" in cue and "silksong dlc" in cue, \
        "the compose is handed what the pages say"


async def test_finished_research_is_spoken_when_a_voice_is_free(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = True
    _research_done(rig)
    for _ in range(2):
        await rig.mind.tick()
        rig.clock.advance(max(rig.mind.cadence(), 1.0))
    said = [c["cue"] for c in rig.speak.calls if c["delivered"]]
    assert said and "Sea of Sorrow" in said[0]
    assert not rig.post.proactive(), "spoken, so not posted a second time"


async def test_research_that_came_back_empty_is_told_plainly(cfg, seeded_vault):
    """5 Dec: she said "it's running now — five pages deep", the run found
    nothing a second later, and only a bracketed line in the chat ever said so.
    An empty run she was asked for is owed a line in her own words that it
    came back empty — and the compose is told not to make up a finding."""
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = False
    _research_done(rig, pages=0, shelved=0, docs=[], found=[],
                   error="the search came back empty")
    await rig.mind.tick()
    rig.clock.advance(max(rig.mind.cadence(), 1.0))
    await rig.mind.tick()
    assert not rig.mind._pending_announce
    assert rig.post.proactive(), "told, not left to the bracketed line"
    cue = rig.chat.calls[-1][-1]["content"]
    assert "didn't get to read anything" in cue
    assert "the search came back empty" in cue
    assert "Don't guess" in cue and "silksong dlc" in cue
    day = "\n".join(p.read_text() for p in
                    (seeded_vault / "memory" / "episodic").glob("*.md"))
    assert "it didn't come out: reading up on silksong dlc" in day
    assert "came back empty" in day
    assert "finished something I'd started" not in day


async def test_a_reading_that_held_every_page_says_it_found_them(cfg, seeded_vault):
    """Every page held by the model-call ceiling: the first line said rightly
    that the pages were on the shelf, then the telling was cued to say it
    "found nothing to read". The search worked; the pages are held."""
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = False
    why = "reading them would exceed this run's model-call ceiling"
    _research_done(rig, pages=0, shelved=0, held=2, docs=[], found=[],
                   held_why=why, error="research held every page unread")
    await rig.mind.tick()
    rig.clock.advance(max(rig.mind.cadence(), 1.0))
    await rig.mind.tick()
    assert not rig.mind._pending_announce
    cue = rig.chat.calls[-1][-1]["content"]
    assert "found 2 pages" in cue and why in cue and "held" in cue
    assert "came back empty" not in cue
    assert "didn't get to read anything" not in cue
    day = "\n".join(p.read_text() for p in
                    (seeded_vault / "memory" / "episodic").glob("*.md"))
    assert "found pages and held them unread" in day
    assert "came back empty" not in day


def test_came_back_empty_is_kept_for_a_search_that_returned_nothing():
    from yurios.mind.acts import (SEARCH_EMPTY, announce_why,
                                  research_tell_cue, unread)
    from yurios.world import research
    # the host and the mind name the empty search in the same words
    assert research.Researcher._nothing(SEARCH_EMPTY)["error"] == SEARCH_EMPTY
    base = {"kind": "research", "task": "reading up on x", "pages": 0}
    empty = {**base, "error": SEARCH_EMPTY}
    failed = {**base, "error": "the search failed: duckduckgo (CAPTCHA)"}
    closed = {**base, "error": "none of the pages would open"}
    assert [unread(i) for i in (empty, failed, closed)] == ["empty", "failed", "failed"]
    assert "came back empty" in research_tell_cue(empty, "G")
    for item in (failed, closed):
        assert "came back empty" not in research_tell_cue(item, "G")
        assert "came back empty" not in announce_why(item)
        assert item["error"] in research_tell_cue(item, "G")


async def test_a_reading_they_stopped_is_not_reported_back_to_them(cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = False
    _research_done(rig, pages=0, found=[], error="stopped before it finished",
                   stopped=True)
    for _ in range(2):
        await rig.mind.tick()
        rig.clock.advance(max(rig.mind.cadence(), 1.0))
    assert not rig.mind._pending_announce
    assert not rig.post.proactive()


def test_what_is_owed_for_a_reading_is_what_appraise_says():
    from yurios.mind.acts import announce_why, research_to_tell
    empty = {"kind": "research", "deliver": "chat", "pages": 0,
             "error": "the search came back empty"}
    assert research_to_tell(empty)
    assert not research_to_tell({**empty, "error": ""}), "no pages, no failure: nothing"
    assert not research_to_tell({**empty, "goal_id": "g-1"})
    assert not research_to_tell({**empty, "deliver": "vault"})
    assert "came back empty" in announce_why(empty)
    assert "what it found" in announce_why({**empty, "pages": 2})
    assert "timer" in announce_why({"kind": "timer"})


async def test_research_already_told_or_owned_by_a_goal_is_not_told_again(
        cfg, seeded_vault):
    rig = make_mind(cfg, seeded_vault)
    rig.speak.connected = False
    _research_done(rig, announced=True)               # a voice took the cue
    _research_done(rig, id="r2", goal_id="g-1")       # the goal reads its own
    _research_done(rig, id="r3", deliver="vault")     # Gate 2's to mention
    for _ in range(2):
        await rig.mind.tick()
        rig.clock.advance(max(rig.mind.cadence(), 1.0))
    assert not rig.mind._pending_announce
    assert not rig.post.proactive()
