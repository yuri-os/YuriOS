"""One missing detail on a goal, owned by that goal (SPEC §43.3)."""
from __future__ import annotations

import asyncio
import json
import re
import unicodedata

from .util import iso_of, new_id


def normal(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold()).replace("’", "'")
    return " ".join(re.findall(r"\w+", "".join(c for c in folded if not unicodedata.combining(c))))


def prepare(loop, goal_id: str, args: dict) -> dict:
    goal = loop.goals.get(goal_id)
    if not goal or goal.kind != "task" or goal.state not in ("pending", "active"):
        raise ValueError("Only an active task can wait for a choice.")
    if goal.meta.get("question") or goal.meta.get("answer"):
        raise ValueError("Use the choice already recorded on this task.")
    text, detail = args.get("question"), args.get("missing_detail")
    choices = args.get("choices", [])
    if (not isinstance(text, str) or not isinstance(detail, str) or not text.strip()
            or not detail.strip() or len(text) > 400 or len(detail) > 80
            or text.count("?") > 1 or not isinstance(choices, list) or len(choices) > 5
            or any(not isinstance(c, str) or normal(c) in ("", "cancel", "you choose")
                   or len(c) > 80 for c in choices)
            or len({normal(c) for c in choices}) != len(choices)):
        raise ValueError("Give one question, a missing_detail, and up to five distinct short choices.")
    return {"id": new_id("q"), "text": " ".join(text.split()), "detail": " ".join(detail.split()),
            "choices": [" ".join(c.split()) for c in choices], "created": iso_of(loop.clock.now())}


def choice_note(answer: dict) -> str:
    return ("THEIR CHOICE (already answered; continue this task)\n"
            + json.dumps({answer["detail"]: answer["value"]}, ensure_ascii=False))


def match(q: dict, text: str, *, explicit: bool = False) -> str:
    """Only positive, unambiguous choices. No substring or sentiment guessing.

    `explicit` is for a question she has not delivered yet: the owner never
    saw it, so a bare "the park" is about something else. Only a stated
    decision ("let's go with the park") may answer it ahead of time, and a
    hedge ("I think the park") is not one.
    """
    value = normal(text)
    if not value or "?" in text:
        return ""
    if not explicit:
        if value in ("you choose", "you decide", "your choice", "you pick"):
            return "You choose"
        if value in ("cancel that goal", "cancel that task", "cancel this task"):
            return "Cancel"
    # "I think" and "actually" soften an answer; they do not make a decision.
    hedged = re.sub(r"^(?:i think|actually) ", "", value)
    stated = re.sub(r"^(?:let s go with|lets go with|let s choose|go with|please use|i choose|"
                    r"i want|i prefer|i d prefer|i ll take|i pick|make it|use|let s do|"
                    r"i d like) ", "", hedged)
    if explicit and stated == hedged:
        return ""
    # The words as typed first: a choice may itself begin "use …" or
    # "make it …", and stripping that would leave it matching nothing.
    forms = list(dict.fromkeys((hedged, stated) if explicit else (value, hedged, stated)))
    for form in forms:
        form = re.sub(r" (?:please|sounds good|works for me|would be great|it is|sounds better)$",
                      "", form).removeprefix("the ")
        hits = [c for c in q["choices"] if form == normal(c).removeprefix("the ")]
        if hits:
            return hits[0] if len(hits) == 1 else ""
    return ""


def resolve(goals, goal_id: str, key: str, value: str, *, evidence: str,
            cancel: bool) -> bool:
    """The goal-file half of an answer. It rewrites `goals.md`, so callers on
    the event loop run it on a worker (SPEC §15.4)."""
    value = " ".join(value.split())
    if not value or len(value) > 400:
        return False
    return goals.resolve_question(goal_id, key, value, evidence, cancel)


def settled(loop, goal_id: str, key: str) -> None:
    """The loop-side half: the goal is workable again and every room hears it."""
    loop.considered.pop(goal_id, None)
    loop.wakeups.pop(goal_id, None)
    loop.hub.publish("goal_question", {"id": key, "settled": True})


async def answer(loop, goal_id: str, key: str, value: str, *, evidence: str = "owner",
                 cancel: bool = False) -> bool:
    if not await asyncio.to_thread(resolve, loop.goals, goal_id, key, value,
                                   evidence=evidence, cancel=cancel):
        return False
    settled(loop, goal_id, key)
    return True


def matching(goals, text: str, when: str = "") -> list[tuple[str, str, str]]:
    matches = []
    for goal in goals.open_goals():
        q = goal.meta.get("question")
        if not q or goal.state != "waiting" or (when and when < q["created"]):
            continue
        value = match(q, text, explicit=not q.get("sent"))
        if value:
            matches.append((goal.id, q["id"], value))
    return matches


async def hear(loop, text: str, evidence: str, when: str) -> bool:
    matches = await asyncio.to_thread(matching, loop.goals, text, when)
    if len(matches) != 1:
        return False
    goal_id, key, value = matches[0]
    return await answer(loop, goal_id, key, value, evidence=evidence, cancel=value == "Cancel")


def recent_choice(loop, goal, q: dict) -> str:
    """Recheck the same filtered room history used by said_since, including
    intervening answers while a question was waiting behind the delivery gate.
    Reads the transcript and `goals.md`: run it on a worker."""
    log = getattr(loop.brain.state.sessions, "log", None)
    if log is None:
        return ""
    rows = loop.store.prompt_history(log.said(40))
    start = next((i + 1 for i, row in enumerate(rows) if row.get("question_id") == q["id"]), 0)
    for i in range(len(rows) - 2, start - 1, -1):
        row = rows[i]
        if (row.get("role") != "user" or (row.get("speaker") or {}).get("is_user") is False
                or row.get("unwound") or str(row.get("ts", "")) < (q.get("sent") or goal.created)
                or rows[i + 1].get("role") != "assistant" or not rows[i + 1].get("turn_id")):
            continue
        value = match(q, row.get("text", ""), explicit=not q.get("sent"))
        if value and len(matching(loop.goals, row["text"])) == 1:
            return value
    return ""


async def answered_already(loop, goal, q: dict, evidence: str) -> bool:
    """Settle `q` from a committed owner line already in the room, if one fits."""
    value = await asyncio.to_thread(recent_choice, loop, goal, q)
    return bool(value) and await answer(loop, goal.id, q["id"], value, evidence=evidence,
                                        cancel=value == "Cancel")


async def recover(loop) -> None:
    """A committed answer may have reached the transcript just before shutdown."""
    for goal in await asyncio.to_thread(loop.goals.open_goals):
        q = goal.meta.get("question")
        if goal.state == "waiting" and q and q.get("sent"):
            await answered_already(loop, goal, q, "committed conversation")


def pending(loop) -> list[dict]:
    return [dict(q, goal=g.id, task=g.text) for g in loop.goals.open_goals()
            if g.state == "waiting" and (q := g.meta.get("question")) and q.get("sent")]
