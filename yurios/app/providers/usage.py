"""Reading one streamed chunk (SPEC §2.4, §11) — text out, token usage teed off.

Its own module for two reasons. It is where both hazards of the streaming shape
live, side by side:

  - **usage arrives on a chunk with no choices.** A server that reports token
    counts (LM Studio, OpenRouter) sends them on a final chunk carrying usage and
    nothing else, so `chunk.choices[0]` — the obvious loop body — raises IndexError
    at the very end of an otherwise perfect reply.
  - **a count may simply never come.** `stream_options={"include_usage": true}` is
    only sent to routes known to accept it (a rejected parameter costs the whole
    reply), so everything here reads what arrives and shrugs at what doesn't —
    the caller falls back to estimating.

And importing it costs nothing — `litellm` is a ~10 s import, so the test suite
gets at this logic here rather than through the provider that uses it.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from typing import Callable, Iterator

from .thoughts import CURRENT


def chunk_text(chunk) -> str:
    """The content this chunk carries, or "" — usage-only and empty-delta chunks
    both land here as "" rather than as an exception."""
    choices = getattr(chunk, "choices", None) or []
    if not choices:
        return ""
    delta = choices[0].delta
    if not delta:
        return ""
    content = delta.get("content") if hasattr(delta, "get") else getattr(
        delta, "content", None)
    return content or ""


def chunk_prompt_tokens(chunk) -> int:
    """The prompt-token count this chunk reports, or 0 if it reports none."""
    usage = getattr(chunk, "usage", None)
    if usage is None:
        return 0
    tokens = (usage.get("prompt_tokens") if hasattr(usage, "get")
              else getattr(usage, "prompt_tokens", None))
    try:
        return max(0, int(tokens))
    except (TypeError, ValueError):
        return 0


# ---- what a call cost (SPEC §17.3) -------------------------------------------
#
# The mind's day is budgeted in tokens, and only the provider knows what a call
# came to: one `complete` can be three requests (a format refused, a schema that
# got nothing, a thought asked for again), each one billed, and a request that
# timed out or was cancelled mid-answer was billed too. So the provider reports
# each request as it ends, to whoever set out to pay for it.

class Spend:
    """One payer's meter. Debits as it is told, never at the end: a call given
    up half way has still cost what it cost."""

    def __init__(self, debit: Callable[[int], None],
                 local: Callable[[int], None] | None = None):
        self._debit = debit
        self._local = local or debit
        self.calls = 0

    def note(self, messages: list[dict], text: str = "", *,
             prompt_tokens: int = 0, completion_tokens: int = 0,
             local: bool = False) -> None:
        """One request, in the server's own counts where it gave them and
        ~4 characters a token where it did not. `local`: a model on this
        machine answered it, which the payer may keep apart."""
        self.calls += 1
        (self._local if local else self._debit)(
            (_int(prompt_tokens) or _estimate(messages))
            + (_int(completion_tokens) or round(len(text) / 4)))


#: Who pays for the model calls this task makes, or None: a conversation's are
#: nobody's day (§17.3). Tasks started inside it inherit it.
SPEND: ContextVar[Spend | None] = ContextVar("model_spend", default=None)


@contextmanager
def spending(debit: Callable[[int], None],
             local: Callable[[int], None] | None = None) -> Iterator[Spend]:
    """Every request made inside is reported to `debit`, or to `local` where one
    is given and the request went to a model on this machine."""
    spend = Spend(debit, local)
    token = SPEND.set(spend)
    try:
        yield spend
    finally:
        SPEND.reset(token)


def _estimate(messages: list[dict]) -> int:
    chars = 0
    for m in messages:
        content = m.get("content")
        if isinstance(content, str):
            chars += len(content)
        elif isinstance(content, list):       # a picture's parts: the words only
            chars += sum(len(p.get("text") or "") for p in content
                         if isinstance(p, dict))
    return round(chars / 4)


# ---- a stream that said nothing (SPEC §10.5) ---------------------------------
#
# A reply stream can end cleanly with no text in it at all, and the turn runner
# can only see the absence: `chunk_text` is all it is handed. Why there is
# nothing is on the chunks it never reads — a `finish_reason`, a reasoning pass
# that ran the whole budget down, a refusal the provider filed beside the
# content rather than in it. So the stream keeps a tally of those as it goes,
# and leaves the tally where the turn that consumed it can read it.

#: The tally of this task's last reply stream that ran to completion, or None.
#: A ContextVar rather than a provider attribute because the provider is
#: shared: the mind can be streaming on the same object while a turn is, and an
#: async generator runs in the context of the task iterating it, so a turn
#: reads its own stream and never the mind's. The reader clears it first.
LAST_STREAM: ContextVar["StreamTally | None"] = ContextVar("last_stream",
                                                           default=None)

#: Whether a hand of hers ran to "ok" in this task's turn. A reply with no words
#: in it after one did is not a turn that didn't happen: the selfie is rendering,
#: the timer is set, the goal is filed. Failing it would roll back the record of
#: the act and tell them to send it again, which does the act twice. Set by
#: `ToolBrain._execute`, in the same context as `LAST_STREAM` and for the same
#: reason; the reader clears it first.
ACTED: ContextVar[bool] = ContextVar("acted", default=False)


def _field(obj, name: str):
    """`obj[name]` or `obj.name` — llama.cpp streams dicts, LiteLLM objects."""
    if obj is None:
        return None
    if isinstance(obj, dict):
        return obj.get(name)
    return getattr(obj, name, None)


def _readable_parts(delta):
    """Some routes provide both layouts. Read one and skip opaque state."""
    thought = _field(delta, "reasoning_content") or _field(delta, "reasoning")
    if isinstance(thought, str) and thought:
        yield thought, False
        return
    details = _field(delta, "reasoning_details")
    if isinstance(details, list):
        for item in details:
            kind = _field(item, "type")
            if kind in ("reasoning.text", "reasoning.summary"):
                summary = kind == "reasoning.summary"
                part = _field(item, "summary" if summary else "text")
                if isinstance(part, str) and part:
                    yield part, summary


class StreamTally:
    """What one reply stream carried besides its text, for when it carried none."""

    def __init__(self, max_tokens: int = 0, *, window_bound: bool = False):
        self.max_tokens = int(max_tokens or 0)
        #: The ask was cut to what the context window had left (world/context.py
        #: `reply_room`), so the knob that would have helped is the window's.
        self.window_bound = window_bound
        self.split = False
        self.spoke = False
        #: A chunk came: the request was accepted, however it ended.
        self.started = False
        self.text_chars = 0
        self.prompt_tokens = 0
        self.finish_reason = ""
        self.reasoning_chars = 0
        self.reasoning_tokens = 0
        self.completion_tokens = 0
        self.refusal = ""

    def note(self, chunk, text: str) -> None:
        self.started = True
        if text:
            self.spoke = True
            self.text_chars += len(text)
        choices = _field(chunk, "choices") or []
        if choices:
            choice = choices[0]
            self.finish_reason = _field(choice, "finish_reason") or self.finish_reason
            delta = _field(choice, "delta")
            viewer = CURRENT.get()
            for part, summary in _readable_parts(delta):
                self.reasoning_chars += len(part)
                self.split = True
                if viewer:
                    viewer.push(part, summary=summary)
            if viewer and self.split and text:
                viewer.stop()
            refusal = _field(delta, "refusal") or _field(
                _field(delta, "provider_specific_fields"), "refusal")
            if isinstance(refusal, str):
                self.refusal += refusal
        usage = _field(chunk, "usage")
        if usage is not None:
            self.prompt_tokens = _int(_field(usage, "prompt_tokens")) \
                or self.prompt_tokens
            self.completion_tokens = _int(_field(usage, "completion_tokens")) \
                or self.completion_tokens
            self.reasoning_tokens = _int(_field(
                _field(usage, "completion_tokens_details"), "reasoning_tokens")) \
                or self.reasoning_tokens

    def charge(self, spend: Spend, messages: list[dict], *, local: bool = False) -> None:
        """What this stream cost, to whoever is paying (SPEC §17.3)."""
        written = round((self.text_chars + self.reasoning_chars) / 4)
        spend.note(messages, prompt_tokens=self.prompt_tokens,
                   completion_tokens=self.completion_tokens or written, local=local)

    def reason(self) -> str:
        """Why it said nothing, as a person would want it said; "" if it spoke."""
        if self.spoke:
            return ""
        if self.refusal or self.finish_reason == "content_filter":
            said = f": “{self.refusal.strip()[:200]}”" if self.refusal.strip() else ""
            return f"the model refused to answer{said}"
        if self.finish_reason == "length":
            budget = f"the whole {self.max_tokens}-token" if self.max_tokens \
                else "the whole"
            knob = ("the prompt left no more room — raise CONTEXT_LENGTH"
                    if self.window_bound else "raise MAX_REPLY_TOKENS")
            return (f"she ran out of room thinking — {budget} reply budget went "
                    f"on reasoning ({knob})")
        return "the model sent back no text"

    def detail(self) -> str:
        """Every number the stream gave, for the log line beside `reason`."""
        parts = [f"finish_reason={self.finish_reason or 'none'}",
                 f"max_tokens={self.max_tokens or 'default'}"]
        if self.text_chars:              # text came, and none of it was sayable
            parts.append(f"text_chars={self.text_chars}")
        if self.completion_tokens:
            parts.append(f"completion_tokens={self.completion_tokens}")
        if self.reasoning_tokens:
            parts.append(f"reasoning_tokens={self.reasoning_tokens}")
        if self.reasoning_chars:
            parts.append(f"reasoning_chars={self.reasoning_chars}")
        return f"({', '.join(parts)})"

    def settle(self) -> None:
        """End of a stream that ran to completion: leave the tally for the turn.
        Not called when the consumer closed the stream early — a tool call ends
        a pass mid-stream, and that is not silence. Nor does it warn: a pass
        after a tool call often has nothing left to say, and only the turn knows
        whether the reply as a whole came back empty."""
        viewer = CURRENT.get()
        if viewer and self.reasoning_tokens:
            viewer.tokens += self.reasoning_tokens
            viewer.counted += 1
        LAST_STREAM.set(self)


def unanswered(why: str) -> str:
    """What the person is told when a turn came back empty — one wording for
    every door a turn comes back through (the text runner, the voice socket)."""
    return f"she didn't answer — {why}. Send it again to retry."


def _int(value) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0
