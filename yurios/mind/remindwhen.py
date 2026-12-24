"""When "remind me" means (SPEC §22.1a).

A reminder you ask for has a time, and the time is most of what you asked. The
model that hears it does the arithmetic badly — at 04:38 it made "9 tomorrow
evening" 1,548 minutes away, which is six in the morning — so the clock words
are read here, by rule, and the countdown is the host's. Only the ordinary
ways of saying it are read; anything else has no time, and is filed without one.
"""
from __future__ import annotations

import datetime
import re

from .util import dt_of

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
#: The hour a part of the day means when no hour was said.
_PARTS = {"morning": 9, "noon": 12, "midday": 12, "afternoon": 15, "evening": 19,
          "tonight": 21, "night": 21, "midnight": 0}

_SPAN = re.compile(r"\bin\s+(an?|half an|\d{1,3}|one|two|three|four|five|ten|fifteen|twenty|"
                   r"thirty)\s+(minute|min|hour|day|week)s?\b", re.I)
_WORDS = {"a": 1, "an": 1, "half an": 0.5, "one": 1, "two": 2, "three": 3, "four": 4,
          "five": 5, "ten": 10, "fifteen": 15, "twenty": 20, "thirty": 30}
_UNIT = {"minute": 60, "min": 60, "hour": 3600, "day": 86400, "week": 604800}
_CLOCK = (r"(?:(?:at|around|by)\s+)?(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*"
          r"(?P<ap>[ap]\.?m\b\.?|o'?clock\b)?")
_TIME = re.compile(r"(?:\bat|\baround|\bby)\s+\d|\d\s*[ap]\.?m\b|\d:\d\d|\d\s*o'?clock", re.I)
_DAY_WORD = re.compile(r"\b(today|tonight|tomorrow|" + "|".join(_DAYS) + r")\b", re.I)
_PART = re.compile(r"\b(" + "|".join(_PARTS) + r")\b", re.I)

#: One stretch of clock words, for finding where a request's time begins.
_PIECE = (r"(?:in\s+(?:half\s+an|an?|\w+)\s+(?:minute|min|hour|day|week)s?"
          r"|(?:(?:at|around|by)\s+)?\d{1,2}(?::[0-5]\d)?\s*(?:[ap]\.?m\b\.?|o'?clock\b)"
          r"|(?:at|around|by)\s+\d{1,2}(?::[0-5]\d)?\b"
          r"|(?:at\s+)?(?:noon|midday|midnight)"
          r"|(?:on\s+|this\s+|next\s+)?(?:" + "|".join(_DAYS) + r")"
          r"|today|tonight|tomorrow|(?:in\s+the\s+|this\s+|at\s+)?"
          r"(?:morning|afternoon|evening|night))")
CLOCK_WORDS = rf"{_PIECE}(?:[\s,]+{_PIECE})*"
#: The same at the end of what she is to remind them of: "to call mom tomorrow".
#: "for tomorrow" and "the 9pm" belong to the errand, not to the reminder.
_TAIL = re.compile(rf"(?<!\bfor)(?<!\bthe)(?<!\bbefore)(?<!\buntil)\s+(?P<when>{CLOCK_WORDS})\s*$",
                   re.I)


def tail(text: str) -> str:
    """The clock words an errand ends in, or ""."""
    hit = _TAIL.search(text or "")
    return hit.group("when") if hit else ""


def due(phrase: str, now: float) -> float | None:
    """The moment `phrase` names, as clock seconds after `now`, or None."""
    text = " ".join((phrase or "").lower().split())
    if not text:
        return None
    span = _SPAN.search(text)
    if span:
        count = _WORDS.get(span.group(1)) or float(span.group(1) if span.group(1).isdigit() else 0)
        return now + count * _UNIT[span.group(2)] if count else None
    here = dt_of(now)
    day = _DAY_WORD.search(text)
    part = _PART.search(text)
    hour, minute, known = None, 0, False
    if _TIME.search(text):
        clock = re.search(_CLOCK, text, re.I)
        if clock is None:
            return None
        hour, minute = int(clock["h"]), int(clock["m"] or 0)
        half = (clock["ap"] or "")[:1]
        if hour > 23 or half in ("a", "p") and not 1 <= hour <= 12:
            return None
        if half in ("a", "p"):
            hour, known = hour % 12 + (12 if half == "p" else 0), True
        elif hour > 12 or hour == 0:
            known = True
        elif part:
            late = part.group(1) in ("afternoon", "evening", "tonight", "night")
            hour, known = (hour % 12 + 12 if late and hour != 12 else hour), True
    elif part:
        hour, known = _PARTS[part.group(1)], True
    elif day and day.group(1) != "today":
        hour, known = 9, True
    if hour is None:
        return None

    word = day.group(1) if day else ""
    ahead = (1 if word == "tomorrow"
             else (_DAYS.index(word) - here.weekday()) % 7 if word in _DAYS else 0)
    # Midnight, and the small hours of a night, are the next day's by the clock.
    if "midnight" in text or part and part.group(1) in ("tonight", "night") and hour in (
            12, 13, 14, 15, 16):
        hour, known = 0 if "midnight" in text else hour - 12, True
        ahead += 1 if word else 0
    base = here.replace(hour=0, minute=minute, second=0, microsecond=0)
    # A bare "at 9" is the next nine o'clock there is; with a day it is the morning.
    hours = [hour] if known or ahead else [hour, hour + 12 if hour < 12 else 0]
    fixed = word in ("today", "tomorrow", "tonight")
    times = [(base + datetime.timedelta(days=ahead + extra)).replace(hour=h)
             for h in hours for extra in ((0,) if fixed else (0, 7) if word else (0, 1))]
    later = sorted(t for t in times if t > here)
    return later[0].timestamp() if later else None
