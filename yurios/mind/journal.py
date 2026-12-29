"""The journal (SPEC §24.1) — the surface that converts autonomy from creepy
to an inner life.

Her autonomous acts write into the *same* episodic day files the conversation
does (`memory/episodic/YYYY-MM-DD.md`), as `[she]` lines — one journal, two
authors, which is what lets DREAM consolidate a day of talk and a day of her
own doing in one pass, and what makes "what did you do while I was gone?"
answerable by opening one file. Each line is also embedded into the memory
index (she can recall her own past acts) and published as a `journal` event on
the outbound bus, so the inner-life panel updates live.

The journal is the default destination of initiative: the interrupt model's
SILENT outcome doesn't discard the act — it journals it. The value of a quiet
companion lives here, not in notifications.
"""
from __future__ import annotations

import asyncio
import datetime
import logging

from yurios.app import vaultgit
from yurios.app.memory.index import embed_rows
from yurios.kernel.clock import Clock
from yurios.kernel.hub import EventHub

from .util import day_of, dt_of, iso_of, utc_iso_of
from .vaultio import MindVault

log = logging.getLogger("mind.journal")


def canonical_day(value: str) -> str:
    """Return a strict calendar-day stem or reject malformed/impossible dates."""
    if not isinstance(value, str) or len(value) != 10:
        raise ValueError("day must be a canonical YYYY-MM-DD date")
    try:
        parsed = datetime.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError("day must be a canonical YYYY-MM-DD date") from exc
    if parsed.isoformat() != value:
        raise ValueError("day must be a canonical YYYY-MM-DD date")
    return value


def is_canonical_day(value: str) -> bool:
    try:
        canonical_day(value)
        return True
    except ValueError:
        return False


class Journal:
    def __init__(self, vault: MindVault, clock: Clock, hub: EventHub, *,
                 store=None):
        self.vault = vault
        self.clock = clock
        self.hub = hub
        self.store = store               # the FileMemoryStore (index)

    async def write(self, text: str, *, kind: str = "act") -> None:
        """One journal line: the day file, the live event, the memory index."""
        now = self.clock.now()
        day = day_of(now)
        rel = f"memory/episodic/{day}.md"
        line = f"### {dt_of(now).strftime('%H:%M')}  [she] {text}\n"
        # The append fsyncs: a worker, or every room on the node waits (§15.4).
        await asyncio.to_thread(self._append, rel, day, line)
        # The line is written, so the panel may show it now: the index row
        # below can take as long as the embedder does.
        self.hub.publish("journal", {"text": text, "kind": kind,
                                     "ts": iso_of(now)})
        # …and the index, unless the weights are still coming. The embed runs
        # on a worker, never the loop — a server embedder mid model-swap holds
        # a call for its whole timeout, and the loop is every other
        # character's room on this host (SPEC §2.4). But a load still in
        # flight is not waited for even there: that would park this tick for
        # the rest of a cold torch load. A journal row is the one embedding
        # that may be dropped: the day file above is truth and the index is a
        # cache, which is what the `except` below has always said. The index is
        # marked behind instead, and the line is picked up once it can be.
        if self.store is not None:
            index, embedder = self.store.index, self.store.embedder
            try:
                if not (getattr(embedder, "ready", True) or getattr(embedder, "disabled", False)):
                    await asyncio.to_thread(index.mark_behind, day)
                    return
                vecs = await asyncio.to_thread(embed_rows, index, embedder, [text], day)
                if vecs is None:
                    return
                await asyncio.to_thread(
                    index.upsert,
                    id=f"act-{iso_of(now)}-{abs(hash(text)) % 10 ** 6}",
                    kind="event", text=text, source_path=rel, source_span="",
                    embedding=vecs[0], created_at=utc_iso_of(now), salience=1.0)
            except Exception:  # noqa: BLE001 — the file is truth; the index is a cache
                log.debug("journal index write skipped", exc_info=True)

    def _append(self, rel: str, day: str, line: str) -> None:
        """The day file's header when it is new, then the line. A turn appends
        to the same day from another worker, hence the file's lock."""
        with vaultgit.file_lock(self.vault.vault / rel):
            if not (self.vault.vault / rel).exists():
                self.vault.append(rel, f"# Journal — {day}\n\n")
            self.vault.append(rel, line)

    def day_entries(self, day: str) -> list[dict]:
        """Parsed entries for one day — the /api/journal shape."""
        day = canonical_day(day)
        return parse_day_entries(self.vault.read(f"memory/episodic/{day}.md"))


def parse_day_entries(text: str) -> list[dict]:
    """One episodic day file's `### HH:MM  ...` lines → the /api/journal shape.
    Standalone (not a `Journal` method) so a reader without a running mind —
    the fleet dashboard, chiefly — can parse a day file straight off disk."""
    out = []
    for line in text.splitlines():
        if not line.startswith("### "):
            continue
        body = line[4:]
        hhmm, _, rest = body.partition("  ")
        hers = rest.startswith("[she] ")
        out.append({"time": hhmm.strip(),
                    "hers": hers,
                    "text": rest[6:] if hers else rest})
    return out
