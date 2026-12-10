"""Origin — the join key that makes the logs one story (SPEC §24.2).

Every durable record she leaves is written by a different object: the tick trace
by `mind/trace.py`, the tool audit by `world/tools/guard.py`, the assembled
prompt by `mind/promptlog.py` and `app/corpus.py`. Read alone, each answers half
a question. "Why did she take that photo" needs the tick that decided it, the
prompt that phrased it and the audit line that ran it — and before this module
those three could only be lined up by comparing timestamps and hoping.

So one unit of work carries one `corr_id`, and every writer stamps it. The
carrier is a ContextVar rather than a parameter because the writers sit several
frames below the thing that knows the answer: `Guard.audit` is called from
`ToolBrain._execute`, which is called from the pass loop, which is called from
the route — and the selfie that turn starts is finished off-turn by a task that
inherits the scope it was created in. Threading an argument through all of that
would touch every signature in the reply path and still miss the deferred work.

Nothing here is required: a writer with no scope in view records `None`, which
reads as "host" and is exactly right for a call nobody asked for.
"""
from __future__ import annotations

import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace
from typing import Iterator, Optional

#: The kinds of work that reach a model or a tool. `kind` is what the debug page
#: filters on, so these names are a contract with the frontend.
CHAT_TURN = "chat_turn"     # a committed conversational turn (corpus/turns.jsonl)
TICK = "tick"               # anything inside one MindLoop tick
AMBIENT = "ambient"         # self-talk, a timer announcement
GREETING = "greeting"       # the arrival hello
COMPOSE = "compose"         # a reach-out being written (gate 2 already crossed)
UTILITY = "utility"         # the small model, unattributed
DREAM = "dream"             # DREAM-state consolidation
GOAL_WORK = "goal_work"     # deliberate work on an open goal
MUSE = "muse"               # free time: nothing was ready, so she looked for something
HANDED = "handed"           # reading a document you handed her, and deciding about it
MIND_TOOL = "mind_tool"     # a tool the mind reached for on its own (§26, amended)
KNOWLEDGE = "knowledge"     # ingesting something you dropped on her shelf
BLOCK = "block"             # a block's standing evaluation (§41)
HOST = "host"               # no scope was in view


@dataclass(frozen=True, slots=True)
class Origin:
    """What one unit of work is, and what it belongs to."""
    corr_id: str
    kind: str = HOST
    session_id: str | None = None
    turn_index: int | None = None
    tick_id: str | None = None
    channel: str | None = None
    client_id: str | None = None
    #: A turn she started rather than one she is answering. The greeting and the
    #: ambient injector ride the same route as a real reply (voice_ws `run`), so
    #: `kind` alone cannot tell them apart — this is how they say so.
    proactive: bool = False
    #: Her answer will be heard: the turn came over a voice socket whose room is
    #: not muted. A spoken reply skips the think pass (SPEC §2.4) — a reasoning
    #: model thinking first stalls the voice loop, or empties the spoken reply.
    spoken: bool = False
    #: The goal a tick is acting on, so its calls join to that goal's record
    #: even after the tick that made them has rolled out of the trace.
    goal_id: str | None = None

    @property
    def answering(self) -> bool:
        """Is this work part of answering something the user said?

        Work started inside a turn and finished off it — a selfie, a research
        read — inherits the answer: a photo you asked for is a reply, however
        many minutes later it lands, and must not be marked "she spoke first"
        (§15.5).
        """
        return self.kind == CHAT_TURN and not self.proactive

    def stamp(self) -> dict:
        """The fields a log line carries. Written flat rather than nested so the
        debug page can filter a JSONL log on one key without unpacking."""
        return {"corr_id": self.corr_id, "origin": self.kind,
                "session_id": self.session_id, "turn_index": self.turn_index,
                "tick_id": self.tick_id, "goal_id": self.goal_id}


#: Absent by default: most code paths have no origin and must not invent one.
_current: ContextVar[Optional[Origin]] = ContextVar("yurios_origin", default=None)

#: What a writer stamps when nothing is in scope. Constant, so a log line always
#: has the same shape and the frontend never has to test for missing keys.
_UNSCOPED = {"corr_id": None, "origin": HOST, "session_id": None,
             "turn_index": None, "tick_id": None, "goal_id": None}


def new_corr_id() -> str:
    return "c-" + uuid.uuid4().hex[:12]


def current() -> Origin | None:
    return _current.get()


def answering() -> bool:
    """Whether the scope in view is a turn answering the user. No scope at all
    is a call nobody asked for, which is exactly not that."""
    origin = _current.get()
    return origin is not None and origin.answering


def stamp() -> dict:
    """The correlation fields for whatever is in scope — the one call a log
    writer makes. Never raises, never absent, always the same six keys."""
    origin = _current.get()
    return origin.stamp() if origin is not None else dict(_UNSCOPED)


@contextmanager
def scope(**overrides) -> Iterator[Origin]:
    """Enter a unit of work.

    A fresh `corr_id` is minted only when none is in scope, so nesting refines
    rather than restarts: a DREAM act inside a tick becomes `kind="dream"` while
    keeping the tick's id, and both records still join to the tick that caused
    them. Pass `corr_id=` explicitly to force a new one.

    A scope may be held across a `yield` — `desktop/brain.py`'s `stream_greeting`
    keeps one open for the whole stream so a barged-in greeting still records
    what it was grounded in. An abandoned generator is then finalized wherever
    the garbage collector reaches it, which is not the Context that opened the
    scope, so the exit is written to survive that.
    """
    parent = _current.get()
    if parent is None:
        overrides.setdefault("corr_id", new_corr_id())
        origin = Origin(**overrides)
    else:
        origin = replace(parent, **overrides)
    token = _current.set(origin)
    try:
        yield origin
    finally:
        try:
            _current.reset(token)
        except ValueError:
            # The token belongs to the Context that entered the scope, and this
            # is a different one: an (async) generator holding a scope across its
            # `yield`, closed from another task — a client that hung up mid-
            # greeting. Leaving the scope is still the right end state, and
            # setting the parent back says so in the Context we are actually in;
            # that Context is discarded on the next line anyway. Raising here
            # would only turn a hang-up into an unretrieved task exception.
            _current.set(parent)
