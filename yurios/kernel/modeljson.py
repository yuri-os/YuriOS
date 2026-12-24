"""A model's JSON, whole but for a bracket.

Every layer asks a model for one JSON object: a block's judgement, what an
exchange said about you, the night's plan. A small local model writes the whole
answer and then ends a list of quotes with `"}` or `"]` where both were due,
and the answer was thrown away for it — silently, in the memory's case. This
puts the bracket back, and does nothing else: each caller still checks what the
answer says.
"""
from __future__ import annotations

import json
from typing import Any


def closed(text: str) -> dict[str, Any] | None:
    """The first object in `text` with its missing closing brackets added, or
    None. Only brackets are added. An answer cut off inside a string is not a
    finished answer, and one that closes something it never opened is not JSON."""
    start = text.find("{")
    if start < 0:
        return None
    out: list[str] = []
    due: list[str] = []
    in_str = esc = False
    for c in text[start:]:
        if in_str:
            in_str = esc or c != '"'
            esc = c == "\\" and not esc
        elif c == '"':
            in_str = True
        elif c in "{[":
            due.append("}" if c == "{" else "]")
        elif c in "}]":
            if c not in due:
                return None
            while due[-1] != c:
                out.append(due.pop())
            due.pop()
        out.append(c)
        if not due:
            break
    if in_str:
        return None
    # a fence after the last bracket is not part of the answer
    body = "".join(out).rstrip().removesuffix("```").rstrip()
    try:
        obj = json.loads(body + "".join(reversed(due)))
    except ValueError:
        return None
    return obj if isinstance(obj, dict) else None
