"""Explicit per-character directions for conversation (SPEC §43.2)."""
from __future__ import annotations

import json
import logging
import math
import threading
import uuid
from pathlib import Path

from yurios.app import vaultgit
from yurios.app.config import REPLY_LENGTHS
from yurios.app.memory.policy import read

NOTES = {
    "questions": {"natural": "", "fewer": "Avoid routine closing questions. Ask only when needed.",
                  "more": "Invite them to explore a relevant detail when it feels natural."},
    "initiative": {"balanced": "", "follow": "Follow their lead. Let them change the subject.",
                   "lead": "Offer a concrete idea of your own when it fits."},
    "reassurance": {"natural": "", "less": "Skip reflexive validation and unsolicited comforting.",
                    "more": "Make room for reassurance when they need it."},
    "playfulness": {"natural": "", "less": "Keep teasing and jokes to a minimum.",
                    "more": "Be playful where it suits your own character."},
    "listening": {"normal": "", "listen": "Just listen. Give advice or solutions only if asked."},
    "background": {"normal": "", "pause": ""},
    "interruptions": {"normal": "", "quiet": ""},
}
DEFAULT = {key: next(iter(options)) for key, options in NOTES.items()}
OPTIONS = {key: tuple(options) for key, options in NOTES.items()} | {"reply_length": REPLY_LENGTHS}
#: Active settings one room may hold: its own session and reply rows plus the
#: timed rows every room shares.
MAX_ROWS = 100
#: Rows kept for other sessions, which this room can neither see nor end.
MAX_HIDDEN = 200


class Style:
    def __init__(self, vault: Path):
        self.path = vault / "state" / "conversation.json"
        self.lock = threading.RLock()
        self.base = DEFAULT.copy()
        self.rows: list[dict] = []
        try:
            data = json.loads(read(self.path) or "{}")
            self.base.update({k: v for k, v in data.get("always", {}).items()
                              if k in NOTES and v in OPTIONS[k]})
            for row in data.get("timed", [])[:MAX_ROWS]:
                if (isinstance(row, dict) and row.get("scope") == "until"
                        and isinstance(row.get("id"), str) and row["id"]
                        and isinstance(row.get("expires"), (int, float))
                        and math.isfinite(row["expires"]) and row["expires"] > 0
                        and isinstance(row.get("values"), dict) and row["values"]
                        and all(v in OPTIONS.get(k, ()) for k, v in row["values"].items())):
                    self.rows.append(dict(id=row["id"], scope="until", session="",
                                          values=row["values"], expires=row["expires"]))
        except (ValueError, OSError, TypeError, AttributeError, OverflowError):
            logging.getLogger(__name__).warning("Invalid conversation settings", exc_info=True)

    def view(self, now: float, session: str, length: str, *, reply: bool = True) -> dict:
        with self.lock:
            self.rows = [r for r in self.rows if not r["expires"] or r["expires"] > now]
            active = [r for r in self.rows if not r.get("session") or r["session"] == session]
            active.sort(key=lambda r: r["scope"] == "reply")
            base = dict(self.base, reply_length=length)
            values = base.copy()
            for row in active:
                if reply or row["scope"] != "reply":
                    values.update(row["values"])
            return {"always": base, "effective": values, "options": OPTIONS,
                    "items": [{k: v for k, v in r.items() if k != "session"} for r in active]}

    def policy(self, now: float) -> dict:
        # No room owns a background tick. These controls are timed or lasting.
        return self.view(now, "", "natural", reply=False)["effective"]

    def apply(self, now: float, session: str, *, scope: str, values: dict[str, str],
              expires: float, confirm: bool, dismiss: str) -> None:
        with self.lock:
            self.view(now, session, "natural")
            base = self.base.copy()
            rows = self.rows.copy()
            if dismiss:
                rows = [r for r in rows if r["id"] != dismiss or
                        (r.get("session") and r["session"] != session)]
                if len(rows) == len(self.rows):
                    raise ValueError("This setting has already ended.")
            else:
                if not values or any(v not in OPTIONS.get(k, ()) for k, v in values.items()):
                    raise ValueError("Choose a valid conversation setting.")
                if scope == "always":
                    if not confirm or "reply_length" in values:
                        raise ValueError("Confirm lasting changes. Save lasting length with the length control.")
                    base.update(values)
                else:
                    if scope == "until":
                        if not now < expires <= now + 366 * 86400:
                            raise ValueError("Choose a future time within one year.")
                    elif not session or {"background", "interruptions"} & values.keys():
                        raise ValueError("Start a conversation first. Use a time for background settings.")
                    # Count only what this room shows and can end: its own
                    # rows and the timed ones. Another session's rows are
                    # invisible here, so they must never block a change.
                    if sum(1 for r in rows if not r.get("session")
                           or r["session"] == session) >= MAX_ROWS:
                        raise ValueError("End an active setting before adding another.")
                    # Sessions end without telling us, and their rows live
                    # only in memory. Bound them by dropping the oldest.
                    hidden = [r for r in rows if r.get("session") and r["session"] != session]
                    for r in hidden[:max(0, len(hidden) - MAX_HIDDEN)]:
                        rows.remove(r)
                    rows.append(dict(id=uuid.uuid4().hex, values=values, scope=scope,
                                     expires=expires if scope == "until" else 0,
                                     session="" if scope == "until" else session))
            timed = [r for r in rows if r["scope"] == "until"]
            changed = base != self.base or timed != [r for r in self.rows if r["scope"] == "until"]
            if changed:
                vaultgit.atomic_write(self.path, json.dumps({"always": base, "timed": timed}, indent=2))
            self.base, self.rows = base, rows
        if changed:
            vaultgit.commit(self.path.parents[1], "conversation settings updated", now=True)

    def consume(self, ids: set[str]) -> None:
        with self.lock:
            self.rows = [r for r in self.rows if r["id"] not in ids]


def instructions(values: dict) -> str:
    lines = [options[values[key]] for key, options in NOTES.items() if options[values[key]]]
    return " ".join(lines)
