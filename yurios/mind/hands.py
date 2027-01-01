"""The mind's hands (SPEC §26, as amended) — policy for a tool call nobody asked for.

SPEC §26 used to end with "the mind never *initiates* tool calls; a tool-bearing
autonomous act needs the broker that comes with the workshop". The broker was
already here: `ToolBrain._execute` does allowlist → rate bucket → dedupe →
timeout → truncate → audit → host realisation, never raises, and has no
dependency on the streaming loop that calls it. What §26 actually deferred was
not the mechanism but the **policy** — five questions conversation answers
implicitly and a tick cannot:

  1. **Which hands?** The conversational allowlist is every discovered tool.
     This one is named explicitly, in `MIND_TOOL_ALLOWLIST`, and is empty even
     when the capability is switched on. Which puts a debt on `HANDS` below:
     names that live only in this file are names nobody can allowlist, so the
     table carries a phrase per hand and both settings surfaces publish it.
  2. **Where does the product land?** In the Vault. A contract built here is
     stamped `_deliver: "vault"`; `Researcher` and `SelfieLab` honour it by
     shelving the product and posting nothing. Delivery to the user is Gate 2's
     decision and Gate 2's alone — a product that posts itself is Gate 2
     bypassed by the back door.
  3. **What stops a repeat?** `Guard.turn()` is one dedupe scope per *reply*,
     and the mind has ticks, not turns. So the fingerprint ledger below is
     persistent and per-tool: research is cooled down for days, the desk for
     minutes.
  4. **Who pays?** A second `Guard` with its own buckets, so a night of
     autonomous work cannot leave the morning's request rate-limited; a hard
     daily call cap that refuses *before* dispatch; and, for the expensive
     class, budget pressure as a **precondition** rather than the post-hoc
     estimate `MIND_DAILY_TOKENS` is.
  5. **How does the answer come back?** `task_completion`, which the loop was
     designed for and which the two off-turn workers now post.

Two switches, in series, never one overriding the other (the §18.4.6 notify
pattern): `MIND_TOOLS_ENABLED` says whether anything on this machine may act
unasked; `LoopSwitches.hands` says whether *she* is one of the ones that may.
Off means the hands are not described to her at all — `SEARCH_BACKEND=off`'s
rule, generalised: a hand she may not use is not advertised to her.

What stays omitted from §26 is the workshop: no code execution, no shell. That
is a different capability with a different threat model, and it is the one that
genuinely needs a sandbox.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import json
import logging
import re
from dataclasses import dataclass, field
from typing import Callable

from yurios.app.core.untrusted import EXTERNAL_RESULT_TOOLS
from yurios.forge.ratings import RATING_GUIDE
from yurios.kernel import correlate
from yurios.kernel.clock import Clock
from yurios.models import model_is_local
from yurios.world.tools.guard import (READ_ONLY, RESULT_LIMITS, Guard, _fingerprint,
                                      failure)
from yurios.world.tooltags import native_call, strip_native_calls

from .goals import GOAL_TEXT_MAX
from .policy import DORMANT, DREAM, ENGAGED
from .util import day_of

log = logging.getLogger("mind.hands")


@dataclass(frozen=True)
class Hand:
    """One hand she has, in the four facts every surface needs of it.

    `does` is written for somebody filling in `MIND_TOOL_ALLOWLIST` — the
    variable is a list of names and nothing else, so the panel and
    `yurios settings MIND_TOOL_ALLOWLIST` read these phrases out beside the
    names. `args` is written for her: one example argument object, kept here
    rather than read off the MCP spec because the tool schema is JSON Schema
    and this has to fit on one line of a prompt.
    """
    #: "cheap" | "expensive" — the whole of the permission model's
    #: read/write/internet axis in this first cut.
    klass: str
    #: One phrase, for whoever is choosing which hands she may have.
    does: str
    #: One example argument object, so the line she writes is shaped right.
    args: str
    #: The `.env` backend this hand is nothing without, or "". A hand whose
    #: backend is off is dropped from the allowlist and never advertised.
    needs: str = ""


#: Every hand she has. ONE table rather than the several keyed by the same names
#: that this used to be: a hand added to the cost class and forgotten in the
#: argument hints is a malformed line in the prompt she answers, and there was
#: no column at all for the thing anybody configuring her needs — what a name
#: means. The classes and the backend requirements are read off it below.
#:
#: Cheap is a step *in* goal work, not a whole tick's intention: local, and with
#: no outside party on the other end. Allowed in any state, including while she
#: is talking, unless `MIND_TOOLS_DURING_CHAT` says her utility model has to
#: stand down for the reply (SPEC §26.3). Expensive is one whole tick's
#: intention — money, somebody else's server, or her GPU — and therefore a
#: pressure ceiling, a stricter state rule, and a cooldown in days.
HANDS: dict[str, Hand] = {
    "write_note": Hand(
        "cheap", "start a new note in her Vault",
        '{"path": "notes/x.md", "text": "..."}'),
    "append_note": Hand(
        "cheap", "add to the end of a note she already has",
        '{"path": "notes/x.md", "text": "..."}'),
    "edit_note": Hand(
        "cheap", "replace a passage inside one of her notes",
        '{"path": "notes/x.md", "old_text": "...", "new_text": "..."}'),
    "delete_note": Hand(
        "cheap", "throw one of her own notes away, for good",
        '{"path": "notes/x.md"}'),
    # `start_line` is in the example because nothing else here can say it: a
    # step sees this line, never the tool's description. Shown only `path`,
    # she read a long inbox document by deleting each page she had read.
    "read_note": Hand(
        "cheap", "read one of her notes back, a text from her shelf by its file "
        "name, or one of her soul files as soul/PERSONA.md (both read-only); for a "
        "guessed desk path, first use list_notes with its folder",
        '{"path": "notes/x.md", "start_line": 1}'),
    "list_notes": Hand(
        "cheap", "see what is on her desk",
        '{"folder": ""}'),
    "count_note_lines": Hand(
        "cheap", "check how long a note has got",
        '{"path": "notes/x.md"}'),
    "read_skill": Hand(
        "cheap", "read back something she wrote down how to do",
        '{"name": "a-skill"}'),
    "write_skill": Hand(
        "cheap", "write down how to do something, for next time",
        '{"name": "a-skill", "description": "...", "instructions": "..."}'),
    "delete_skill": Hand(
        "cheap", "forget a skill she wrote down that turned out wrong",
        '{"name": "a-skill"}'),
    "set_timer": Hand(
        "cheap", "leave herself a reminder to come back to this",
        '{"minutes": 10, "label": "..."}'),
    "create_goal": Hand(
        "cheap", "put a separate goal on her list, worked on its own turn",
        # The limit is in the example because this row is the one place every
        # surface that offers the hand shows her (§22.1d).
        f'{{"text": "what you\'ll do, one line of at most {GOAL_TEXT_MAX} '
        f'characters", "kind": "task"}}'),
    "propose_edit": Hand(
        "cheap", "propose a change to one of her own soul files, for review; "
        "first read it with read_note using a path like soul/PERSONA.md",
        '{"surface": "PERSONA.md", "find": "exact text from the file", '
        '"replace": "what it becomes", "reason": "..."}'),
    "list_blocks": Hand(
        "cheap", "see the standing jobs she runs on herself, and where each stands",
        "{}"),
    "read_block": Hand(
        "cheap", "read one of her blocks before changing it", '{"name": "a-block"}'),
    "propose_block": Hand(
        "cheap", "start a standing job of her own — a block that looks at something "
        "on a schedule and keeps notes; one that changes who she is waits for review",
        '{"name": "a-block", "content": "---\\ntitle: ...\\ntrigger: {every: 7d}\\n'
        'writes: [notes]\\n---\\nthe prompt", "reason": "..."}'),
    "research": Hand(
        "expensive", "read several pages on a topic and write up what she found",
        '{"topic": "...", "depth": 3}', needs="SEARCH_BACKEND"),
    "read_page": Hand(
        "expensive", "read one web page she has the address of",
        '{"url": "https://..."}', needs="SEARCH_BACKEND"),
    "web_search": Hand(
        "expensive", "search the web and read what comes back",
        '{"query": "..."}', needs="SEARCH_BACKEND"),
    "take_selfie": Hand(
        "expensive", "make a selfie and choose its rating",
        '{"look": "reading on a train", "rating": "general"}', needs="SELFIE_BACKEND"),
    "show_picture": Hand(
        "expensive", "make a picture of something she is thinking about",
        '{"subject": "..."}', needs="SELFIE_BACKEND"),
    # Embodied 3D world hands (SPEC §7.1, §40.8): cheap, local simulation intents
    # advertised only when she is a resident in a simulated World.
    "world_go_to": Hand(
        "cheap", "walk or take the lift to a place or room in her World",
        '{"place": "window"}', needs="WORLD_RESIDENT"),
    "world_approach": Hand(
        "cheap", "walk over to a person in her World",
        '{"person": "user"}', needs="WORLD_RESIDENT"),
    "world_use": Hand(
        "cheap", "interact with an object in her World",
        '{"object": "coffee-table", "verb": "use"}', needs="WORLD_RESIDENT"),
    "world_look_around": Hand(
        "cheap", "look around her current surroundings in her World",
        '{}', needs="WORLD_RESIDENT"),
}

#: How much of one result goes back to her in a step of her own work. The tool
#: already bounds its payload (SPEC §34.2); this bounds a step that chains
#: several of them.
RESULT_CHARS = 4000


def span(seconds: float) -> str:
    """A wait as she would say it: "40 min", "26 h"."""
    if seconds >= 90 * 60:
        return f"{round(seconds / 3600)} h"
    return f"{max(1, round(seconds / 60))} min"


def repeat_refused(left_s: float) -> str:
    """What a call refused as a repeat tells her (§26.3).

    It used to read "she already did this — 1576 min of cooldown left": about
    her rather than to her, and in the words of a rate limit. Live, 7 Dec 2026,
    she took it for the website's — "the blob URL… may bypass the raw
    cooldown" — and sent the same refused `read_page` twice more inside seven
    seconds. Nothing she can route around is holding it: it is her own call,
    already made, and what to do instead is the half that was missing."""
    return (f"you already made exactly this call, and it is not made again for "
            f"another {span(left_s)} — work from what it gave you, or ask for "
            "something different")


def bounded(tool: str, result: str, *, most: int = RESULT_CHARS) -> str:
    """`result` as it goes back to her: cut at `most`, but never below the
    guard's own bound for the tool (`RESULT_LIMITS`).

    Those tools size their answers to fit that bound and put the text last.
    A cut below it lands inside the text and takes what follows with it — a
    4,000-character page of a note is about 4,200 on the wire, so a step's
    4,000 cut every full page above `end_line`, and she never learned where
    the page ended (SPEC §26.2)."""
    limit = max(most, RESULT_LIMITS.get(tool, 0))
    return result if len(result) <= limit else result[:limit] + " …(cut)"


CHEAP = tuple(n for n, h in HANDS.items() if h.klass == "cheap")
EXPENSIVE = tuple(n for n, h in HANDS.items() if h.klass == "expensive")

#: Web hands need `SEARCH_BACKEND != off`; camera hands need a camera. Read off
#: the table rather than tested for inline so the "off means unadvertised" rule
#: is one column instead of three conditionals.
NEEDS_WEB = tuple(n for n, h in HANDS.items() if h.needs == "SEARCH_BACKEND")
NEEDS_CAMERA = tuple(n for n, h in HANDS.items() if h.needs == "SELFIE_BACKEND")

#: Tools that answer `{"status": "started"}` and finish off-tick (§7.6). A goal
#: that dispatches one goes to `waiting` and is woken by `task_completion`.
START_DONT_AWAIT = ("research", "take_selfie", "show_picture")

#: How a goal step says something to the user (SPEC §18.2b). Not a row in
#: `HANDS`: nothing runs and no tool server is asked, so neither the switches
#: nor the allowlist nor the daily call cap are its business — it files a
#: decided message for Gate 2, whose quiet hours and daily cap still hold. It
#: is offered on every goal step, hands or none, because a step told it could
#: not speak was a step that acted the conversation out on her desk instead.
ASK = "ask_user"
TELL = "tell_them"
TELL_ARGS = '{"text": "exactly what you want them to hear"}'

#: The one hand whose tool server only *validates*: `goals.md` belongs to the
#: host process, so the goal is filed on this side of the wire (§7.5). In a
#: reply `ToolBrain._execute` files it; from a goal step `handwork.dispatch`
#: does, under SPEC §22.1c. A night job is not
#: offered it — the stock-take is how a night files a goal.
FILE_GOAL = "create_goal"


#: Built-in host tools offered only in chat (never to the mind loop, so absent
#: from `HANDS`) whose results are our own JSON, not outside text (SPEC §7.4).
CHAT_BUILTIN_TOOLS = frozenset({"cancel_timer", "show_held_picture"})


def is_outside(tool: str, args: object = None, *,
               untrusted_tools: object = ()) -> bool:
    """Whether what this call returns is outside web/untrusted content (SPEC §7.4).

    Only raw web scrapes (`web_search`, `read_page`, `research`) and MCP tools
    whose server is explicitly marked `trusted: false` count as outside text.
    Owner-uploaded documents, `inbox/` files, built-in tools, and trusted local
    MCP servers are not wrapped as hostile."""
    if tool in EXTERNAL_RESULT_TOOLS:
        return True
    if untrusted_tools and tool in untrusted_tools:       # type: ignore[operator]
        return True
    return False

#: `needs` -> the config attribute that says whether that backend is on.
#: `WORLD_RESIDENT` reads `world_embodied`: whether her body is in a running World
#: right now, which the host's WorldBridge flips while she runs (SPEC §40.8).
_BACKEND_ATTR = {"SEARCH_BACKEND": "search_backend",
                 "SELFIE_BACKEND": "selfie_backend",
                 "WORLD_RESIDENT": "world_embodied"}

#: Needs that are a live condition rather than a setting. Her Guard is built once,
#: so it holds these hands' buckets whenever the house can offer them at all
#: (`world_hands`), and `available` decides per call whether they are offered.
LIVE_NEEDS = frozenset({"WORLD_RESIDENT"})


def klass(tool: str) -> str:
    """"cheap" | "expensive" | "" — the cost class, which is the whole of the
    permission model's read/write/internet axis in this first cut."""
    hand = HANDS.get(tool)
    return hand.klass if hand else ""


#: `MIND_TOOLS_DURING_CHAT`. `on` keeps her hands through a conversation; `off`
#: is the old rule and always stands down; anything else, including a typo, is
#: `auto` so a misspelt knob cannot turn the yield off on a local model.
_DURING_CHAT_ON = frozenset({"on", "true", "yes", "1", "always"})
_DURING_CHAT_OFF = frozenset({"off", "false", "no", "0", "never"})
_during_chat_warned: set[str] = set()


def stands_down_while_talking(cfg: object) -> bool:
    """Whether ENGAGED refuses her hands (SPEC §26.3).

    `auto` stands down only when the utility model is local. That model is the
    machine her reply is using, and one local model cannot talk and do this
    work at the same time. A hosted utility model is somebody else's machine,
    so the hands keep working through the conversation.
    """
    mode = str(getattr(cfg, "mind_tools_during_chat", "auto") or "auto").strip().lower()
    if mode in _DURING_CHAT_ON:
        return False
    if mode in _DURING_CHAT_OFF:
        return True
    if mode != "auto" and mode not in _during_chat_warned:
        _during_chat_warned.add(mode)
        log.warning("MIND_TOOLS_DURING_CHAT: %r is not auto, on, or off — "
                    "treating it as auto", mode)
    return model_is_local(str(getattr(cfg, "utility_model", "") or ""))


def available(tool: str, cfg: object) -> bool:
    """Whether this installation can offer this hand at all — its backend is on.

    Separate from the allowlist because the two answer different questions:
    the allowlist is what you asked for, this is what the machine can do. The
    settings surfaces show a hand whose backend is off rather than hiding it,
    with the reason beside it — "there is no such hand" and "you have not turned
    its backend on" are different sentences and only one of them is fixable.
    """
    hand = HANDS.get(tool)
    if hand is None:
        return False
    if not hand.needs:
        return True
    attr = _BACKEND_ATTR[hand.needs]
    val = getattr(cfg, attr, "off")
    if isinstance(val, bool):
        return val
    return str(val or "off") != "off"


#: `MIND_TOOL_ALLOWLIST=*` — every hand this installation can offer, including
#: ones a later build adds. The default. Empty still means none, because an
#: empty list is what unticking every box in the settings panel saves.
EVERY_HAND = "*"


def configured_names(cfg: object) -> tuple[str, ...] | None:
    """The names `MIND_TOOL_ALLOWLIST` lists, or None for `*` (every hand)."""
    raw = str(getattr(cfg, "mind_tool_allowlist", EVERY_HAND) or "")
    names = tuple(dict.fromkeys(n.strip() for n in raw.split(",") if n.strip()))
    return None if EVERY_HAND in names else names


def permits(cfg: object, tool: str) -> bool:
    """Whether the allowlist admits `tool` — the one rule every call obeys.

    Her own hands must also have their backend on. A tool from another MCP
    server (§7.2) has no row in `HANDS`, so `*` admits it and an explicit list
    has to name it.
    """
    if tool in HANDS and not available(tool, cfg):
        return False
    names = configured_names(cfg)
    return names is None or tool in names


def autonomous_permits(cfg: object, tool: str, *, granted: bool) -> bool:
    """The live switches shared by the mind and DREAM's direct web calls."""
    return (granted and bool(getattr(cfg, "mind_tools_enabled", False))
            and permits(cfg, tool) and activity.tool_allowed(cfg, tool, background=True))


def describe_hands(cfg: object | None = None) -> list[dict]:
    """The whole vocabulary `MIND_TOOL_ALLOWLIST` is written in.

    This exists because the variable is a comma-separated list of names and
    nothing on either surface could say what the names were: a text box with no
    catalogue behind it asks you to allowlist things you have never been shown.
    The settings panel renders this as tick-boxes and `yurios settings` prints
    it; both therefore say what a hand does, what it costs, and — given a
    `cfg` — whether this machine can offer it at all.
    """
    return [{"name": name, "klass": hand.klass, "does": hand.does,
             "needs": hand.needs,
             "available": True if cfg is None else available(name, cfg)}
            for name, hand in HANDS.items()]


@dataclass(frozen=True)
class Offer:
    """What her hands can reach for on this tick, and why not when they can't.

    `reason` is non-empty exactly when `tools` is empty, and it is written to be
    read in the tick trace: a blocked hand should show up as a runner-up with a
    sentence on it, not as an exception inside ACT.
    """
    tools: tuple[str, ...] = ()
    reason: str = ""
    #: Hands she has but may not reach for on this tick — the expensive ones,
    #: while the room is occupied or the budget is tight — and why. Named to
    #: her rather than left out: a hand missing from the list reads as a hand
    #: she does not have, and she wrote exactly that on her desk ("I don't have
    #: a web tool") about a search that was only waiting for the room to empty
    #: (SPEC §26.3).
    held: tuple[str, ...] = ()
    held_why: str = ""

    def __bool__(self) -> bool:
        return bool(self.tools)

    def waiting(self) -> str:
        """The line her prompt carries about the held hands, or ""."""
        if not self.held:
            return ""
        return (f"Also yours, but not this step: {', '.join(self.held)} — "
                f"{self.held_why}. You still have them; plan as though you "
                "do, and leave the part that needs them for a later step.")


@dataclass
class Hands:
    """The mind's tool policy: the allowlist, the ledger, the caps, the guard.

    Built even when the capability is off — `enabled` is then False, `offer()`
    returns nothing, and nothing about the tools reaches a prompt. That keeps
    the loop free of `if self.hands is not None` at six call sites, and keeps
    the default-off proof to one property rather than an absence.
    """

    cfg: object
    clock: Clock
    guard: Guard | None = None
    #: () -> ToolRunner | None. A getter, not a reference: the runner is wired
    #: onto the brain at start-up and can be replaced (a failed MCP start leaves
    #: None), and the mind is built either side of that.
    runner: object = None
    #: () -> bool: is her tool server still being spawned? A runner that is
    #: None because discovery hasn't answered yet is not the same fact as one
    #: that is None because there is no server, and the trace must not say the
    #: second when the first is true.
    starting: object = None
    #: The live per-character switch. Revoking it denies every subsequent call
    #: and says so in the audit; it cancels nothing already dispatched, because
    #: a kill switch that pretends to recall a running request is lying.
    granted: bool = True

    #: fingerprint -> the clock time it was last dispatched (persistent, §22).
    ledger: dict = field(default_factory=dict)
    #: {"date": "YYYY-MM-DD", "count": n} — rolls at local midnight the same way
    #: `interrupts` does, and for the same reason: her day is a local day.
    spent: dict = field(default_factory=lambda: {"date": "", "count": 0})

    #: Names already complained about. `allowlist` is read on every tick, and a
    #: misconfiguration that logged once a minute forever would be the loudest
    #: line in the file and still tell you nothing the first one didn't.
    _warned: set = field(default_factory=set, repr=False)

    # ------------------------------------------------------------- the switches

    @property
    def allowlist(self) -> tuple[str, ...]:
        """Exactly the names configured, filtered to hands that exist here.

        No wildcard and no inheritance from the conversational set: a tool the
        house has never heard of is not a hand, and a tool the *config* has
        turned off (no camera, no search backend) is not one either. Both drops
        say so in the log, because a typo in this variable is the difference
        between "she may write notes" and "she may do nothing" and both of
        those are quiet — and because "I ticked research and she never
        researches" has an answer (`SEARCH_BACKEND=off`) that is nowhere near
        this variable.
        """
        listed = configured_names(self.cfg)
        if listed is None:
            return tuple(n for n in HANDS if available(n, self.cfg))
        names: list[str] = []
        for name in listed:
            hand = HANDS.get(name)
            if hand is None:
                self._warn(name, "%r is not a hand she has — known names are %s",
                           name, ", ".join(HANDS))
                continue
            if not available(name, self.cfg):
                # A live need being off is her situation, not a misconfiguration.
                if hand.needs not in LIVE_NEEDS:
                    self._warn(name, "%s needs %s, which is off — dropping it",
                               name, hand.needs)
                continue
            names.append(name)
        return tuple(dict.fromkeys(names))

    @property
    def permitted_names(self) -> tuple[str, ...]:
        """Filter live approvals at offer time. The guard keeps the configured
        allowlist so a later approval works without rebuilding the guard."""
        return tuple(name for name in self.allowlist
                     if activity.tool_allowed(self.cfg, name, background=True))

    def _warn(self, name: str, message: str, *args) -> None:
        """One line per bad name, whatever the tick rate."""
        if name in self._warned:
            return
        self._warned.add(name)
        log.warning("MIND_TOOL_ALLOWLIST: " + message, *args)

    @property
    def enabled(self) -> bool:
        """Both switches, an allowlist with something in it, and a way to call.

        The house switch stays on the config. The character switch is live
        and independent of it, as are the owner's activity permissions.
        """
        return bool(getattr(self.cfg, "mind_tools_enabled", False)
                    and self.granted
                    and self.permitted_names
                    and self.guard is not None
                    and self._runner() is not None)

    def _runner(self):
        try:
            return self.runner() if callable(self.runner) else self.runner
        except Exception:       # noqa: BLE001 — a brain mid-rebuild
            return None

    def _starting(self) -> bool:
        try:
            return bool(self.starting()) if callable(self.starting) else False
        except Exception:       # noqa: BLE001 — same rule as _runner
            return False

    # ------------------------------------------------------------- the ledger

    def load(self, state: dict) -> None:
        """Rehydrate from `state/engine.json` (§15.4). A restart resumes its
        cooldowns and its daily count; forgetting them is how a restart loop
        becomes an unmetered one."""
        ledger = state.get("hand_calls")
        self.ledger = dict(ledger) if isinstance(ledger, dict) else {}
        spent = state.get("hand_spend")
        if isinstance(spent, dict) and "count" in spent:
            self.spent = {"date": str(spent.get("date", "")),
                          "count": int(spent.get("count", 0))}

    def snapshot(self) -> dict:
        return {"hand_calls": dict(self.ledger), "hand_spend": dict(self.spent)}

    def roll(self) -> None:
        """Roll the day and forget cooldowns that have fully expired.

        Called from REGULATE. The pruning is not tidiness: the ledger is
        persisted in the engine snapshot every tick, and an always-on mind that
        never forgot a fingerprint would rewrite a growing file forever.
        """
        today = day_of(self.clock.now())
        if self.spent.get("date") != today:
            self.spent = {"date": today, "count": 0}
        now = self.clock.now()
        longest = max(self._cooldown_s(t) for t in (CHEAP + EXPENSIVE))
        self.ledger = {fp: at for fp, at in self.ledger.items()
                       if now - float(at) < longest}

    def _cooldown_s(self, tool: str) -> float:
        """Per-tool if the override names it, else the class default — and never
        shorter than the goal's own re-consider gap.

        That floor is the whole difference between a cooldown and a decoration.
        A goal is re-appraised every `MIND_CONSIDER_COOLDOWN_S`; if a hand's
        fingerprint has expired by then, the goal comes back round, the ledger
        has forgotten, and she makes the identical call again — hourly, forever.
        Applied to the per-tool override too, because a knob that can be set
        below the floor is a knob that will be.
        """
        floor = float(getattr(self.cfg, "mind_consider_cooldown_s", 0.0) or 0.0)
        for raw in str(getattr(self.cfg, "mind_tool_cooldown_s", "") or "").split(","):
            name, _, seconds = raw.partition("=")
            if name.strip() == tool and seconds.strip():
                try:
                    return max(floor, float(seconds))
                except ValueError:
                    log.warning("MIND_TOOL_COOLDOWN_S: %r is not a number", seconds)
        if klass(tool) == "expensive":
            return max(floor, float(
                getattr(self.cfg, "mind_tool_cooldown_expensive_s", 172_800)))
        return max(floor, float(getattr(self.cfg, "mind_tool_cooldown_cheap_s", 21_600)))

    def cooling(self, tool: str, args: dict | None) -> float:
        """Seconds left on this exact call's cooldown, or 0.0.

        Exact, like `Guard._fingerprint`: `cozy` and `bare` are two photos she
        may well have meant, so only a byte-identical repeat is a repeat.
        """
        if tool in READ_ONLY:
            # Looking at her own desk again is not the loop the ledger stops:
            # the step that reads is the cost, and it runs either way. Reading
            # back what she just wrote is how she checks it landed.
            return 0.0
        at = self.ledger.get(_fingerprint(tool, args))
        if at is None:
            return 0.0
        left = self._cooldown_s(tool) - (self.clock.now() - float(at))
        return max(0.0, left)

    # ------------------------------------------------------- the preconditions

    def offer(self, *, state: str, pressure: float,
              user_present: bool) -> Offer:
        """Which hands are reachable on this tick — DECIDE's question (§18.1).

        Checked here rather than inside ACT so a blocked hand shows up in the
        trace with its score and its reason, instead of as an exception behind
        a decision that already committed.
        """
        if (not getattr(self.cfg, "mind_tools_enabled", False)
                or not activity.allowed(self.cfg, "tools")
                or not activity.allowed(self.cfg, "autonomy")):
            return Offer(reason="")             # off means invisible, trace included
        if not self.granted:
            return Offer(reason="her hands are switched off for this character")
        names = self.permitted_names
        if not names:
            return Offer(reason="" if self.allowlist else "no hand is on MIND_TOOL_ALLOWLIST")
        if self.guard is None or self._runner() is None:
            if self.guard is not None and self._starting():
                return Offer(reason="her hands are still starting")
            return Offer(reason="no tool server is running")
        if state == ENGAGED and stands_down_while_talking(self.cfg):
            return Offer(reason="she is mid-conversation — those are the "
                                "conversational hands' turn")
        cap = int(getattr(self.cfg, "mind_tool_calls_per_day", 8))
        if self._count() >= cap:
            return Offer(reason=f"today's {cap} autonomous calls are spent")
        ceiling = float(getattr(self.cfg, "mind_tool_pressure_ceiling", 0.5))
        over = pressure >= ceiling
        room = state in (DORMANT, DREAM) or not user_present
        # The token ceiling gates the hands that spend tokens: a web result is
        # read back into her prompts. A camera's cost is the render, which the
        # token budget never counts — and it has its own rate bucket, the daily
        # call cap and the fingerprint cooldown — so a day of thinking must not
        # lock it (§26.3). Live, a selfie she had been asked for sat held all
        # afternoon behind a ceiling her goal work had spent.
        tools = tuple(t for t in names
                      if klass(t) == "cheap"
                      or (room and (t in NEEDS_CAMERA or not over)))
        held = tuple(t for t in names if t not in tools)
        why = []
        if held and not room:
            why.append("they wait until the room is empty")
        if over and any(t not in NEEDS_CAMERA for t in held):
            why.append(f"today's budget is past the {ceiling:g} line the web "
                       "ones wait behind")
        held_why = "; ".join(why)
        if not tools:
            if not room:
                return Offer(reason="expensive hands wait for the room to be empty")
            return Offer(reason=f"budget pressure {pressure:.2f} is over the "
                                f"{ceiling:g} ceiling for the web hands")
        return Offer(tools=tools, held=held, held_why=held_why)

    def check(self, tool: str, args: dict | None, *, state: str,
              pressure: float, user_present: bool,
              cooldown: bool = True) -> tuple[bool, str]:
        """The one call's own preconditions, re-checked at dispatch.

        `offer()` says what she may reach for; this says whether *this* reach is
        allowed. Both, because the offer is computed before the model chooses
        and the switch can be revoked in between — which is exactly what the
        kill switch has to survive. `cooldown=False` leaves the repeat to the
        caller, which may have a better answer to one than no (a page she
        already read is on her shelf: `handwork.dispatch`).
        """
        if not activity.tool_allowed(self.cfg, tool, background=True):
            return False, "blocked by Privacy and background activity"
        available = self.offer(state=state, pressure=pressure,
                               user_present=user_present)
        if not available:
            return False, available.reason or "her hands are off"
        if tool not in available.tools:
            if tool in available.held:
                return False, f"{tool} is held back — {available.held_why}"
            return False, "not a hand she may use on her own"
        left = self.cooling(tool, args) if cooldown else 0.0
        if left > 0:
            return False, repeat_refused(left)
        return True, ""

    def _count(self) -> int:
        if self.spent.get("date") != day_of(self.clock.now()):
            return 0
        return int(self.spent.get("count", 0))

    def spend(self, tool: str, args: dict | None) -> None:
        """Book the call: the fingerprint into the ledger, one off the day's cap.

        Called after a call is *allowed*, not after it succeeds. A research run
        that errored still went and asked somebody's server, and re-dispatching
        it on the next tick because it failed is precisely the loop the ledger
        exists to stop.
        """
        if tool not in READ_ONLY:
            self.ledger[_fingerprint(tool, args)] = self.clock.now()
        today = day_of(self.clock.now())
        if self.spent.get("date") != today:
            self.spent = {"date": today, "count": 0}
        self.spent["count"] = int(self.spent.get("count", 0)) + 1

    # ------------------------------------------------------------ the dispatch

    async def execute(self, tool: str, args: dict, *, timeout_s: float,
                      prompt_id: str | None = None,
                      realise: Callable[[str], str] | None = None
                      ) -> tuple[str, str]:
        """Guard → MCP → audit. Never raises: a failed hand is a sentence in the
        journal, not a dead heartbeat.

        Returns `(verdict, text)` — `"ok"`, `"denied"` or `"error"`, and what
        she reads. The verdict is returned rather than left for the caller to
        infer from the text, because the caller used not to: a `write_note`
        that timed out was `error` in `calls.jsonl` and `(ok)` in the tick
        trace, two records of one call that disagreed.

        Deliberately the same shape as `ToolBrain._execute`, with one difference
        that matters and one that doesn't. The one that matters: the guard is
        the mind's own instance, with its own buckets, so this can never spend
        conversation's. The one that doesn't: there is no `Turn`, because there
        is no turn — the persistent ledger above is the mind's dedupe scope.

        `realise` turns the tool's answer into what actually happened, before
        the audit line is written — `create_goal`'s server returns a contract
        saying the goal is *ready*, and an audit that recorded that as the
        outcome said "ok" about a goal nobody filed. A raise is an error, as it
        is from the tool itself.

        The audit line lands in the SAME `calls.jsonl` as her conversational
        hands, because there must be exactly one honest record of what her hands
        did. The `mind_tool` correlate kind is what tells the two apart, and it
        gives the debug page "what did she reach for on her own" for free.
        """
        assert self.guard is not None
        runner = self._runner()
        t0 = self.guard.clock.now()
        if not autonomous_permits(self.cfg, tool, granted=self.granted):
            reason = "blocked by hands or activity settings"
            self.guard.audit(tool, args, f"denied: {reason}", 0.0, "")
            return "denied", reason
        ok, reason = self.guard.check(tool, args)
        if not ok or runner is None:
            reason = reason or "no tool server is running"
            self.guard.audit(tool, args, f"denied: {reason}", 0.0, "")
            return "denied", f"denied ({reason})"
        try:
            text = await asyncio.wait_for(runner.call(tool, args),
                                          timeout=timeout_s)
            if realise is not None:
                text = realise(text)
        except Exception as e:                 # timeout, tool error, transport
            dt = (self.guard.clock.now() - t0) * 1000
            why = failure(e, timeout_s)
            self.guard.audit(tool, args, "error", dt, why)
            return "error", f"error ({why})"
        dt = (self.guard.clock.now() - t0) * 1000
        self.guard.audit(tool, args, "ok", dt, self.guard.truncate(text), full=text,
                         source_prompt_id=prompt_id)
        return "ok", text

    def deny(self, tool: str, args: dict, reason: str) -> None:
        """Audit a call the preconditions refused before it was ever dispatched.

        A denial that leaves no line is the failure mode the whole audit exists
        against: "what did she try to do at 4am" has to be answerable in the
        same file as "what did she do".
        """
        if self.guard is None:
            return
        self.guard.audit(tool, args, f"denied: {reason}", 0.0, "")

    # --------------------------------------------------------------- the prompt

    def catalog(self, tools: tuple[str, ...], *, cap: int | None = None) -> str:
        """How the offered hands are described to her, or "" for none.

        Only the offered ones — off means invisible (principle 9). She is asked
        for a line of intent, not for a tool-marker grammar: the conversational
        parser exists because a reply is a stream she is talking through, and a
        step is not. One structured line is easier for a 12B model to get right
        and easier for this file to refuse. A step may chain several of them
        (mind/handwork.py): each result comes back before she writes the next.
        """
        if not tools:
            return ""
        rows = self.rows(tools)
        limit = int(cap if cap is not None
                    else getattr(self.cfg, "tool_max_calls_per_turn", 1))
        discovery = ("For a guessed note path, first use list_notes with its "
                     "folder to find what exists. A known path can be read "
                     "directly.\n\n"
                     if "read_note" in tools and "list_notes" in tools else "")
        return (
            "Answer with one line, in one of these forms:\n\n"
            "  think <a short note to yourself about this goal>\n"
            f"{rows}\n\n"
            + discovery +
            # She writes the reason beside the call anyway; asking for it is
            # cheaper than parsing around it, and the note is what the next tick
            # reads off the desk.
            "If you reach for a hand, put a `think` line above it saying why — "
            "the result alone won't tell you next time.\n\n"
            "…where the part after the tool name is one line of JSON. Each "
            "result comes back to you before you go on, so you can chain hands "
            f"— read, then change; search, then open — up to {limit} in this "
            "step. End the step with a `think` line. Never reach for something "
            "you already did. Whatever a hand produces is kept for you, not "
            "sent to anyone"
            + (f" — use `{TELL}` for a message or `{ASK}` for a blocking choice."
               if TELL in tools else "."))

    @staticmethod
    def rows(tools: tuple[str, ...]) -> str:
        """One `use` example per hand, with the argument shape it takes."""
        def args(t: str) -> str:
            if t == ASK:
                return '{"question": "One missing choice?", "missing_detail": "detail needed", "choices": ["first option", "second option"]}'
            if t == TELL:
                return TELL_ARGS
            return HANDS[t].args if t in HANDS else '{...}'
        rows = "\n".join(f"  use {t} {args(t)}" for t in tools)
        if "take_selfie" in tools:
            rows += f"\n  For take_selfie, set rating yourself. {RATING_GUIDE}"
        return rows


@dataclass(frozen=True)
class Intent:
    """One parsed line of the answer above: a thought, or a reach."""
    kind: str               # "think" | "use"
    #: Her words either way. On a `think` that is the whole note; on a `use` it
    #: is the reason she gave for reaching, which she writes beside the call far
    #: more often than not — and which is the half the *next* tick needs, since
    #: a tool result says what happened and never why she wanted it.
    text: str = ""
    tool: str = ""
    args: dict = field(default_factory=dict)
    #: Hands she wrote out as calls that this answer does not run: named on a
    #: thought or above the call a `use` runs, or dropped past the step's cap.
    #: A done-mark beside one is a finish she narrated rather than did
    #: (SPEC §22.3).
    unrun: tuple[str, ...] = ()
    #: She wrote arguments and they did not parse — why, in a sentence she can
    #: act on. A fumbled reach is not run: run with `{}` it failed at the
    #: server, booked `{}` in the cooldown ledger, and every later fumble of
    #: the same hand came back "she already did this" for six hours.
    fumbled: str = ""
    #: On a `use`: her answer up to the end of the call that runs — what the
    #: step's transcript keeps as her turn (SPEC §26.2). Empty means the whole
    #: answer. Kept whole, a second call below the first went back to her with
    #: one result under both, and she wrote the missing one herself: live,
    #: 4 Oct, 2,066 tokens of a `read_note` result for a note she never read,
    #: carried through every later call of the step and planned from.
    said: str = ""


#: A `use <hand> {` anywhere in a line — at its start, or run onto the end of
#: the sentence before it. Live on GLM, 29 Sep: a whole chain written as one
#: paragraph, "…what I actually gathered.use read_note {…}use read_note {…}",
#: parsed as a thought because no line *began* with `use`. None of the six
#: calls ran, and the "goal complete" at its end closed the goal on a skill
#: that was never written. Mid-line it needs the brace — "I'll use read_note to
#: check" is prose — and a letter before it is a longer word ("reuse").
CALL_SHAPE = re.compile(r"(?<!\w)use\s+`?([A-Za-z_][\w-]*)`?\s*(?=\{)",
                        re.IGNORECASE)


def _calls(line: str) -> list[tuple[int, str]]:
    """Where a line reaches for a hand: (offset, name), in order."""
    head = line.lower().startswith("use ")
    found = [(m.start(), m.group(1)) for m in CALL_SHAPE.finditer(line)]
    if head and not any(at == 0 for at, _ in found):
        # The one shape that never needed the brace: a bare `use tool` line.
        # The server refuses its empty arguments with a sentence she can read.
        name = line[4:].strip().partition(" ")[0].strip("`\"'")
        found.insert(0, (0, name))
    return found


def telling_text(args: dict) -> str:
    """The words kept in goals.md, where a pipe separates fields."""
    return strip_native_calls(str(args.get("text") or "")).strip().replace("|", "/")


def parse_intent(reply: str, *, allowed: tuple[str, ...]) -> Intent:
    """Read her one line back. Anything unparseable is a thought, not an error.

    Failing safe *towards thinking* is the whole point: a malformed reach does
    nothing and journals the words, which is the same thing a quiet tick does.
    The conversational path can afford to ask her to retry a broken marker
    because somebody is waiting; here nobody is, and the next tick will come.
    """
    text = (reply or "").strip()
    call = native_call(text)
    if call is not None and call[0] in allowed:
        return Intent("use", tool=call[0], args=call[1],
                      text=_thought(strip_native_calls(text).splitlines()))
    text = strip_native_calls(text)
    lines = text.splitlines()
    named: list[str] = []
    for index, raw in enumerate(lines):
        line = raw.strip().lstrip("-• ").strip()
        for at, tool in _calls(line):
            if tool not in allowed:
                if tool in HANDS or tool in (TELL, ASK):
                    named.append(tool)
                continue
            head = line[at:].strip()
            raw = head[4:].strip()
            reach = head[:len(head) - len(raw)]     # "use <hand> ", as written
            start = raw.find("{")
            # The object may run past this line: a note's text written with
            # real line breaks, JSON pretty-printed, or the `{` on the line
            # under a bare `use tool`. Read only this line and every one of
            # those was `{}` — live, 28 Sep to 2 Oct, a night's write_note.
            below = "\n".join(lines[index + 1:])
            rest = f"{raw}\n{below}"
            if start < 0 and below.lstrip().startswith("{"):
                start = len(raw) + 1 + len(below) - len(below.lstrip())
            args: dict = {}
            fumbled = ""
            said = "\n".join([*lines[:index], line]).strip()
            if start >= 0:
                try:
                    # The first object, not first `{` to last `}`: a second
                    # call run onto the same line (`use a {…}use b {…}`, live
                    # on GLM) spanned both and lost the first call's
                    # arguments. The second is dropped — she is asked again
                    # once the first comes back. Not strict: a raw newline
                    # inside a string is what a model writes for a paragraph.
                    parsed, end = json.JSONDecoder(strict=False).raw_decode(rest, start)
                    args = parsed if isinstance(parsed, dict) else {}
                    said = "\n".join([*lines[:index],
                                      line[:at] + reach + rest[:end]]).strip()
                except json.JSONDecodeError as e:
                    # She named the hand and fumbled the JSON. Guessing what
                    # she meant is worse than saying where it broke.
                    fumbled = f"the arguments are not valid JSON ({e.msg})"
            # Her reason is what she wrote above the call — and, when she ran
            # it onto a sentence, that sentence. What comes after it was
            # written before any result existed: live, GLM followed a `use`
            # line with "Result: …" it had made up, and with "the note is
            # there" about a read that had not run — kept, that was her reason
            # for the call and a place a done-mark could be (SPEC §26.2).
            # A call above this one to a hand she was not offered did not
            # run and will not: it goes out of her reason and her turn, and
            # stays named, so a done-mark above it is not taken as a finish
            # (SPEC §22.3) — the step still runs the call that *was* offered.
            unrun = tuple(dict.fromkeys(named))
            reason = _thought([*lines[:index], line[:at]])
            if unrun:
                reason = without_calls(reason, unrun)
                said = without_calls(said, unrun)
            return Intent("use", tool=tool, args=args, text=reason, unrun=unrun,
                          fumbled=fumbled, said="" if fumbled else said)
    # everything else — including a plain paragraph — is her thinking. A call
    # to a hand she was not offered is still named, so a done-mark written
    # beside it is not read as a finish (goalwork).
    return Intent("think", text=_thought(lines), unrun=tuple(named))


def without_calls(text: str, tools: tuple[str, ...]) -> str:
    """Her note with every call to one of `tools` taken out (SPEC §22.3).

    For a call that never ran: kept, `use web_search {…}` sits in her goal file
    and her journal reading as a search she made. The words before a call on
    its line — and anything after its JSON object, including a call that *did*
    run on the same line — stay; the call and its JSON go, even when the object
    runs onto the lines below or follows a blank line.
    """
    if not tools:
        return (text or "").strip()
    lines = list((text or "").splitlines())
    out: list[str] = []
    index = 0
    while index < len(lines):
        raw = lines[index]
        line = raw.strip().lstrip("-• ").strip()
        at = next((a for a, tool in _calls(line) if tool in tools), None)
        if at is None:
            out.append(raw)
            index += 1
            continue
        before = line[:at].rstrip()
        call = line[at:]
        match = CALL_SHAPE.match(call)
        if match is not None:
            start = match.end()
            rest = "\n".join([call, *lines[index + 1:]])
        else:
            # A bare `use <tool>` at the start of the line has no `{` of its
            # own here: another call later on the same line keeps its own tail,
            # otherwise an object starting below (even after blank lines, as
            # `parse_intent` reads it) belongs to this call.
            other = [a for a, _ in _calls(call) if a > 0]
            if other:
                tail = call[other[0]:].lstrip()
                lines[index] = " ".join(p for p in (before, tail) if p)
                continue
            below = "\n".join(lines[index + 1:])
            if below.lstrip().startswith("{"):
                rest = f"{call}\n{below}"
                start = len(call) + 1 + len(below) - len(below.lstrip())
            else:
                if before:
                    out.append(before)
                index += 1
                continue
        try:
            _obj, end = json.JSONDecoder(strict=False).raw_decode(rest, start)
        except json.JSONDecodeError:
            if before:
                out.append(before)
            index += 1                       # a fumbled object: the line is enough
            continue
        consumed = rest[:end].count("\n")
        tail = rest[end:].split("\n", 1)[0].lstrip()
        if consumed == 0:
            combined = " ".join(p for p in (before, tail) if p)
            if combined:
                lines[index] = combined      # re-check tail for further unrun calls
            else:
                index += 1
        else:
            if before:
                out.append(before)
            end_line = index + consumed
            if tail:
                lines[end_line] = tail
                index = end_line
            else:
                index = end_line + 1
    return "\n".join(out).strip()


def _thought(lines: list[str]) -> str:
    """Her prose, with the `think` marker taken off the front if she wrote one.

    Kept separate from the reach because a 12B model reliably answers with both
    — a sentence of reasoning and then the call — and the reasoning is the part
    that has to survive to the next tick. Dropping it was how a goal ended up
    redoing on step 3 the thing step 2 had already done.
    """
    note = "\n".join(lines).strip()
    if note.lower().startswith("think "):
        note = note[6:].strip()
    return note.strip()


def stamp_contract(contract: dict, *, goal_id: str) -> dict:
    """The three fields the mind puts on every contract it builds.

    `_deliver` is the landing rule (SPEC §18, principle 8) and `_goal_id` is
    principle 7 — every autonomous call names the goal that wanted it, so
    `goals.md` stays the complete, readable list of what her hands might do and
    `task_completion` knows which goal to wake.

    `_by` says the mind started it. A night job or her free time names no goal,
    and without this its picture came back looking exactly like one the owner
    rendered from the gallery — so nothing could tell that it was hers to send,
    and nothing sent it (§18.2a).
    """
    return {**contract, "_deliver": "vault", "_goal_id": goal_id, "_by": "mind"}


def build_guard(cfg, clock: Clock) -> Guard | None:
    """The mind's own Guard: its own buckets, the shared audit (SPEC §7.3).

    `rates_per_min` doubles as the allowlist, which is exactly the property
    wanted here — a hand missing from this dict does not exist to the mind,
    whatever the conversational guard happens to allow. Returns None when there
    is nothing on the allowlist, so "she has no hands" is an absence rather than
    an empty object that looks like a capability.
    """
    hands = Hands(cfg=cfg, clock=clock)
    names = list(hands.allowlist)
    if getattr(cfg, "world_hands", False) or getattr(cfg, "world_resident", False):
        listed = configured_names(cfg)
        names += [name for name, hand in HANDS.items()
                  if hand.needs in LIVE_NEEDS and name not in names
                  and (listed is None or name in listed)]
    if not names:
        return None
    rates = {}
    for name in names:
        if name in NEEDS_WEB:
            rates[name] = int(getattr(cfg, "tool_rate_mind_web", 4))
        elif name in NEEDS_CAMERA:
            rates[name] = int(getattr(cfg, "tool_rate_mind_camera", 1))
        elif klass(name) == "cheap":
            rates[name] = int(getattr(cfg, "tool_rate_mind_desk", 4))
        else:
            rates[name] = int(getattr(cfg, "tool_rate_mind_other", 1))
    return Guard(rates_per_min=rates, log_dir=cfg.tool_log_dir, clock=clock,
                 max_bytes=getattr(cfg, "tool_log_max_bytes", None))


#: The correlate kind every mind-initiated call is stamped with, re-exported so
#: callers don't have to reach across into `kernel.correlate` for one constant.
MIND_TOOL = correlate.MIND_TOOL
