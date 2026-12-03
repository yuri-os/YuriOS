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
