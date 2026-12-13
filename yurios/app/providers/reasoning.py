"""A completion's answer, without the reasoning pass in front of it (SPEC §2.4).

A server that splits a reasoning model's pass out (LM Studio's
`reasoning_content`) hands a caller the answer alone. An inline one — the direct
GGUF route, Ollama — hands it `<think>…</think>` and then the answer, in the
same string. Every utility caller reads the answer, and most of them write it
somewhere: a selfie's look, `summary.md`, a line of `facts.md`, a research page.
On 1–3 Dec 2026, on YuriCore, the pass went to all of those, because only the
callers that parse JSON knew to take it off.

Its own module so that importing it costs nothing — both utility providers
use it, and neither is cheap to import.
"""
from __future__ import annotations

import re

from .thoughts import Thoughts

_OPENS = re.compile(r"\s*<think>", re.IGNORECASE)
_CLOSES = re.compile(r"</think>", re.IGNORECASE)


def answer_of(text: str) -> str:
    """What the model answered, without the `<think>` pass it wrote first.

    Only a *leading* block is the pass; a tag further in is something she wrote.
    A block that never closed is all reasoning — the call ran out of room before
    the answer began — so there is no answer, and this returns "": what a
    splitting server returns for the same call, and what a caller that retries
    with more room is waiting to see.
    """
    text = text or ""
    head = _OPENS.match(text)
    if head is None:
        return text
    close = _CLOSES.search(text, head.end())
    if close is None:
        return ""
    return text[close.end():].lstrip()


#: The reasoning tags a pass may open with — the family the reply parser drops
#: (`desktop/voice/emotion.py`): qwen and r1 write `<think>`, gemma `<thought>`.
PRIVATE_CHANNELS = ("think", "thought", "thinking", "reasoning")
_NAMES = (*PRIVATE_CHANNELS, "scratchpad")
_CHANNELS = tuple("<|channel>" + name for name in PRIVATE_CHANNELS)
_CHANNEL_CLOSE = re.compile(r"<channel\|>")
_PASS_OPENS = re.compile(
    r"<\s*(" + "|".join(_NAMES) + r")\s*>", re.IGNORECASE)
#: What might still become an opener once the next chunk arrives: `<`, `<thi`.
_HALF_OPEN = re.compile(r"<\s*([A-Za-z]*)")
#: A closer split across chunks is never longer than this; the rest of a block
#: being dropped need not be held.
_CLOSER_TAIL = 32


class PassHead:
    """One streamed pass, less the reasoning block it opens with (SPEC §2.4).

    The streaming form of `answer_of`, for a reply: a tool turn is several
    passes streamed into one reply, and on a template that opens the block in
    the prompt (YuriCore's) every one of them begins `<think>\\n`. The reply's
    parser can only see the head of the whole reply, so each pass's own head is
    taken off here, where the boundary is known. Only a *leading* block is the
    pass; a tag further in is something she wrote, and passes through. A block
    that never closed is all reasoning, and `finish` drops it.
    """

    def __init__(self, viewer: Thoughts | None = None) -> None:
        self._viewer = viewer
        self._held = ""
        self._closer: re.Pattern[str] | None = None
        self._through = False

    @property
    def stripped(self) -> bool:
        return self._closer is not None

    def push(self, text: str) -> str:
        if self._through:
            return text
        self._held += text
        if self._closer is None:
            head = self._held.lstrip()
            if not head:
                return ""
            opens = _PASS_OPENS.match(head)
            if opens:
                self._closer = re.compile(
                    r"<\s*/\s*" + opens.group(1) + r"\s*>", re.IGNORECASE)
                self._held = head[opens.end():]
            else:
                half = _HALF_OPEN.fullmatch(head)
                if half and any(n.startswith(half.group(1).lower()) for n in _NAMES):
                    return ""
                # Gemma's named channel can itself be split across chunks.
                prefix = head[:32].lower()
                if any(tag.startswith(prefix) for tag in _CHANNELS):
                    return ""
                channel = next((tag for tag in _CHANNELS if prefix.startswith(tag)
                                and (head[len(tag)].isspace() or head[len(tag)] == "<")), None)
                if not channel:
                    self._through = True
                    out, self._held = self._held, ""
                    return out
                self._closer = _CHANNEL_CLOSE
                self._held = head[len(channel):]
        closes = self._closer.search(self._held)
        if closes is None:
            # Hold only a possible split closer. A short first word should
            # start the timer immediately, even on a slow local model.
            cut = self._held.rfind("<", -_CLOSER_TAIL)
            if cut < 0:
                cut = len(self._held)
            if self._viewer and cut:
                self._viewer.push(self._held[:cut])
            self._held = self._held[cut:]
            return ""
        self._through = True
        if self._viewer:
            self._viewer.push(self._held[:closes.start()])
            self._viewer.stop()
        out, self._held = self._held[closes.end():], ""
        return out

    def finish(self) -> str:
        """End of the pass: a head that never became an opener is text; a
        block that never closed is reasoning, and goes."""
        if self._viewer:
            if self._closer and not self._through:
                self._viewer.push(self._held)
            self._viewer.stop()
        out = "" if self._closer is not None or self._through else self._held
        self._held = ""
        return out
