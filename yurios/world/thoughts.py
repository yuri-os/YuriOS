"""A room's display copy of provider reasoning (SPEC §2.6).

Only a random reference and timing travel with a reply variant. Bodies stay
outside the Vault, prompt, chat history payloads, and training export.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from contextlib import closing
from pathlib import Path

from yurios.app.providers.thoughts import Thoughts

log = logging.getLogger(__name__)


class ThoughtStore:
    def __init__(self, corpus: Path, retain: bool):
        self.path = corpus / "reasoning.sqlite3"
        self.retain = retain
        self.recent: dict[str, str] = {}

    def _write(self, key: str, body: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=1)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS thoughts "
                       "(id TEXT PRIMARY KEY, body TEXT NOT NULL)")
            db.execute("INSERT INTO thoughts VALUES (?, ?)", (key, body))
            db.execute("DELETE FROM thoughts WHERE rowid <= "
                       "(SELECT rowid FROM thoughts ORDER BY rowid DESC LIMIT 1 OFFSET 2000)")

    def _read(self, key: str) -> str | None:
        if not self.path.is_file():
            return None
        with closing(sqlite3.connect(self.path, timeout=1)) as db:
            row = db.execute("SELECT body FROM thoughts WHERE id = ?", (key,)).fetchone()
            return row[0] if row else None

    async def get(self, key: str) -> str | None:
        if key in self.recent:
            return self.recent[key]
        if self.retain:
            try:
                return await asyncio.to_thread(self._read, key)
            except (OSError, sqlite3.Error):
                log.warning("Couldn't read reply reasoning", exc_info=True)
        return None

    async def save(self, view: Thoughts) -> dict | None:
        view.stop()
        body = view.text
        if not body:
            return None
        meta = view.metadata(view.now())
        if self.retain:
            try:
                await asyncio.to_thread(self._write, view.id, body)
                return meta
            except (OSError, sqlite3.Error):
                log.warning("Couldn't save reply reasoning", exc_info=True)
        # Retention off or disk unavailable. Keep a bounded session copy.
        self.recent[view.id] = body
        if len(self.recent) > 100:
            self.recent.pop(next(iter(self.recent)))
        meta["temporary"] = True
        return meta

    def visible(self, entry: dict) -> dict:
        meta = entry.get("reasoning")
        if meta and meta["id"] not in self.recent and (
                meta.get("temporary") or not self.retain):
            return {k: v for k, v in entry.items() if k != "reasoning"}
        return entry


def viewer(rt, again: str | None = None) -> Thoughts:
    tag = {"again": again} if again else {}
    return Thoughts(rt.clock.now, lambda data: rt.hub.publish("reasoning", {**tag, **data}))
