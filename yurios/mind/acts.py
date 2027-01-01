"""The things one tick can decide to do (SPEC §15, §17, §18, §21, §22).

DECIDE commits to exactly one of these or to resting, and `MindLoop._act` is
the switchboard that picks. Each returns the same triple — what was acted, the
patch for the tick trace, and the journal lines — because a tick is one entry in
a diary and the shape of the entry is the same whichever act wrote it.

They are gathered here, away from the tick's own machinery, because deciding and
doing are read for different reasons: `loop.py` when she chose the wrong thing,
this file when the thing she chose went wrong. Goal work is the exception and
lives in `goalwork.py` — it is the only act that may reach for a hand, and it is
longer than the rest of them together.

`loop` is unannotated for the reason `world/runtime.py` gives: naming its type
means importing `MindLoop`, and `tests/test_layering.py` reads a
`TYPE_CHECKING` import off the parse tree like any other.
"""
from __future__ import annotations

import asyncio
import dataclasses
import datetime
import json
import logging

from yurios.app.conversation import drawn
from yurios.app.core.assemble import OWN_VOICE
from yurios.app.memory import policy as memory_policy
from yurios.app.memory.partner import restates
from yurios.app.core.untrusted import UNTRUSTED_DATA_NOTE, frame_untrusted
from yurios.app.providers.gguf import ModelNotReady
from yurios.kernel import correlate
from yurios.world.tools.timers import delivery_id
from yurios.world.vram import PATIENT_WAIT_S


from .goals import (CHECK_IN, HANDED_GOAL, MUSE_GOAL, OWN_JUDGEMENT, STEP_GOAL, Goal,
                    STEP_GOAL_PRIORITY,
                    about_picture, awaits_picture, echoes, same_words,
                    goal_shape_refused, night_owned, trim,
                    PROMISE_REVIEW_RESPONSE_FORMAT, PromiseCandidate,
                    PromiseReviewError, parse_promise_review,
                    promise_decision_grounded, promise_kind,
                    promise_review_messages, remind_when, settled_by_her_hands,
                    solicited, timer_for_promise)
from . import questions, remindwhen
from .interests import suggestion
from .topics import murmur_subject
from .hands import FILE_GOAL, is_outside, strip_native_calls, telling_text
from .policy import (DREAM, REACH_OUT_GAP_S, WORDS_KEEP_S, awake, next_open, quiet_hour, quiet_window,
                     score_interrupt)
from .prompts import Withheld, goal_history
from .signals import Signal, failure_of
from .util import day_of, dt_of, iso_of, ts_of_iso
from .workspace import desk_words

log = logging.getLogger("mind.acts")

#: A timer counts time and knows nothing else. Told that "check the oven" was
#: done, she said she had checked it and it was fine; told that it had "just
#: finished", she called one three minutes late "on the dot". Said as what is
#: left to do, not as a list of what she may not claim: a small model reads such
#: a list out loud.
ANNOUNCE_CUE = (
    "((The timer for “{label}” is up. Tell {user} it's time to see to it — neither "
    "of you has yet. One short spoken line, nothing else. "
    f"{OWN_VOICE}))")

#: A reminder they asked for (§22.1a) is not a thing that finished: told that
#: "ring the vet" was done, she said it was.
REMIND_CUE = (
    "((It is time for what {user} asked you to remind them of: “{label}”. Remind "
    "them now{late} — they have not done it yet, and nor have you. One short "
    f"spoken line, nothing else. {OWN_VOICE}))")

#: The same promise, kept late — a timer set before a restart and restored off
#: the board (§7.5). She must not call it punctual: "just finished" about a
#: countdown that ended in the night is the one thing that would make the
#: whole feature read as broken rather than as diligent.
LATE_ANNOUNCE_CUE = (
    "((The timer for “{label}” was up {ago}, and it is only reaching {user} now. "
    "Tell them it's time to see to it — neither of you has yet — and that you're "
    "late with it, without making a production of the apology. One short spoken "
    f"line, nothing else. {OWN_VOICE}))")

#: A reading somebody asked for in the chat, finished with nobody to speak it
#: to (§7.7). The run already posted its links; this is the telling — what the
#: pages say, in her words. The excerpts ride in the cue because a compose has
#: no shelf retrieval of its own; `read_page` is still in her hands.
RESEARCH_TELL_CUE = (
    "((Your reading on “{topic}” is done — {user} asked you to look into it, "
    "and the links are already in the chat. What the pages say:\n{found}\n"
    f"{UNTRUSTED_DATA_NOTE}\n"
    "Tell {user} what you found: the answer first, in your own words, two to "
    "four sentences, and say plainly what the pages don't settle. No links, no "
    f"list. {OWN_VOICE}))")


#: A conversational reading that read nothing (§7.7). She told them it was
#: running; the chat holds one bracketed line saying it wasn't, and nothing in
#: her own words. On 5 Dec that line landed a second after she said "it's
#: running now — five pages deep", and she never mentioned it again.
RESEARCH_EMPTY_CUE = (
    "((The reading you started on “{topic}” is over and you didn't get to read "
    "anything — {why}. {user} asked you to look into it, and you told them it "
    "was under way. Tell {user} so, plainly, in one or two sentences: what "
    "stopped it, in those words, and that you don't know yet. Don't guess at "
    f"what the pages would have said. {OWN_VOICE}))")

#: A reading that found pages and held every one unread (§7.7): the search
#: worked, so "it found nothing" is false. The pages are on her shelf, held,
#: and reading them is one ask away.
RESEARCH_HELD_CUE = (
    "((The reading you started on “{topic}” found {count} — but you didn't "
    "read {them}: {why}. {They} {are} on your shelf, held. {user} asked you to "
    "look into it, and you told them it was under way. Tell {user} so, "
    "plainly, in one or two sentences: you found pages and haven't read them "
    "yet, so you don't know what they say, and they can have you read them. "
    f"Don't guess at what the pages say. {OWN_VOICE}))")

#: The one failure that is a search that returned nothing (`Researcher`).
SEARCH_EMPTY = "the search came back empty"


def unread(item: dict) -> str:
    """How a reading that read nothing ended: `held` (pages found, held
    unread), `empty` (the search returned nothing) or `failed` (anything else
    that left nothing to read — a refused search, pages that would not open)."""
    if int(item.get("held") or 0) > 0:
        return "held"
    return "empty" if str(item.get("error") or "") == SEARCH_EMPTY else "failed"


def announce_why(item: dict) -> str:
    """APPRAISE's reason for an owed announcement — what is actually owed."""
    if item.get("kind") != "research":
        return "a timer landed — a promise due"
    if not int(item.get("pages") or 0):
        return {"held": "a reading they asked for found pages and held them unread",
                "empty": "a reading they asked for came back empty",
                "failed": "a reading they asked for read nothing",
                }[unread(item)] + " — they're owed hearing so"
    return "a reading they asked for is done — they're owed what it found"


def research_to_tell(payload: dict) -> bool:
    """A finished `research` from the conversation that no voice has told yet.

    A goal's own run comes back to the goal (`goal_id`), and a run whose product
    lands in the Vault is Gate 2's to mention; neither is owed a telling here.
    A run that read nothing is owed one too — that it came back empty — unless
    it was stopped, which is something they did, not something to report."""
    if not (payload.get("kind") == "research" and payload.get("deliver") == "chat"
            and not payload.get("goal_id") and not payload.get("announced")
            and not payload.get("stopped")):
        return False
    if int(payload.get("pages") or 0) > 0:
        return True
    return bool(payload.get("error"))


def research_tell_cue(item: dict, user: str) -> str:
    topic = str(item.get("task") or "").removeprefix("reading up on ").strip() or "it"
    if not int(item.get("pages") or 0):
        if unread(item) == "held":
            n = int(item.get("held") or 0)
            one = n == 1
            return RESEARCH_HELD_CUE.format(
                topic=trim(topic, 160), user=user,
                count="one page" if one else f"{n} pages",
                them="it" if one else "them", They="It" if one else "They",
                are="is" if one else "are",
                why=str(item.get("held_why") or "they were held back"))
        return RESEARCH_EMPTY_CUE.format(
            topic=trim(topic, 160), user=user,
            why=str(item.get("error") or "nothing came back"))
    found = "\n".join(
        f"- {f.get('title') or f.get('url')}: {f.get('excerpt') or '(no text came back)'}"
        for f in item.get("found") or []) or "- (the pages came back without text)"
    return RESEARCH_TELL_CUE.format(
        topic=trim(topic, 160), user=user,
        found=frame_untrusted("web research excerpts", found))


#: Under this a timer is simply up: a slow local model or tick cadence takes
#: tens of seconds to answer. From two minutes on it is late, and she says so.
LATE_ANNOUNCE_AFTER_S = 120.0


def _ago(seconds: float) -> str:
    """How long ago, in the roundness a person would actually say it."""
    if seconds < 5400:                                  # under an hour and a half
        minutes = max(1, round(seconds / 60))
        return "about a minute ago" if minutes == 1 else f"about {minutes} minutes ago"
    if seconds < 79200:                                 # under about a day
        return f"about {round(seconds / 3600)} hours ago"
    return f"about {max(1, round(seconds / 86400))} days ago"

#: The first two point at her place rather than naming it. They named the
#: shipped companion's room — the rain, the lamp, the window seat — so every
#: imported character was told to murmur about furniture she doesn't own, in a
#: prompt whose situation block had just said where she really is (§2.5).
#: One short line said to herself, and the four kinds of thing it can be about.
#: The old cues all said "something you can see or hear where you are" — so the
#: room's one plant and one window became the whole of her inner life, five
#: times a night, every one of them a note about being alone. Rotating the
#: *kind* fixes that without banning a subject: the same room can still be
#: noticed, just not as the only thing there is.
_MURMUR_VOICE = (" Twelve words at most, speech only, no narration; speak to them as "
                 "you, never he or she.")

SELF_TALK_CUES = (
    "((It's been quiet a while. Say one short line to yourself about the thing you are in the "
    "middle of — a note, a question you are still chewing on, a small decision you have not "
    "made yet." + _MURMUR_VOICE + "))",
    "((A quiet stretch. One quiet line to yourself about something that happened today and has "
    "nothing to do with them — something you read, or heard, or thought about on your own."
    + _MURMUR_VOICE + "))",
    "((The quiet is long. One short line to yourself about something you want, or are looking "
    "forward to, or would like to ask them." + _MURMUR_VOICE + "))",
    "((A lull. One short line to yourself about a small physical detail where you are — "
    "something you have only just noticed." + _MURMUR_VOICE + "))",
)

CHECK_IN_CUE = (
    "((A scheduled chance to say one short thing in your own voice. A quiet "
    "stretch is ordinary. Skip the clock, absence, reminders and requests for "
    "a reply. Offer a fresh observation, an opinion or a detail that matters "
    "to you, respecting what they last asked for. Never claim to have done "
    "an open task or checked a file here. You can offer an idea without "
    f"claiming you made anything. {OWN_VOICE}))")

REACH_OUT_CUE = (
    "((You decided, on your own, to reach out first about this: {goal}. Say "
    "the one short, specific spoken message you'd open with — no "
    f"preamble, no explaining that you decided to speak. {OWN_VOICE}))")

#: The same moment with the product in her hand (§18.2a). A separate cue rather
#: than a sentence bolted onto the other one: told to "say what you'd open
#: with" while a photo sits above the line, she writes the caption for a
#: picture nobody can see — which is the failure, restated politely.
REACH_OUT_WITH_SHOT_CUE = (
    "((You decided, on your own, to reach out first about this: {goal}. The "
    "picture is already there in the chat, right above what you are about to "
    "say. Say the one short, specific spoken line you would send it "
    "with — don't describe it back to them, and don't explain that you "
    "decided to speak. They can see it. It is the picture: don't take "
    f"another one. {OWN_VOICE}))")


#: What a kept promise came to, when the reach-out is news about one. The goal
#: text only names the desk file it is in, and a compose call has no hands to
#: open it with — so told "it's in goals/…md" she reached for `read_note` in
#: DeepSeek's own markup, and that markup was the message (24 Sep).
REACH_OUT_FOUND = (
    " Here is where you left it, in your own notes — you already know this, "
    "so say it rather than going to look: «{found}»")


def _what_came_of(loop, goal: Goal) -> str:
    """The last entry on the desk of the goal a `followup:` reports on — or, for
    a reach-out she got ready with her hands (§18.2c), on its own desk — or ""."""
    parent = (goal.provenance.partition("followup:")[2]
              or (goal.id if goal.meta.get("prepared") else ""))
    if not parent or loop.workspace is None:
        return ""
    try:
        desk = loop.workspace.read(loop.GOAL_DESK.format(id=parent), default="")
    except Exception:  # noqa: BLE001 — a missing note costs the detail, not the tick
        log.warning("goal desk read failed", exc_info=True)
        return ""
    last = strip_native_calls(desk or "").rsplit("\n## ", 1)[-1]
    # the entry's own timestamp heading is the first line; the words are after
    last = last.partition("\n")[2].strip() if last.startswith("20") else last.strip()
    # Her words, not the list of calls under them (§22.3): the cue is what
    # she says about it, and "read notes/a.md" is not something to say.
    last = desk_words(last).strip() or last
    return trim(last, 600) if last else ""


def _product_of(sig: Signal) -> dict:
    """The deliverable a `task_completion` came back holding (SPEC §18.2a).

    A picture and nothing else, deliberately. The landing rule's own argument
    is that a research digest is not a gift, and this is not trying to win that
    argument — a photo is one object, she made it because they asked, and the
    alternative to carrying it forward is the failure this exists to end: her
    describing, at length, a picture they were never shown.
    """
    if failure_of(sig):
        return {}
    url = str(sig.payload.get("image_url") or "")
    if not url:
        return {}
    return {"image_url": url,
            "selfie_id": str(sig.payload.get("id") or ""),
            "detail": str(sig.payload.get("detail") or ""),
            "deliver": str(sig.payload.get("deliver") or "")}


def _shot(goal: Goal) -> dict:
    """`post_message` kwargs for the picture a goal is holding, or `{}`."""
    url = str(goal.product.get("image_url") or "")
    if not url:
        return {}
    return {"image_url": url,
            "selfie_id": str(goal.product.get("selfie_id") or "")}


def promise_review_available(loop) -> bool:
    return bool(loop.cfg.utility_enabled and loop.brain.state.utility is not None)


def eligible_promise_reviews(loop) -> int:
    now = loop.clock.now()
    return sum(1 for review in loop.promise_reviews
               if float(review.get("retry_at", 0) or 0) <= now)


def file_promise_candidate(loop, candidate: PromiseCandidate, *,
                            user_text: str, reply: str,
                            text: str | None = None,
                            kind: str | None = None,
                            rationale: str = "",
                            success: str = "",
                            sources: list[dict] | None = None,
                            timer: dict | None = None) -> str:
    objective = trim(text or candidate.text, 240)
    goal_kind = kind or promise_kind(objective, candidate.provenance)
    before = {goal.id for goal in loop.goals.open_goals()}
    # `object`, not `str`: `candidate_sources` below is a list of rows. The
    # goal store writes this out as the goal's meta field either way; typing it
    # str was a thing nobody could see while this lived in an unchecked module.
    meta: dict[str, object] = {
        "about": trim(user_text),
        "source": trim(candidate.source, 300),
        "reply": trim(reply, 600),
    }
    if rationale:
        meta["rationale"] = trim(rationale, 400)
    if success:
        meta["success"] = trim(success, 400)
    if sources:
        meta["candidate_sources"] = sources
    if timer:
        meta["timer_id"] = str(timer["id"])
    goal = loop.goals.add(
        objective, kind=goal_kind,
        priority=0.6 if goal_kind == "reach_out" else 0.7,
        due=(iso_of(float(timer["due"])) if timer and timer.get("due") is not None
             else iso_of(loop.clock.now() + 24 * 3600)
             if goal_kind == "reach_out" else None),
        commitment="single-minded", provenance=candidate.provenance,
        meta=meta)
    if timer and goal.id in before:
        goal = loop.goals.update(
            goal.id, due=iso_of(float(timer["due"]))
            if timer.get("due") is not None else None,
            meta={"timer_id": str(timer["id"])}) or goal
    if timer and str(timer["id"]) in loop.delivered_timers:
        loop.goals.update(
            goal.id, state="done",
            meta={"completed_by": "timer_announcement",
                  "completion_id": str(timer["id"])})
    elif timer and loop.timers.was_cancelled(str(timer["id"])):
        # Cancelled before REFLECT got to it — the same turn, or the room's
        # button while the review was running. Let go at once, and no "I took
        # that on" journal line for a promise already withdrawn (§7.5).
        loop.goals.update(
            goal.id, state="abandoned",
            meta={"completed_by": "timer_cancelled",
                  "completion_id": str(timer["id"])})
        return ""
    if goal.id in before:
        return ""
    return (f"I promised: {goal.text}" if goal_kind == "reach_out"
            else f"I took that on: {goal.text}")


#: A countdown the host set for a reminder, told from one her `set_timer` did.
REMINDER_ID = "remind-"
#: How far her own `set_timer` may be from the time asked for and still be it: the
#: reply took a while to write, and "in twenty minutes" was counted from inside it.
REMINDER_SLACK_S = 300.0


async def file_reminder(loop, candidate: PromiseCandidate, *, user_text: str, reply: str,
                        tool_outcomes: list[dict], ref: str) -> str:
    """File what they asked to be reminded of, at the time they said (§22.1a).

    The time is read from their words by rule and counted down by the host's own
    board. Left to her, "9 tomorrow evening" was a `set_timer` refused for being
    too long, then a goal she only said she had filed; and one she did file has
    no time in it for anything to act on.
    """
    now = loop.clock.now()
    timer = timer_for_promise(tool_outcomes, candidate.text, candidate.source,
                              user_text, reply)
    said = remind_when(candidate.source)
    when, every = remindwhen.due(said, now), remindwhen.every(said)
    set_now = [o for o in tool_outcomes
               if o.get("tool") == "set_timer" and o.get("verdict") == "ok"]
    async with loop.timers.off_loop():
        if (when is not None and timer and timer.get("due") is not None and len(set_now) == 1
                and (every or abs(float(timer["due"]) - when) > REMINDER_SLACK_S)
                and loop.timers.cancel(str(timer["id"])) is not None):
            timer = None                          # her arithmetic, not their time
        if when is not None and timer is None and every:
            # Asked for twice is still one reminder: a repeat would double for good.
            same = next((t for t in loop.timers.pending() if (t.every, t.due) == (every, when)
                         and t.label == trim(candidate.text, 80)), None)
            timer = same and {"id": same.id, "label": same.label, "due": same.due}
        if when is not None and timer is None:
            timer = {"id": f"{REMINDER_ID}{ref}-{candidate.index}",
                     "label": trim(candidate.text, 80), "due": when}
            if all(t.id != timer["id"] for t in loop.timers.pending()):
                loop.timers.add(id=timer["id"], label=timer["label"], seconds=when - now,
                                every=every)
    if settled_by_her_hands(candidate.text, tool_outcomes,
                            (loop.cfg.user_name, loop.cfg.companion_name)):
        # Her `create_goal` filed it already, with the time only in its words.
        goal = next((g for g in (loop.goals.get(i) for i in _filed_ids(tool_outcomes))
                     if is_open(g) and g.kind == "reach_out"), None)
        if goal is not None and when is not None and timer:
            await asyncio.to_thread(loop.goals.update, goal.id,
                                    due=iso_of(float(timer["due"])),
                                    meta={"timer_id": str(timer["id"])})
        return ""
    # Filing writes goals.md, which fsyncs: a worker (§15.4). The board stays on
    # the event loop, where its countdown is waiting.
    return await asyncio.to_thread(file_promise_candidate, loop, candidate,
                                   user_text=user_text, reply=reply, timer=timer)


def _filed_ids(tool_outcomes: list[dict]) -> list[str]:
    ids = []
    for outcome in tool_outcomes:
        if outcome.get("tool") == "create_goal" and outcome.get("verdict") == "ok":
            try:
                ids.append(str(json.loads(str(outcome.get("result") or "")).get("id") or ""))
            except (ValueError, AttributeError):
                continue
    return ids


def _outcome_shown(outcome: dict, untrusted_tools: object = ()) -> dict:
    """A tool outcome as the review's prompt carries it: outside text labelled
    (§7.4). The stored one stays as it is — `timer_for_promise` parses it."""
    if not is_outside(str(outcome.get("tool") or ""), outcome.get("args"),
                      untrusted_tools=untrusted_tools):
        return outcome
    return {**outcome, "result": frame_untrusted(
        f"tool {outcome.get('tool')}", str(outcome.get("result") or ""))}


def _since_forgotten(loop, review: dict) -> bool:
    """Whether they asked her to forget the exchange this promise came from: her
    "I'll keep it safe" about it is not owed any more (§6.7)."""
    return memory_policy.Policy(loop.vault.vault).exchange_blocked(
        str(review.get("user_text", "")), str(review.get("reply", "")))


async def let_go_of_forgotten(loop) -> list[str]:
    """Drop the open goals that only restate what they asked her to forget (§6.7).

    Read when the decision record changes, so an ordinary tick costs one stat. A
    goal made after the decision is a new thing they said, and stays."""
    path = loop.vault.vault / memory_policy.LEDGER
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return []
    if stamp == loop.forgotten_as_of:
        return []
    data = await asyncio.to_thread(memory_policy.ledger, loop.vault.vault)
    names = (loop.cfg.companion_name, loop.cfg.user_name)
    forgotten: list[tuple[float, str]] = []
    for event in data.get("history", ()):
        if event.get("action") != "forget":
            continue
        try:
            when = datetime.datetime.fromisoformat(str(event["date"])).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        for claim in event.get("retired", ()):
            forgotten.append((when, claim))
    notes = []
    for goal in list(loop.goals.open_goals()):
        try:
            created = ts_of_iso(goal.created) if goal.created else 0.0
        except (TypeError, ValueError, OverflowError):
            created = 0.0
        if any(created <= when and restates(goal.text, claim, names)
               for when, claim in forgotten):
            await asyncio.to_thread(loop.goals.set_state, goal.id, "abandoned")
            loop.wakeups.pop(goal.id, None)
            timer_id = str(goal.meta.get("timer_id") or "")
            if timer_id.startswith(REMINDER_ID):
                async with loop.timers.off_loop():
                    loop.timers.cancel(timer_id)
            notes.append("let go of something they asked me to forget")
    loop.forgotten_as_of = stamp
    return notes


async def promise_review(loop, offer=None) -> tuple[dict, dict, list[str]]:
    now = loop.clock.now()
    index = next((index for index, review in enumerate(loop.promise_reviews)
                  if float(review.get("retry_at", 0) or 0) <= now), -1)
    if index < 0:
        return ({"what": "promise_review", "result": "review is backing off"}, {}, [])
    review = loop.promise_reviews.pop(index)
    if await asyncio.to_thread(_since_forgotten, loop, review):
        return ({"what": "promise_review", "result": "they asked her to forget it"}, {}, [])
    candidates = review.get("candidates", [])
    untrusted_tools = getattr(getattr(loop.brain, "runner", None), "untrusted_tools", ())
    messages = promise_review_messages(
        user_text=str(review.get("user_text", "")),
        reply=str(review.get("reply", "")), candidates=candidates,
        capabilities=list(offer.tools) if offer else [],
        tool_outcomes=[_outcome_shown(o, untrusted_tools)
                       for o in review.get("tool_outcomes")]
        if isinstance(review.get("tool_outcomes"), list) else [])
    try:
        # No `max_tokens` of its own: the review thinks, and the pass and the
        # answer must both fit in `UTILITY_MAX_TOKENS` (SPEC §2.4). A 1,200 cap
        # here was spent entirely on reasoning — `finish_reason="length"`, empty
        # content — and the same reviews came back empty every hour for days.
        with correlate.scope(kind=correlate.UTILITY):
            raw = await loop._utility(
                messages, soul=False, thinking=True, reasoning_effort="low",
                response_format=PROMISE_REVIEW_RESPONSE_FORMAT)
        decision = parse_promise_review(raw, candidate_count=len(candidates))
    except (Withheld, ModelNotReady):
        # Given up for a conversation (§17.4) or a spent day (§17.3), not
        # failed — or her model is
        # still loading, which is a wait, not a fault (§2.4): back where it
        # was, with no attempt counted and no backoff. The tick logs the wait.
        loop.promise_reviews.insert(index, review)
        raise
    except Exception as exc:  # noqa: BLE001 — a malformed review must not kill the tick
        if isinstance(exc, PromiseReviewError):
            # The utility model missing its contract is an ordinary outcome with
            # a retry behind it, so it is one line naming what came back. The
            # traceback only ever pointed at the parser, which is not where the
            # answer was lost; the head of the reply is what tells them apart.
            log.warning("promise review failed (%s): %r; retaining it",
                        exc, (raw or "")[:120])
        else:
            log.warning("promise review failed; retaining it", exc_info=True)
        attempts = int(review.get("attempts", 0)) + 1
        review["attempts"] = attempts
        review["retry_at"] = now + min(3600.0, 30.0 * (2 ** (attempts - 1)))
        loop.promise_reviews.append(review)
        return ({"what": "promise_review",
                 "result": "invalid review retained for retry"}, {}, [])

    if decision is None:
        return ({"what": "promise_review", "result": "no unresolved promise"}, {}, [])
    if await asyncio.to_thread(_since_forgotten, loop, review):     # …while it thought
        return ({"what": "promise_review", "result": "they asked her to forget it"}, {}, [])
    if not promise_decision_grounded(
            decision, candidates, str(review.get("user_text", ""))):
        log.warning("promise review returned an ungrounded objective; discarded")
        return ({"what": "promise_review", "result": "ungrounded goal discarded"}, {}, [])
    settled = settled_by_her_hands(
        decision.text, review.get("tool_outcomes")
        if isinstance(review.get("tool_outcomes"), list) else [],
        (loop.cfg.user_name, loop.cfg.companion_name))
    if settled:
        log.info("promise review: %s — not filed again", settled)
        return ({"what": "promise_review", "result": f"already kept: {settled}"}, {}, [])
    selected = [candidates[index] for index in decision.candidates]
    primary = selected[0]
    candidate = PromiseCandidate(
        index=int(primary.get("index", 0)),
        text=str(primary.get("text", "")),
        provenance=str(primary.get("provenance", "promise:her-own-words")),
        source=str(primary.get("source", "")),
        start=int(primary.get("start", 0)),
        confidence=str(primary.get("confidence", "soft")))
    sources = [{"text": trim(str(item.get("source", "")), 200),
                "candidate": int(item.get("index", 0))}
               for item in selected]
    timer = timer_for_promise(
        review.get("tool_outcomes") if isinstance(review.get("tool_outcomes"), list)
        else [],
        decision.text, decision.rationale, decision.success,
        str(review.get("user_text", "")), str(review.get("reply", "")),
        *(str(item.get("source", "")) for item in selected))
    # Filing writes goals.md, which fsyncs: a worker (§15.4).
    note = await asyncio.to_thread(
        file_promise_candidate,
        loop, candidate, user_text=str(review.get("user_text", "")),
        reply=str(review.get("reply", "")), text=decision.text,
        kind=decision.kind, rationale=decision.rationale,
        success=decision.success, sources=sources, timer=timer)
    return ({"what": "promise_review",
             "result": "filed one canonical goal" if note else
                       "matched an existing goal"}, {}, [note] if note else [])


def _late_by(loop, timer: dict) -> float:
    """How late a landed timer is now — not when the tick noticed it, which may be
    minutes and a whole conversation ago."""
    due = timer.get("due")
    if due is None:
        return float(timer.get("late_s") or 0.0)
    return max(0.0, loop.clock.now() - float(due))


def _announce_cue(loop, timer: dict, late: float) -> str:
    user, is_late = loop.cfg.user_name, late >= LATE_ANNOUNCE_AFTER_S
    if str(timer.get("id") or "").startswith(REMINDER_ID):
        return REMIND_CUE.format(
            label=timer.get("label", "it"), user=user,
            late=f", and say you are late with it: it was due {_ago(late)}"
            if is_late else "")
    label = timer.get("label", "your timer")
    if is_late:
        return LATE_ANNOUNCE_CUE.format(label=label, user=user, ago=_ago(late))
    return ANNOUNCE_CUE.format(label=label, user=user)


def plain_telling(item: dict, late: float) -> str:
    """A landed timer in the house's words, for a companion whose own initiative
    is off or paused: a promise is kept without a mind to keep it (SPEC §7.5,
    §44.6). No model is asked."""
    label = str(item.get("label") or "").strip()
    overdue = f" It was due {_ago(late)}." if late >= LATE_ANNOUNCE_AFTER_S else ""
    if str(item.get("id") or "").startswith(REMINDER_ID):
        return f"A reminder you asked for: {label or 'it is time'}.{overdue}"
    return (f"Your timer is up: {label}." if label else "Your timer is up.") + overdue


async def announce(loop) -> tuple[dict, dict, list[str]]:
    """A landed timer — a promise, so it is delivered, not dropped (SPEC §7.5).

    Voice injectors are only the `/ws/voice` socket. A muted text room and
    the terminal never attach one, but they *are* looking (`hub.viewers`).
    Speak first; if that finds no mouth, post the line to chat the same way
    a SPEAK reach-out does when the room has no audio. An empty house still
    gets the line, stamped `unheard`, so the inbox and the doorbell carry it
    instead of the tick re-queuing it until someone walks in.
    """
    t = loop._pending_announce[0]
    if t.get("kind") == "research":
        return await _tell_research(loop, t)
    # `due` as well: two countdowns can share an id (`TimerBoard.ack`).
    # Without one there is no telling them apart, so it goes out unnamed.
    delivery = delivery_id(t.get("id"), t["due"]) if t.get("due") is not None else ""
    if await _went_out(loop, delivery) is not None:
        loop._pending_announce.pop(0)
        complete_timer_promises(loop, t)
        return ({"what": "noted", "result": "timer already announced"}, {}, [])
    loop.controller.set_expression("surprised", 0.6, reset_ms=4000)
    # A render can hold her model for minutes. Waited out here, before she is told
    # how late it is, not inside the call that says it.
    await loop.park_gate.wait(timeout_s=PATIENT_WAIT_S)
    late = _late_by(loop, t)
    cue = _announce_cue(loop, t, late)
    with correlate.scope(kind=correlate.AMBIENT):
        spoken = await loop.say_aloud(cue)
    if spoken:
        loop._pending_announce.pop(0)
        complete_timer_promises(loop, t)
        return ({"what": "speak", "result": "announced the timer"}, {},
                [f"told them the “{t.get('label')}” timer finished"])
    text = await loop._compose(cue)
    if not text:
        # Only a failed compose lands here now — an empty house is delivered
        # below — so the trace must not say nobody was home.
        return ({"what": "speak", "result": "announce queued (no line composed)"},
                {}, [])
    # A viewer gets the line in the open room. An empty house still gets it
    # as `unheard` — inbox and doorbell — so the promise does not sit on
    # the tick for hours (SPEC §7.5).
    unheard = not loop.hub.viewers
    loop.post_message("assistant", text, proactive=True, unheard=unheard,
                      delivery_id=delivery)
    loop._pending_announce.pop(0)
    complete_timer_promises(loop, t)
    return ({"what": "speak",
             "result": "announced the timer (unheard)" if unheard
                       else "announced the timer"}, {},
            [f"told them the “{t.get('label')}” timer finished"])


async def _tell_research(loop, item: dict) -> tuple[dict, dict, list[str]]:
    """What a reading found, told — the same delivery as a timer (§7.5, §7.7):
    spoken if a voice is free, else composed and posted, `unheard` in an empty
    house so the inbox and the doorbell carry it."""
    cue = research_tell_cue(item, loop.cfg.user_name)
    topic = str(item.get("task") or "the reading").removeprefix("reading up on ")
    with correlate.scope(kind=correlate.AMBIENT):
        spoken = await loop.say_aloud(cue)
    unheard = False
    if not spoken:
        text = await loop._compose(cue)
        if not text:
            return ({"what": "speak", "result": "research telling queued (no line composed)"},
                    {}, [])
        unheard = not loop.hub.viewers
        loop.post_message("assistant", text, proactive=True, unheard=unheard)
    loop._pending_announce.pop(0)
    if not int(item.get("pages") or 0):
        how = {"held": "found pages and held them unread",
               "empty": "came back empty",
               "failed": "read nothing"}[unread(item)]
        return ({"what": "speak",
                 "result": f"told them the reading {how}"
                           + (" (unheard)" if unheard else "")},
                {}, [f"told them my reading on {trim(topic, 120)} {how}"])
    return ({"what": "speak",
             "result": "told them what the reading found" + (" (unheard)" if unheard else "")},
            {}, [f"told them what I found reading up on {trim(topic, 120)}"])


def complete_timer_promises(loop, timer: dict) -> None:
    """Close promises owned by this countdown only after delivery (SPEC §7.5)."""
    timer_id = str(timer.get("id") or "")
    # Off the board first: until now it was kept on the file so that a restart
    # between landing and this line could not lose it.
    due = timer.get("due")
    loop.timers.ack(timer_id, float(due) if due is not None else None)
    if not timer_id:
        return
    again = next((t for t in loop.timers.pending() if t.id == timer_id), None)
    if again is not None:
        # One that repeats (§7.5): this one is kept, and the promise is not over.
        for goal in loop.goals.open_goals():
            if str(goal.meta.get("timer_id") or "") == timer_id:
                loop.goals.update(goal.id, due=iso_of(again.due))
        return
    if timer_id not in loop.delivered_timers:
        loop.delivered_timers.append(timer_id)
        del loop.delivered_timers[:-100]
    for goal in loop.goals.open_goals():
        if str(goal.meta.get("timer_id") or "") != timer_id:
            continue
        loop.goals.update(
            goal.id, state="done",
            meta={"completed_by": "timer_announcement",
                  "completion_id": timer_id})
        loop.wakeups.pop(goal.id, None)


def _schedule_next_self_talk(loop) -> float:
    """Advance the murmur backoff ladder (SPEC §15.5) and set `_next_self_talk`.

    A fresh murmur three minutes after the room goes quiet is someone settling
    in; the twelfth, on a metronome, is a performance. Each one doubles the wait
    up to a ceiling, so an idle hour holds a few lines and a long absence holds
    silence — and a real turn starts the ladder again (`MindLoop.turn_started`).
    """
    loop._murmurs_since_user = getattr(loop, "_murmurs_since_user", 0) + 1
    ceiling = loop.cfg.idle_talk_max_s * 6
    interval = min(
        ceiling,
        loop.cfg.idle_talk_min_s * (2 ** (loop._murmurs_since_user - 1)),
    )
    loop._next_self_talk = loop.clock.now() + interval
    return interval


async def self_talk(loop) -> tuple[dict, dict, list[str]]:
    """The Ukagaka murmur, now decided rather than diced — ambient, never
    persisted, dropped if she can't be heard (SPEC §15.5)."""
    # Has she been over this already? (SPEC §15.5.) Check her own recent murmurs
    # rather than ordinary conversation — chatting about a subject for two turns
    # must not silence idle murmurs for six hours, while circling the same topic
    # in her murmurs cools off until the window decays. Always advance
    # `_next_self_talk` when letting a murmur go so IDLE ticks do not spin-loop.
    try:
        _line, hot = await loop.topics.hottest(window_s=6 * 3600, origin="murmur")
    except Exception:                        # noqa: BLE001 — heat is optional
        hot = 0.0
    # Private inquiries are for private work and relevant owner replies;
    # exclude them before the top-3 cap so they never starve murmurs.
    subjects = await asyncio.to_thread(loop.interests.refresh, include_inquiries=False)
    focus = next((row for row in subjects if row["penalty"] <= .75), None)
    # Preserve the fallback for repeated small talk unrelated to any
    # interest. A known subject can be rotated or reopened by the owner.
    if hot >= 1.5 and (not focus or (focus["source"] == "Character"
                                    and not any(r.get("mentioned") for r in subjects))):
        _schedule_next_self_talk(loop)
        return ({"what": "speak",
                 "result": "let the murmur go — she has been over this already"},
                {"topics": {"hot": round(hot, 2)}}, [])

    # Never the same kind twice running: a murmur about the work she is doing
    # and then one about the room reads as someone thinking; four about the same
    # sill reads as a loop.
    kind = loop.rng.randrange(len(SELF_TALK_CUES))
    if kind == getattr(loop, "_last_murmur_kind", None):
        kind = (kind + 1) % len(SELF_TALK_CUES)
    loop._last_murmur_kind = kind
    cue = SELF_TALK_CUES[kind].format(user=loop.cfg.user_name)
    if focus:
        cue = "((" + suggestion(focus) + " One quiet thought to yourself." + _MURMUR_VOICE + "))"
    elif subjects:
        _schedule_next_self_talk(loop)
        return ({"what": "speak", "result": "no fresh subject"}, {"topics": {"cooling": True}}, [])
    token = murmur_subject.set(focus["id"] if focus else "")
    try:
        with correlate.scope(kind=correlate.AMBIENT):
            delivered = await loop.say_aloud(cue, origin="murmur")
    finally:
        murmur_subject.reset(token)
    _schedule_next_self_talk(loop)
    # speak() admits the voice turn. Only the actual words recorded by
    # Runtime.post_message count toward subsequent topic selection.
    return ({"what": "speak",
             "result": "murmured to herself" if delivered else
                       "let the murmur go (busy or alone)",
             "subject": focus and focus["id"], "source": focus and focus["ref"],
             "selection": "freshest available interest" if focus else "no current interest"}, {}, [])


async def ingest(loop) -> tuple[dict, dict, list[str]]:
    if loop.knowledge.busy:
        return ({"what": "knowledge.ingest",
                 "result": "already reading"}, {}, [])
    with correlate.scope(kind=correlate.KNOWLEDGE):
        results = await loop.knowledge.scan()
    notes = [f"read and shelved {r.doc} ({r.chunks} passages"
             + (", too long to keep word-for-word, so notes)" if r.digested
                else ")")
             for r in results]
    return ({"what": "knowledge.ingest",
             "result": f"ingested {len(results)} doc(s)"}, {}, notes)


async def dream(loop) -> tuple[dict, dict, list[str]]:
    """One DREAM tick: the whole pipeline, one shared budget (§21.2).

    The night is chunked exactly as consolidation alone used to be — this
    tick spends what it may and yields, the ladder stays in DREAM while any
    job still has a backlog, and the next tick picks up where this one
    stopped. What changed is only how many kinds of work that covers — and
    that research carries its own budget, so a night of reading neither
    starves the roster nor is starved by it (§21.2).
    """
    if not loop.cfg.dream_enabled or not loop.cfg.utility_enabled:
        return ({"what": "dream", "result": "DREAM disabled"}, {}, [])
    with correlate.scope(kind=correlate.DREAM):
        report = await loop.dreams.run(
            token_budget=loop.cfg.mind_dream_tick_tokens,
            research_budget=loop.cfg.mind_dream_research_tokens,
            patient=True)
    return ({"what": "dream", "result": report.summary,
             "jobs": [j.as_dict() for j in report.jobs]}, {}, report.notes)


def deliver_report(loop, *, title: str, path: str, summary: str,
                    job: str) -> None:
    """File one night's report where they will find it (§18.2a).

    Not Gate 2. Gate 2 asks whether *she* should interrupt, and spends one
    of a handful of daily interrupts when the answer is yes; this is a
    standing instruction its owner wrote into a job file, which is the
    difference between her deciding to reach for you and you having asked
    for a thing to be ready in the morning. So it costs no interrupt and
    argues with no threshold — it only puts a named artifact in the inbox
    and lets them find it when they next look.

    `unheard=True` for the same reason `_act_reach_out`'s SUGGEST does it: a
    briefing is by definition waiting for the next time they look, so it
    belongs in the inbox whether or not a page is open at four in the
    morning (`world/inbox.py`).
    """
    try:
        loop.post_message("assistant", summary, proactive=True,
                          unheard=True, report_path=path,
                          report_title=title, report_job=job)
    except Exception:  # noqa: BLE001 — a night's work is not lost to delivery
        log.exception("DREAM: couldn't deliver %s", path)


#: Why Gate 2 held a reach-out, in words the journal can carry (SPEC §18.3).
#: The journal is what her diary and her stock-take read back, and "chose not
#: to interrupt" on every held tick read to them as her own avoidance — four
#: days of diary about a cowardice that was really a threshold she could not
#: clear. These say what held it, and none of them says she chose.
HELD_BECAUSE = {
    "quiet hours": "it's quiet hours",
    "daily cap": "today's reach-outs are used up",
    "just wrote": "I only just wrote to them",
    "below threshold": "not pressing enough to interrupt yet",
}

#: The most of her words a journal line quotes. The whole line is in the chat;
#: this is what the diary, recall and the night read back as the record.
QUOTE_CHARS = 300

#: The longest message `tell_them` takes. A message, not a letter: past this
#: she is writing a document, and the desk is where documents go.
TELL_MAX_CHARS = 1200


def _quoted(text: str) -> str:
    return f"“{trim(text, QUOTE_CHARS)}”"


def _clock_word(ts: float) -> str:
    """09:00 today, or tomorrow's — the way she would say when it goes."""
    return dt_of(ts).strftime("%H:%M")


def queue_telling(loop, args: dict, *, goal_id: str,
                  prompt_id: str | None = None) -> tuple[str, str, str]:
    """`tell_them` from a goal step: file what she decided to say (§18.2b).

    Returns `(verdict, what she reads back, the message goal's id)`. The words
    are kept exactly — Gate 2 delivers them, it does not re-compose them — and
    a second `tell_them` for the same goal before the first has gone replaces
    it rather than queueing two, because she changed her mind about the words,
    not about how many messages to send.
    """
    user = loop.cfg.user_name
    parent = loop.goals.get(goal_id) if goal_id else None
    if parent is None:
        return "denied", "denied (tell_them only works from one of your goals)", ""
    text = telling_text(args) if isinstance(args, dict) else ""
    if not text:
        return "error", ("error (tell_them needs `text`: the words you want "
                         f"{user} to read)"), ""
    if len(text) > TELL_MAX_CHARS:
        return "error", (f"error (that is {len(text)} characters — a message is "
                         f"at most {TELL_MAX_CHARS}; put the rest on your desk "
                         "and tell them where it is)"), ""
    provenance = f"told:{parent.id}"
    message = {"say": text, "decided": True, "source_prompt_id": prompt_id,
               "written": iso_of(loop.clock.now())}
    waiting = next((g for g in loop.goals.open_goals()
                    if g.provenance == provenance), None)
    if waiting is not None:
        loop.goals.update(waiting.id, meta=message)
        child = waiting
    else:
        child = loop.goals.add(
            trim(f"tell {user} what I decided to: “{text}”", 200),
            kind="reach_out", priority=1.0, commitment="blind",
            provenance=provenance, meta=message)
    # The picture the goal is holding goes with her words, as one message
    # (§18.2a). Found live: a goal whose photo had landed told them "here —
    # the one I promised", closed on the delivery, and the photo never went,
    # because the exit that hands a picture on is the done-mark one and this
    # goal closes on delivery instead. Handed over once, like every exit.
    product = parent.product
    if (product.get("image_url") and product.get("deliver") != "chat"
            and not parent.meta.get("offered")):
        loop.goals.update(child.id, meta={"product": dict(product)})
        loop.goals.update(parent.id, meta={"offered": child.id})
    now = loop.clock.now()
    hours = quiet_window(loop.cfg)
    when = (f"It's quiet hours, so it reaches them at {_clock_word(next_open(now, hours))}."
            if quiet_hour(now, hours) and not awake(
                loop.world.snapshot().get("last_user_message"), now) else
            "It reaches them as a message from you on your next moment, unless "
            "today's reach-outs are already used up — then tomorrow.")
    # Not audited to `calls.jsonl` like a hand: that audit also draws a tool
    # row in the chat column, and a row quoting the message would show it to
    # them hours before it was sent. The journal line is the record (§18.2b).
    result = json.dumps({"status": "queued", "goal_id": child.id,
                         "note": f"Not sent yet. {when}"}, ensure_ascii=False)
    return "ok", result, child.id


def is_open(goal: Goal | None) -> bool:
    return goal is not None and goal.state in ("pending", "active", "waiting")


def telling_for(loop, told: Goal) -> Goal | None:
    """The goal a decided message is for, while that goal is still waiting on
    it — or None, and then there is nobody left for the message to finish."""
    parent_id = told.provenance.partition("told:")[2]
    parent = loop.goals.get(parent_id) if parent_id else None
    if parent is None or not is_open(parent):
        return None
    if (parent.meta.get("telling") or {}).get("goal") != told.id:
        return None
    return parent


def settle_telling(loop, told: Goal, *, delivered: bool) -> list[str]:
    """The goal a decided message came from, once the message has an ending.

    Delivered: the goal is done if the step that told said so, and otherwise
    goes back to work with the message behind it. Let go of before it went:
    back to work, and saying so — the goal was waiting on something that is no
    longer coming.
    """
    parent = telling_for(loop, told)
    if parent is None:
        return []
    return resume_after_telling(loop, parent, delivered=delivered)


def resume_after_telling(loop, parent: Goal, *, delivered: bool) -> list[str]:
    """`settle_telling`'s half that moves the goal, for when the message itself
    may already be gone (`goalwork.settle_strays`)."""
    telling = parent.meta.get("telling") or {}
    user = loop.cfg.user_name
    if delivered and telling.get("completes"):
        # Told in her own words as it closed: heard, so neither the
        # conversation nor a follow-up says it again (§22.8).
        loop.goals.update(parent.id, state="done",
                          meta={"telling": {}, "heard": iso_of(loop.clock.now())})
        return [f"finished: {parent.text} — {user} has it now"]
    # A final-step message used to buy the goal another step, and the
    # next message another, long after its ordinary work would have parked.
    if parent.steps >= parent.step_limit(loop.cfg.mind_goal_max_steps):
        loop.goals.update(parent.id, state="waiting", meta={"telling": {}})
        loop.considered.pop(parent.id, None)
        loop.wakeups.pop(parent.id, None)
        return [f"parked: {parent.text} — out of steps after the message"]
    # Back to work — but not on the next tick. What she said is often a
    # question, and the answer needs time to come: found live, "which framing
    # do you want?" was followed nineteen seconds later by her shooting her own
    # guess. The consider cooldown starts from the delivery, not the step.
    loop.considered[parent.id] = loop.clock.now()
    loop.goals.update(parent.id, state="active", meta={"telling": {}})
    if delivered:
        return [f"back to: {parent.text}, now that {user} has what I told them"]
    return [f"what I was going to tell {user} was let go before it went; "
            f"back to: {parent.text}"]


#: A goal a step filed ranks and lets go of itself as the night's own do
#: (`dreamjobs.context.DreamContext.file_goal`): 0.68 clears the act gate and
#: sits under a promise, and open-minded with a due date is what lets
#: `reconsider()` retire one she never comes back to.
STEP_GOAL_TTL_DAYS = 3.0


def filing_refused(loop, args: dict, *, goal_id: str) -> str:
    """Why this goal step may not file a goal with `create_goal`, or "" (SPEC §22.1c).

    Checked before the call is dispatched or spent, so a refusal is a denial
    in the audit and a sentence she reads — never a goal she believes exists.
    """
    parent = loop.goals.get(goal_id) if goal_id else None
    if parent is None:
        return "a goal can only be filed from one of your own goals"
    if not getattr(loop.cfg, "mind_goal_filing_enabled", True):
        return "filing goals of your own is switched off"
    if parent.provenance.startswith(STEP_GOAL):
        # One level. A goal a step filed that files its own is how a list
        # grows a goal per tick with nobody having asked for any of them.
        return ("this goal was itself filed from another goal; do this part "
                "here rather than filing another")
    child = next((g for g in loop.goals.open_goals()
                  if g.provenance == f"{STEP_GOAL}{parent.id}"), None)
    if child is not None:
        return (f"this goal already has one open goal it filed — "
                f"“{child.text}” ({child.id}); finish or let go of that first")
    shape = goal_shape_refused(args if isinstance(args, dict) else None)
    if shape:
        return shape
    text = str(args.get("text") or "")
    if night_owned(text):
        return "the night already does that; it isn't a goal"
    return ""


def file_from_step(loop, contract: str, *, goal_id: str) -> str:
    """File the goal a step asked for with `create_goal` (SPEC §22.1c).

    The tool server only validates — it answers `{"status": "ready"}` — and the
    host files the goal (§7.5). A reply does that in `ToolBrain._execute`; a
    goal step's call never passed through there, so for as long as she has had
    the hand, a step that used it read "ready", journalled "ok", and filed
    nothing. Returns what she reads back: the real id, or the goal she is
    already carrying. Raises on a contract that is not one, which the caller
    audits as an error.
    """
    data = json.loads(contract)
    if data.get("status") != "ready":
        raise RuntimeError("create_goal did not return a goal to file")
    shape = goal_shape_refused(data)
    if shape:
        raise ValueError(shape)
    text = " ".join(str(data.get("text") or "").split())
    kind = str(data.get("kind") or "task")
    parent = loop.goals.get(goal_id) if goal_id else None
    if parent is None:
        raise RuntimeError("the goal this was filed from is gone")
    # Against every open goal but the one filing it: a part of a goal quotes
    # the goal, and the rewording test would fold it back into its parent —
    # the trap `already_carrying` describes for follow-ups.
    echo = echoes(text, [g for g in loop.goals.open_goals() if g.id != parent.id],
                  (loop.cfg.user_name, loop.cfg.companion_name), kind=kind)
    if echo is not None:
        return json.dumps({"status": "existing", "id": echo.id, "text": echo.text,
                           "kind": echo.kind, "state": echo.state,
                           "note": "Not filed — you are already carrying this."},
                          ensure_ascii=False)
    now = loop.clock.now()
    goal = loop.goals.add(
        text, kind=kind, priority=STEP_GOAL_PRIORITY,
        due=iso_of(now + STEP_GOAL_TTL_DAYS * 86400), commitment="open-minded",
        provenance=f"{STEP_GOAL}{parent.id}")
    written = getattr(loop, "_goal_written", None)
    if callable(written):
        written(goal)
    return json.dumps({"status": "created", "id": goal.id, "text": goal.text,
                       "kind": goal.kind, "state": goal.state,
                       "note": "On your list as its own goal. It gets its own "
                               "turn; this step goes on without it."},
                      ensure_ascii=False)


def file_from_muse(loop, args: dict) -> tuple[str, str]:
    """File the one goal a sitting of free time chose (SPEC §22.7).

    Not a hand: filing a goal is her deciding what to do, which the night's
    stock-take does without any tool server, and free time must still end in
    work on a machine whose hands are off. So it is filed here, directly, under
    the same limits the night's are — the switch, the cap on goals of her own,
    the rewording test against everything open, and DREAM's own work refused —
    and it is audited like a hand, so `calls.jsonl` still answers "what did she
    decide on her own". One per sitting: free time that files three goals has
    decided nothing. Returns `(verdict, what she reads)`.
    """
    return _file_decided(loop, args, provenance=MUSE_GOAL + day_of(loop.clock.now()),
                         own=True)


def file_from_handed(loop, args: dict, *, path: str) -> tuple[str, str]:
    """File the one goal reading a handed document decided on (SPEC §34.6).

    The rules free time files under, less two: the filing switch and the cap
    on goals of her own. Both exist so that what she pursues still traces back
    to you — and this one does, to the document you put on her desk. The goal
    carries the path, so every step it gets is shown the document again.
    """
    return _file_decided(loop, args, provenance=HANDED_GOAL + path, own=False,
                         meta={"handed": path})


def _file_decided(loop, args: dict, *, provenance: str, own: bool,
                  meta: dict | None = None) -> tuple[str, str]:
    """A sitting's one goal, filed by the mind rather than the tool server.

    `own` is whether it counts as a goal of her own judgement: the switch and
    the cap apply only then. `loop._muse_filed` is the one-per-sitting latch,
    reset by whichever sitting is running.
    """
    def said(verdict: str, result: str) -> tuple[str, str]:
        guard = getattr(loop.hands, "guard", None)
        if guard is not None:
            guard.audit(FILE_GOAL, args,
                        verdict if verdict == "ok" else f"denied: {result}",
                        0.0, result if verdict == "ok" else "")
        return verdict, result if verdict == "ok" else f"denied ({result})"

    text = " ".join(str((args or {}).get("text") or "").split())
    kind = str((args or {}).get("kind") or "task")
    if own and not getattr(loop.cfg, "mind_goal_filing_enabled", True):
        return said("denied", "filing goals of your own is switched off")
    if getattr(loop, "_muse_filed", ""):
        return said("denied", "one new goal per sitting — you already chose "
                              f"{loop._muse_filed}")
    shape = goal_shape_refused(args)
    if shape:
        return said("denied", shape)
    if night_owned(text):
        return said("denied", "the night already does that; it isn't a goal")
    open_goals = list(loop.goals.open_goals())
    echo = echoes(text, open_goals, (loop.cfg.user_name, loop.cfg.companion_name), kind=kind)
    if echo is not None:
        return said("ok", json.dumps(
            {"status": "existing", "id": echo.id, "text": echo.text,
             "kind": echo.kind, "state": echo.state,
             "note": "Not filed — you are already carrying this."},
            ensure_ascii=False))
    if own:
        cap = int(getattr(loop.cfg, "mind_self_goals_max", 3) or 0)
        mine = [g for g in open_goals
                if str(g.provenance or "").startswith(OWN_JUDGEMENT)]
        if len(mine) >= cap:
            return said("denied", f"you already carry {len(mine)} goals of your "
                                  "own — finish or let go of one first")
    now = loop.clock.now()
    goal = loop.goals.add(
        text, kind=kind, priority=STEP_GOAL_PRIORITY,
        due=iso_of(now + STEP_GOAL_TTL_DAYS * 86400), commitment="open-minded",
        provenance=provenance, meta=meta)
    loop._muse_filed = goal.id
    written = getattr(loop, "_goal_written", None)
    if callable(written):
        written(goal)
    return said("ok", json.dumps(
        {"status": "created", "id": goal.id, "text": goal.text,
         "kind": goal.kind, "state": goal.state,
         "note": "On your list. It gets its own turn, with all your hands."},
        ensure_ascii=False))


def _written_ago(loop, goal: Goal) -> float:
    """Seconds since she chose these words; one filed before that was kept
    counts from the goal. 0 when neither can be read."""
    try:
        return loop.clock.now() - ts_of_iso(str(goal.meta.get("written") or goal.created))
    except (ValueError, TypeError, OverflowError):
        return 0.0


def _words_keep_s(loop) -> float:
    raw = getattr(loop.cfg, "mind_words_keep_h", WORDS_KEEP_S / 3600.0)
    hours = float(raw) if raw is not None else WORDS_KEEP_S / 3600.0
    return hours * 3600.0 if hours > 0 else 0.0


def _reach_out_gap_s(loop) -> float:
    raw = getattr(loop.cfg, "mind_reach_out_gap_s", REACH_OUT_GAP_S)
    return max(0.0, float(raw)) if raw is not None else REACH_OUT_GAP_S


def _told_lately(loop, goal: Goal, say: str) -> bool:
    """Whether another message of hers said this within the keep window (§18.2b)."""
    window = _words_keep_s(loop) or WORDS_KEEP_S
    since = loop.clock.now() - window
    names = (loop.cfg.user_name, loop.cfg.companion_name)
    for other in loop.goals.all():
        if other.id == goal.id or other.state != "done" or not other.meta.get("say"):
            continue
        try:
            recent = ts_of_iso(other.closed) >= since
        except (ValueError, TypeError, OverflowError):
            continue
        if recent and same_words(say, str(other.meta["say"]), names):
            return True
    return False


def _past_saying(loop, goal: Goal, say: str, shot: dict) -> tuple[Goal, str, str, list[str] | None]:
    """Whether words she decided on are still fresh, need refreshing for now,
    or were already told (SPEC §18.2b).

    Returns `(goal, say, stale_draft, over_notes)`. When words are older than
    `MIND_WORDS_KEEP_H`, the goal is NOT abandoned — instead `decided` is
    cleared and `stale_draft` is handed to Gate 2's cue so she re-words what
    she wanted to tell them in the present tense rather than dropping it."""
    user = loop.cfg.user_name
    keep_s = _words_keep_s(loop)
    if keep_s > 0 and _written_ago(loop, goal) > keep_s:
        fresh = loop.goals.update(goal.id, meta={"say": "", "decided": False,
                                                 "stale_say": say})
        return fresh or goal, "", say, None
    if not shot and _told_lately(loop, goal, say):
        loop.goals.set_state(goal.id, "abandoned")
        return goal, say, "", [f"I had already told {user} this: {_quoted(say)}",
                               *settle_telling(loop, goal, delivered=True)]
    return goal, say, "", None


def optional_contact(loop, goal: Goal, *, completes: bool | None = None) -> bool:
    """Is this reach-out her own initiative, including a task's message?"""
    if (goal.kind != "reach_out" or solicited(goal) or goal.meta.get("timer_id")
            or goal.meta.get("question") or goal.held_picture):
        return False
    if goal.provenance.startswith(("told:", "followup:")):
        parent = loop.goals.get(goal.provenance.partition(":")[2])
        if parent is not None and solicited(parent):
            # A promise to do something does not invite a stream of
            # progress messages. Preserve the promised result itself.
            if (parent.provenance.startswith("promise:")
                    and goal.provenance.startswith("told:")):
                if completes is not None:
                    return not completes
                telling = parent.meta.get("telling") or {}
                return telling.get("goal") == goal.id and not telling.get("completes")
            return False
    return True


def contact_limit_reached(loop) -> bool:
    limit = getattr(loop.cfg, "mind_check_in_limit", 0)
    return bool(limit and loop.world.snapshot().get("unanswered_initiatives", 0) >= limit)


async def reach_out(loop, goal: Goal) -> tuple[dict, dict, list[str]]:
    q = goal.meta.get("question")
    if contact_limit_reached(loop) and optional_contact(loop, goal):
        return ({"what": None, "result": "waiting for a reply"}, {}, [])
    if ((q or not solicited(goal))
            and loop.store.style.policy(loop.clock.now())["interruptions"] == "quiet"):
        # Held, not refused (§43.2): the consider cooldown the loop just set
        # stands, so a held reach-out cannot win every tick of the quiet
        # window. A goal question or her own initiative waits; a message the
        # owner asked for does not.
        return ({"what": None, "result": "quiet requested"}, {}, [])
    today = day_of(loop.clock.now())       # her day rolls at local midnight
    if loop.interrupts.get("date") != today:
        loop.interrupts = {"date": today, "count": 0}
    world = loop.world.snapshot()
    last_out = world.get("last_contact_out")
    user = loop.cfg.user_name
    hours = quiet_window(loop.cfg)
    # A message she wrote herself on a goal step (§18.2b): her words, already
    # chosen, and the score no longer asked.
    say = str(goal.meta.get("say") or "").strip() if goal.meta.get("decided") else ""
    stale_draft = str(goal.meta.get("stale_say") or "").strip()
    if q:
        if q.get("sent") or goal.state != "waiting":
            return ({"what": None, "result": "already asked"}, {}, [])
        if await questions.answered_already(loop, goal, q, "recent conversation"):
            return ({"what": None, "result": "already answered"}, {}, [])
        say = q["text"]
    elif say:
        goal, say, refreshed, over = _past_saying(loop, goal, say, _shot(goal))
        if refreshed:
            stale_draft = refreshed
        if over is not None:
            return ({"what": None, "result": "not worth saying any more"}, {}, over)
    # Dated goals keep their real timing; waiting must not bring an appointment
    # forward. A shelf life is not an appointment, so a goal she filed scores
    # as undated. Missing legacy timestamps earn no invented age (SPEC §18.2).
    waiting_hours = 0.0
    if not goal.dated and goal.created:
        try:
            waiting_hours = (loop.clock.now() - ts_of_iso(goal.created)) / 3600
        except (ValueError, TypeError, OverflowError):
            pass
    decision = score_interrupt(
        clock=loop.clock,
        relevance=goal.priority,
        time_sensitivity=1.0 if goal.dated and goal.is_due(loop.clock, 6) else 0.2,
        last_contact_out=ts_of_iso(last_out) if last_out else None,
        interrupts_today=loop.interrupts["count"],
        max_interrupts_per_day=loop.cfg.mind_max_interrupts_per_day,
        threshold=loop.cfg.mind_interrupt_threshold,
        waiting_hours=waiting_hours,
        # …or a check-in: the owner set how long a silence is, so the score is
        # not asked whether this one is long enough (§18.2d).
        decided=bool(say or stale_draft or goal.provenance == CHECK_IN),
        awake=awake(world.get("last_user_message"), loop.clock.now()),
        quiet=hours)
    # Held messages come free together when the gate opens, and went out five
    # seconds apart. A date or something they asked for keeps its own time.
    gap_s = _reach_out_gap_s(loop)
    gap_ends = (ts_of_iso(last_out) + gap_s) if last_out and gap_s > 0 else 0.0
    crowded = (gap_s > 0 and decision.outcome != "SILENT" and not q
               and not goal.dated and not solicited(goal)
               and loop.clock.now() < gap_ends)
    if crowded:
        decision = dataclasses.replace(decision, outcome="SILENT")
    reason = ("just wrote" if crowded
              else "daily cap" if loop.interrupts["count"] >= loop.cfg.mind_max_interrupts_per_day
              else "quiet hours" if decision.factors["availability"] < 0.5
              else "below threshold" if decision.outcome == "SILENT"
              else "decided" if say
              else "eligible")
    interrupt = {"score": decision.score, "threshold": decision.threshold,
                 "outcome": decision.outcome, "factors": decision.factors,
                 "goal": goal.text, "reason": reason}

    # The picture this goal has been holding, if it has one (§18.2a). Gate 2
    # still rules on whether she reaches out at all; what changed is that when
    # the answer is yes, the delivery carries the thing the goal was about
    # instead of a sentence describing it.
    shot = _shot(goal)
    cue = (REACH_OUT_WITH_SHOT_CUE if shot else REACH_OUT_CUE).format(
        goal=goal.text)
    if goal.provenance == CHECK_IN and not shot:
        cue = CHECK_IN_CUE
    found = "" if shot else _what_came_of(loop, goal)
    if found:
        cue = cue[:-2] + REACH_OUT_FOUND.format(found=found) + "))"
    if stale_draft and not say:
        cue = (cue[:-2]
               + f" Earlier you had drafted this to tell {user}, though time has "
                 f"passed — say it afresh for right now: {_quoted(stale_draft)}))")
    history = goal_history(goal)
    if history:
        cue = cue[:-2] + "\n\n" + history + "))"

    if q:
        if decision.outcome == "SILENT":
            loop.goals.update(goal.id, meta={"question": dict(
                q, retry_at=next_open(loop.clock.now(), hours), held=reason)})
            return ({"what": None, "result": "choice held"}, interrupt, [])
        entry = loop.post_message("assistant", say, proactive=True, unheard=True, question_id=q["id"])
        loop.goals.update(goal.id, meta={"question": dict(q, sent=iso_of(loop.clock.now()),
                                                       message=entry.get("id") or q["id"])})
        loop.interrupts["count"] += 1
        await asyncio.to_thread(loop.world.note_contact_out)
        loop.hub.publish("goal_question", {"id": q["id"]})
        return ({"what": "chat", "result": "asked once"}, interrupt, ["asked for " + q["detail"]])

    if decision.outcome == "SILENT":
        # THE DEFAULT: do it silently and journal it — once per reason a day
        # (§18.3). Free time reads back only her newest two dozen lines, and
        # an hourly "not sent" on two goals filled every one of them: a day of
        # the gate holding read back as a day of her hesitating.
        why = HELD_BECAUSE.get(reason, reason)
        if (not say and not shot and goal.is_stale(loop.clock)
                and goal.commitment != "blind"):
            # A stale reach-out is let go: news keeps badly, and opening with
            # something three days old is worse company than saying nothing.
            # A photo she promised is not news — it is the promise, already
            # made, and "let it go quietly" is precisely how it disappears
            # (§18.2a) — so it keeps its turn at Gate 2 for as long as it takes.
            loop.goals.set_state(goal.id, "abandoned")
            return ({"what": None, "result": "stayed quiet"}, interrupt,
                    [f"let it go quietly: {goal.text} (the moment passed)"])
        now = loop.clock.now()
        held = {"reason": reason, "day": day_of(now)}
        repeat = goal.meta.get("held") == held
        again = ""
        if say or crowded or reason in ("quiet hours", "daily cap"):
            # A hard gate opens at a known moment, and nothing before it can
            # change the answer. Parked until then rather than retried hourly.
            at = gap_ends if crowded else next_open(now, hours)
            loop.goals.update(goal.id, state="waiting",
                              meta={"held": held, "parked": iso_of(at)})
            loop.wakeups[goal.id] = at
            again = f"; I'll look again at {_clock_word(at)}"
        else:
            # Below threshold the score keeps climbing — contact license,
            # waiting credit, a due date coming near — so the hourly look
            # stays; only its line goes after the first.
            loop.goals.update(goal.id, meta={"held": held})
        if say:
            note = (f"what I decided to tell {user} waits until "
                    f"{_clock_word(at)} — {why}: {_quoted(say)}")
        elif shot:
            note = f"still holding the picture for: {goal.text} — {why}{again}"
        else:
            note = (f"wanted to reach {user} about {goal.text}; not sent — "
                    f"{why}{again}")
        return ({"what": None, "result": "stayed quiet"}, interrupt,
                [] if repeat else [note])

    if decision.outcome == "SUGGEST":
        # a soft line in the chat — waiting when they next look, never spoken
        # Her words were lifted out of a call's arguments, past her reasoning:
        # a `<think>` in them is one she wrote about (§18.2b), and read as a
        # pass it cut her message off there, with everything after it.
        text = drawn(say, strip_reasoning=False) if say else await loop._compose(cue)
        if not text and not shot:
            # Nothing to post is nothing delivered: no interrupt spent, the
            # goal still open, and the journal saying so. This used to close
            # the goal and write "left a quiet note" about a message that was
            # never posted. Not a hold either: the next one is journaled.
            loop.goals.update(goal.id, meta={"held": {}})
            return ({"what": None, "result": "no words came"}, interrupt,
                    [f"went to reach {user} about {goal.text} and the words "
                     "didn't come; not sent"])
        # `unheard`: a SUGGEST is *by definition* a line waiting for the
        # next time they look, so it belongs in the inbox whether or not
        # a page happens to be open right now (world/inbox.py).
        # One entry, her line and the picture together — the message and
        # the thing it is about were never two deliveries. No line but a
        # photo: the photo IS the delivery, and sending it wordlessly beats
        # spending one of two or three interrupts a day on nothing (§18.4).
        loop.post_message("assistant", text or "", proactive=True, unheard=True,
                          origin="reach_out", delivery_id=delivery_of(goal), **shot)
        settled = await _delivered(loop, goal, shot)
        if say:
            notes = [f"told {user}: {_quoted(text)}", *settled]
        elif shot:
            notes = [f"sent {user} the picture for {goal.text}"
                     + (f", with: {_quoted(text)}" if text else "")]
        else:
            notes = [f"reached out to {user} about {goal.text}: {_quoted(text)}"]
        return ({"what": "chat", "result": notes[0]}, interrupt, notes)

    # SPEAK: aloud through the ambient seam if a page is open (the full turn
    # pipeline — voice, face, barge-in); as a chat line if the room is empty
    if shot:
        # The picture goes first, so the line she says over it is true by the
        # time she says it — the order the lab already uses for its own
        # announce cue (world/selfies.py). It cannot ride along with her
        # spoken line: that comes back through the turn pipeline as its own
        # entry, which this function never gets to touch.
        loop.post_message("assistant", "", proactive=True, unheard=True,
                          delivery_id=f"{delivery_of(goal)}:picture", **shot)
    with correlate.scope(kind=correlate.COMPOSE):
        spoken = await loop.say_aloud(cue, origin="reach_out")
    text = ""
    if not spoken:
        # `speak` said no: there is no page to say it through, so this is the
        # case the inbox exists for — she spent an interrupt on an empty room.
        # The photo, if there was one, is already posted above.
        text = await loop._compose(cue)
        if text:
            loop.post_message("assistant", text, proactive=True, unheard=True,
                              origin="reach_out", delivery_id=delivery_of(goal))
        elif not shot:
            return ({"what": None, "result": "no words came"}, interrupt,
                    [f"went to reach {user} about {goal.text} and the words "
                     "didn't come; not sent"])
    settled = await _delivered(loop, goal, shot)
    picture = " with the picture" if shot else ""
    if spoken:
        # The words went through the turn pipeline and are in the
        # conversation; this act never sees them, so it says where they are.
        note = f"said it aloud to {user}{picture}, first: {goal.text}"
    elif text:
        note = f"reached out to {user}{picture} about {goal.text}: {_quoted(text)}"
    else:
        note = f"sent {user} the picture for {goal.text}"
    return ({"what": "speak", "result": note}, interrupt, [note, *settled])


def delivery_of(goal: Goal) -> str:
    """The one name a goal's message ever goes out under (SPEC §18.4.8)."""
    return f"goal:{goal.id}"


async def _delivered(loop, goal: Goal, shot: dict) -> list[str]:
    """The books on a message that has gone: spent, closed, and settled with
    the goal it spoke for."""
    # Settling clears the parent's marker distinguishing progress from delivery.
    initiative = optional_contact(loop, goal)
    loop.interrupts["count"] += 1
    loop.goals.set_state(goal.id, "done")
    if shot:
        # …and on every other goal holding it, or one of them offers it
        # again (§18.2a).
        loop.goals.picture_shown(shot["image_url"])
    notes = settle_telling(loop, goal, delivered=True)
    await asyncio.to_thread(loop.world.note_contact_out, initiative=initiative)
    return notes


async def _went_out(loop, delivery_id: str) -> dict | None:
    """The chat line a delivery already became. The line is written the moment
    it is sent, so it outlives an act that never got to say it had sent it."""
    log_ = getattr(loop.brain.state.sessions, "log", None)
    return (await asyncio.to_thread(log_.delivered, delivery_id)
            if log_ is not None else None)


async def already_sent(loop, goal: Goal) -> tuple[dict, dict, list[str]] | None:
    """Close an open reach-out whose message is in the chat already (§18.4.8)."""
    if await _went_out(loop, delivery_of(goal)) is None:
        return None
    today = day_of(loop.clock.now())
    if loop.interrupts.get("date") != today:
        loop.interrupts = {"date": today, "count": 0}
    notes = await _delivered(loop, goal, _shot(goal))
    return ({"what": "noted", "result": "already sent"}, {},
            [f"I had already reached {loop.cfg.user_name} about {goal.text}", *notes])


def open_the_night(loop, now: float) -> None:
    """Bring forward what quiet hours held, once they turn up in them (§18.2).

    A held message sleeps until morning, which is right for someone asleep. For
    someone who only ever talks to her at night the morning never comes: the
    machine is off by nine, and one waited from October to Christmas."""
    if not quiet_hour(now, quiet_window(loop.cfg)) or not awake(
            loop.world.snapshot().get("last_user_message"), now):
        return
    for goal in loop.goals.open_goals():
        if goal.kind != "reach_out" or goal.state != "waiting":
            continue
        question = goal.meta.get("question")
        if question:
            if (not question.get("sent") and question.get("held") == "quiet hours"
                    and question.get("retry_at", 0) > now):
                loop.goals.update(goal.id, meta={"question": dict(question, retry_at=0)})
        elif (goal.meta.get("parked")
              and (goal.meta.get("held") or {}).get("reason") == "quiet hours"):
            loop.wakeups[goal.id] = now


def wake_goal(loop, goal_id: str) -> str:
    """A `wakeup` the loop scheduled has landed.

    Two things it can mean, and the goal's own state says which: a parked
    goal is due another look (clear the consider cooldown and let APPRAISE
    see it), or a goal has been sitting in `waiting` on work that never
    posted its `task_completion` (unstrand it, and say so — a goal invisible
    to every gate she has is worse than one that failed).
    """
    goal = loop.goals.get(goal_id) if goal_id else None
    if goal is None or goal.state not in ("pending", "active", "waiting"):
        return ""
    loop.considered.pop(goal.id, None)
    if goal.state != "waiting" or goal.meta.get("question"):
        return ""
    told = str((goal.meta.get("telling") or {}).get("goal") or "")
    if told and is_open(loop.goals.get(told)):
        # Waiting on a message she decided to send (§18.2b), which is still on
        # its way: a stale wake from an earlier park must not put her back to
        # work on it before they have read it. Its delivery wakes it.
        return ""
    dispatched = goal.dispatched
    loop.goals.update(goal.id, state="active",
                      meta={"dispatched": {}, "parked": ""})
    if dispatched:
        return (f"the {dispatched.get('tool', 'work')} I started for "
                f"“{goal.text}” never came back; picking it up myself")
    if goal.meta.get("parked"):
        # A reach-out a hard gate parked (§18.3): the gate opening is not her
        # coming back to anything, and the line it held on already said when
        # she would look again.
        return ""
    return f"came back to: {goal.text}"


def land_dispatched(loop, sig: Signal) -> str:
    """`task_completion` → the goal that dispatched it returns to `active`.

    This is the whole reason the signal type existed and was never posted:
    the loop was built for a return path and the return path was a stub.
    Bookkeeping, done in SENSE, so a busy tick cannot leave a finished run's
    goal stranded in `waiting` behind some louder intention.
    """
    goal_id = str(sig.payload.get("goal_id") or "")
    goal = loop.goals.get(goal_id) if goal_id else None
    if goal is None or goal.state not in ("pending", "active", "waiting"):
        return adopt_stray_picture(loop, sig)
    product = _product_of(sig)
    question = goal.meta.get("question")
    if sig.payload.get("complete_goal") and not failure_of(sig):
        completion_meta: dict = {
            "completed_by": str(sig.payload.get("kind") or "work"),
            "completion_id": str(sig.payload.get("id") or "")}
        if product:
            completion_meta["product"] = product
        loop.goals.update(goal.id, state="done", meta=completion_meta)
        loop.considered.pop(goal.id, None)
        loop.wakeups.pop(goal.id, None)
        if question:
            # The work finished the goal; the choice it was waiting on is moot.
            loop.hub.publish("goal_question", {"id": question["id"], "settled": True})
        return (f"completed “{goal.text}” when its "
                f"{completion_meta['completed_by']} landed")
    if goal.state != "waiting":
        return adopt_stray_picture(loop, sig)
    # What came back is put ON the goal, not posted (§18.2a — the lab still
    # posts nothing). This is the step that was missing: without somewhere to
    # keep it, a rendered photo existed only in the gallery and the goal that
    # asked for it went on describing it forever.
    meta: dict = {"dispatched": {}}
    if product:
        meta["product"] = product
    earlier = str(goal.product.get("image_url") or "")
    replaced = bool(product and earlier and earlier != product["image_url"])
    # A goal waiting on the owner's choice (§43.3) keeps what came back and
    # keeps waiting: the answer, not the late result, is what resumes it.
    loop.goals.update(goal.id, state="waiting" if question else "active", meta=meta)
    loop.considered.pop(goal.id, None)     # workable again on this very tick
    loop.wakeups.pop(goal.id, None)        # the safety net is not needed now
    what = sig.payload.get("kind") or "work"
    # The goal comes back to `active` either way — that is what posting the
    # failure down this path buys — but the note must not promise a product
    # that isn't there. "It's in the chat" sends her (and you) looking.
    if (err := failure_of(sig)):
        return (f"the {what} I started for “{goal.text}” failed "
                f"({err}) — nothing landed")
    if product:
        # The third thing this line can say, and the one it could not before:
        # not in the chat, but no longer out of reach either.
        where = "it's mine to send now, not sent yet"
        if replaced:
            # Only one picture rides on a goal, so the one it displaced is
            # now nobody's to send. Say so, or it vanishes without a line.
            where += f"; it replaces {earlier}, which stays in the gallery unsent"
    else:
        where = ("it's in the vault, not in the chat"
                 if sig.payload.get("deliver") == "vault" else "it's in the chat")
    return (f"the {what} I started for “{goal.text}” came back — {where}")


def close_arrived(loop, sig: Signal) -> list[str]:
    """A picture reached the chat: goals that were only waiting for it are done.

    Live, "Complete the selfie of Yuri on the snowy street" stayed on her list
    after the picture was in front of them, she told them about it again, and the
    night's review built two more goals on it (SPEC §7.6).
    """
    if (failure_of(sig) or sig.payload.get("kind") != "selfie"
            or str(sig.payload.get("deliver") or "") == "vault"):
        return []
    detail = str(sig.payload.get("detail") or "")
    notes = []
    for goal in loop.goals.open_goals():
        if (not goal.provenance.startswith("promise:") or goal.product or goal.dated
                or not awaits_picture(goal.text) or not about_picture(goal.text, detail)):
            continue
        loop.goals.update(goal.id, state="done", meta={
            "completed_by": "selfie", "completion_id": str(sig.payload.get("id") or ""),
            "heard": iso_of(loop.clock.now())})
        loop.wakeups.pop(goal.id, None)
        notes.append(f"finished: {goal.text} — {loop.cfg.user_name} has it now")
    return notes


def adopt_stray_picture(loop, sig: Signal) -> str:
    """A picture her hands made that no goal took delivery of (SPEC §18.2a).

    A night job, or her free time, reaches for the camera with no goal behind
    the call; and a goal can close, or stop waiting, before its render lands.
    Either way the mind's landing rule kept the picture out of the chat and
    nothing held it for Gate 2, so it sat in the gallery for good. Live, 6 Oct:
    the stock-take took the raincheck selfie at 02:10, rated 9, and nobody was
    ever going to send it. It is handed to the same errand a goal's picture
    gets — a `single-minded` `followup:` reach-out holding it, so Gate 2 brings
    it to them when it is a moment to, and either door's delivery closes it.

    Only the mind's (`by: mind`): a picture the owner rendered from the gallery
    is theirs already. Deduplicated on the render's id, which the provenance
    carries, so the same completion seen twice is one errand.
    """
    if str(sig.payload.get("by") or "") != "mind":
        return ""
    product = _product_of(sig)
    if not product or product.get("deliver") == "chat":
        return ""
    url = product["image_url"]
    detail = str(product.get("detail") or "").strip()
    sid = str(product.get("selfie_id") or "").strip()
    about = f" — {detail}" if detail else (f" ({sid})" if sid else "")
    loop.goals.add(
        trim("send them the picture I took" + about),
        kind="reach_out", priority=0.7,
        due=iso_of(loop.clock.now() + 24 * 3600),
        commitment="single-minded", provenance=f"followup:{sid or url}",
        meta={"product": product})
    return f"a picture I took came back with no goal holding it — it's for them, not the shelf: {url}"


async def maintenance(loop, goal: Goal,
                           auto: str) -> tuple[dict, dict, list[str]]:
    """A `maintenance:*` goal that stands for a standing leftover (§22).

    It does not get a paragraph written about it — it gets the leftover
    done, through the same act the cheap impulse path uses, and it closes
    itself the moment there is nothing left. That is what keeps the goals
    page from filling with to-dos nobody can finish by reading them.
    """
    if auto == "shelf":
        acted, interrupt, notes = await ingest(loop)
        left = bool(loop.knowledge.pending_docs())
    elif loop.activity.state != DREAM:
        # Defence, not a path she is expected to take: the dream goal
        # carries no due time precisely so it never outranks the window
        # that owns this decision (§21). If somebody raises its priority by
        # hand, it still waits for the night rather than starting one.
        loop.goals.update(goal.id, meta={"last_step": iso_of(loop.clock.now())})
        return ({"what": None, "result": "the backlog waits for tonight"},
                {}, [f"still to do tonight: {goal.text}"])
    else:
        acted, interrupt, notes = await dream(loop)
        left = bool(loop.dreams.backlog())
    state = "active" if left else "done"
    if state == "done":
        notes.append(f"cleared: {goal.text}")
    loop.goals.update(goal.id, state=state,
                      meta={"steps": goal.steps + 1,
                            "last_step": iso_of(loop.clock.now())})
    return ({**acted, "goal": goal.id, "state": state}, interrupt, notes)


async def respond_heard_speech(loop, sig: Signal) -> tuple[dict, dict, list[str]]:
    """Handle one earshot `heard_speech` signal (SPEC §40.9).

    Overheard speech (e.g., user addressing another resident nearby) is noted
    silently without interrupting. Direct or peer speech within earshot is
    handed to the host's per-world `TurnArbiter` callback; if granted the floor,
    it runs an attributed peer turn (`is_user=False`) leaving `USER.md` intact.
    """
    payload = sig.payload or {}
    raw_speaker = payload.get("speaker")
    speaker: dict[str, object] = dict(raw_speaker) if isinstance(raw_speaker, dict) else {}
    who = str(speaker.get("name") or speaker.get("id") or "someone")
    text = str(payload.get("text") or "").strip()
    if not text:
        return ({"what": "noted", "result": "empty heard_speech"}, {}, [])
    if payload.get("overheard"):
        return ({"what": "noted",
                 "result": f'overheard {who}: "{trim(text, 100)}"'}, {}, [])
    cb = getattr(loop, "_peer_reply_cb", None)
    if cb is None or not payload.get("can_reply", True):
        return ({"what": "noted",
                 "result": f'heard {who}: "{trim(text, 100)}"'}, {}, [])
    try:
        res = cb(speaker, text)
        if hasattr(res, "__await__"):
            res = await res
    except Exception:  # noqa: BLE001 — failed social reply leaves no trace (§40.9)
        log.warning("peer speech reply failed for %s", who, exc_info=True)
        return ({"what": "social_reply", "result": f"reply to {who} failed"}, {}, [])
    if isinstance(res, dict) and res.get("spoken"):
        reply_text = str(res.get("reply") or "")
        return ({"what": "social_reply", "speaker": who,
                 "result": f'replied to {who}: "{trim(reply_text, 100)}"'}, {},
                [f'spoke with {who}: "{trim(reply_text, 120)}"'])
    reason = str(res.get("reason") if isinstance(res, dict) else "declined")
    return ({"what": "noted", "speaker": who,
             "result": f"held floor ({reason}) on speech from {who}"}, {}, [])
