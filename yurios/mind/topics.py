"""What she has already been over lately — heat that cools (SPEC §15.5).

The problem this exists for: five murmurs in half an hour, four of them the same
plant on the same sill. Nothing in her prompt said *don't mention the plant*
(and it must not — a list of her own lines read back to her is a reminiscence
card, and it makes a companion sound like she is consulting her notes). What was
missing was any sense that a subject had been *used*.

So: a short horizon, a similarity test, and a decaying count. Every line she or
you says is remembered as text, with when it was said. When something asks
"have I been over this?", the line is embedded, compared with the last two days,
and the matches are summed with an exponential age weight — one day's half-life,
the same idiom as memory recall (§2.4). A subject mentioned twice tonight is
warm; the same subject tomorrow is cold again, and nothing is ever forbidden.

Deliberately *not* a topic model: clustering short chat lines by embedding
collapses half a transcript into one blob (the threshold decides everything, and
0.62 is not a topic). A windowed nearest-neighbour test is threshold-robust,
needs no training, and asks the only question the caller has: "how close is this
to something already said, lately?"
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from yurios.app import vaultgit

from .goals import trim

log = logging.getLogger("mind.topics")

STOP = set("the and for with from into about that this they them you your who what how why "
           "one her our she was there when have has want their just would could more some "
           "like are been will should something about today look think read".split())


def words(text: str) -> set[str]:
    return {w for w in re.findall(r"[^\W_]+", text.casefold()) if len(w) >= 3} - STOP


def related(left: str, right: str) -> bool:
    a, b = words(left), words(right)
    return bool(a & b) and (len(a & b) >= 2 or min(len(a), len(b)) <= 3)


def subject_key(title: str) -> str:
    return hashlib.sha256(trim(title, 180).casefold().encode()).hexdigest()[:20]


# The ambient voice task inherits the cue's source. Admission alone is not
# delivery and must not heat the subject if the voice task is cancelled.
murmur_subject = ContextVar("murmur_subject", default="")

#: How far back a line counts. Two days: long enough that "last night" is still
#: warm, short enough that a subject becomes fair game again by tomorrow.
WINDOW_S = 2 * 24 * 3600
#: Cosine that means "the same subject" for short lines from bge-small.
SAME = 0.75
#: Heat halves about every seventeen hours.
TAU_S = 24 * 3600
#: Keep the store bounded; oldest go first.
MAX_RECORDS = 400
#: Compact the append-only file once it grows to twice the live ceiling.
COMPACT_AT = MAX_RECORDS * 2

GITIGNORE = (
    "# what she has been over lately (§15.5): two-day topic-heat log,\n"
    "# derived from what was said, never committed to the vault's diary.\n"
    "topics.jsonl\n")

_TAGS = re.compile(r"\[[^\]]*\]")
_SPACES = re.compile(r"\s+")


def normalise(text: str) -> str:
    """Strip expression tags and collapse whitespace: the same line can arrive
    twice — tagged and stripped, drawn and verbatim — and both are one thought."""
    return _SPACES.sub(" ", _TAGS.sub(" ", text or "")).strip()


def _unit(vec: list[float]) -> list[float] | None:
    """L2-normalise so dot products are true cosines for any embedder."""
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 0.0:
        return None
    return [v / norm for v in vec]


@dataclass
class Said:
    ts: float
    role: str
    origin: str
    text: str
    subject: str = ""
    vec: list[float] | None = field(default=None, repr=False)


class TopicHeat:
    """The last two days of what was said, and how warm each subject is."""

    def __init__(self, clock: Any, embedder: Any, path: Path | None = None):
        self.clock = clock
        self.embedder = embedder
        self.path = path
        self.records: list[Said] = []
        self._ensured = False
        self._disk_lines = 0
        if path is not None:
            self._load()

    def _ensure(self) -> None:
        """Make `state/` exist and mark the log untracked in Vault git (§15.5)."""
        if self._ensured or self.path is None:
            return
        self._ensured = True
        try:
            state = self.path.parent
            state.mkdir(parents=True, exist_ok=True)
            ignore = state / ".gitignore"
            existing = ignore.read_text(encoding="utf-8") if ignore.exists() else ""
            if self.path.name not in existing.splitlines():
                sep = "\n" if existing and not existing.endswith("\n") else ""
                entry = (GITIGNORE if self.path.name == "topics.jsonl"
                         else f"{self.path.name}\n")
                vaultgit.atomic_write(ignore, existing + sep + entry)
        except OSError:                       # a read-only vault is not fatal
            log.debug("topics: could not prepare gitignore", exc_info=True)

    # ---- recording (cheap, synchronous: called from post_message) ----------
    def note(self, text: str, *, role: str = "assistant", origin: str = "") -> None:
        clean = normalise(text)
        if len(clean) < (2 if role == "user" or origin in ("murmur", "reach_out") else 8):
            return
        # The same line lands twice whenever a reply is drawn and then rewritten
        # (a regenerate, or the tagged half and the stripped half of one post).
        # One thought, one record — otherwise merely *storing* a line makes its
        # subject look twice as warm, which is the bug this class exists to fix.
        now = self.clock.now()
        if any(r.role == role and r.text == clean and now - r.ts < 120 for r in reversed(self.records[-8:])):
            return
        subject = murmur_subject.get() if origin == "murmur" else ""
        record = Said(ts=now, role=role, origin=origin, text=clean, subject=subject)
        self.records.append(record)
        self._prune()
        self._append(record)

    def _prune(self) -> None:
        cutoff = self.clock.now() - WINDOW_S
        self.records = [r for r in self.records if r.ts >= cutoff][-MAX_RECORDS:]

    @staticmethod
    def _line(r: Said) -> str:
        row = {"ts": r.ts, "role": r.role, "origin": r.origin, "text": r.text}
        if r.subject:
            row["subject"] = r.subject
        return json.dumps(row) + "\n"

    def _compact(self) -> None:
        if self.path is None:
            return
        self._ensure()
        try:
            body = "".join(self._line(r) for r in self.records)
            vaultgit.atomic_write(self.path, body)
            self._disk_lines = len(self.records)
        except OSError:                       # a read-only vault is not fatal
            log.debug("topics: could not compact", exc_info=True)

    def _append(self, record: Said) -> None:
        if self.path is None:
            return
        self._ensure()
        if self._disk_lines + 1 >= COMPACT_AT:
            self._compact()
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as fh:
                fh.write(self._line(record))
            self._disk_lines += 1
        except OSError:                       # a read-only vault is not fatal
            log.debug("topics: could not append", exc_info=True)

    def _load(self) -> None:
        if self.path is None or not self.path.is_file():
            return
        cutoff = self.clock.now() - WINDOW_S
        try:
            lines = self.path.read_text(encoding="utf-8").splitlines()
            self._disk_lines = len(lines)
            for line in lines:
                if not line.strip():
                    continue
                row = json.loads(line)
                if row.get("ts", 0) >= cutoff:
                    self.records.append(Said(ts=row["ts"], role=row.get("role", ""),
                                             origin=row.get("origin", ""),
                                             text=row["text"], subject=row.get("subject", "")))
        except (OSError, ValueError, KeyError):
            log.debug("topics: unreadable history, starting empty", exc_info=True)
        self._prune()
        if self._disk_lines >= COMPACT_AT:
            self._compact()

    # ---- asking (embeds off the event loop, once per record) ---------------
    async def _vectors(self, wanted: list[Said]) -> None:
        missing = [r for r in wanted if r.vec is None]
        if not missing or self.embedder is None:
            return
        try:
            vectors = await asyncio.to_thread(
                self.embedder.embed, [r.text for r in missing])
        except Exception:                     # noqa: BLE001 — no embedder, no heat
            log.debug("topics: embedder unavailable", exc_info=True)
            return
        for record, vec in zip(missing, vectors):
            record.vec = _unit(vec)

    async def heat(self, text: str, *, window_s: float = WINDOW_S,
                   role: str | None = None,
                   origin: str | None = None) -> float:
        """How warm is this line's subject, inside *window_s*?"""
        if self.embedder is None or not self.records:
            return 0.0
        clean = normalise(text)
        if not clean:
            return 0.0
        now = self.clock.now()
        cutoff = now - window_s
        sims = [r for r in self.records if r.ts >= cutoff
                and (role is None or r.role == role)
                and (origin is None or r.origin == origin)]
        if not sims:
            return 0.0
        try:
            probe_raw = (await asyncio.to_thread(self.embedder.embed, [clean]))[0]
        except Exception:                     # noqa: BLE001
            return 0.0
        probe = _unit(probe_raw)
        if probe is None:
            return 0.0
        await self._vectors(sims)
        total = 0.0
        for record in sims:
            if record.vec is None:
                continue
            dot = sum(a * b for a, b in zip(probe, record.vec))
            if dot >= SAME:
                total += math.exp(-(now - record.ts) / TAU_S)
        return total

    async def hottest(self, *, window_s: float = 6 * 3600,
                      role: str | None = None,
                      origin: str | None = None) -> tuple[str, float]:
        """The warmest subject of the last *window_s*, as (line, heat). Cheap
        enough to ask before every murmur: it embeds only new records."""
        now = self.clock.now()
        cutoff = now - window_s
        recent = [r for r in self.records if r.ts >= cutoff
                  and (role is None or r.role == role)
                  and (origin is None or r.origin == origin)]
        if not recent:
            return "", 0.0
        await self._vectors(recent)
        best_text, best = "", 0.0
        for record in reversed(recent):
            if record.vec is None:
                continue
            heat = 0.0
            for other in recent:
                if other.vec is None:
                    continue
                dot = sum(a * b for a, b in zip(record.vec, other.vec))
                if dot >= SAME:
                    heat += math.exp(-(now - other.ts) / TAU_S)
            if heat > best:
                best_text, best = record.text, heat
        return best_text, best
