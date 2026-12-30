"""Goals & intentions (SPEC §22) — `goals.md` is the store, human-readable.

This is what gives the background loop direction; without it an always-on
agent is a screensaver. Every goal carries **provenance** (who created it,
from what), a **commitment strategy** (how hard it defends itself against a
changing world), and a lifecycle: pending → active → waiting → done|abandoned.

Goal genesis is designed, not assumed — a store only the user writes to
starves the loop within weeks. The sources, stamped on every goal:
  * `user:*`     — explicit asks ("remind me to…").
  * `promise:*`  — REFLECT scans her own replies for commitments she made
    ("I'll look into that") and files each one; a companion who forgets her
    own promises is worse than one who forgets yours.
  * `maintenance:*` — DREAM backlog, knowledge drops.
  * `followup:<goal>` — work she finished, waiting to be mentioned (§22.8).
The file itself is a markdown checklist: `cat vault/goals.md` reads as her
to-do list, because it is one.

A promise splits two ways and the difference decides everything downstream.
"I'll tell you when it lands" is a `reach_out`: the whole content is that you
hear it, so its act is a message and Gate 2 rules on it. "I'll look into that"
is a `task`: the content is work, its act is a working step, and it may reach
for a hand (§26.2). Filing both as `reach_out` — which is what this did until
`promise_kind` — meant she talked about everything and did none of it.
"""
from __future__ import annotations

import functools
import json
import re
from dataclasses import dataclass, field

from typing import Callable, Concatenate, Iterable, ParamSpec, TypeVar

from yurios.app import vaultgit
from yurios.kernel import correlate
from yurios.kernel.clock import Clock

from . import remindwhen
from .util import iso_of, new_id, ts_of_iso
from .vaultio import MindVault

COMMITMENTS = ("blind", "single-minded", "open-minded")

#: The meta key naming the unit of work a goal was filed in (SPEC §24.4).
FILED_BY = "filed_by"

# Content-word overlap catches one intention rephrased without collapsing two
# generic relationship goals whose embeddings happen to sit close together.
GOAL_ECHO_THRESHOLD = 0.28
_ECHO_STOP = frozenset("""
a an the and or but if then so to of in on at for with without from by as is
are was were be been being it its this that these those there here you your
yours i me my mine we our us he him his she her hers they them their do does
did done doing have has had having will would can could should may might must
not no nor now just about into over under before after again more most one two
three what which who whom when where why how all any both each few other some
such only own same than too very
""".split())
#: Words half of all goals are made of. Two goals of hers that share only these,
#: or somebody's name, share nothing: "ask Sam about Mika on the way" was once
#: taken for an unrelated goal on the strength of "ask", "way" and "Sam".
_ECHO_COMMON = frozenset("""
ask tell say know think feel feels feeling like want wants need make get give go
going come keep let put see look find take read write way thing things something
anything someone time day today tonight tomorrow morning evening night week first
next new still really back good
""".split())
#: What the exact test below may ignore: articles, prepositions, auxiliaries.
#: Not the words that change what is asked for — a number, "before", "him".
_RESTATE_STOP = (_ECHO_STOP | {"me", "please"}) - frozenset("""
not no nor one two three before after under over again more most he him his she
her hers all each other few only same
""".split())
_NEGATIONS = frozenset("not no nor never without don won doesn didn shouldn".split())
#: How much of the open goal the new one has to cover to be the same goal.
RESTATE_COVER = 0.75


@dataclass
class Goal:
    id: str
    text: str
    kind: str = "task"          # reach_out | task | maintenance
    priority: float = 0.5
    due: str | None = None      # ISO — when this becomes time-sensitive
    commitment: str = "single-minded"
    provenance: str = "user"    # source[:detail]
    state: str = "pending"      # pending | active | waiting | done | abandoned
    created: str = ""
    meta: dict = field(default_factory=dict)

    def is_due(self, clock: Clock, horizon_hours: float = 12.0) -> bool:
        if self.due is None:
            return False
        return (ts_of_iso(self.due) - clock.now()) / 3600 <= horizon_hours

    @property
    def dated(self) -> bool:
        """Whether `due` is a real time, not a filer's shelf life (SPEC §18.2)."""
        shelf = (self.provenance.startswith(SHELF_LIFE)
                 or (self.kind == "task" and self.provenance.startswith("block:")))
        return self.due is not None and not shelf

    def is_stale(self, clock: Clock) -> bool:
        """Past due — whether it is defended or dropped is the commitment's call."""
        return self.due is not None and ts_of_iso(self.due) < clock.now()

    @property
    def steps(self) -> int:
        """How many working ticks this goal has already had (SPEC §22).

        The horizon lives in `meta` rather than in a column because it is
        bookkeeping the *loop* keeps, not something a person reading
        `goals.md` as a checklist needs a heading for.
        """
        try:
            return int(self.meta.get("steps", 0))
        except (TypeError, ValueError):
            return 0

    def step_limit(self, maximum: int) -> int:
        """An answered choice starts a new allowance from its recorded step."""
        try:
            base = int((self.meta.get("answer") or {}).get("step", 0))
        except (TypeError, ValueError):
            base = 0
        return base + max(1, int(maximum))

    @property
    def dispatched(self) -> dict:
        """The tool call this goal is waiting on, or `{}` (SPEC §22, §7.3).

        Written when a `tool_step` starts work the loop will not await, read
        when `task_completion` comes back to decide which goal it belongs to.
        """
        d = self.meta.get("dispatched")
        return d if isinstance(d, dict) else {}

    @property
    def product(self) -> dict:
        """What this goal's dispatched work actually made, or `{}` (SPEC §18.2a).

        `dispatched` is the call she is waiting on; this is what came back from
        it and is still sitting in the gallery. The landing rule keeps the lab
        from posting its own product, which is right — but it left the product
        with nowhere to *be* between the render and the delivery, so a photo she
        took for you could only ever be described, never sent. Kept in `meta`
        for `dispatched`'s reason: it is the loop's bookkeeping, not a column
        somebody reading `goals.md` as a checklist needs.
        """
        p = self.meta.get("product")
        return p if isinstance(p, dict) else {}

    @property
    def held_picture(self) -> str:
        """The `image_url` of a picture this goal holds and nobody has seen, or "".

        A product marked `deliver: chat` is already in the conversation; every
        other one — a vault product, or a legacy one with no marker — is still
        waiting to be shown (SPEC §18.2a).
        """
        p = self.product
        if p.get("deliver") == "chat":
            return ""
        return str(p.get("image_url") or "")

    @property
    def made(self) -> list[str]:
        """The desk files this goal's steps wrote or changed (SPEC §22.8).

        Her desk file (`goals/<id>.md`) is where she *thinks* about a goal; this
        is where the work went. Without it the only trace of the README she
        wrote overnight was a `write_note` line in the journal, and the goals
        list said "done" with nothing to open.
        """
        made = self.meta.get("made")
        return [str(p) for p in made if p] if isinstance(made, list) else []

    @property
    def closed(self) -> str:
        """When this goal left the open states, as ISO, or "" (SPEC §22.8).

        A goal closed before the stamp existed reads its last working step
        instead — for a goal a step finished, that is the same minute.
        """
        if self.state not in ("done", "abandoned"):
            return ""
        return str(self.meta.get("closed") or self.meta.get("last_step") or "")

    @property
    def heard(self) -> bool:
        """Whether the user has been told this goal is finished (SPEC §22.8).

        Stamped by the two doors that tell them in her own words — a
        `tell_them` that closed it, a conversational turn that carried it.
        The third door, a delivered `followup:` reach-out, is read from the
        follow-up itself (`GoalStore.unheard`).
        """
        return bool(self.meta.get("heard"))


#: A goal still in play, and the two ways out of it (SPEC §22.3).
OPEN_STATES = ("pending", "active", "waiting")
CLOSED_STATES = ("done", "abandoned")


def is_news(goal: Goal) -> bool:
    """Is this a finished piece of work worth telling the user about (§22.8)?

    A `task` she brought to `done`. Not a `reach_out` — its whole act was a
    message, already delivered — and not the night's bookkeeping.
    """
    return (goal.state == "done" and goal.kind == "task"
            and not goal.meta.get("auto")
            and not goal.provenance.startswith("maintenance:"))


def told_of(goals: Iterable[Goal]) -> set[str]:
    """The ids of goals the user has been told are finished (§22.8): stamped
    `heard`, or with a `followup:` reach-out that was delivered."""
    goals = list(goals)
    return ({g.id for g in goals if g.heard}
            | {g.provenance.split(":", 1)[1] for g in goals
               if g.provenance.startswith("followup:") and g.state == "done"})


def _echo_words(text: str) -> set[str]:
    return {word for word in re.findall(r"[a-z]+", (text or "").lower())
            if len(word) >= 3 and word not in _ECHO_STOP}


def night_owned(text: str) -> bool:
    """True when the text is DREAM's job, not a daytime desk task (SPEC §22.1b).

    Strategy used to refile the `maintenance:dream` leftover as "list diary
    vs kept-memory", and she then spent days on `list_notes` looking for a
    folder that is not on the desk. Consolidation writes
    `memory/semantic/facts.md`; `workspace/diary/` is a separate night job.
    A standing research job writes the morning brief. None of those is a hand.
    """
    t = " ".join((text or "").lower().split())
    if "kept-memory" in t or "kept memory" in t:
        return True
    if "unconsolidated" in t:
        return True
    if "consolidat" in t and any(
            w in t for w in ("night", "nights", "diary", "memory")):
        return True
    if any(p in t for p in ("morning brief", "market brief", "overnight brief",
                            "market-brief")):
        return True
    if "wake" in t and any(
            p in t for p in ("spot price", "s&p", "bitcoin", "gold",
                             "market number")):
        return True
    return False


def _report_only(goal: Goal, kind: str) -> bool:
    return (kind == "task" and getattr(goal, "kind", "") == "reach_out"
            and getattr(goal, "provenance", "").startswith(("followup:", "told:")))


def restated(text: str, existing: Iterable[Goal], *, kind: str = "") -> Goal | None:
    """The open goal that already says all of this, if one exists.

    The test for filing what somebody was promised. Merging two different
    promises loses one of them, silently and for good; keeping one twice is a line
    she lets go of. So it merges only when nothing the new one says is missing
    from the old: "send Sam the harbour photo" is not "send Sam the lighthouse
    photo", however many words they share, and Monday's call is not Friday's.
    """
    def said(s: str) -> set[str]:
        # "timetables" loses "es" and "timetable" nothing: the last "e" goes too.
        return {_stem(w).rstrip("e") or w for w in re.findall(r"[a-z]+|\d+(?:[:.]\d+)*", (s or "").lower())
                if w not in _RESTATE_STOP and (len(w) > 1 or w.isdigit())}

    plain, words = " ".join((text or "").lower().split()), said(text)
    for goal in existing:
        if " ".join(goal.text.lower().split()) == plain:
            return goal
        if _report_only(goal, kind):
            continue
        theirs = said(goal.text)
        if (len(words) >= 3 and words <= theirs
                and len(words) / len(theirs) >= RESTATE_COVER
                and words & _NEGATIONS == theirs & _NEGATIONS):
            return goal
    return None


def _apart(text: str, names: Iterable[str]) -> set[str]:
    """`_echo_words` that tell one goal from another: no names, no common words."""
    return _echo_words(text) - _ECHO_COMMON - _echo_words(" ".join(names))


def echoes(text: str, existing: Iterable[Goal], names: Iterable[str] = (), *,
           kind: str = "task") -> Goal | None:
    """The open goal that a goal *of her own* rewords, if one exists.

    Loose on purpose, and only for what she thought of herself (§22.1b): there a
    wrong match costs one idea she can have again, and a miss fills her slots with
    one thought. What she promised anybody goes by `restated`. `names` are hers
    and the user's, which are in most of her goals and say nothing about any.
    """
    names = tuple(names)
    words = _apart(text, names)
    for goal in existing:
        if getattr(goal, "text", "").strip().lower() == (text or "").strip().lower():
            return goal
    # One content word ("see what's there") is too little evidence for a
    # repository-wide semantic merge. Exact equality above still deduplicates it.
    if len(words) < 2:
        return None
    for goal in existing:
        # Reporting on a subject and doing new work on it are distinct.
        # Exact copies still match above, as do other tasks on the same topic.
        if _report_only(goal, kind):
            continue
        theirs = _apart(getattr(goal, "text", ""), names)
        if len(theirs) < 2:
            continue
        shared = words & theirs
        overlap = len(shared) / min(len(words), len(theirs))
        if len(shared) >= 3 and overlap >= GOAL_ECHO_THRESHOLD:
            return goal
    return None


#: How long a goal she files with `create_goal` may be (SPEC §22.1d). It is a
#: title on her list, one line of `goals.md`; the reasons behind it are the
#: `think` line she writes above the call, which is kept beside it.
GOAL_TEXT_MAX = 200


def goal_shape_refused(args: dict | None) -> str:
    """Why `create_goal`'s arguments are not a goal's shape, or "" (§22.1d).

    The one refusal she can fix by writing the same call again, which is why
    `handwork` lets her do that without spending one of the step's calls.
    """
    text = " ".join(str((args or {}).get("text") or "").split())
    kind = str((args or {}).get("kind") or "task")
    if not text:
        return "a goal needs text saying what you'll do"
    if len(text) > GOAL_TEXT_MAX:
        return (f"a goal is one line of at most {GOAL_TEXT_MAX} characters and "
                f"this one is {len(text)} — write just what you'll do, and put "
                "why in the `think` line above it")
    if "|" in text:
        return "a goal's text cannot contain '|'"
    if kind not in ("task", "reach_out"):
        return 'kind is "task" or "reach_out"'
    return ""


#: Provenance of a goal a goal step filed with `create_goal` (SPEC §22.1c): the
#: step's own goal is the parent, and it has at most one such goal open.
STEP_GOAL = "goal:"

#: Provenance of a goal she filed in her free time (SPEC §22.7): nothing on her
#: list was ready, she looked back over her days, and this is what she chose.
MUSE_GOAL = "muse:"

#: Provenance of a goal she filed after reading a document you handed her
#: (SPEC §34.6): `handed:<desk path>`. Not one of her own-judgement goals — it
#: traces back to something you did, so neither the filing switch nor the cap
#: on goals of her own applies to it.
HANDED_GOAL = "handed:"

#: Goals she filed on her own judgement rather than for a parent goal — the
#: night's stock-take (`strategy:<day>`, §22.1b) and her free time. These are
#: what `MIND_SELF_GOALS_MAX` counts and what the inner-life panel marks hers.
OWN_JUDGEMENT = ("strategy:", MUSE_GOAL)

#: A check-in (SPEC §18.2d): she missed them, and that is the whole subject.
CHECK_IN = "check-in"

#: Goals whose `due` is a shelf life, not an appointment (SPEC §18.2). Nothing
#: she files names a date — `create_goal` takes none — so the one these carry
#: is only when an untouched goal lets go of itself. Gate 2 scores them as
#: undated: a three-day expiry read as a deadline denied her the waiting
#: credit and held the reach-out under the threshold until its last six hours.
SHELF_LIFE = (STEP_GOAL, HANDED_GOAL, *OWN_JUDGEMENT)

#: A self-filed task clears the standard action gate but sits below a promise.
STEP_GOAL_PRIORITY = 0.68

#: Provenance prefixes that name a parent goal, deduplicated on the parent.
PARENTED = ("followup:", "told:", STEP_GOAL)


def already_carrying(text: str, provenance: str,
                     existing: Iterable[Goal], *, kind: str = "") -> Goal | None:
    """Is this a goal she is already carrying? Two questions, not one.

    A goal that names a parent — `followup:<id>`, the news half of a promise
    she has now kept (§22.1) — is a *second act* about content she already has
    a goal for. Comparing its words to anything is therefore the wrong test:
    the follow-up quotes its parent in order to say what it is about, scores an
    overlap of 1.0 against it, and is merged back into the very goal it exists
    to report on. That is not a near miss. Of the first seven promises she
    kept, the four whose text ran to three content words or more were never
    mentioned to anybody — she did the research, she wrote the thing, and the
    goal that would have told them was quietly absorbed on the way out. The
    three that survived were the short ones ("see what's there"), which fell
    under `echoes`' three-word floor by luck.

    The boilerplate is the same trap from the other side: two follow-ups of
    *different* parents share "tell", "came" and "goals" and merge into each
    other at 0.38 overlap, so the second promise kept while the first is still
    waiting to be told loses its news too.

    For these the honest question is whether this parent already has one —
    which is an exact test, and idempotent. Everything else asks the original
    question: does an open goal already say this (`restated`)?

    A message she decided to send from a goal step (`told:<id>`, §18.2b) is
    the same shape for the same reason: it quotes the goal it came from, and
    the rewording test would fold her words back into the goal they finish.

    A goal a step filed (`goal:<id>`) is exact on its parent here because that
    is the cap — one open at a time per parent; the rewording test against
    every *other* open goal is `acts.file_from_step`'s, which can say which
    goal she is already carrying rather than handing one back unexplained.
    """
    if provenance.startswith(PARENTED):
        return next((g for g in existing if g.provenance == provenance), None)
    return restated(text, existing, kind=kind)



LINE_RE = re.compile(r"^- \[(?P<done>[ x~])\] \((?P<id>[\w-]+)\) (?P<text>.*?)"
                     r"(?P<fields>(?: \| \w[\w-]*: [^|]*)*)$")


def trim(text: str, limit: int = 200) -> str:
    """One line, short enough that `goals.md` still reads as a checklist —
    the meta field rides on the goal's own line."""
    one = " ".join((text or "").split())
    return one if len(one) <= limit else one[:limit - 1].rstrip() + "…"


_P = ParamSpec("_P")
_R = TypeVar("_R")


def _locked(method: Callable[Concatenate["GoalStore", _P], _R]
            ) -> Callable[Concatenate["GoalStore", _P], _R]:
    """One read-modify-write of `goals.md` at a time (SPEC §15.4): the mind
    files a promise on a worker thread while the loop may be changing a goal.

    On the event loop the write is queued and the tick waits for it. A worker
    waits here, so a change is on disk when it returns, but only once the lock
    is free: the loop takes the same lock, and must never wait out an fsync."""
    @functools.wraps(method)
    def run(self: "GoalStore", *args: _P.args, **kwargs: _P.kwargs) -> _R:
        with self._lock:
            self._depth += 1
            try:
                result = method(self, *args, **kwargs)
            finally:
                self._depth -= 1
            outermost = self._depth == 0
        if outermost and not vaultgit.on_event_loop():
            self._file.flush()
        return result
    return run


def solicited(goal: "Goal") -> bool:
    """Whether the owner asked for this goal — filed from their words (`user…`)
    or promised to them in conversation (`promise:…`). A quiet request holds her
    own initiative, never these (SPEC §43.2)."""
    return goal.provenance.split(":", 1)[0] in ("user", "promise")


class GoalStore:
    def __init__(self, vault: MindVault, clock: Clock):
        self.vault = vault
        self.clock = clock
        self._file = vaultgit.StateFile((vault.vault / "goals.md").resolve())
        self._lock = vaultgit.file_lock(self._file.path)
        self._depth = 0                      # nested mutators, under the lock

    # ------------------------------------------------------------------ parse

    def all(self) -> list[Goal]:
        goals = []
        for line in self.vault.read("goals.md").splitlines():
            m = LINE_RE.match(line.strip())
            if not m:
                continue
            fields = dict(re.findall(r"\| (\w[\w-]*): ([^|]*)", m.group("fields")))
            state = fields.get("state", "").strip()
            if not state:
                state = {"x": "done", "~": "abandoned"}.get(m.group("done"), "pending")
            provenance = fields.get("from", "user").strip()
            goals.append(Goal(
                id=m.group("id"),
                text=_plain_text(m.group("text").strip(), provenance),
                kind=fields.get("kind", "task").strip(),
                priority=float(fields.get("priority", 0.5)),
                due=fields.get("due", "").strip() or None,
                commitment=fields.get("commit", "single-minded").strip(),
                provenance=provenance,
                state=state, created=fields.get("created", "").strip(),
                meta=_parse_meta(fields.get("meta", ""))))
        return goals

    def open_goals(self) -> list[Goal]:
        return [g for g in self.all() if g.state in OPEN_STATES]

    def desk_labels(self, desk: str = "goals/{id}.md", *,
                    this: str = "") -> dict[str, str]:
        """Which goal each desk file belongs to, for the desk digest (§22.3).

        By id alone, `goals/g-8c6059baa064.md` and four others like it named
        nothing — live, 4 Oct, a skill goal's step took the newest of them,
        the finished diary goal's, for its own. `this` marks the goal asking.
        """
        return {desk.format(id=g.id):
                ("this goal" if g.id == this else f"“{trim(g.text, 60)}” ({g.state})")
                for g in self.all()}

    def get(self, goal_id: str) -> Goal | None:
        return next((g for g in self.all() if g.id == goal_id), None)

    # ------------------------------------------------------------------ write

    def _render(self, goals: list[Goal]) -> str:
        lines = ["# Goals", ""]
        for g in goals:
            box = {"done": "x", "abandoned": "~"}.get(g.state, " ")
            parts = [f"- [{box}] ({g.id}) {g.text}",
                     f"kind: {g.kind}", f"priority: {g.priority}"]
            if g.due:
                parts.append(f"due: {g.due}")
            parts += [f"commit: {g.commitment}", f"from: {g.provenance}",
                      f"state: {g.state}", f"created: {g.created}"]
            if g.meta:
                parts.append("meta: " + json.dumps(g.meta, ensure_ascii=False).replace("|", "\\u007c"))
            lines.append(" | ".join(parts))
        return "\n".join(lines) + "\n"

    def _save(self, goals: list[Goal]) -> None:
        self.vault.save("goals.md", self._render(goals))

    @_locked
    def add(self, text: str, *, kind: str = "task", priority: float = 0.5,
            due: str | None = None, commitment: str = "single-minded",
            provenance: str = "user", meta: dict | None = None) -> Goal:
        goals = self.all()
        open_goals = [g for g in goals
                      if g.state in ("pending", "active", "waiting")]
        meta = dict(meta or {})
        # Two countdowns are two things to say, however alike: the pills at nine
        # in the morning and the pills at nine at night.
        timer_id = str(meta.get("timer_id") or "")
        existing = already_carrying(
            text, provenance,
            [g for g in open_goals if not timer_id or
             str(g.meta.get("timer_id") or timer_id) == timer_id], kind=kind)
        if isinstance(existing, Goal):
            return existing
        filed = filed_by()
        if filed:
            meta.setdefault(FILED_BY, filed)
        g = Goal(id=new_id("g"), text=text, kind=kind, priority=priority, due=due,
                 commitment=commitment, provenance=provenance,
                 created=iso_of(self.clock.now()), meta=meta)
        goals.append(g)
        self._save(goals)
        return g

    @_locked
    def resolve_question(self, goal_id: str, key: str, value: str, evidence: str, cancel: bool) -> bool:
        goal = self.get(goal_id)
        if not goal or goal.state != "waiting":
            return False
        q = goal.meta.get("question") or {}
        if not key or q.get("id") != key or (evidence == "owner" and not q.get("sent")):
            return False
        # The step it was answered at restarts the task's horizon (§22.3): a
        # choice asked on the last step must not buy only one more.
        result = dict(q, value=value, evidence=evidence, answered=iso_of(self.clock.now()),
                      step=goal.steps)
        self.update(goal.id, state="abandoned" if cancel else "active",
                    meta={"question": {}, "answer": result})
        return True

    @_locked
    def drop_closed(self, provenance: str) -> None:
        """Take the finished goals of one standing provenance off the list. Every
        reader parses the whole file, and a check-in is filed as often as every
        few minutes; what she said is in the chat and the journal (§18.2d)."""
        goals = self.all()
        kept = [g for g in goals if g.provenance != provenance
                or g.state in ("pending", "active", "waiting")]
        if len(kept) != len(goals):
            self._save(kept)

    def set_state(self, goal_id: str, state: str) -> None:
        self.update(goal_id, state=state)

    @_locked
    def update(self, goal_id: str, *, state: str | None = None,
               meta: dict | None = None, priority: float | None = None,
               due: str | None = None) -> Goal | None:
        """One read-modify-write over `goals.md`, for everything a working tick
        changes about a goal at once.

        `set_state` used to be the only mutator, which is why the lifecycle was
        never used: advancing a goal means moving its state *and* recording what
        step it is on *and* often when to look at it again, and three separate
        rewrites of the checklist would be three chances to lose one of them.
        `meta` is merged, not replaced — the provenance a dispatched tool call
        leaves behind must survive the next step's step-counter bump.
        """
        goals = self.all()
        found: Goal | None = None
        for g in goals:
            if g.id != goal_id:
                continue
            found = g
            if state is not None:
                self._move(g, state)
            if meta:
                g.meta = {**g.meta, **meta}
            if priority is not None:
                g.priority = priority
            if due is not None:
                g.due = due
        if found is not None:
            self._save(goals)
        return found

    def _move(self, g: Goal, state: str) -> None:
        """Set a goal's state, stamping `meta.closed` on the way out (§22.8).

        Every exit goes through here — a finished step, a delivered message,
        `reconsider`, a picture shown — so "finished since you last wrote" has
        one clock to read and nothing has to remember to stamp it.
        """
        if state in CLOSED_STATES and g.state not in CLOSED_STATES:
            g.meta = {**g.meta, "closed": iso_of(self.clock.now())}
        g.state = state

    def unheard(self, *, since: float | None, oldest: float,
                limit: int = 5) -> list[Goal]:
        """Finished work the user has not been told about, newest last (§22.8).

        Closed after `since` — the user's previous line, or None when there is
        none — and after `oldest`, the earliest close still worth a sentence:
        back after a fortnight, they want the last few days, not a ledger. A
        goal is told once a `tell_them` or a turn has said it (`Goal.heard`),
        or once its `followup:` reach-out has been delivered.
        """
        goals = self.all()
        told = told_of(goals)
        floor = max(oldest, since) if since is not None else oldest
        news = []
        for g in goals:
            if not is_news(g) or g.id in told or not g.closed:
                continue
            try:
                at = ts_of_iso(g.closed)
            except (TypeError, ValueError):
                continue
            if at > floor:
                news.append((at, g))
        news.sort(key=lambda pair: pair[0])
        return [g for _, g in news][-limit:] if limit > 0 else []

    @_locked
    def mark_heard(self, goal_ids: Iterable[str]) -> list[Goal]:
        """The conversation told them: these goals are heard (§22.8).

        An open `followup:` for the same goal is settled with them, or Gate 2
        would tell them a second time later in the day. One holding a picture
        is not — the turn carried a sentence, not the photograph, and §18.2a's
        own door is what sends that. Returns the goals changed.
        """
        ids = {i for i in goal_ids if i}
        if not ids:
            return []
        now = iso_of(self.clock.now())
        goals = self.all()
        changed = []
        for g in goals:
            if g.id in ids and not g.heard:
                g.meta = {**g.meta, "heard": now}
                changed.append(g)
            elif (g.state in OPEN_STATES and g.provenance.startswith("followup:")
                    and g.provenance.split(":", 1)[1] in ids
                    and not g.product.get("image_url")):
                self._move(g, "done")
                g.meta = {**g.meta, "completed_by": "conversation"}
                changed.append(g)
        if changed:
            self._save(goals)
        return changed

    @_locked
    def picture_shown(self, image_url: str) -> list[Goal]:
        """A picture reached the chat: no goal holding it may send it again.

        One photo rides on two goals once it is handed on — the goal that made
        it and the follow-up `offer_the_picture` files to send it (§18.2a) —
        and whichever delivered it only marked itself. Live, 5 Oct: the
        follow-up sent the picture at 09:01, the parent went on telling chat
        "the picture is already taken; Grant hasn't seen it yet", and at 09:04
        she showed it again. Every holder is re-marked `deliver: chat`; an
        open follow-up holding it is done, its whole errand having happened.
        Returns the goals changed.
        """
        if not image_url:
            return []
        goals = self.all()
        changed = []
        for g in goals:
            if str(g.product.get("image_url") or "") != image_url:
                continue
            if g.product.get("deliver") != "chat":
                g.meta = {**g.meta, "product": {**g.product, "deliver": "chat"}}
                changed.append(g)
            if (g.state in OPEN_STATES
                    and g.provenance.startswith("followup:")):
                self._move(g, "done")
                if g not in changed:
                    changed.append(g)
        if changed:
            self._save(goals)
        return changed

    @_locked
    def reconsider(self) -> list[Goal]:
        """Apply commitment strategies to stale goals (SPEC §22.2): blind is
        defended, open-minded drops the moment it stops being timely.

        Returns the goals *this* pass let go of, not every goal that happens to
        be abandoned. The difference is the whole value of the return: the day
        rollover journals a line per goal it gets back (`loop._day_rollover`),
        so the wider reading re-announced "let go of: X (the moment for it
        passed)" every morning for every goal ever dropped — including ones you
        let go of yourself, hours earlier, by hand.
        """
        goals = self.all()
        dropped = []
        for g in goals:
            if g.state not in ("pending", "waiting"):
                continue
            if not g.meta.get("question") and g.is_stale(self.clock) and g.commitment == "open-minded":
                self._move(g, "abandoned")
                dropped.append(g)
        if dropped:
            self._save(goals)
        return dropped


def filed_by() -> dict | None:
    """The correlation of the work a goal is being filed in (SPEC §24.4).

    Every filing goes through `GoalStore.add`, from a tick, a chat turn, a
    DREAM job or a goal step, and each of them is already inside a
    `correlate.scope`. Keeping that stamp on the goal is what lets its record
    find the calls that filed it, without every filing path threading a prompt
    id through. Only the fields the scope set are kept: the line is in
    `goals.md`, and a row of nulls would tell a reader nothing. With no scope
    in view there is nothing to keep.
    """
    origin = correlate.current()
    if origin is None:
        return None
    return {k: v for k, v in origin.stamp().items() if v is not None}


#: A plan object where a goal's words should be, and the follow-up quoting it.
_PLAN_AS_TEXT = re.compile(
    r'\{\s*"objective"\s*:\s*"((?:[^"\\]|\\.)+)"[^”]*')


def _plain_text(text: str, provenance: str) -> str:
    """The objective alone, for a goal filed with its whole plan as its text.

    Builds before 24 Dec could file a night's goal as raw JSON (§22.1b), and a
    vault keeps what they wrote: the title shows on the return card, the goals
    page and in her prompts. Healed on read, so the next save writes it right.
    """
    if not provenance.startswith(("strategy:", "followup:")):
        return text
    return _PLAN_AS_TEXT.sub(lambda m: m.group(1).replace('\\"', '"'), text)


def _parse_meta(raw: str) -> dict:
    raw = raw.strip()
    if not raw:
        return {}
    try:
        obj = json.loads(raw)
        return obj if isinstance(obj, dict) else {}
    except json.JSONDecodeError:
        return {}


# --- REFLECT's promise scan (SPEC §22.1) ---------------------------------------
#
# A promise is not only "I'll". Live, the commitments that went unfiled were the
# softer ones — "let me look that up", "I can dig into that tonight", "I want to
# read more about it before I answer" — which is exactly the register a warm
# companion makes most of her commitments in. So the scan is a small family of
# openers rather than one, with three rules holding it steady:
#
#   * **the negation guard is shared.** "I'll never leave", "let me not push",
#     "I can't look that up" are not promises and must never become goals; the
#     guard is written once, in `_NEGATED`, and every opener consults it.
#   * **the cap and the dedupe stay.** At most three per exchange (a reply that
#     enumerates six things is not six commitments), and the same commitment
#     phrased twice in one reply is one goal.
#   * **conditionals are left alone.** "if you want, I can…" is an offer she is
#     waiting on an answer to, not something she has taken on — filing it makes
#     her chase work nobody asked for.
PROMISE_RES = (
    # "I'll look into it", "I will read it tonight"
    re.compile(r"\bI(?:'ll| will| shall)\s+(.{4,100}?)(?:[.!?\n]|$)", re.I),
    # "let me look that up" — an offer she has already started making good on
    re.compile(r"\blet me\s+(.{4,100}?)(?:[.!?\n]|$)", re.I),
    # "I can look that up", "I could dig into it" — capability offered as intent
    re.compile(r"\bI(?: can| could| should)\s+(.{4,100}?)(?:[.!?\n]|$)", re.I),
    # "I want to read up on it first", "I'd like to think about it"
    re.compile(r"\bI(?: want to| need to|'d like to| mean to)\s+"
               r"(.{4,100}?)(?:[.!?\n]|$)", re.I),
    # "I'm going to sit with that"
    re.compile(r"\bI(?:'m| am) going to\s+(.{4,100}?)(?:[.!?\n]|$)", re.I),
)

def remind_when(source: str) -> str:
    """The clock words of an explicit reminder, or "" when it named no time."""
    found = remindwhen.reminders(source or "")
    return found[0].when if found else ""


def remind_due(source: str, now: float) -> float | None:
    """When an explicit reminder asked to be said, or None if it named no time."""
    return remindwhen.due(remind_when(source), now)


#: What the opener may not be followed by. `not`/`never` invert the promise;
#: the modal "have to"/"had to" turns "I can" into a report rather than an offer.
_NEGATED = re.compile(r"^(?:never|not|n't|no\b|hardly|barely)\b", re.I)

#: An opener sitting inside a conditional is a question, not a commitment. Only
#: the clause the opener starts is inspected, so "I'll read it if you send it"
#: still files — she committed and named a precondition, which is different from
#: "if you like, I can read it".
_CONDITIONAL = re.compile(r"\b(?:if|unless|whether)\b[^.!?\n]{0,60}$", re.I)

#: …and the same offer, phrased with the condition on the end. "if you send it"
#: is a precondition on work she took on; "if you want" is her asking. Only the
#: second is excluded, and only because it is the one she is waiting on an
#: answer to.
_TRAILING_OFFER = re.compile(
    r",?\s*\b(?:if|unless)\s+(?:you|you'd|you would)\s+"
    r"(?:want|like|wish|prefer|care)\b.*$", re.I)

# Quoted examples are evidence about what somebody said, not a new commitment in
# the reply that quotes them. Straight/curly double quotes and Markdown code spans
# cover the live false positive without treating the apostrophe in "I'll" as a quote.
_QUOTED = re.compile(r'"[^"\n]*"|“[^”\n]*”|`[^`\n]*`')


def _clean(text: str) -> str:
    return text.strip().rstrip(",;:").strip()


@dataclass(frozen=True)
class PromiseCandidate:
    """One possible commitment, preserving enough source for semantic review."""

    index: int
    text: str
    provenance: str
    source: str
    start: int
    confidence: str                 # explicit | strong | soft

    def as_dict(self) -> dict:
        return {"index": self.index, "text": self.text,
                "provenance": self.provenance, "source": self.source,
                "start": self.start, "confidence": self.confidence}


@dataclass(frozen=True)
class PromiseDecision:
    """The one canonical unresolved objective accepted from an exchange."""

    text: str
    kind: str
    rationale: str
    success: str
    candidates: tuple[int, ...]


class PromiseReviewError(ValueError):
    """A utility completion did not satisfy the promise-review contract."""


PROMISE_REVIEW_SYSTEM = """\
You are reviewing possible commitments extracted from one completed conversation.
Decide whether the character left any NEW, UNRESOLVED work after the reply ended.
Conversational framing, principles, feelings, capabilities, hypotheticals, and work
already completed in the same reply are not goals. Merge clauses that are steps of
one intention. Judge only the supplied candidates and user request. Return at most
one concrete, standalone objective grounded in their subject and object. Never copy
another task or invent work. A preference about future conversation is a way
to respond next time, never a standalone errand. For promises to refrain from
something or change conversational style, return null unless there is separate
concrete work to perform. If so, file only that work. Physical gestures and
offers inside a scene belong to the conversation. Never turn pretend actions
into real errands. A separate promise to write, draw or send something later
can still be work. If every candidate is framing, return null.

The final state at the END of the assistant reply controls. If the reply later gives
the result, confirmation, answer, artifact, or explicitly says the work is complete,
return null even when an earlier sentence said "I will" or "let me" do that work —
but only when completion is supported by the supplied exchange or tool outcomes.
Do not treat the assistant's own narration as proof that an action happened. An `ok`
tool outcome proves only what that tool returned: `list_notes` proves an index of paths
and sizes, not that any file was read; `read_note` proves only the returned file and
line range; and quantified work such as "read them all" requires outcomes covering the
claimed scope. An error or denial proves nothing completed. A result whose status is
`started` proves dispatch, not that the resulting work finished — but a picture or a
reading that was started finishes and arrives in the chat by itself. Waiting for it,
completing it or showing it is not work she owes: return null for it.

Return exactly one JSON object and no prose:
{"goal": null}
or
{"goal":{"text":"imperative objective","kind":"task|reach_out",\
"rationale":"why it remains owed","success":"observable completion",\
"candidates":[0]}}
"""

PROMISE_REVIEW_RESPONSE_FORMAT = {
    "type": "json_schema",
    "json_schema": {
        "name": "promise_review",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["goal"],
            "properties": {
                "goal": {
                    "anyOf": [
                        {"type": "null"},
                        {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["text", "kind", "rationale", "success",
                                         "candidates"],
                            "properties": {
                                "text": {"type": "string"},
                                "kind": {"type": "string",
                                         "enum": ["task", "reach_out"]},
                                "rationale": {"type": "string"},
                                "success": {"type": "string"},
                                "candidates": {
                                    "type": "array",
                                    "items": {"type": "integer"},
                                    "minItems": 1,
                                    "uniqueItems": True,
                                },
                            },
                        },
                    ],
                },
            },
        },
    },
}


def discover_promise_candidates(reply: str, user_msg: str) -> list[PromiseCandidate]:
    """Find possible commitments in source order; make no semantic decision."""
    reply = reply or ""
    quoted = [(match.start(), match.end()) for match in _QUOTED.finditer(reply)]

    def is_quoted(start: int) -> bool:
        return any(left <= start < right for left, right in quoted)

    raw: list[tuple[int, str, str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def take(start: int, text: str, provenance: str, source: str,
             confidence: str) -> None:
        if _TRAILING_OFFER.search(text):
            return
        text = _clean(text)
        key = (text.lower(), provenance)
        if not text or _NEGATED.match(text) or key in seen:
            return
        seen.add(key)
        raw.append((start, text, provenance, source.strip(), confidence))

    # Explicit reminders are already decisions by the user. They remain first
    # for compatibility with the old three-item cap and bypass model review.
    for asked in remindwhen.reminders(user_msg or ""):
        take(asked.start, asked.what, "user:remind-me", asked.source, "explicit")

    patterns = (
        (PROMISE_RES[0], "strong"),
        (PROMISE_RES[1], "soft"),
        (PROMISE_RES[2], "soft"),
        (PROMISE_RES[3], "soft"),
        (PROMISE_RES[4], "strong"),
    )
    found: list[tuple[int, str, str, str, str]] = []
    for pattern, confidence in patterns:
        for match in pattern.finditer(reply):
            if is_quoted(match.start()):
                continue
            if _CONDITIONAL.search(reply[:match.start()].rsplit("\n", 1)[-1]):
                continue
            found.append((match.start(), match.group(1),
                          "promise:her-own-words", match.group(0), confidence))
    for item in sorted(found, key=lambda value: value[0]):
        take(*item)

    # User reminders precede assistant candidates; each group retains source order.
    explicit = [item for item in raw if item[2].startswith("user:")]
    assistant = sorted((item for item in raw if item[2].startswith("promise:")),
                       key=lambda value: value[0])
    ordered = [*explicit, *assistant][:6]
    return [PromiseCandidate(index=i, start=item[0], text=item[1],
                             provenance=item[2], source=item[3],
                             confidence=item[4])
            for i, item in enumerate(ordered)]


def fallback_promises(candidates: list[PromiseCandidate]) -> list[PromiseCandidate]:
    """High-precision behavior when semantic review is unavailable."""
    return [candidate for candidate in candidates
            if candidate.confidence in ("explicit", "strong")][:1]


_TIMER_PROMISE_RE = re.compile(
    r"\b(?:timer|countdown|clock|remind|seconds?|minutes?|hours?|"
    r"goes? off|fires?|rings?|when (?:it(?:'s| is)?|the) time)\b", re.I)


def timer_for_promise(tool_outcomes: list[dict] | None,
                      *evidence: str) -> dict | None:
    """Return the successful timer contract that owns this promise, if any.

    The timer board and the goal store are deliberately separate, but a turn can
    create both: "say hi in five minutes" schedules the countdown and REFLECT
    files the future delivery as a promise. The timer id is their stable join.
    """
    text = " ".join(str(item or "") for item in evidence)
    for outcome in tool_outcomes or []:
        if outcome.get("tool") != "set_timer" or outcome.get("verdict") != "ok":
            continue
        try:
            result = json.loads(str(outcome.get("result") or ""))
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(result, dict) or not result.get("id"):
            continue
        label = str(result.get("label") or outcome.get("args", {}).get("label") or "")
        if (_TIMER_PROMISE_RE.search(text)
                or (label.strip() and label.strip().lower() in text.lower())):
            return result
    return None


def promise_review_messages(*, user_text: str, reply: str,
                             candidates: list[dict], capabilities: list[str],
                             tool_outcomes: list[dict] | None = None) -> list[dict]:
    payload = {
        "user_request": user_text,
        "assistant_reply": reply,
        "candidates": candidates,
        "available_capabilities": capabilities,
        "tool_outcomes": tool_outcomes or [],
    }
    return [{"role": "system", "content": PROMISE_REVIEW_SYSTEM},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]


def _json_payload(raw: str) -> dict:
    """The review's JSON — strictly, but saying which way it failed.

    The parser stays strict about prose: a model that wraps the object in
    commentary has not followed the contract, and this decides whether a goal
    enters her store, so a near-miss is refused rather than dug out of the
    sentence around it (`test_promise_review_parser_is_strict`).

    What it does *not* conflate any more is an empty answer with a malformed
    one. Empty is not the model failing the contract — it is the route saying
    nothing at all, most often because it would not serve the JSON Schema
    (§2.4, handled a layer down) — and reported as "was not JSON" it sent every
    reader looking at the parser for a bug that was never here (SPEC §22.1a).
    """
    text = re.sub(r"^\s*<think>.*?</think>\s*", "", raw or "", flags=re.S)
    if not text.strip():
        raise PromiseReviewError("promise review came back empty")
    fence = re.fullmatch(r"\s*```(?:json)?\s*(.*?)\s*```\s*", text, flags=re.S | re.I)
    if fence:
        text = fence.group(1)
    try:
        value = json.loads(text)
    except (TypeError, json.JSONDecodeError) as exc:
        raise PromiseReviewError("promise review was not JSON") from exc
    if not isinstance(value, dict) or set(value) != {"goal"}:
        raise PromiseReviewError("promise review must contain only goal")
    return value


def parse_promise_review(raw: str, *, candidate_count: int) -> PromiseDecision | None:
    """Parse the strict utility contract; `None` is a valid no-goal decision."""
    value = _json_payload(raw)
    goal = value["goal"]
    if goal is None:
        return None
    required = {"text", "kind", "rationale", "success", "candidates"}
    if not isinstance(goal, dict) or set(goal) != required:
        raise PromiseReviewError("promise goal fields do not match the contract")
    text = " ".join(str(goal["text"]).split()).strip()
    rationale = " ".join(str(goal["rationale"]).split()).strip()
    success = " ".join(str(goal["success"]).split()).strip()
    kind = goal["kind"]
    indexes = goal["candidates"]
    if (not text or len(text) > 240 or "|" in text
            or kind not in ("task", "reach_out")
            or not rationale or len(rationale) > 400
            or not success or len(success) > 400
            or not isinstance(indexes, list) or not indexes
            or any(type(index) is not int for index in indexes)
            or len(set(indexes)) != len(indexes)
            or any(index < 0 or index >= candidate_count for index in indexes)):
        raise PromiseReviewError("invalid canonical promise goal")
    return PromiseDecision(text=text, kind=kind, rationale=rationale,
                           success=success, candidates=tuple(indexes))


def promise_decision_grounded(decision: PromiseDecision, candidates: list[dict],
                              user_text: str) -> bool:
    """A canonical objective must retain subject matter from its source exchange."""
    source = " ".join([
        user_text,
        *(str(candidates[index].get("text", "")) for index in decision.candidates),
        *(str(candidates[index].get("source", "")) for index in decision.candidates),
    ])
    return bool(_echo_words(decision.text) & _echo_words(source))


def _stems(text: str) -> set[str]:
    """`_echo_words` with the plural and -ing/-ed endings off ("calling" is "call")."""
    return {_stem(word) for word in _echo_words(text)}


def _stem(word: str) -> str:
    for suffix in ("ing", "ed", "es", "s"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            return word[:-len(suffix)]
    return word


_EDIT_WORDS = frozenset({"edit", "persona", "soul", "patch", "propos", "propose",
                         "constitution", "manner", "card"})


#: What a promise to deliver a picture opens with, what it calls the picture, and
#: what says it means a different one from the picture she has just started.
_DELIVER_WORDS = frozenset({"complete", "finish", "deliver", "send", "show", "share", "post",
                            "take", "render", "generate", "wait"})
_PICTURE_WORDS = frozenset({"selfie", "photo", "picture", "pic", "portrait", "render", "image"})
#: Openers that mean delivery only when the rest says it is the landing they are about.
_CHECK_WORDS = frozenset({"confirm", "ensure", "make", "check", "follow", "have", "get", "bring",
                          "see", "let", "verify", "tell"})
_LANDING_STEMS = frozenset({"land", "deliver", "arriv", "seen", "sees", "shown", "render", "finish",
                            "ready", "reach", "dispatch", "develop", "complet"})
_ANOTHER_WORDS = frozenset({"another", "next", "new", "more", "tomorrow", "tonight", "later",
                            "every", "each", "daily", "weekly", "morning"})


def awaits_picture(text: str) -> bool:
    """Whether a goal is only waiting for a picture already on its way to arrive."""
    said = re.findall(r"[a-z]+", text.lower())
    if not said or not _PICTURE_WORDS.intersection(said) or _ANOTHER_WORDS.intersection(said):
        return False
    return said[0] in _DELIVER_WORDS or (
        said[0] in _CHECK_WORDS
        and any(word.startswith(stem) for word in said for stem in _LANDING_STEMS))


def about_picture(text: str, detail: str) -> bool:
    """Whether a goal waiting for a picture means this one. One that says nothing
    about what is in it means whichever arrived."""
    own = _stems(text) - {_stem(w) for w in _ECHO_COMMON | _PICTURE_WORDS | _DELIVER_WORDS
                          | _CHECK_WORDS}
    own = {w for w in own if not any(w.startswith(stem) for stem in _LANDING_STEMS)}
    return not own or bool(own & _stems(detail))


def same_words(a: str, b: str, names: Iterable[str] = ()) -> bool:
    """Whether two messages say the same thing: most of the shorter's own words
    are in the other. Strict, because the cost of a miss is one repeated line and
    the cost of a false match is something never said."""
    common = _stems(" ".join(names)) | {_stem(word) for word in _ECHO_COMMON}
    left, right = _stems(a) - common, _stems(b) - common
    small = min(len(left), len(right))
    return small >= 4 and len(left & right) / small >= 0.7


def settled_by_her_hands(text: str, tool_outcomes: Iterable[dict],
                         names: Iterable[str] = ()) -> str:
    """Why a promise found in her reply is already kept by a call that same turn, or "".

    The commitment review sees the turn's tool outcomes, yet live it refiled
    what her own hands had just done: "remind me at 9pm to call my mom" got
    her `create_goal` *and* a second reach-out from the review ("come find
    Grant and nudge him toward calling his mom"), which `echoes` let through
    because the two share only "grant" and "mom". A queued `propose_edit`
    came back as a task to "apply the persona edit", and goal work proposed it
    a second time. Both are the same commitment, so they are checked against
    the same turn's calls here, more loosely than `echoes` checks the whole
    list: the call and the promise come from one reply about one thing. `names`
    are hers and the user's: sharing one is not sharing a subject.
    """
    named = _stems(" ".join(names))
    words = _stems(text) - named
    for outcome in tool_outcomes or ():
        if not isinstance(outcome, dict) or outcome.get("verdict") != "ok":
            continue
        raw = outcome.get("args")
        args: dict = raw if isinstance(raw, dict) else {}
        tool = outcome.get("tool")
        if tool == "create_goal":
            theirs = _stems(str(args.get("text", ""))) - named
            shared = words & theirs
            if (len(shared) >= 2 and theirs and words
                    and len(shared) / min(len(words), len(theirs)) >= 0.4):
                return "her create_goal this turn already filed it"
        elif tool in ("take_selfie", "show_picture"):
            # The host posts it when the render lands (§7.6). Refiled as work,
            # "complete the selfie" had her write to them about a picture they
            # had been looking at for hours.
            if awaits_picture(text):
                return "the picture she started this turn arrives by itself"
        elif tool == "propose_edit" and words & _EDIT_WORDS:
            # The promise has to be ABOUT an edit. `replace` can be a whole
            # paragraph of persona, and two words shared with it alone ("read",
            # "poetry") would swallow an unrelated promise made in the same reply.
            theirs = _stems(" ".join(str(args.get(k, "")) for k in
                                     ("surface", "reason", "replace"))) | _EDIT_WORDS
            if len(words & theirs) >= 2:
                return "her propose_edit this turn is already waiting on review"
    return ""


_SETTING_WORDS = frozenset({"set", "remind", "nudge", "file", "ping", "poke", "tell", "come",
                            "find", "make", "put", "keep", "note", "let", "wake", "call"})


def same_reminder(text: str, reminders: Iterable[str], names: Iterable[str] = ()) -> bool:
    """Whether her "I'll set nine o'clock for the vet" is a reminder they asked for
    in the same breath, which is filed already with its time. A name the two share
    does not make them one: "I'll find Sam a recipe" is not "call Sam's mum"."""
    said = re.findall(r"[a-z]+", text.lower())
    if not said or said[0] not in _SETTING_WORDS:
        return False
    common = _stems(" ".join(names)) | {_stem(word) for word in _ECHO_COMMON}
    return any((_stems(text) & _stems(reminder)) - common for reminder in reminders)


#: Telling verbs: the promise whose whole substance is that *they* hear it.
#:
#: Anchored at the front of the captured predicate on purpose. "I'll read it and
#: let you know" is work with a report on the end, and the work is the half she
#: has to do first — so it files as a `task`, and finishing it is what schedules
#: the telling (`_offer_to_tell`). "I'll let you know once I've read it" leads
#: with the report and files as a `reach_out`. The leading verb is the promise;
#: everything after it is when.
_TELLING_RE = re.compile(
    # optional throat-clearing before the verb — "probably tell you", "try to
    # let you know", "go and ask you". Deliberately a closed list: a wildcard
    # here would eat the verb it is supposed to be standing in front of.
    r"^(?:(?:probably|definitely|certainly|then|also|just|first|soon|quickly|"
    r"actually|maybe)\s+|(?:try|make sure|be sure|remember)\s+to\s+|"
    r"(?:go|come)\s+(?:and\s+)?)*"
    r"(?:"
    r"(?:tell|remind|update|warn|notify|ping|message|text|email|call|show|"
    r"send|ask|nudge|alert|answer)\s+you\b"
    r"|let\s+you\s+know"
    r"|keep\s+you\s+(?:posted|updated|informed|in\s+the\s+loop)"
    r"|fill\s+you\s+in"
    r"|(?:get|come|circle)\s+back\s+to\s+you"
    r"|(?:report|check|circle)\s+back\b"
    r"|follow\s+up\s+with\s+you"
    r"|run\s+(?:it|this|that|them)\s+(?:by|past)\s+you"
    r"|share\s+(?:it|this|that|them)\s+with\s+you"
    r")", re.I)


def promise_kind(text: str, provenance: str) -> str:
    """`task` or `reach_out` — which half of a promise this one is (§22.1).

    Only her own words are ever a `task`. An explicit "remind me to…" is a
    `reach_out` by definition however it is phrased: the entire thing they asked
    for is to be told, and doing it quietly would be doing the opposite.

    Anything else defaults to `reach_out`, which is the behaviour every goal had
    before this existed — an unrecognised provenance should not silently gain a
    capability, it should keep the one it had.
    """
    if not provenance.startswith("promise:"):
        return "reach_out"
    return "reach_out" if _TELLING_RE.match(_clean(text)) else "task"


def extract_promises(reply: str, user_msg: str) -> list[tuple[str, str]]:
    """Scan an exchange for commitments: hers, in her own words, and the
    user's explicit remind-me asks. Returns (text, provenance) pairs.

    Hers first and capped at three, because a reply that offers a list is one
    conversation, not a day's work — and a companion who files everything she
    ever said "I could" about ends up with a to-do list she can only fail."""
    return [(candidate.text, candidate.provenance)
            for candidate in discover_promise_candidates(reply, user_msg)[:3]]
