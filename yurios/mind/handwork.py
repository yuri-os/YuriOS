"""Several hands in one step of her own work (SPEC §26, as amended).

A goal step, or a night's job written in her own voice, is one utility call —
and it used to be allowed **one** intent: a thought, or a single tool call, and
then the step was over. Which meant a goal that needed "read the note, then fix
the passage" took two ticks an hour apart, and the second one had to work out
from the desk what the first had been for.

Now a step is a short conversation with her own hands. She answers with a `use`
line, the hand runs, the result goes back to her as the next message, and she is
asked again — until she answers with prose (a thought, the job's output) or the
step's calls run out — `MIND_GOAL_MAX_HANDS` for a goal step, a job's own
`max_hands` for a night, and never past `TOOL_MAX_CALLS_PER_TURN`, the number a
reply to you gets (`capped`). Each call still passes every precondition `Hands.check` has, one at a
time: the daily cap, the cooldowns, the expensive class waiting for an empty
room. What changed is how many a step may make, not what any one of them needs.

`dispatch` is the one way the mind runs a hand, and the only caller of
`Hands.execute` — so the audit line, the host-side realisation and the chat
notice are the same whichever job reached.
"""
from __future__ import annotations

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Awaitable, Callable

from yurios.app.core.untrusted import UNTRUSTED_DATA_NOTE, frame_untrusted, mend
from yurios.kernel import correlate
from yurios.world.research import shelved_page
from yurios.world.tooltags import autonomous_url_allowed, extract_urls, url_origin

from . import acts, prompts
from .goals import goal_shape_refused
from . import questions
from .hands import (ASK, FILE_GOAL, START_DONT_AWAIT, TELL, Hands, Intent, Offer, bounded,
                    is_outside, parse_intent, repeat_refused, span, stamp_contract)

log = logging.getLogger("mind.handwork")

#: How many times a step may write a refused goal again without it costing one
#: of the step's calls (SPEC §22.1d). Free, because a goal that was only too
#: long is the one refusal she fixes by rewriting the same call — and free time
#: once ended on exactly that, with the goal she had decided on unfiled because
#: the refusal was her sixth call. Bounded, because a model that cannot shorten
#: a line must not be asked again forever; past this a refusal costs a call.
GOAL_REWORDS = 3

#: Appended to a prompt that did not ask for hands — a DREAM job in her own
#: voice. Additive on purpose: the job's own instructions still say what its
#: answer looks like, and this only says how to reach for something first.
HANDS_BEFORE_ANSWER = """## YOUR HANDS

Before you answer, you may use your hands. Your limit for this answer is {cap}, so plan them: reach for what you need to see, not for everything you could. Each result tells you how many you have left. To use one, reply with ONLY a line like this and nothing else:

  use <hand> {{"arg": "value"}}

You will get its result back, and then you can use another or give your answer. When you are ready, give your answer exactly as asked above — with no `use` line in it.

{catalog}"""


@dataclass
class Reach:
    """One call a step made, and what came of it."""
    tool: str
    args: dict
    verdict: str                 # ok | denied | error
    result: str
    #: It started work that finishes off-tick (§7.6) — a render, a research run.
    dispatched: bool = False
    #: Why she reached, in her own words, when she said.
    why: str = ""
    #: Why the preconditions refused it, when they did.
    refused: str = ""
    #: The message goal a `tell_them` filed (§18.2b), or "".
    told: str = ""
    #: A `create_goal` refused for its shape alone (§22.1d): she can write it
    #: again, and up to `GOAL_REWORDS` times that costs the step nothing.
    reword: bool = False


@dataclass
class Worked:
    """A whole step: the answer she ended on, and every call on the way."""
    answer: Intent
    reaches: list[Reach] = field(default_factory=list)
    #: Every hand she wrote out in this step that did not run, from any round
    #: — not only the answer's. A held `web_search` above a `write_note` that
    #: ran was lost with the round it was written in, and the done-mark beside
    #: it closed the goal (SPEC §22.3).
    unrun: list[str] = field(default_factory=list)

    @property
    def not_run(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(self.unrun))

    @property
    def dispatched(self) -> Reach | None:
        return next((r for r in self.reaches if r.dispatched), None)


async def dispatch(loop, tool: str, args: dict, *, goal_id: str = "",
                   prompt_id: str | None = None,
                   file_goal: Callable[[dict], tuple[str, str]] | None = None
                   ) -> Reach:
    """check → spend → execute → realise, for one call. Never raises.

    Every precondition is checked again here, not because the offer was wrong
    but because the switch can be revoked between the two — which is exactly
    what a kill switch has to survive. A denial is audited and becomes a result
    she can read; it is never an exception, and it never ends the step.
    """
    args = dict(args)
    if tool == ASK:
        try:
            question = questions.prepare(loop, goal_id, args)
        except ValueError as exc:
            return Reach(tool, args, "denied", str(exc), refused=str(exc))
        return Reach(tool, question, "ok", "Waiting for a choice", told=question["id"])
    if tool == TELL:
        # Not a hand: no tool server, no switch, no call cap. What it files is
        # Gate 2's to deliver, under Gate 2's hard limits (§18.2b).
        verdict, result, told = acts.queue_telling(loop, args, goal_id=goal_id, prompt_id=prompt_id)
        return Reach(tool, args, verdict, result, told=told,
                     refused=result if verdict == "denied" else "")
    if tool == FILE_GOAL and file_goal is not None:
        # A sitting's one decision — free time (§22.7), a handed document
        # (§34.6): filed by the mind, not the tool server, so it works whether
        # or not her hands are on. The caller says under what rules.
        verdict, result = file_goal(args)
        shape = goal_shape_refused(args) if verdict == "denied" else ""
        return Reach(tool, args, verdict, result,
                     refused=result if verdict == "denied" else "",
                     reword=bool(shape) and result == f"denied ({shape})")
    ok, why = loop.hands.check(
        tool, args, state=loop.activity.state,
        pressure=loop.budget.pressure(),
        user_present=bool(loop.world.snapshot().get("user_present")),
        cooldown=False)
    left = loop.hands.cooling(tool, args) if ok else 0.0
    if left > 0:
        if tool == SHELVED:
            kept = await _from_the_shelf(loop, args, left)
            if kept is not None:
                return kept
        ok, why = False, repeat_refused(left)
    if ok and tool == FILE_GOAL:
        why = acts.filing_refused(loop, args, goal_id=goal_id)
        ok = not why
    if not ok:
        loop.hands.deny(tool, args, why)
        return Reach(tool, args, "denied", f"denied ({why})", refused=why,
                     reword=tool == FILE_GOAL and why == goal_shape_refused(args))
    # Principle 7: every autonomous call names the goal that wanted it, when a
    # goal wanted it — so `goals.md` stays the readable list of what her hands
    # might do. A night job's call names none, and lands in the Vault the same.
    loop.hands.spend(tool, args)
    with correlate.scope(kind=correlate.MIND_TOOL):
        # The one hand filed on this side of the wire (§7.5, SPEC §22.1c): what she
        # reads back, and what the audit records, is the goal as filed.
        # `world_look_around` hydrates in-process from cached perception (§40.8).
        realiser = None
        if tool == FILE_GOAL:
            realiser = lambda contract: acts.file_from_step(  # noqa: E731
                loop, contract, goal_id=goal_id)
        elif tool == "world_look_around":
            hydrate = getattr(loop.brain, "hydrate_world_look_around", None)
            if callable(hydrate):
                realiser = hydrate
        verdict, result = await loop.hands.execute(
            tool, args, timeout_s=loop.cfg.tool_timeout_s, realise=realiser,
            prompt_id=prompt_id)
        # Host-side realisation (§7.5) — the timer actually scheduled, the
        # render actually started. The stamp is what makes the product land in
        # the Vault instead of in the chat (§18, principle 8).
        realise = getattr(loop.brain, "realise", None)
        if verdict == "ok" and callable(realise):
            try:
                realise(tool, result, extra=stamp_contract({}, goal_id=goal_id))
            except Exception:  # noqa: BLE001 — realisation is not the call
                log.exception("mind tool realisation failed")
    dispatched = (verdict == "ok" and tool in START_DONT_AWAIT
                  and '"started"' in result)
    return Reach(tool, args, verdict, result, dispatched=dispatched)


#: The hand whose repeat has an answer better than no: every page she reads is
#: filed on her shelf (`world/research.py`), found again by its address.
SHELVED = "read_page"


async def _from_the_shelf(loop, args: dict, left: float) -> Reach | None:
    """A page she already read, from the copy she kept — or None, and the
    repeat is refused as any other (§26.3).

    The cooldown is there for somebody else's server; it was never meant to
    keep her from knowing what the page said. Refused with nothing in its
    place, a step that needed the page read it as a rate limit and went round
    it — 7 Dec 2026, eight model calls in fifteen seconds on a README sitting
    on her shelf since the day before. Nothing goes out, so nothing is booked:
    not the ledger, not the day's count."""
    root = loop.vault.vault / "knowledge" / "reference"
    page = await asyncio.to_thread(shelved_page, root, str(args.get("url") or ""))
    if page is None or not page["text"]:
        return None
    when = f" on {page['retrieved'].replace('T', ' ')[:16]}" if page["retrieved"] else ""
    result = json.dumps({
        "url": page["url"], "title": page["title"], "status": "from your shelf",
        # Ahead of the text: a step cuts a long result, and this is the part
        # that tells her she has the page rather than that she was refused it.
        "note": (f"You read this page{when}, and this is the copy you kept. "
                 f"It is not fetched again for another {span(left)}."),
        "chars": len(page["text"]), "text": page["text"]}, ensure_ascii=False, indent=2)
    guard = loop.hands.guard
    if guard is not None:
        with correlate.scope(kind=correlate.MIND_TOOL):
            guard.audit(SHELVED, args, "ok", 0.0, guard.truncate(result), full=result)
    return Reach(SHELVED, args, "ok", result)


#: How much of the step's opening message a follow-up keeps when the caller
#: names no anchor of its own (SPEC §22.4) — its head, never a bare heading.
ANCHOR_CHARS = 1500

#: An earlier hand as a follow-up repeats it: her call and its result, each
#: cut to this. The newest result goes back whole (SPEC §22.4).
EARLIER_CHARS = 300

#: Earlier hands whose result goes back whole all the same: what she read is
#: what the rest of the step is written from. Cut to 300 characters, a
#: `read_note` page kept its JSON head and lost its text — "…prinsessa.com w…"
#: — and a step reading a note in order to edit it read 171–204, then
#: 205–213, then 171–204 again and 205–213 again, each read hiding the one
#: before it, until its four hands were spent. A listing cut the same way
#: sent her back to `list_notes` for the desk she had just been shown. All
#: three are already bounded by the guard (`RESULT_LIMITS`), so a step holds
#: at most a few pages.
KEPT_WHOLE = ("read_note", "read_skill", "list_notes")

#: The heading a step's opening message puts her desk listing under. One
#: string, because a later round finds the listing by it (`desk_listing`).
DESK_HEADING = "YOUR DESK (paths only — `read_note` opens one)"

#: What a later round is told above the step's own instructions. The name
#: sentence goes in front when her card is on; `off` sends this alone.
_FOLLOWUP_TASK = (
    "Continue this step. You already looked at the situation; what you have "
    "done so far in it and what just came back are below.")


def followup_system(loop, instructions: str) -> str:
    """The system message of a later round (SPEC §22.4): a one-line reminder
    of who she is, then the step's own instructions, every word of them.

    The instructions are what her answer is read against — the finished mark
    of a goal step, a night job's JSON — so a round that dropped them was a
    round that could not finish. Only the card stays behind. A follow-up
    that fused it again would spend it on every hand, which is the cost this
    switch exists to stop. `MIND_SOUL_IN_PROMPTS=off` sends no name: a house
    that turned the card off does not get it back on round two.
    """
    mode = str(getattr(loop.cfg, "mind_soul_in_prompts", "full") or "full").lower()
    name = (getattr(loop.cfg, "companion_name", "") or "").strip()
    head = _FOLLOWUP_TASK
    if mode != "off":
        head = (f"You are {name}. Continue as yourself. " if name
                else "Continue as yourself. ") + head
    instructions = instructions.strip()
    return f"{head}\n\n{instructions}" if instructions else head


#: The count `_returned` puts at the end of a result. An earlier result
#: repeated in a follow-up loses it: "2 hands left" is no longer true.
_COUNT = re.compile(r"\s*(?:You have \d+ hands? left|Your hands are spent) "
                    r"for this step\b.*?(?=\)\)\s*$)", re.S)


#: The tool a result came from, as `_returned` writes it.
_FROM = re.compile(r"\(\((\w+) returned: ")


def _earlier(back: str) -> str:
    """An earlier result as a follow-up repeats it: without its hands-left
    count, cut short unless it is something she read (`KEPT_WHOLE`)."""
    back = _COUNT.sub("", back)
    tool = _FROM.match(back.strip())
    if tool and tool.group(1) in KEPT_WHOLE:
        return back.strip()
    return mend(_cut(back, EARLIER_CHARS))      # the cut takes the closer (§7.4)


def desk_block(digest: str) -> str:
    """The desk listing as an opening message carries it, or "" for an empty
    desk. Built once by the caller and handed to `work(desk=…)` as well, so a
    later round keeps *this* listing (SPEC §22.4)."""
    digest = (digest or "").strip()
    return f"{DESK_HEADING}\n\n{digest}" if digest else ""


def desk_listing(text: str) -> str:
    """The desk listing in an opening message — heading and paths — or "".

    Only for a caller that did not hand its listing over (`work(desk=…)`):
    this takes the first heading in the text, and a note quoting an older
    listing above the real one is found first.

    A later round keeps it (SPEC §22.4). Left on the first call, the paths
    went with it: on 5 Dec a goal step was shown `blocks/slow-burn/notes.md`,
    read another note first, and on the next round — her plan naming only
    "the slow-burn note", and `free-time/2026-12-05.md` the one path in view —
    asked for `slow-burn/2026-12-05.md`, which was never there.
    """
    at = text.find(DESK_HEADING)
    if at < 0:
        return ""
    body = text[at + len(DESK_HEADING):].lstrip("\n").split("\n\n", 1)[0].strip()
    return f"{DESK_HEADING}\n\n{body}" if body else ""


def _cut(text: str, limit: int, *, tail: bool = False) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return "…" + text[-limit:].lstrip() if tail else text[:limit].rstrip() + "…"


def compact_followup(loop, messages: list[dict], *, anchor: str | None = None,
                     preamble: str = "", desk: str | None = None) -> list[dict]:
    """What a later round of this step is asked (SPEC §22.4).

    The step's instructions, without her card. The anchor the caller named —
    what the step is *about* — or the head of its opening message. Every
    earlier hand, cut short, so she knows what she has already done — except
    what she read, which goes back whole, because a page reduced to its
    header is a page she has to read again (`KEPT_WHOLE`). Her
    previous answer and the newest result, whole. The desk listing, if the
    opening had one: paths only, a few lines, and without it a later round
    guesses a path from the one file it can still see (`desk_listing`). The
    rest of the opening message — the situation, the facts, the recall —
    stays on the first call.

    `preamble` is the card when the caller fused it into the system message
    itself (a night job, dreamjobs/context.py); it is cut off the front.

    `desk` is the listing the caller built for the opening message
    (`desk_block`). Given, it is the one kept — never a listing found by its
    heading, which an earlier goal note quoting an old listing could supply.
    """
    system = (messages[0].get("content") or "") \
        if messages and messages[0].get("role") == "system" else ""
    card = preamble.strip()
    if card and system.startswith(card):
        system = system[len(card):]
    turns = [m for m in messages if m.get("role") in ("user", "assistant")]
    original = (turns[0].get("content") or "") \
        if turns and turns[0].get("role") == "user" else ""
    later = turns[1:] if original else turns
    pairs = [(later[i].get("content") or "", later[i + 1].get("content") or "")
             for i in range(0, len(later) - 1, 2)]
    derived = anchor is None
    if anchor is None:
        anchor = _cut(original, ANCHOR_CHARS)
    desk = (desk if desk is not None else desk_listing(original)).strip()
    at = original.find(desk) if desk and derived else -1
    if desk and desk in anchor:
        desk = ""                       # a night job's whole input carries it
    elif 0 <= at < len(anchor):
        # a head cut off inside the listing: the whole listing follows instead
        anchor = original[:at]
    parts: list[str] = []
    if anchor.strip():
        parts.append(mend(anchor.strip()))
    if desk:
        parts.append(desk)
    earlier, last = pairs[:-1], (pairs[-1] if pairs else ("", ""))
    if earlier:
        parts.append("WHAT YOU HAVE ALREADY DONE IN THIS STEP (cut short, "
                     "except what you read: that is here whole)\n\n"
                     + "\n".join(f"- you: {_cut(said, EARLIER_CHARS, tail=True)}"
                                 f"\n  back: {_earlier(back)}"
                                 for said, back in earlier))
    if last[0].strip():
        parts.append("WHAT YOU JUST SAID\n\n" + last[0].strip())
    if last[1].strip():
        parts.append(last[1].strip())
    return [
        {"role": "system", "content": followup_system(loop, system)},
        {"role": "user", "content": "\n\n".join(parts)},
    ]


def _record_search_urls(result: str, allowed_urls: set[str],
                        allowed_origins: set[tuple[str, str, int]]) -> None:
    """Record URLs returned by `web_search` so autonomous `read_page` may open them."""
    try:
        payload = json.loads(result)
    except ValueError:
        return
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or "").strip()
        if not url:
            continue
        allowed_urls.add(url)
        origin = url_origin(url)
        if origin is not None:
            allowed_origins.add(origin)


def _untrusted_tools(loop) -> object:
    runner = getattr(getattr(loop, "brain", None), "runner", None)
    return getattr(runner, "untrusted_tools", ())


def from_outside(reach: Reach, *, untrusted_tools: object = ()) -> bool:
    """Whether what came back is outside web/untrusted text (SPEC §7.4). A
    failure counts too; a denial is ours."""
    return reach.verdict != "denied" and is_outside(
        reach.tool, reach.args, untrusted_tools=untrusted_tools)


def labelled(reach: Reach, body: str, *, untrusted_tools: object = ()) -> str:
    """`body`, some or all of this call's result, labelled if it is outside
    text. Cut it to size first: the label goes on last, so it stays whole."""
    return (frame_untrusted(f"tool {reach.tool}", body)
            if from_outside(reach, untrusted_tools=untrusted_tools) else body)


def recorded(loop, reach: Reach, body: str) -> str:
    """`body`, some of this call's result, as one line of her diary or desk.

    A web result is kept clean, because `mend` knows the web hands by name and
    labels it on read. It cannot know the tools of an MCP server marked
    `trusted: false`, so those are labelled here, as they are written (§7.4)."""
    marked = _untrusted_tools(loop)
    if reach.tool in marked:                              # type: ignore[operator]
        body = labelled(reach, body, untrusted_tools=marked)
    return body.replace("\n", " ")


def _returned(reach: Reach, *, left: int, untrusted_tools: object = ()) -> str:
    """A result, and how many hands the step has left after it.

    The count is the point: told only her total up front, a chain spent its
    whole allowance reading and had none left for the thing it was reading
    toward. With the count beside each result she can plan the rest.
    """
    body = labelled(reach, bounded(reach.tool, reach.result),
                    untrusted_tools=untrusted_tools)
    trust_note = (f" {UNTRUSTED_DATA_NOTE}"
                  if from_outside(reach, untrusted_tools=untrusted_tools) else "")
    tail = (" Your hands are spent for this step — answer now, without a "
            "`use` line." if left <= 0 else
            f" You have {left} {'hand' if left == 1 else 'hands'} left for "
            "this step — use another if you need one, or give your answer.")
    return f"(({reach.tool} returned: {body}.{trust_note}{tail}))"


async def work(loop, messages: list[dict], *, offer: Offer,
               ask: Callable[[list[dict]], Awaitable[str]],
               goal_id: str = "", stop_on_dispatch: bool = False,
               on_reach: Callable[[Reach], None] | None = None,
               cap: int | None = None,
               file_goal: Callable[[dict], tuple[str, str]] | None = None,
               anchor: str | None = None, preamble: str = "",
               desk: str | None = None, stop_on_duplicate: bool = False
               ) -> Worked:
    """Ask; while she answers with a `use` line, run it and ask again.

    `ask` is the model call — the caller's, so a goal step keeps its soul and a
    night job keeps its transcript. `stop_on_dispatch` ends the step on work
    that finishes off-tick: a goal then waits for its `task_completion` rather
    than reasoning about a photo that does not exist yet.

    `anchor` is what a later round keeps of the opening message — what the
    step is about — `preamble` the card a caller fused into the system
    message itself, and `desk` the listing the opening carried; all three are
    `compact_followup`'s (SPEC §22.4).
    """
    limit = max(0, int(cap if cap is not None
                       else getattr(loop.cfg, "tool_max_calls_per_turn", 1)))
    messages = list(messages)
    done = Worked(Intent("think"))
    rewords = 0     # refused goals she wrote again for free (§22.1d)
    # Autonomous `read_page` may only open URLs already named in this task or
    # returned by `web_search` in this step (or already cached on her shelf),
    # blocking arbitrary exfiltration URLs (HIGH-08).
    allowed_urls: set[str] = set()
    allowed_origins: set[tuple[str, str, int]] = set()
    for seed_text in [*(str(m.get("content") or "") for m in messages), str(anchor or "")]:
        for u in extract_urls(seed_text):
            allowed_urls.add(u)
            origin = url_origin(u)
            if origin is not None:
                allowed_origins.add(origin)
    # Resend the accumulated transcript unless compact rounds are enabled (§22.4).
    compact = bool(getattr(loop.cfg, "mind_compact_followups", False))
    while True:
        outbound = messages
        followup = compact and any(m.get("role") == "assistant" for m in messages)
        if followup:
            outbound = compact_followup(loop, messages, anchor=anchor,
                                        preamble=preamble, desk=desk)
        # `prompts.utility` reads this and leaves the card off. A context
        # variable rather than a loop attribute, so another task's call made
        # while this one waits on the model does not lose its card.
        token = prompts.FOLLOWUP.set(followup)
        capture = prompts.PROMPT_ID.set(None)
        try:
            reply = await ask(outbound)
            prompt_id = prompts.PROMPT_ID.get()
        finally:
            prompts.PROMPT_ID.reset(capture)
            prompts.FOLLOWUP.reset(token)
        intent = parse_intent(reply, allowed=offer.tools)
        done.unrun += intent.unrun
        if intent.kind != "use" or len(done.reaches) - rewords >= limit:
            # Past the cap a `use` line is dropped, not run — her reasoning
            # beside it is still the step's answer.
            if intent.kind == "use":
                done.unrun.append(intent.tool)
            done.answer = intent if intent.kind != "use" \
                else Intent("think", text=intent.text,
                            unrun=(*intent.unrun, intent.tool))
            return done
        if intent.fumbled:
            # Not dispatched: nothing reached a server, so nothing is booked —
            # not the ledger, not the day's count. It costs her one of the
            # step's calls, which is what bounds a model that cannot stop.
            why = (f"{intent.fumbled} — write the call again as `use "
                   f"{intent.tool} {{…}}` with one complete JSON object, "
                   "\\n for a line break inside text")
            loop.hands.deny(intent.tool, intent.args, why)
            reach = Reach(intent.tool, intent.args, "denied", f"denied ({why})",
                          refused=why)
        elif intent.tool == SHELVED:
            target_url = str(intent.args.get("url") or "").strip()
            permitted_url = autonomous_url_allowed(target_url, allowed_urls, allowed_origins)
            if not permitted_url:
                shelf_root = loop.vault.vault / "knowledge" / "reference"
                permitted_url = (await asyncio.to_thread(
                    shelved_page, shelf_root, target_url)) is not None
            if not permitted_url:
                why = ("autonomous read_page may only open URLs returned by "
                       "web_search or already named in this task")
                loop.hands.deny(intent.tool, intent.args, why)
                reach = Reach(intent.tool, intent.args, "denied",
                              f"denied ({why})", refused=why)
            else:
                reach = await dispatch(loop, intent.tool, intent.args,
                                       goal_id=goal_id, file_goal=file_goal, prompt_id=prompt_id)
        else:
            reach = await dispatch(loop, intent.tool, intent.args,
                                   goal_id=goal_id, file_goal=file_goal, prompt_id=prompt_id)
            if intent.tool == "web_search" and reach.verdict == "ok":
                _record_search_urls(reach.result, allowed_urls, allowed_origins)
        reach.why = (intent.text or "").strip()
        done.reaches.append(reach)
        if reach.reword and rewords < GOAL_REWORDS:
            rewords += 1
        if on_reach is not None:
            on_reach(reach)
        if stop_on_duplicate and reach.tool == FILE_GOAL and reach.verdict == "ok":
            # The open goal already has a turn of its own. Asking again here
            # tends to produce six paraphrases of the same decision.
            if json.loads(reach.result).get("status") == "existing":
                done.answer = Intent("think", text=reach.why)
                return done
        if (reach.dispatched or reach.told) and stop_on_dispatch:
            # A message filed ends the step as a dispatch does: the goal now
            # waits on it being delivered, and anything she wrote after it would
            # be written about a message nobody has read yet.
            done.answer = Intent("think", text=reach.why)
            return done
        # Her turn as far as the call that ran (SPEC §26.2): a second call, or
        # a "result" she wrote under the first, never goes back to her as
        # something she said and is still owed an answer to.
        messages += [{"role": "assistant", "content": intent.said or reply},
                     {"role": "user",
                      "content": _returned(
                          reach, left=limit - (len(done.reaches) - rewords),
                          untrusted_tools=_untrusted_tools(loop))}]


def capped(loop, wanted: int | None) -> int:
    """How many hands a step of hers may chain: `wanted`, never past the house.

    `None` is the house's `TOOL_MAX_CALLS_PER_TURN` itself. The clamp is the
    §26.1 two-switch rule one layer down — a job file or a mind setting may ask
    for fewer than a reply gets, never more — and it is applied here, where the
    call is made, so the number she is told is the one that holds.
    """
    house = int(getattr(loop.cfg, "tool_max_calls_per_turn", 1))
    return house if wanted is None else max(0, min(int(wanted), house))


def goal_cap(loop) -> int:
    """A goal step's hands (§26.2): `MIND_GOAL_MAX_HANDS`, clamped."""
    return capped(loop, getattr(loop.cfg, "mind_goal_max_hands", None))


class LoopHands:
    """The mind's hands, as a DREAM job reaches them (dreamjobs/context.py).

    Bound to the loop rather than to `loop.hands`, because the runner is built
    before the hands are, and a rebuilt runner must see the live switch.
    """

    def __init__(self, loop) -> None:
        self.loop = loop

    @property
    def granted(self) -> bool:
        return self.loop.hands.granted

    def offer(self) -> Offer:
        """Her hands, less `create_goal`: a goal is filed from one of her
        goals (§22.1), and a night files its own through the stock-take.
        Left in, it was a hand every call of which would be refused."""
        loop = self.loop
        offer = loop.hands.offer(
            state=loop.activity.state, pressure=loop.budget.pressure(),
            user_present=bool(loop.world.snapshot().get("user_present")))
        if FILE_GOAL not in offer.tools:
            return offer
        tools = tuple(t for t in offer.tools if t != FILE_GOAL)
        return Offer(tools=tools, held=offer.held, held_why=offer.held_why,
                     reason="" if tools else "no hand but create_goal, which "
                                             "a night job does not file with")

    async def run(self, messages: list[dict],
                  ask: Callable[[list[dict]], Awaitable[str]], *,
                  cap: int | None = None, preamble: str = "") -> str:
        """One job's call, with her hands offered before she answers.

        With none offered it is exactly the call it was. The answer comes back
        as she wrote it, minus any `use` line and any native call markup. The
        hands block is added to `messages` in place, so the job's transcript
        records the prompt that was actually sent.

        Each round keeps the job's whole input. Only compact follow-ups drop
        `preamble`, the card the job fused onto its system message (SPEC §22.4).
        """
        offer = self.offer()
        if not offer:
            return await ask(messages)
        # The job's own `max_hands`, never past the house's (§21.2) — the
        # number she is told below is then the one that will actually hold.
        cap = capped(self.loop, cap)
        if not cap:
            return await ask(messages)
        catalog = Hands.rows(offer.tools)
        if offer.waiting():
            catalog += "\n\n" + offer.waiting()
        messages[0]["content"] = (messages[0].get("content") or "") + "\n\n" + \
            HANDS_BEFORE_ANSWER.format(cap=cap, catalog=catalog)
        anchor = next((m.get("content") or "" for m in messages
                       if m.get("role") == "user"), "")
        worked = await work(self.loop, messages, offer=offer, ask=ask, cap=cap,
                            anchor=anchor, preamble=preamble)
        return worked.answer.text

    async def use(self, tool: str, args: dict) -> Reach:
        """One call, for a job that runs its own loop (research)."""
        return await dispatch(self.loop, tool, args)
