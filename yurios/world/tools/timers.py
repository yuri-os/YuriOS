"""The timer board (SPEC §7.5) — the host schedules the wake, not the MCP server.

`set_timer`'s MCP call validates and returns the contract (`seconds`, `due`);
*this* object owns the actual countdown, on the injected clock, because only the
host owns her voice — when a timer lands it becomes a `timer` signal on the
SignalBus, and the mind announces it (SPEC §15.5): a timer is a promise, so the
announcement queues until it can actually be delivered.

**And a promise outlives the process.** The board used to hold its countdowns in
a list and nothing else, so every pending timer died with the server — a
restart, a crash, a `yurios configure`. That cost little while the ceiling was
three hours and is untenable at a day (`TIMER_MAX_MINUTES`): "wake me at seven"
set at midnight has a whole night to be restarted through. So the board is
**written to `<vault>/state/timers.json` on every change and read back at
construction**, which is the same bookkeeping-on-disk the inbox keeps, for the
same reason and with the same rules — untracked (it churns on every countdown
and what she *said* about a timer is already in the journal), best-effort (a
board that cannot be saved is still a board), and atomic (`vaultgit.atomic_write`
is plain file IO, not one of the git-shelling `BLOCKING` calls, so it is safe on
the event loop).

A restored timer needs no catching-up logic, because `due` is an absolute wall
epoch rather than a countdown: one that came due while she was down is simply
already due, and the first `poll` lands it like any other. What the signal adds
is `late_s`, so her announcement can say *"that was two hours ago"* instead of
"just finished" — a promise kept late is still kept, but it must not be
described as punctual.

`STALE_AFTER_S` is the one thing dropped on the way in: past it a timer is older
than the longest one anybody can set, so it is not a promise still owed but a
leftover from some earlier era of the process, and announcing a fortnight of
them at boot is noise rather than delivery.

**A landed timer stays on the file until it is delivered.** Landing is not
keeping: between `poll` and the announcement the promise crosses the `due`
queue, the SignalBus and the mind's announce queue, all in memory, and waits
there as long as a conversation is running or a line will not compose. The
board used to drop a timer from the file the moment it landed, so a restart
anywhere in that stretch kept it zero times. Now `poll` only marks it `landed`
— out of the public snapshot, off the next poll, still on disk — and the mind's
`ack` after delivery is what removes it. A boot restores it as already due, and
the first poll lands it again. A crash between delivering and `ack` announces it
twice, which is a small window and the better failure than never.

**Some promises repeat.** `every` is how ("every day at nine", read from their own
words by `mind/remindwhen.py`): `days:` and the weekdays it falls on, or `every:`
and the seconds between. The next one goes on the board as this one lands, under
the same id, so neither a delivery that waits nor a restart can end the run; only
cancelling it does. One that was missed is said once, never once per day away.

**And a promise can be taken back.** `cancel` takes a still-running countdown
off the board — from her `cancel_timer` hand (the host resolves which one with
`match`, world/brain.py) or the room's button (`POST /api/timers/{id}/cancel`).
A landed one is past cancelling: it already went off. The goal REFLECT may have
filed for the same promise goes with it (`abandon_timer_goals`), or it would sit
on her list owed by a countdown that no longer exists.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import threading
import math
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from ...app import vaultgit
from ...kernel.clock import Clock

log = logging.getLogger("world.timers")

#: How late a restored timer may be and still be worth announcing. A day, which
#: is `TIMER_MAX_MINUTES`' own ceiling: anything further past due was already
#: overtaken by a timer you could have set from scratch since.
STALE_AFTER_S = 86400.0

_WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")

GITIGNORE = (
    "# pending countdowns, not memory: scheduling state that changes every time\n"
    "# a timer is set or lands. What she *said* when one finished is already in\n"
    "# the journal and the corpus — committing this would put one entry per\n"
    "# countdown in the Vault's history.\n"
    "timers.json\n")


def next_due(every: str, due: float, now: float) -> float | None:
    """The first time after `now` that a timer due at `due` comes round again, at
    the same hour of the day whatever the clocks did between. None: it does not."""
    kind, _, value = every.partition(":")
    if not value.isdigit():
        return None
    at = datetime.datetime.fromtimestamp(due)
    if kind == "days":
        ahead = max(0, (datetime.datetime.fromtimestamp(now).date() - at.date()).days)
        for n in range(ahead, ahead + 9):
            t = at + datetime.timedelta(days=n)
            if str(t.weekday()) in value and t.timestamp() > max(now, due):
                return t.timestamp()
        return None
    step = int(value)
    if kind != "every" or step <= 0:
        return None
    turns = max(1, math.floor((now - due) / step))
    while True:
        later = ((at + datetime.timedelta(seconds=turns * step)).timestamp()
                 if step % 86400 == 0 else due + turns * step)
        if later > now:
            return later
        turns += 1


def how_often(every: str) -> str:
    """`every` as she would say it."""
    kind, _, value = every.partition(":")
    if kind == "days":
        named = {"0123456": "every day", "01234": "every weekday", "56": "every weekend"}
        return named.get(value) or "every " + " and ".join(
            _WEEKDAYS[int(d)] for d in value if d in "0123456")
    if kind != "every" or not value.isdigit():
        return ""
    seconds = int(value)
    for size, unit in ((604800, "week"), (86400, "day"), (3600, "hour"), (60, "minute")):
        if seconds % size == 0:
            n = seconds // size
            return f"every {unit}" if n == 1 else f"every {n} {unit}s"
    return f"every {seconds} seconds"


def abandon_timer_goals(goals, timer_id: str) -> list:
    """Let go of every open goal that mirrors this countdown (SPEC §7.5).

    REFLECT files "say hi in five minutes" as a promise owned by the timer
    (`meta.timer_id`), and only the board ever closes it — so a cancelled timer
    must close it too, or the promise stays on her list owed forever by a
    countdown that no longer exists. `goals` is the GoalStore, duck-typed so
    this module stays below `yurios.mind`; None (no mind) closes nothing.
    """
    if goals is None or not timer_id:
        return []
    closed = []
    for goal in goals.open_goals():
        if str(goal.meta.get("timer_id") or "") != timer_id:
            continue
        closed.append(goals.update(
            goal.id, state="abandoned",
            meta={"completed_by": "timer_cancelled",
                  "completion_id": timer_id}) or goal)
    return closed


def delivery_id(id: str | None, due: float) -> str:
    """What the chat line that tells a landed countdown is filed under (§18.4.8)."""
    return f"timer:{id}:{due}"


def tells_a_timer(event: dict) -> bool:
    """Whether a `message` event is such a line: something the owner asked for,
    rather than something she wanted to say."""
    return str(event.get("delivery_id") or "").startswith("timer:")


@dataclass
class Timer:
    id: str
    label: str
    due: float                       # clock seconds (wall epoch, so it survives)
    #: On the announcement queue, not yet delivered — kept on the file, left out
    #: of the snapshot. Never written: a restored one simply lands again.
    landed: bool = False
    every: str = ""                  # how it repeats, or "" (`next_due`)

    def row(self) -> dict:
        return {"id": self.id, "label": self.label, "due": self.due,
                **({"every": self.every} if self.every else {})}


@dataclass
class TimerBoard:
    clock: Clock
    #: Where the board is kept between processes. None — the bare-runtime tests,
    #: a config with no Vault — is a working in-memory board, exactly as before.
    vault: Path | None = None
    _timers: list[Timer] = field(default_factory=list)
    # elapsed timers, drained by the mind's SENSE into `timer` signals (§15.5)
    due: asyncio.Queue = field(default_factory=asyncio.Queue)
    _wake: asyncio.Event = field(default_factory=asyncio.Event)
    on_change: Callable[[], None] | None = None
    #: Ids taken off the board by `cancel`, newest last, bounded — the join
    #: REFLECT reads so a mirrored promise is not filed for a timer already gone.
    cancelled: list[str] = field(default_factory=list)
    _held: bool = False                 # `off_loop` will write it, not `_save`
    _dirty: bool = False                # a change happened inside `off_loop`
    _writing: threading.Lock = field(default_factory=threading.Lock)

    def __post_init__(self) -> None:
        self.vault = Path(self.vault) if self.vault else None
        self._timers.extend(self._load())

    # ---- the countdown -------------------------------------------------------

    def add(self, *, id: str, label: str, seconds: float, every: str = "") -> Timer:
        t = Timer(id=id, label=label, due=self.clock.now() + seconds, every=every)
        self._timers.append(t)
        self._save()
        self._wake.set()             # re-plan the sleep: a nearer deadline may exist
        self._changed()
        return t

    def pending(self) -> list[Timer]:
        """The countdowns still running — a landed one is no longer pending."""
        return sorted((t for t in self._timers if not t.landed),
                      key=lambda t: t.due)

    def snapshot(self) -> dict:
        """The public, character-scoped countdown state (SPEC §7.5, §10)."""
        return {"timers": [t.row() for t in self.pending()]}

    def poll(self) -> list[Timer]:
        """Move every elapsed timer onto the announcement queue. Deterministic —
        the sim-time tests drive this directly (SPEC §27)."""
        now = self.clock.now()
        landed = sorted((t for t in self._timers if not t.landed and t.due <= now),
                        key=lambda t: t.due)
        for t in landed:
            # Still on the file: only `ack` takes it off, after delivery. Off
            # the file at this point was the promise kept zero times by any
            # restart before the mind got to say it.
            t.landed = True
            self.due.put_nowait(t)
            again = next_due(t.every, t.due, now) if t.every else None
            if again is not None:
                # Before this one is even said. It hands the repeat on, or a
                # restart that lands it a second time would start a second run.
                self._timers.append(Timer(t.id, t.label, again, every=t.every))
                t.every = ""
                self._save()
        if landed:
            self._changed()
        return landed

    def ack(self, id: str, due: float | None = None) -> bool:
        """The announcement was delivered: the promise is kept, off the board.

        `due` picks the one countdown when two share an id — a `set_timer`
        result without one lands here as the default `"t"` (world/brain.py).
        """
        for t in self._timers:
            if t.landed and t.id == id and (due is None or t.due == due):
                self._timers.remove(t)
                self._save()
                return True
        return False

    def cancel(self, id: str) -> Timer | None:
        """Take one countdown that is still running off the board (SPEC §7.5).

        Only a pending one: a landed timer has already gone off and is on its
        way to being said, so "cancel" is too late for it — the caller reports
        that rather than silently swallowing an announcement in flight. The id
        is remembered (`was_cancelled`), so a promise REFLECT files after the
        turn that cancelled it is not filed as still owed.
        """
        for t in self._timers:
            if not t.landed and t.id == id:
                self._timers.remove(t)
                self.cancelled.append(t.id)
                del self.cancelled[:-100]
                self._save()
                self._wake.set()
                self._changed()
                return t
        return None

    def match(self, ref: str) -> list[Timer]:
        """The running countdowns `ref` names, for a hand that speaks in words.

        An exact id wins outright; then a label, case-folded — whole first, a
        part of one only when no whole label matches. An empty `ref` names
        every running timer, so "cancel it" with one running is unambiguous and
        with two is a question back, never a guess.
        """
        pending = self.pending()
        ref = " ".join((ref or "").split())
        if not ref:
            return pending
        exact = [t for t in pending if t.id == ref]
        if exact:
            return exact
        folded = ref.casefold().strip("\"'“”‘’")
        whole = [t for t in pending if t.label.casefold() == folded]
        if whole:
            return whole
        return [t for t in pending if folded and folded in t.label.casefold()]

    def was_cancelled(self, id: str) -> bool:
        return bool(id) and id in self.cancelled

    def _changed(self) -> None:
        if self.on_change is not None:
            self.on_change()

    async def run(self) -> None:
        """Production loop: sleep to the nearest deadline, wake early on add."""
        while True:
            async with self.off_loop():
                self.poll()
            now = self.clock.now()
            wait = min((t.due - now for t in self.pending()), default=60.0)
            self._wake.clear()
            await self.clock.sleep(max(0.05, min(wait, 60.0)), wake=self._wake)

    # ---- the file ------------------------------------------------------------

    @property
    def path(self) -> Path | None:
        return self.vault / "state" / "timers.json" if self.vault else None

    def _load(self) -> list[Timer]:
        """What was still pending when the process went away, minus the stale.

        An unreadable board is an empty one, the inbox's rule: refusing to start
        her because a scheduling file was hand-edited or half-written would be
        the worse bug, and the next `add` rewrites it whole.
        """
        path = self.path
        if path is None or not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            log.warning("timer board at %s is unreadable; starting empty",
                        path, exc_info=True)
            return []
        rows = data.get("timers") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        floor = self.clock.now() - STALE_AFTER_S
        out: list[Timer] = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                due = float(row["due"])
            except (KeyError, TypeError, ValueError):
                continue
            if not math.isfinite(due):
                continue
            every = str(row.get("every") or "")
            if due < floor and every:
                # Days late is not worth saying, but the run is not over.
                due = next_due(every, due, self.clock.now()) or due
            if due < floor:
                log.info("dropping a timer %.0fh past due: %r",
                         (self.clock.now() - due) / 3600.0, row.get("label"))
                continue
            out.append(Timer(id=str(row.get("id") or ""),
                             label=str(row.get("label") or ""), due=due, every=every))
        return out

    @asynccontextmanager
    async def off_loop(self) -> AsyncIterator[None]:
        """What is changed in here is on the file when this returns, written by
        a worker: a tick may not sync a disk on the event loop (§15.4). Nothing
        in the block may await."""
        self._held = True
        self._dirty = False
        try:
            yield
        finally:
            dirty, self._held, self._dirty = self._dirty, False, False
            if dirty:
                await asyncio.to_thread(self._save)

    def _save(self) -> None:
        """Best-effort, like the inbox's: a board that cannot be written is
        still a board, and a timer you can't persist is better than a refused
        `set_timer`."""
        path = self.path
        if path is None:
            return
        if self._held:
            self._dirty = True
            return
        try:
            state = path.parent
            state.mkdir(parents=True, exist_ok=True)
            ignore = state / ".gitignore"
            existing = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
            if "timers.json" not in existing:
                # Append rather than overwrite: `state/` already carries the
                # inbox's and the conversation's lines (world/inbox.py).
                vaultgit.atomic_write(ignore, existing + GITIGNORE)
            with self._writing:            # the last to write reads the newest
                vaultgit.atomic_write(path, json.dumps(
                    {"timers": [t.row() for t in sorted(list(self._timers), key=lambda t: t.due)]},
                    indent=1))
        except OSError:
            log.warning("couldn't save the timer board to %s", path, exc_info=True)
