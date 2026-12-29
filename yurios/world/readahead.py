"""Her next prompt, read before anybody asks (SPEC §2.4).

On an M4 her card, her hands and what she knows of you are 7,500 tokens and
36 s of reading. The provider keeps them once read (gguf_snapshots.py), so only
two turns ever paid for it: the first after a start, and the first after
something she knows had changed. Both are known about before the turn arrives —
she has just started, a room has just opened, a tick has just written on her
desk — and the model is idle while you type. So it is read then.

Whoever wants the model takes it back: a person's line, and any chat call of
hers, stop the read within one batch (`InferenceAdmission.gives_way`). What had
been read by then is the start of the prompt that stopped it.

There is no loop here. `nudge()` says something may have changed; one task
settles, asks the brain for her prompt as it stands, and ends. A prompt that is
already kept costs a tokenizer pass and no model time.
"""
from __future__ import annotations

from yurios import activity

import asyncio
import logging

from yurios.app.providers.admission import GaveWay, InferenceBusy
from yurios.app.providers.base import ReadsAhead
from yurios.app.providers.gguf import ModelNotReady

log = logging.getLogger("world.readahead")

#: From the nudge to the read: a turn's end is followed at once by the memory
#: write that changes what is being read, and a room's opening by her greeting.
SETTLE_S = 1.0


class ReadAhead:
    """One per runtime. `nudge()` from the event loop, as often as you like."""

    def __init__(self, rt, *, settle_s: float = SETTLE_S):
        self.rt = rt
        self.settle_s = settle_s
        self._task: asyncio.Task | None = None
        self._again = False

    def _wanted(self) -> bool:
        rt = self.rt
        if not activity.allowed(rt.cfg, "autonomy"):
            return False
        if rt.stopping.is_set() or not rt.autonomous or not rt.cfg.gguf_read_ahead:
            return False
        chat = getattr(getattr(rt.brain, "state", None), "chat", None)
        return isinstance(chat, ReadsAhead)

    def nudge(self) -> None:
        """What she would be asked next may have changed."""
        if not self._wanted():
            return
        self._again = True
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run(), name="read-ahead")
            self.rt._tasks.append(self._task)
            self._task.add_done_callback(self.rt._forget_task)

    async def _run(self) -> None:
        while self._again and self._wanted():
            await asyncio.sleep(self.settle_s)
            await self._quiet()
            self._again = False          # a nudge from here on is a newer prompt
            try:
                await self._read()
            except (GaveWay, InferenceBusy):
                # somebody wants the model; the end of their turn nudges again
                log.debug("read ahead: gave way")
            except ModelNotReady as exc:
                log.debug("read ahead: %s", exc)
            except Exception:  # noqa: BLE001 — a turn reads her prompt, as it did
                log.warning("reading her prompt ahead failed", exc_info=True)

    async def _quiet(self) -> None:
        """Her model is loaded, no render has it, and no call is under way
        that may be writing what is about to be read."""
        rt = self.rt
        await rt.tools_settled.wait()    # her hands are part of the prompt
        while rt.model_waking() is not None:
            await asyncio.sleep(self.settle_s)
        await rt.park_gate.settled()
        await rt.park_gate.wait()

    async def _read(self) -> None:
        rt = self.rt
        session_id, channel = self._next_turn()
        async with rt.park_gate.hold():
            # With nobody here, only onto a context that keeps nothing yet:
            # every character on the node shares it, and a house of them
            # reading in turn would push each other's prompts out all night.
            if await rt.brain.read_ahead(session_id, channel=channel,
                                         spare=not rt.effective_present):
                log.info("read ahead: her prompt is ready for the next turn")

    def _next_turn(self) -> tuple[str, str]:
        """The conversation a next line would most likely join, and how it
        would arrive: those of the last thing you said. A session's temporary
        requests and the spoken-style block are both in what gets kept."""
        chatlog = getattr(self.rt.brain.state.sessions, "log", None)
        for row in reversed(chatlog.entries() if chatlog is not None else []):
            if row.get("role") == "user":
                return str(row.get("session_id") or ""), str(row.get("channel") or "web")
        return "", "web"
