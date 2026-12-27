"""What a message plainly asks her hands for (SPEC §7.4).

Live, on the local 9B: "Set a 30 minute timer for the bread and a 35 minute one
for the soup" set the bread and said both were ticking, and "I'd really like to
see you in a selfie" got her settling in front of a camera nobody had raised. A
reply that says a thing is done reads the same whether or not it was, so the two
requests that can be read by rule are: how many timers, and whether a picture of
her. Only the ordinary ways of asking are read; anything else is left to her.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Collection

_NUMBER = (r"(?:\d+(?:\.\d+)?|half\s+an?|an?\s+couple\s+of|a\s+few|an?|one|two|three|four|"
           r"five|six|seven|eight|nine|ten|eleven|twelve|fifteen|(?:twenty|thirty|forty|"
           r"fifty)(?:[- ]five)?|sixty|ninety)")
_UNIT = r"(?:seconds?|secs?|minutes?|mins?|hours?|hrs?)\b"
_LENGTH = rf"\b{_NUMBER}[\s-]*{_UNIT}(?:\s+and\s+a\s+(?:half|quarter)\b)?"
#: "an hour and 20 minutes" is one length, so it is one timer.
_LENGTHS = re.compile(
    rf"\b{_NUMBER}[\s-]*(?:hours?|hrs?)\s*,?\s*(?:and\s+)?{_NUMBER}[\s-]*(?:minutes?|mins?)\b"
    rf"|{_LENGTH}", re.I)

_LISTED = re.compile(rf"\btimers\b[^.?!\n]*?\b(\d+(?:\s*,\s*\d+)*)\s*,?\s+and\s+\d+\s*{_UNIT}",
                     re.I)

_TIMER = re.compile(r"\btimers?\b", re.I)
_TIMER_ASK = re.compile(
    r"\b(?:set|start|add|put|make|run|need|want|give|have|get|do)\b[^.?!\n]{0,60}\btimers?\b"
    r"|^\W*(?:(?:and|also|now|then|plus|ok(?:ay)?|please|hey)\W+|[a-z]+,\s+)*"
    r"(?:an?|another|one\s+more|\d+)\b[^.?!\n]{0,40}\btimers?\b"
    r"|^\W*timers?\b\W*(?:for\s+)?\d", re.I)
_TIMER_NOT = re.compile(
    r"\b(?:don'?t|do\s+not|didn'?t)\s+(?:set|start|add|put|make|run|bother|need|want)\b"
    r"|\b(?:cancel|stop|remove|clear|no\s+need|instead\s+of)\b"
    r"|\b(?:did|have|had)\s+you\b|\byou\s+(?:already\s+)?(?:set|started)\b"
    r"|\bI\s+(?:already\s+)?(?:set|started|have|had)\b"
    r"|\bhow\s+(?:long|much)\b|\b(?:left|remaining)\b", re.I)

_PICTURE = (r"(?:selfies?|(?:photos?|pictures?|pics?|snaps?|shots?)\s+of\s+"
            r"(?:you|yourself)\b)")
_SELFIE_ASK = re.compile(
    r"\b(?:take|send|snap|show|give|get|have|see|want|love|like|another|one\s+more|need)\b"
    rf"[^.?!\n]{{0,60}}\b{_PICTURE}|^\W*(?:an?\s+)?(?:\w+\s+)?selfies?\W*(?:please\W*)?$", re.I)
_SELFIE_NOT = re.compile(
    r"\b(?:don'?t|do\s+not|didn'?t)\s+(?:take|send|snap|show|make|do|post|bother)\b"
    r"|\b(?:no\s+more|stop\s+(?:taking|sending))\b|\b(?:did|have|had)\s+you\b"
    r"|\bdo\s+you\s+(?:like|want|love|enjoy|ever)\b"
    r"|\byou\s+(?:\w+\s+)?(?:took|sent|made|showed)\b"
    r"|\b(?:the|that|this|your|those|these|last)\s+(?:\w+\s+){0,2}" + _PICTURE, re.I)

#: Any of these answers a request for a picture of her.
CAMERA = frozenset({"take_selfie", "show_picture", "show_held_picture"})


def _timers(text: str) -> int:
    if not _TIMER.search(text) or _TIMER_NOT.search(text) or not _TIMER_ASK.search(text):
        return 0
    # "timers for 5, 10 and 15 minutes" says the unit once.
    listed = sum(len(re.findall(r"\d+", run)) for run in _LISTED.findall(text))
    return len(_LENGTHS.findall(text)) + listed


@dataclass(frozen=True)
class Asked:
    """The calls a message plainly asks for."""

    timers: int = 0
    selfie: bool = False

    def missing(self, called: list[str], hands: Collection[str]) -> str:
        """What is still owed after `called`, in words for her — "" when nothing."""
        timers = called.count("set_timer")
        if self.timers > timers and "set_timer" in hands:
            if self.timers == 1:
                return "the timer they asked for has not been set: call set_timer"
            return (f"they asked for {self.timers} timers and {timers} "
                    f"{'has' if timers == 1 else 'have'} been set: call set_timer "
                    "for the next one")
        if self.selfie and "take_selfie" in hands and not CAMERA & set(called):
            return "the selfie they asked for has not been taken: call take_selfie"
        return ""

    def note(self, hands: Collection[str], *, starting: bool = False) -> str:
        """The reminder beside the request itself, read after the history."""
        lines = []
        if starting and (self.timers or self.selfie):
            lines.append("your hands are still waking up, so this can't be done in this "
                         "reply. Say you need a moment and to ask you again shortly")
        if self.timers and "set_timer" in hands:
            lines.append("this asks for a timer. Call set_timer; only the call starts it"
                         if self.timers == 1 else
                         f"this asks for {self.timers} timers. Call set_timer once for "
                         "each, one after another; only the calls start them")
        if self.selfie and "take_selfie" in hands:
            lines.append(
                "this asks for a picture of you. Call take_selfie with the requested "
                "details visible in `look` and exclusions in `avoid`. Leave `style` empty "
                "unless they asked for a medium. Only the call takes it")
        return "".join(f"\n\n[system note — read after conversation history: {line}.]"
                       for line in lines)


def read(text: str) -> Asked:
    text = (text or "").replace("’", "'")
    return Asked(_timers(text),
                 bool(_SELFIE_ASK.search(text)) and not _SELFIE_NOT.search(text))
