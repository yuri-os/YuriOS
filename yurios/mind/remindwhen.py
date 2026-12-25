"""When "remind me" means (SPEC §22.1a).

A reminder you ask for has a time, and the time is most of what you asked. The
model that hears it does the arithmetic badly — at 04:38 it made "9 tomorrow
evening" 1,548 minutes away, which is six in the morning — so the clock words
are read here, by rule, and the countdown is the host's. So is how often: "every
day at 9" was answered "it's set" with nothing set. Only the ordinary ways of
saying it are read; anything else has no time, and is filed without one.
"""
from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from .util import dt_of

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august",
           "september", "october", "november", "december")
#: The hour a part of the day means when no hour was said.
_PARTS = {"morning": 9, "noon": 12, "midday": 12, "afternoon": 15, "evening": 19,
          "tonight": 21, "night": 21, "midnight": 0}
_HOURS = {w: n for n, w in enumerate(
    "one two three four five six seven eight nine ten eleven twelve".split(), 1)}
_WORDS = {**_HOURS, "a": 1, "an": 1, "half a": .5, "half an": .5, "other": 2, "a couple": 2,
          "a couple of": 2, "a few": 3, "fifteen": 15, "twenty": 20, "thirty": 30,
          "forty": 40, "forty five": 45, "sixty": 60, "ninety": 90}
_UNIT = {"minute": 60, "min": 60, "hour": 3600, "day": 86400, "week": 604800}
#: The shortest repeat she keeps. Under it is a metronome, not a reminder.
MIN_EVERY_S = 300

_COUNT = (r"(?:\d{1,3}(?:\.\d+)?|half\s+an?|an?\s+couple(?:\s+of)?|a\s+few|an?|forty[- ]five|"
          + "|".join(w for w in _WORDS if w.isalpha() and w not in ("a", "an", "other")) + r")\b")
_UNITS = r"(?:minute|min|hour|day|week)s?\b"
_SPAN_TEXT = (rf"in\s+(?:about\s+)?{_COUNT}(?:\s+and\s+a\s+half)?\s+{_UNITS}"
              rf"(?:\s+and\s+(?:a\s+half\b|{_COUNT}\s+(?:minute|min)s?\b))?")
_SPAN = re.compile(rf"\bin\s+(?:about\s+)?(?P<n>{_COUNT})(?P<h1>\s+and\s+a\s+half)?\s+"
                   rf"(?P<unit>minute|min|hour|day|week)s?\b"
                   rf"(?:\s+and\s+(?:(?P<h2>a\s+half)\b|(?P<n2>{_COUNT})\s+(?:minute|min)s?\b))?",
                   re.I)

_AP = r"(?:[ap]\.?m\b\.?|o'?clock\b)"
_HOUR = r"(?:\d{1,2}(?::[0-5]\d)?(?!\d)|(?:" + "|".join(_HOURS) + r")\b)"
_PAST = r"(?:half|(?:a\s+)?quarter|five|ten|twenty(?:[- ]five)?)\s+(?:past|after|to)\s+"
_MONTH = "(?:" + "|".join(_MONTHS) + ")"
_NTH = r"\d{1,2}(?:st|nd|rd|th)"
_DATE_TEXT = (rf"(?:on\s+)?(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)?\s+(?:of\s+)?{_MONTH}\b"
              rf"|(?:on\s+)?{_MONTH}\s+(?:the\s+)?\d{{1,2}}(?:st|nd|rd|th)?(?![\d:])"
              rf"|on\s+the\s+{_NTH}\b")
_DATE = re.compile(rf"\b(?:{_DATE_TEXT})", re.I)
_DAY = "(?:" + "|".join(_DAYS) + ")"
_EVERY_TEXT = (rf"(?:every|each)\s+(?:single\s+)?(?:(?:other|{_COUNT})\s+)?{_UNITS}"
               r"|(?:every|each)\s+(?:single\s+)?(?:morning|afternoon|evening|night|weekday|weekend)\b"
               rf"|(?:every|each)\s+{_DAY}(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_DAY})*\b"
               rf"|on\s+{_DAY}s(?:(?:\s*,\s*(?:and\s+)?|\s+and\s+){_DAY}s)*\b"
               r"|daily\b|(?:on\s+)?(?:weekdays|weekends)\b")
_EVERY = re.compile(rf"\b(?:{_EVERY_TEXT})", re.I)

_CLOCK = re.compile(r"(?:(?:at|around|by)\s+)?(?P<h>\d{1,2})(?::(?P<m>[0-5]\d))?\s*"
                    r"(?P<ap>[ap]\.?m\b\.?|o'?clock\b)?", re.I)
_TIME = re.compile(r"(?:\bat|\baround|\bby)\s+\d|\d\s*[ap]\.?m\b|\d:\d\d|\d\s*o'?clock", re.I)
_DAY_WORD = re.compile(r"\b(day after tomorrow|next week|today|tonight|tomorrow|"
                       + "|".join(_DAYS) + r")\b", re.I)
_PART = re.compile(r"\b(" + "|".join(_PARTS) + r")\b", re.I)

#: One stretch of clock words, for finding where a request's time begins.
_PIECE = (rf"(?:{_SPAN_TEXT}|{_EVERY_TEXT}|{_DATE_TEXT}"
          rf"|(?:(?:at|around|by)\s+)?{_PAST}{_HOUR}(?:\s*{_AP})?"
          rf"|(?:(?:at|around|by)\s+)?{_HOUR}\s*{_AP}"
          rf"|(?:at|around|by)\s+{_HOUR}"
          r"|(?:at\s+)?(?:noon|midday|midnight)\b"
          rf"|(?:on\s+|this\s+|next\s+)?{_DAY}\b"
          r"|(?:the\s+)?day\s+after\s+tomorrow\b|next\s+week\b"
          r"|today\b|tonight\b|tomorrow\b|(?:in\s+the\s+|this\s+|at\s+)?"
          r"(?:morning|afternoon|evening|night)\b)")
CLOCK_WORDS = rf"{_PIECE}(?:[\s,]+{_PIECE})*"
#: The same at the end of what she is to remind them of: "to call mom tomorrow".
#: "for tomorrow" and "the 9pm" belong to the errand, not to the reminder.
_TAIL = re.compile(rf"(?<!\bfor)(?<!\bthe)(?<!\bbefore)(?<!\buntil)\s+(?P<when>{CLOCK_WORDS})\s*$",
                   re.I)


# ---- what they asked --------------------------------------------------------

@dataclass(frozen=True)
class Reminder:
    start: int
    what: str
    when: str           # the clock words, or ""
    source: str         # words that read back as this same reminder


_AGAIN = (r"(?:remind\s+me|don'?t\s+let\s+me\s+forget|wake\s+me|"
          r"(?:set|make|create|add)\s+(?:me\s+)?(?:a|another)\s+reminder)\b")
#: Where an errand stops: the sentence, or the next thing they ask to be told.
#: "Dr. Smith" and "9 p.m." carry a full stop that ends nothing.
_END = (r"(?=[\s,;]+(?:(?:and|then|also|please)\s+)*" + _AGAIN +
        r"|(?<!\bdr)(?<!\bmr)(?<!\bmrs)(?<!\bms)(?<!\bst)(?<!\bprof)\.(?!m\b)(?=\s|$)|[!?\n]|$)")
_WHAT = rf"(?P<what>[^\n]{{2,200}}?){_END}"
#: A moment only they will know has come. Kept in the errand, with no time.
_LOOSE = (r"later(?:\s+on)?|(?:when|once|after|before|next\s+time|as\s+soon\s+as)\s+"
          r"[^,.!?\n]{2,60}?")
_PRE = (rf"(?:\b(?!(?:morning|afternoon|evening|night)\b)(?P<pre>{CLOCK_WORDS})[\s,]+"
        r"(?:(?:please|can\s+you|could\s+you|will\s+you|would\s+you)\s+)*)?")
_ASKS = tuple(re.compile(p, re.I) for p in (
    rf"{_PRE}\b(?:remind\s+me|(?:set|make|create|add)\s+(?:me\s+)?(?:a|another)\s+reminder"
    rf"(?:\s+for\s+me)?(?:\s+for)?)(?:\s+(?:(?P<when>{CLOCK_WORDS})|(?P<loose>{_LOOSE})))?,?\s+"
    rf"(?P<how>to|about|that)\s+{_WHAT}",
    rf"\bdon'?t\s+let\s+me\s+forget\s+(?:(?:to|about|that)\s+)?{_WHAT}",
    rf"{_PRE}\bwake\s+me(?:\s+up)?(?:\s+(?P<when>{CLOCK_WORDS}))?"
    rf"(?:\s+(?:to|for)\s+{_WHAT}|{_END})",
))
#: Talk about reminding rather than asking for it.
_REPORTED = re.compile(
    r"(?:\byou(?:['’]d|\s+would|\s+always|\s+never|\s+used\s+to)"
    r"|(?:^|[.!?,]\s*|\band\s+)you(?:\s+really)?"
    r"|\b(?:said|promised|told\s+me|remember\s+when)\b[^.!?\n]{0,60}"
    r"|\b(?:don'?t|do\s+not|never|stop|didn'?t|no\s+need\s+to))\s*$", re.I)
#: "…, would you?" is manners, not part of the errand.
_MANNERS = re.compile(r"(?:,?\s+(?:please|thanks|thank you)|,\s*(?:would|could|can|will) you"
                      r"(?:\s+please)?|,\s*ok(?:ay)?)\s*$", re.I)
_TIMED_NEXT = re.compile(rf"\s*,?\s+and\s+(?P<when>{CLOCK_WORDS})\s+to\s+", re.I)
_AND = re.compile(r"\s*,?\s+and\s+(?:to\s+)?", re.I)


def reminders(message: str) -> list[Reminder]:
    """What they asked to be reminded of, in the order they said it."""
    message = (message or "").replace("’", "'")
    found: list[Reminder] = []
    for ask in _ASKS:
        for hit in ask.finditer(message):
            if _REPORTED.search(message[:hit.start()]):
                continue
            got = hit.groupdict()
            when = " ".join(p for p in (got.get("pre"), got.get("when")) if p)
            what = _MANNERS.sub("", (got.get("what") or "").strip()).strip(" ,;")
            if "wake" in hit.group(0).lower() and ask is _ASKS[2]:
                when = when or tail(what)
                if not when:
                    continue
                # Nobody is woken at seven in the evening for having said "7".
                if not (_PART.search(when) or re.search(r"\d\s*[ap]\.?m|\bin\b", when, re.I)):
                    when += " in the morning"
                found.append(Reminder(hit.start(), what or "wake up", when,
                                      f"remind me {when} to {what or 'wake up'}"))
                continue
            if got.get("loose"):
                what = f"{what} {got['loose'].strip()}"
            parts = [(when, what)]
            if when:
                cut = _TIMED_NEXT.split(what)       # "at 5 to call mom and at 6 to…"
                parts = [(when, cut[0]), *zip(cut[1::2], cut[2::2])]
            else:
                cut = _AND.split(what)              # "to call mom at 5 and to … at 6"
                if len(cut) > 1 and all(tail(c) for c in cut):
                    parts = [("", c) for c in cut]
            for at, errand in parts:
                said = at or tail(errand)
                if got.get("how") in ("about", "that") and not said:
                    continue        # "remind me about our plan" is asking to be told now
                source = hit.group(0) if len(parts) == 1 else (
                    f"remind me {at} to {errand}" if at else f"remind me to {errand}")
                found.append(Reminder(hit.start(), errand, said, source.strip()))
    return sorted(found, key=lambda r: r.start)


def tail(text: str) -> str:
    """The clock words an errand ends in, or ""."""
    hit = _TAIL.search(text or "")
    return hit.group("when") if hit else ""


# ---- when that is -----------------------------------------------------------

def _count(text: str) -> float:
    text = " ".join(text.lower().replace("-", " ").split())
    return _WORDS.get(text) or (float(text) if re.fullmatch(r"\d+(?:\.\d+)?", text) else 0)


def _plain(phrase: str) -> str:
    """Clock words with the spoken times put into figures."""
    text = " ".join((phrase or "").lower().replace("’", "'").split())

    def past(hit: re.Match) -> str:
        said, way, hour = hit.group(1), hit.group(2), hit.group(3)
        minutes = {"half": 30, "quarter": 15, "a quarter": 15}.get(said) or (
            25 if said.startswith("twenty") and said != "twenty" else int(_count(said)))
        h = _HOURS.get(hour) or int(hour)
        if way == "to":
            h, minutes = (h - 1) or 12, 60 - minutes
        return f"{h}:{minutes:02d}"

    text = re.sub(r"\b(half|(?:a )?quarter|five|ten|twenty(?:[- ]five)?) (past|after|to) "
                  r"(\d{1,2}(?![\d:])|" + "|".join(_HOURS) + r")\b", past, text)
    text = re.sub(r"\b(at|around|by) (" + "|".join(_HOURS) + r")\b",
                  lambda m: f"{m[1]} {_HOURS[m[2]]}", text)
    return re.sub(r"\b(" + "|".join(_HOURS) + rf")(?= ?{_AP})",
                  lambda m: str(_HOURS[m[1]]), text)


def every(phrase: str) -> str:
    """How `phrase` repeats, as the timer board keeps it: `days:` and the
    weekdays it falls on (Monday is 0), or `every:` and the seconds between.
    "" when it does not, or repeats in a way that is not read."""
    hit = _EVERY.search(_plain(phrase))
    if hit is None:
        return ""
    text = hit.group(0)
    days = sorted({_DAYS.index(d) for d in re.findall(_DAY, text)})
    if days:
        return "days:" + "".join(map(str, days))
    if "weekday" in text:
        return "days:01234"
    if "weekend" in text:
        return "days:56"
    step = re.search(rf"(?:every|each) (?:single )?(?:(other|{_COUNT}) )?"
                     r"(minute|min|hour|day|week)s?\b", text)
    if step is None or step[1] is None and step[2] == "day":
        return "days:0123456"
    seconds = round((_count(step[1]) if step[1] else 1) * _UNIT[step[2]])
    return f"every:{seconds}" if seconds >= MIN_EVERY_S else ""


def _on(text: str, here: datetime.datetime) -> list[datetime.date] | None:
    """The days a date like "the 3rd" or "January 5th" could mean, soonest first."""
    hit = _DATE.search(text)
    if hit is None:
        return None
    number = re.search(r"\d{1,2}", hit.group(0))
    named = re.search(_MONTH, hit.group(0))
    out = []
    for ahead in range(0, 25):
        year, month = here.year + (here.month - 1 + ahead) // 12, (here.month - 1 + ahead) % 12 + 1
        if number is None or named and month != _MONTHS.index(named.group(0)) + 1:
            continue
        try:
            out.append(datetime.date(year, month, int(number.group(0))))
        except ValueError:
            continue                    # no 31st this month: the next one that has it
    return out


def due(phrase: str, now: float) -> float | None:
    """The moment `phrase` names, as clock seconds after `now`, or None. For
    one that repeats, the first."""
    text = _plain(phrase)
    if not text:
        return None
    span = _SPAN.search(text)
    if span:
        count = _count(span["n"]) + (.5 if span["h1"] or span["h2"] else 0)
        extra = _count(span["n2"]) * 60 if span["n2"] else 0
        return now + count * _UNIT[span["unit"]] + extra if count else None
    here = dt_of(now)
    repeats, dates = every(text), _on(text, here)
    part = _PART.search(text)
    text = _DATE.sub(" ", _EVERY.sub(" ", text))      # their figures are not an hour
    day = _DAY_WORD.search(text)
    word = day.group(1) if day else ""
    dated = bool(repeats or dates or word and word not in ("today", "tonight"))
    hour, minute, known = None, 0, False
    if _TIME.search(text):
        clock = _CLOCK.search(text)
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
        elif dated:
            # "tomorrow at 9" is the morning; "tomorrow at 3" is not the night.
            hour, known = hour + 12 if hour < 7 else hour, True
    elif part:
        hour, known = _PARTS[part.group(1)], True
    elif repeats.startswith("every:") and int(repeats[6:]) % 86400:
        return now + int(repeats[6:])                 # "every two hours" starts with one
    elif dated:
        hour, known = 9, True
    if hour is None:
        return None

    ahead = {"tomorrow": 1, "day after tomorrow": 2, "next week": 7}.get(
        word, (_DAYS.index(word) - here.weekday()) % 7 if word in _DAYS else 0)
    # Midnight, and the small hours of a night, are the next day's by the clock.
    if "midnight" in text or part and part.group(1) in ("tonight", "night") and hour in (
            12, 13, 14, 15, 16):
        hour, known = 0 if "midnight" in text else hour - 12, True
        ahead += 1 if word else 0
    if dates is not None:
        found = [datetime.datetime.combine(d, datetime.time(hour, minute)) for d in dates]
    elif repeats:
        days = repeats[5:] if repeats.startswith("days:") else "0123456"
        start = here + datetime.timedelta(days=ahead)
        week = [start.replace(hour=hour, minute=minute, second=0, microsecond=0)
                + datetime.timedelta(days=n) for n in range(8)]
        found = [t for t in week if str(t.weekday()) in days]
    else:
        base = here.replace(hour=0, minute=minute, second=0, microsecond=0)
        # A bare "at 9" is the next nine o'clock there is.
        hours = [hour] if known or ahead else [hour, hour + 12 if hour < 12 else 0]
        fixed = word in ("today", "tonight", "tomorrow", "day after tomorrow", "next week")
        found = [(base + datetime.timedelta(days=ahead + extra)).replace(hour=h)
                 for h in hours for extra in ((0,) if fixed else (0, 7) if word else (0, 1))]
    later = sorted(t for t in found if t > here)
    return later[0].timestamp() if later else None
