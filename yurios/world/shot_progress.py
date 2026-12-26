"""How far a picture has got, for a room that is waiting for it (SPEC §7.6b).

A render is seconds on a card and minutes on a Mac, and the chat used to say
nothing between "let me take one" and the picture. The lab holds one of these
per shot: the camera says where it is (`ImageBackend.progress`), this works out
how long is left, and the room draws the sentence.

The time left comes from this render's own steps once two of them are done, and
before that from what the same camera took last time (the ledger's `seconds`).
With neither there is no estimate: a room that says "two minutes" on no
evidence is worse than one that counts up.
"""
from __future__ import annotations

import logging
import statistics
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

from yurios.kernel.clock import Clock

log = logging.getLogger("world.selfies")

#: What each phase is called in the room. The words are the host's, like
#: `busy`'s, so every room says the same thing.
LABELS = {
    "queued": "waiting for the camera, another picture is first",
    "waiting": "waiting for a quiet moment",
    "parking": "making room for the camera",
    "loading": "loading the camera",
    "drawing": "drawing",
    "sharpening": "sharpening",
    "paused": "paused to answer you",
    "finishing": "finishing up",
}

#: How many of the camera's last renders the first estimate is the middle of,
#: and how far back in the ledger they are looked for.
RECENT, LOOK_BACK = 5, 60


def typical_seconds(ledger: Iterable[dict], backend: Any) -> Optional[float]:
    """What this camera's recent renders took, newest first in *ledger*."""
    name = getattr(backend, "name", "")
    path = getattr(backend, "model_path", "")
    model = Path(path).name if path else getattr(backend, "model", None)
    took: list[float] = []
    for i, row in enumerate(ledger):
        if i >= LOOK_BACK or len(took) >= RECENT:
            break
        seconds = row.get("seconds")
        if (row.get("backend") == name and (not model or row.get("model") == model)
                and isinstance(seconds, (int, float)) and seconds > 0):
            took.append(float(seconds))
    return statistics.median(took) if took else None


class ShotProgress:
    """One shot, from asked for to on the page. Called from the event loop and
    from the render's thread, never both at once."""

    def __init__(self, clock: Clock, show: Optional[Callable[[Optional[dict]], None]],
                 **who: str):
        self.clock = clock
        self._show = show
        self._who = who                        # id, noun, and whose turn asked
        self._asked = clock.now()
        self._began: Optional[float] = None    # when the work itself started
        self._idle = 0.0                       # …and how much of it stood still
        self._paused_at: Optional[float] = None
        self._last: tuple = ("waiting",)
        self._phase = ""
        self._from: Optional[tuple[float, float]] = None
        self._pace: Optional[float] = None     # seconds per unit of work
        self._over = False
        self.typical: Optional[float] = None

    def begin(self) -> None:
        self._began = self.clock.now()

    @property
    def seconds(self) -> float:
        """How long the work has taken, leaving out any time it stood still."""
        if self._began is None:
            return 0.0
        return max(0.0, self.clock.now() - self._began - self._idle)

    def say(self, phase: str, step: int = 0, steps: int = 0,
            done: float = 0.0, total: float = 0.0) -> None:
        """`done` of `total` is the whole render's work, in steps of the first
        pass: a step of a larger second pass counts for more than one."""
        self._last = (phase, step, steps, done, total)
        now = self.clock.now()
        if phase != self._phase:
            self._phase, self._from = phase, None
        if step:
            # Counted from the end of the first step, which carries the prompt
            # being read and the kernels being compiled.
            if self._from is None:
                self._from = (now, done)
            elif done > self._from[1]:
                self._pace = (now - self._from[0]) / (done - self._from[1])
        event: dict[str, Any] = {**self._who, "phase": phase, "label": LABELS[phase],
                                 "started": round(self._asked, 1)}
        if steps:
            event.update(step=step, steps=steps)
        if total:
            event["percent"] = min(100, round(100 * done / total))
        left = (self._pace * (total - done) if total and self._pace is not None
                else self.typical - self.seconds
                if self.typical is not None and phase != "finishing" else None)
        if left is not None and left > 0 and phase != "paused":
            event["eta_s"] = round(left, 1)
        self._emit(event)

    def pause(self) -> None:
        last = self._last
        self._paused_at = self.clock.now()
        self.say("paused", *last[1:])
        self._last = last

    def resume(self) -> None:
        stood = self.clock.now() - (self._paused_at or self.clock.now())
        self._paused_at = None
        self._idle += stood
        self._from = None                      # the pace so far still holds
        self.say(*self._last)

    def end(self) -> None:
        """The picture is here, or it is not coming. Safe to call twice."""
        if not self._over:
            self._over = True
            self._put(None)

    def _emit(self, event: dict) -> None:
        if not self._over:
            self._put(event)

    def _put(self, event: Optional[dict]) -> None:
        if self._show is None:
            return
        try:
            self._show(event)
        except Exception:                      # a render outranks its caption
            log.exception("selfie: couldn't say how far the render has got")
