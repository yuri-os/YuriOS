"""MemoryStore — the ch. 19 contract, file-backed (SPEC §6).

Two homes, two jobs, never conflated:
  * `vault/soul/USER.md` — the partner model: durable, small, always injected whole.
    A living file: per-turn ops merge by topic, DREAM rewrites the narrative
    sections, and preferences about *her* become a gated PERSONA.md proposal.
  * `vault/memory/episodic/` — the journal: append-only prose events, embedded
    into the derived index for approximate recall.
Plus `memory/semantic/facts.md` (consolidated general facts; grows in DREAM
later) and `memory/semantic/forgotten.md` — the forget-ledger (§6.7).

The files are the source of truth; the index is a cache (§4). Nothing here is
rebuilt for Build #5 — the tick loop bolts onto this exact contract (§15).

Note on shape: the spec's §6.1 Protocol is the contract; `remember` and
`consolidate` are `async` here because they call the utility model — same
names, same semantics, awaited from the post-turn background task.
"""
from __future__ import annotations

import asyncio
import datetime
import json
import logging
import math
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Awaitable, Callable, Protocol

import numpy as np

from yurios import blocks
from yurios.app import vaultgit
from yurios.app.memory import partner
from yurios.app.memory.index import Chunk, ChunkIndex
from yurios.app.providers.admission import GaveWay

log = logging.getLogger("mvw.memory")

MMR_LAMBDA = 0.5  # §6.4 — relevance vs. diversity trade-off


# --- contract types (§6.1) ----------------------------------------------------

@dataclass
class Record:
    """One exchange, handed to remember() after the reply streams."""
    session_id: str
    turn_index: int
    user_msg: str
    reply: str
    ts: datetime.datetime = field(
        default_factory=lambda: datetime.datetime.now(datetime.UTC))
    #: Optional speaker descriptor `{id, name, is_user}` (SPEC §40.9).
    #: None defaults to the human user (`is_user=True`).
    speaker: dict | None = None


def is_peer_journal_line(line: str) -> bool:
    """True when an episodic journal line records speech from a non-user resident (SPEC §40.9)."""
    return line.startswith("### ") and "  [peer] " in line


@dataclass
class Memory:
    """One recalled/inspected memory, traceable to its source file (§6.1 inspect)."""
    text: str
    source: str          # vault-relative path (+ span) it came from
    kind: str            # 'turn' | 'summary' | 'user_md' | 'fact'
    created_at: str = ""
    similarity: float = 0.0
    salience: float = 1.0
    score: float = 0.0   # blended rank (§6.4)

    def age_days(self, now: datetime.datetime | None = None) -> float:
        if not self.created_at:
            return 0.0
        now = now or datetime.datetime.now(datetime.UTC)
        then = datetime.datetime.fromisoformat(self.created_at)
        return max((now - then).total_seconds() / 86400.0, 0.0)


@dataclass
class WriteResult:
    journal_path: str
    chunks_indexed: int
    user_md_ops: int
    quarantined: int
    #: The exchange, when its partner-model update gave way to a person's turn
    #: (SPEC §2.6) and is still owed; "" when it ran or had nothing to do.
    partner_owed: str = ""


@dataclass
class ConsolidationReport:
    note: str
    merged: int = 0


class MemoryStore(Protocol):
    """The ch. 19 contract (§6.1). Build #5 wraps a tick loop around the same
    five verbs; a PgVectorMemoryStore is a legal drop-in (§6.6); a cloud memory
    service is not — it cannot answer inspect() ownably."""

    async def remember(self, record: Record) -> WriteResult: ...
    async def refile(self, record: Record) -> WriteResult: ...
    def recall(self, query: str, k: int,
               leave_out: tuple[str, ...] = ()) -> list[Memory]: ...
    async def arecall(self, query: str, k: int,
                      leave_out: tuple[str, ...] = ()) -> list[Memory]: ...
    async def consolidate(self) -> ConsolidationReport: ...
    def forget(self, selector: str) -> int: ...
    def inspect(self, selector: str = "") -> list[Memory]: ...


# --- the file backend (§6) ------------------------------------------------------

def _one_line(text: str) -> str:
    """A message as one journal line: its own line breaks become ` / `."""
    return " / ".join(text.strip().splitlines())


class FileMemoryStore:
    def __init__(self, vault: Path, embedder, utility=None, *,
                 char_name: str = "yuri", user_name: str = "you",
                 embed_dim: int = 384,
                 retrieval_min_sim: float = 0.25,
                 half_life_days: float = 30.0,
                 utility_log=None):
        self.vault = Path(vault)
        self.embedder = embedder
        #: Whether blocks may own a USER.md slot (§41.4, `BLOCKS_ENABLED`).
        self.blocks_enabled = True
        self.utility = utility  # None ⇒ partner-model updates are skipped (tests)
        self.utility_log = utility_log  # None ⇒ no transparency sidecar (tests)
        self.char_name = char_name
        self.user_name = user_name
        # Whose names the slot matcher should discount. A host holds every
        # character on the node, so this cannot be a constant in partner.py —
        # it was "yuri", and every other character paid for the difference.
        self.names = (char_name, user_name)
        self.retrieval_min_sim = retrieval_min_sim
        self.half_life_days = half_life_days
        self.index = ChunkIndex(self.vault / "memory" / "index" / "chunks.db",
                                dim=embed_dim)
        self.quarantine = partner.Quarantine(
            self.vault / "state" / "quarantine.json", self.names)

    def set_user_name(self, name: str) -> None:
        """Call the person by a new name from the next line on (SPEC §11).

        Lines already in the journal keep the label they were written under —
        that is what they said — and the next one, the partner-model extraction
        and the slot matcher all use the new name."""
        self.user_name = name
        self.names = (self.char_name, name)
        self.quarantine.names = self.names

    def phase_owned(self) -> bool:
        """Whether an enabled block keeps USER.md's phase line (§41.4)."""
        if not self.blocks_enabled:
            return False
        try:
            return "phase" in blocks.owned_slots(self.vault)
        except Exception:  # noqa: BLE001 — a broken block is not a lost turn
            log.warning("blocks unreadable; the partner model keeps the phase",
                        exc_info=True)
            return False

    # -- paths --
    @property
    def user_md_path(self) -> Path:
        return self.vault / "soul" / "USER.md"

    @property
    def facts_path(self) -> Path:
        return self.vault / "memory" / "semantic" / "facts.md"

    @property
    def forgotten_path(self) -> Path:
        return self.vault / "memory" / "semantic" / "forgotten.md"

    def read_user_md(self) -> str:
        return self.user_md_path.read_text(encoding="utf-8") \
            if self.user_md_path.exists() else ""

    def read_summary(self) -> str:
        p = self.vault / "memory" / "summary.md"
        return self.without_forgotten(p.read_text(encoding="utf-8")) if p.exists() else ""

    def partner_evolution_pending(self) -> bool:
        """Whether USER.md contains learned state beyond a fresh card's seed."""
        current = self.read_user_md()
        if not current.strip():
            return False
        _, sections = partner.parse_user_md(current)
        # A fresh card's headings and early phase are scaffolding, not learned
        # state. Scheduling them would create maintenance work before the first
        # conversation. Keep this knowledge beside the partner parser so the
        # mind layer does not import characters through it and form a cycle.
        return bool(
            partner.all_bullets(sections)
            or partner.scrub(sections.get(partner.WHO, ""))
            or partner.phase_of(sections.get(partner.PHASE, "")) not in ("", "early")
        )

    # -- remember (§6.2) --------------------------------------------------------

    def _speaker_of(self, record: Record) -> tuple[str, bool]:
        """Return `(speaker_name, is_user)` for `record` (SPEC §40.9)."""
        sp = record.speaker
        if not isinstance(sp, dict):
            return self.user_name, True
        is_user = bool(sp.get("is_user", True))
        name = str(sp.get("name") or "").strip() or (
            self.user_name if is_user else str(sp.get("id") or "resident"))
        return name, is_user

    def _journal_append(self, record: Record) -> tuple[str, str]:
        """Step 1: append the exchange to memory/episodic/<today>.md as a dated
        prose event. Append-only. Returns (vault-relative path, line span)."""
        # `record.ts` is aware UTC — right for the index, whose recency math
        # subtracts against `now(UTC)`. It is the wrong clock to *render*: every
        # other writer of this file stamps her local wall reading (mind/journal.py
        # `dt_of`), so an exchange landed nine hours adrift among her own lines,
        # out of order, and — because the day was picked the same way — 38% of
        # them landed in the previous day's file, which DREAM then consolidated
        # under the wrong date. The file is her diary; it reads in her time.
        when = record.ts.astimezone() if record.ts.tzinfo else record.ts
        day = when.strftime("%Y-%m-%d")
        rel = f"memory/episodic/{day}.md"
        path = self.vault / rel
        speaker_name, is_user = self._speaker_of(record)
        entry = self._journal_line(
            when, record.user_msg, record.reply,
            speaker_name=speaker_name, is_user=is_user) + "\n"
        # Blocking, and run on a worker: the mind appends to this day too (§15.4).
        with vaultgit.file_lock(path):
            before = path.read_text(encoding="utf-8").count("\n") if path.exists() else 0
            if not path.exists():
                vaultgit.atomic_write(path, f"# Journal — {day}\n\n")
                before = 2
            vaultgit.atomic_append(path, entry)
        return rel, f"{before + 1}-{before + 1}"

    def _journal_prefix(self, when: datetime.datetime, user_msg: str, *,
                        speaker_name: str | None = None,
                        is_user: bool = True) -> str:
        """Everything an exchange's journal line says before her reply."""
        who = speaker_name or self.user_name
        tag = "" if is_user else "[peer] "
        return (f"### {when.strftime('%H:%M')}  "
                f"{tag}{who}: {_one_line(user_msg)}  ⇄  {self.char_name}: ")

    def _journal_line(self, when: datetime.datetime, user_msg: str,
                      reply: str, *, speaker_name: str | None = None,
                      is_user: bool = True) -> str:
        return self._journal_prefix(
            when, user_msg, speaker_name=speaker_name, is_user=is_user
        ) + _one_line(reply)

    def _exchange_text(self, record: Record) -> str:
        """What the index embeds for one exchange."""
        speaker_name, _is_user = self._speaker_of(record)
        return f"{speaker_name}: {record.user_msg}\n{self.char_name}: {record.reply}"

    async def refile(self, record: Record) -> WriteResult:
        """The same exchange, with a different reply of hers (SPEC §39.3).

        When you ask her for another reply, or pick an earlier one back, what
        she remembers saying has to follow — otherwise the journal and the
        index keep a reply that is no longer in the conversation, and DREAM
        consolidates a night around words you threw away. So the exchange's
        one journal line is rewritten where it stands, keeping its time, and
        its one index row is re-embedded under the same id.

        USER.md is left alone, deliberately: it is about *you*, your line has
        not changed, and the extraction already read it. A line DREAM or a hand
        has already moved is not chased: if the old line is not where the index
        says, the exchange is written again at the end of the day it belongs to.
        """
        chunk_id = f"turn-{record.session_id}-{record.turn_index}"
        old = self.index.get(chunk_id)
        if old is None:
            rel, span = await asyncio.to_thread(self._journal_append, record)
            created = record.ts
        else:
            created = datetime.datetime.fromisoformat(old.created_at)
            when = created.astimezone() if created.tzinfo else created
            rel = old.source_path
            span = await asyncio.to_thread(
                self._rewrite_journal_line, rel, when, record)
        text = self._exchange_text(record)
        vec = (await asyncio.to_thread(self.embedder.embed, [text]))[0]
        # A commit to the index syncs the disk several times: a worker (§15.4).
        await asyncio.to_thread(
            self.index.upsert,
            id=chunk_id, kind="turn", source_path=rel, source_span=span,
            text=text, embedding=vec, created_at=created.isoformat(),
            salience=old.salience if old is not None else 1.0)
        return WriteResult(journal_path=rel, chunks_indexed=1,
                           user_md_ops=0, quarantined=0)

    def _rewrite_journal_line(self, rel: str, when: datetime.datetime,
                              record: Record) -> str:
        """Replace the newest line for this exchange in `rel`, keeping its
        place and its time; append it if it is not there. Returns the span.
        One read and one atomic write, back to back: the mind appends to the
        same file without the Vault lock, and the window between the two is
        what a line of hers could fall into."""
        path = self.vault / rel
        speaker_name, is_user = self._speaker_of(record)
        prefix = self._journal_prefix(
            when, record.user_msg, speaker_name=speaker_name, is_user=is_user)
        line = self._journal_line(
            when, record.user_msg, record.reply,
            speaker_name=speaker_name, is_user=is_user)
        with vaultgit.file_lock(path):
            lines = path.read_text(encoding="utf-8").split("\n") \
                if path.exists() else []
            for i in range(len(lines) - 1, -1, -1):
                if lines[i].startswith(prefix):
                    lines[i] = line
                    vaultgit.atomic_write(path, "\n".join(lines))
                    return f"{i + 1}-{i + 1}"
        moved = Record(session_id=record.session_id,
                       turn_index=record.turn_index, user_msg=record.user_msg,
                       reply=record.reply, ts=when, speaker=record.speaker)
        return self._journal_append(moved)[1]

    async def remember(self, record: Record, *,
                       gives_way: Callable | None = None) -> WriteResult:
        """journal → index → partner model (§6.2, §40.9). Tolerant by contract: a
        malformed utility reply is logged and dropped, never fatal to the turn.

        `gives_way` is the inference gate's (`InferenceAdmission.gives_way`):
        passed, the partner-model call stands down for a person waiting on the
        node, and the exchange comes back as `partner_owed` for the caller to
        run through `update_partner` later (SPEC §2.6). The journal and the
        index never wait — they need no model."""
        # Every write below fsyncs, and this runs after each turn: the file
        # work goes to workers, or the loop every room shares stalls (§15.4).
        rel, span = await asyncio.to_thread(self._journal_append, record)
        _speaker_name, is_user = self._speaker_of(record)

        # 2. embed + upsert one chunk row, traceable back to the journal line
        text = self._exchange_text(record)
        # Off the loop, loaded or not: a cold load is tens of seconds, a server
        # embedder can hold the call for its whole timeout, and this host is
        # holding every other character's room open while it runs (§2.4).
        vec = (await asyncio.to_thread(self.embedder.embed, [text]))[0]
        await asyncio.to_thread(
            self.index.upsert,
            id=f"turn-{record.session_id}-{record.turn_index}",
            kind="turn", source_path=rel, source_span=span, text=text,
            embedding=vec,
            created_at=record.ts.isoformat(), salience=1.0)

        # 3. partner model — this is where USER.md grows (§2.1).
        # SPEC §40.9: non-user speakers (other residents in a shared World)
        # MUST NOT trigger USER.md extraction so peer dialogue never pollutes
        # the human partner model.
        applied, held, owed = 0, 0, ""
        if self.utility is not None and is_user:
            try:
                applied, held = await self.update_partner(record, gives_way=gives_way)
            except GaveWay:
                owed = text

        return WriteResult(journal_path=rel, chunks_indexed=1,
                           user_md_ops=applied, quarantined=held,
                           partner_owed=owed)

    async def update_partner(
        self, record: Record, *,
        gives_way: Callable[[Callable[[], Awaitable]], Awaitable] | None = None,
    ) -> tuple[int, int]:
        """`remember`'s partner-model step for one exchange: what the model
        proposes about the user, triaged into `USER.md` and the quarantine.
        Returns (applied, quarantined). The prompt names the labels this
        exchange's lines carry, the user's own name among them (§2.1).

        Tolerant like `remember`: a failed call or a malformed reply is logged
        and counts as nothing. The one thing it raises is `GaveWay`, when
        `gives_way` stood it down for a person's turn — owed, not failed. It
        reads `USER.md` at call time, so an update run later merges into the
        model as it stands then."""
        exchange = self._exchange_text(record)
        speaker, _is_user = self._speaker_of(record)

        if self.without_forgotten(exchange) != exchange:
            return 0, 0

        def extract():
            return partner.extract_ops(self.utility, self.read_user_md(), exchange,
                                       user=speaker, companion=self.char_name)

        try:
            raw, ops = await (gives_way(extract) if gives_way is not None
                              else extract())
            apply_now, quarantined = await asyncio.to_thread(self._file_ops, ops, exchange)
            # transparency sidecar: what the model proposed and how triage
            # handled it — makes "why did this fact land?" answerable (§2.1)
            if self.utility_log is not None:
                self.utility_log.log(
                    kind="extract", exchange=exchange, raw_reply=raw,
                    parsed=[asdict(o) for o in ops],
                    applied=[asdict(o) for o in apply_now],
                    quarantined=[asdict(o) for o in quarantined])
            return len(apply_now), len(quarantined)
        except GaveWay:
            raise
        except Exception:
            log.exception("partner-model update dropped (non-fatal, §6.2)")
            return 0, 0

    def _file_ops(
        self, ops: list[partner.Op], exchange: str,
    ) -> tuple[list[partner.Op], list[partner.Op]]:
        """Triage the extracted ops and write what lands: the quarantine,
        USER.md and the persona delta. Blocking: `remember` runs it on a worker."""
        with vaultgit.file_lock(self.user_md_path):
            # Forget may have run while the model was reading the exchange.
            stones = self.tombstones()
            if self.without_forgotten(exchange, stones) != exchange:
                return [], []
            ops = [op for op in ops if self.without_forgotten(op.text, stones) == op.text]
            apply_now, quarantined = self.quarantine.triage(ops)
            if apply_now:
                new_md = partner.apply_ops(
                    self.read_user_md(), apply_now, self.names,
                    phase_owned=self.phase_owned())
                vaultgit.atomic_write(self.user_md_path, new_md)
                self._record_persona_delta(new_md, apply_now)
        return apply_now, quarantined

    def _record_persona_delta(self, user_md: str, ops: list[partner.Op]) -> None:
        """Preferences about *her* wait in state/persona_delta.json for the
        mind's gated PERSONA.md door. USER.md is ours to write; her identity
        is not (§23.3).

        Which ops those are is the extractor's `about_her` — the same model call
        that already read the turn, so the hot path stays one call (§6.2).
        """
        learned = {o.text: "learned" for o in ops
                   if o.about_her and o.op != "remove" and o.text}
        if not learned:
            return
        _, sections = partner.parse_user_md(user_md)
        delta = partner.persona_delta_from(sections, classified=learned,
                                           names=self.names)
        if delta is not None:
            partner.write_persona_delta(self.vault, delta, merge=True,
                                        names=self.names)

    @property
    def filing_path(self) -> Path:
        return self.vault / "state" / "partner_filing.json"

    async def _filing(self, bullets: list[str]) -> dict[str, str]:
        """`classify_bullets`, cached on the exact bullets it was asked about.

        The cache is keyed per bullet, so a night that added one line pays for
        one line rather than the whole file, and a bullet whose wording changed
        is simply a bullet the cache has never seen.

        It is also stamped with the rules it was judged under. The prompt *is*
        the implementation of this judgement, so tightening it is a behaviour
        change — and without the stamp every bullet already in the file would
        keep the verdict the old wording gave it, forever, while new bullets
        got the new one. A changed prompt is a cold cache.
        """
        cached: dict[str, str] = {}
        if self.filing_path.is_file():
            try:
                data = json.loads(self.filing_path.read_text(encoding="utf-8"))
                if data.get("rules") == partner.CLASSIFY_FINGERPRINT:
                    cached = {k: v for k, v in (data.get("labels") or {}).items()
                              if isinstance(k, str) and v in partner.LABELS}
            except (json.JSONDecodeError, AttributeError, OSError):
                cached = {}     # a corrupt cache is a cold cache, never a crash
        fresh = [b for b in bullets if b not in cached]
        if fresh:
            cached.update(await partner.classify_bullets(self.utility, fresh))
        keep = {b: cached[b] for b in bullets if b in cached}
        if fresh or keep != cached:   # also drops labels for bullets now gone
            vaultgit.atomic_write(self.filing_path, json.dumps(
                {"rules": partner.CLASSIFY_FINGERPRINT, "labels": keep}, indent=2))
        return keep

    def user_journal_days(self) -> int:
        """Count episodic journal days with at least one non-peer line (SPEC §40.9)."""
        episodic = self.vault / "memory" / "episodic"
        if not episodic.exists():
            return 0
        total = 0
        for p in episodic.glob("*.md"):
            try:
                lines = p.read_text(encoding="utf-8").splitlines()
            except OSError:
                continue
            # Count days that have any exchange line not tagged as [peer], or
            # non-exchange prose (existing tests/legacy journals).
            entry_lines = [ln for ln in lines if ln.startswith("### ")]
            if not entry_lines or any(not is_peer_journal_line(ln) for ln in entry_lines):
                total += 1
        return total

    async def evolve_partner(self, *, days_together: int = 0) -> bool:
        """DREAM rewrite of USER.md (§2.1, §21, §40.9): one bullet per topic, phase
        from evidence, Who filled if it was still an empty slot. Returns True
        when the file changed.

        Async because the filing pass is a model call — one, off the hot path,
        which is what a DREAM is for. With no utility model the bullets stay in
        the sections they are in and the rest of the compact still runs.
        """
        current = self.read_user_md()
        if not current.strip():
            return False
        if days_together <= 0:
            days_together = self.user_journal_days()
        _, sections = partner.parse_user_md(current)
        bullets = partner.all_bullets(sections)
        # Every night is a DREAM, and most nights the bullets are yesterday's.
        # Re-asking the model where they go would buy the same answer for the
        # price of a call, so the filing is cached against the bullets it read
        # and only the rest of the compact (phase, Who, collapse) runs.
        classified = await self._filing(bullets)
        # The model call yields to edits and forget(). Merge against the file
        # as it stands now, and only reuse labels for unchanged bullets.
        current = self.read_user_md()
        if not current.strip():
            return False
        _, sections = partner.parse_user_md(current)
        classified = {b: classified[b] for b in partner.all_bullets(sections)
                      if b in classified}
        new_md, delta = partner.compact_user_md(
            current, days_together=days_together, classified=classified,
            names=self.names, phase_owned=self.phase_owned())
        changed = new_md != current
        if changed:
            vaultgit.atomic_write(self.user_md_path, new_md)
        if delta is not None:
            restated = await self._restated(delta.lines)
            partner.write_persona_delta(self.vault, delta, restated=restated)
        return changed

    async def _restated(self, lines: list[str]) -> dict[str, str]:
        """`restate_learned`, cached on the lines already restated in the
        pending delta — a night that learned one new direction pays for one
        line. A failed call restates nothing: those lines wait for the next
        night rather than reaching PERSONA.md in a note-taker's words."""
        known = partner.restated_lines(partner.read_persona_delta(self.vault) or {})
        fresh = [line for line in lines if line not in known]
        if fresh and self.utility is not None:
            persona_path = self.vault / "soul" / "PERSONA.md"
            try:
                persona = persona_path.read_text(encoding="utf-8")
            except OSError:
                persona = ""
            try:
                known.update(await partner.restate_learned(self.utility, fresh, persona))
            except Exception:
                log.exception("restating the learned lines failed — they wait "
                              "for the next night")
        return {line: known[line] for line in lines if line in known}

    # -- recall (§6.4, the hot path) ---------------------------------------------

    def _recency(self, created_at: str, now: datetime.datetime) -> float:
        """exp(-age_days / HALF_LIFE_DAYS) — old memories fade, never vanish."""
        try:
            age = (now - datetime.datetime.fromisoformat(created_at)).total_seconds() / 86400
        except ValueError:
            return 1.0
        return math.exp(-max(age, 0.0) / self.half_life_days)

    @staticmethod
    def _mmr(chunks: list[Chunk], k: int, lam: float = MMR_LAMBDA,
             relevance: dict[str, float] | None = None) -> list[Chunk]:
        """Maximal Marginal Relevance — diversify so recall surfaces the small
        load-bearing detail, not k paraphrases of one memory (→ ch. 15).

        `relevance` is the blended §6.4 score the caller sorted by. It has to
        be passed in, because this used to re-score from raw `similarity` and
        so threw that sort away: recency was computed, reported on `Memory`,
        and played no part in *choosing*. A fifteen-day-old line took a slot
        over an answer an hour old. Scores are normalised to the pool's best,
        so `lam` still trades a like-for-like relevance against a cosine.
        """
        selected: list[Chunk] = []
        pool = list(chunks)
        scores = relevance or {c.id: c.similarity for c in chunks}
        top = max(scores.values(), default=0.0) or 1.0
        while pool and len(selected) < k:
            def mmr_score(c: Chunk) -> float:
                redundancy = max(
                    (float(np.dot(c.embedding, s.embedding)
                           / ((np.linalg.norm(c.embedding) or 1)
                              * (np.linalg.norm(s.embedding) or 1)))
                     for s in selected), default=0.0)
                return lam * (scores.get(c.id, c.similarity) / top) \
                    - (1 - lam) * redundancy
            best = max(pool, key=mmr_score)
            pool.remove(best)
            selected.append(best)
        return selected

    def _can_recall(self) -> bool:
        if self.index.count() == 0:
            return False   # empty Vault ⇒ []; assembly proceeds on SOUL + USER.md alone
        # Weights still loading (SPEC §2.4): same as empty, not a freeze of the
        # event loop and not a failed turn.
        return bool(getattr(self.embedder, "ready", True))

    def recall(self, query: str, k: int = 6,
               leave_out: tuple[str, ...] = ()) -> list[Memory]:
        """Blocking: embeds the query on this thread. For a worker or a script —
        anything on the event loop awaits `arecall` instead. `leave_out` names
        index rows this recall must not return — the exchange a reply said
        again is replacing (SPEC §39.2), which the first reply never saw."""
        if not self._can_recall():
            return []
        return self._rank(self.embedder.embed([query])[0], k, leave_out)

    async def arecall(self, query: str, k: int = 6,
                      leave_out: tuple[str, ...] = ()) -> list[Memory]:
        """`recall` for the event loop (SPEC §2.4). The embed is the one step
        that waits on something else — a server that is swapping models, or a
        torch forward pass — so it alone goes to a worker; ranking stays here."""
        if not self._can_recall():
            return []
        q = (await asyncio.to_thread(self.embedder.embed, [query]))[0]
        return self._rank(q, k, leave_out)

    def _rank(self, q, k: int, leave_out: tuple[str, ...] = ()) -> list[Memory]:
        now = datetime.datetime.now(datetime.UTC)
        rows = self.index.search(q, limit=k * 4 + len(leave_out))
        rows = [r for r in rows if r.similarity >= self.retrieval_min_sim
                and r.id not in leave_out]
        # tombstoned memories are gone from every future prompt (§6.7)
        stones = [t.lower() for t in self.tombstones()]
        rows = [r for r in rows
                if not any(t in r.text.lower() for t in stones)]
        # blended rank, not raw similarity (§6.4) — and the same blend decides
        # the selection below, which is the part that used to be dropped.
        blended = {r.id: r.similarity * r.salience
                   * self._recency(r.created_at, now) for r in rows}
        rows.sort(key=lambda r: blended[r.id], reverse=True)
        # One copy of a sentence, the best-ranked. MMR's redundancy term only
        # discounts a repeat, and against a thin pool a verbatim one still
        # wins: six identical "finished something I'd started: a selfie she
        # took" lines once filled all six slots.
        seen: set[str] = set()
        unique = []
        for r in rows:
            key = " ".join(r.text.lower().split())
            if key not in seen:
                seen.add(key)
                unique.append(r)
        rows = self._mmr(unique, k, relevance=blended)
        return [Memory(text=r.text, source=f"{r.source_path}:{r.source_span}",
                       kind=r.kind, created_at=r.created_at,
                       similarity=r.similarity, salience=r.salience,
                       score=r.similarity * r.salience
                       * self._recency(r.created_at, now))
                for r in rows]

    # -- consolidate (stub in Build #1) -------------------------------------------

    async def consolidate(self) -> ConsolidationReport:
        """The mind's DreamConsolidator owns the journal pass; this slot is the
        partner-model rewrite that used to be a stub, so a caller without a
        mind still gets a living USER.md."""
        changed = await self.evolve_partner()
        return ConsolidationReport(
            note="partner model rewritten" if changed else "partner model unchanged",
            merged=int(changed))

    # -- forget (§6.7, the covenant) -----------------------------------------------

    def tombstones(self) -> list[str]:
        """Selectors used to suppress recall and stale model writes (§2.1)."""
        if not self.forgotten_path.exists():
            return []
        out = []
        for line in self.forgotten_path.read_text(encoding="utf-8").splitlines():
            m = re.match(r"###\s+\d{4}-\d{2}-\d{2}\s+forgot:\s*(.+)", line)
            if m:
                text = m.group(1)
                # strip the trailing "— <why/who asked>" if present
                text = text.rsplit("  —", 1)[0].strip()
                out.append(text)
        return out

    def without_forgotten(self, text: str, stones: list[str] | None = None) -> str:
        """Apply recall's literal, case-insensitive selectors to model input/output."""
        if stones is None:
            stones = self.tombstones()
        if not stones:
            return text
        selectors = tuple(t.lower() for t in stones)
        return "".join(line for line in text.splitlines(keepends=True)
                       if not any(t in line.lower() for t in selectors))

    def prompt_history(self, rows: list[dict]) -> list[dict]:
        """Filter the prompt's copy of recent speech, leaving scrollback intact.

        A raw reply can carry a multi-line tool call and its result. Omit a
        matching message whole so we never feed the model a partial call.
        """
        stones = self.tombstones()
        if not stones:
            return rows

        def allowed(row: dict) -> bool:
            for key in ("content", "raw", "text"):
                text = row.get(key) or ""
                if self.without_forgotten(text, stones) != text:
                    return False
            return True

        return [row for row in rows if allowed(row)]

    def forget(self, selector: str, why: str = "asked to forget") -> int:
        """Supersede-not-delete (→ ch. 15): remove matching lines from the
        working USER.md / facts.md, append a tombstone to forgotten.md, commit.
        The old value survives in `git log` (auditability) but is gone from
        every future prompt. Returns the count of memories superseded."""
        with vaultgit.file_lock(self.user_md_path):
            removed = self._forget_locked(selector, why)
        vaultgit.commit(self.vault, f"forget: {selector}", now=True)
        return removed

    def _forget_locked(self, selector: str, why: str) -> int:
        sel = selector.lower().strip()
        removed = 0
        self.quarantine.forget(sel)
        for path in (self.user_md_path, self.facts_path):
            if not path.exists():
                continue
            lines = path.read_text(encoding="utf-8").splitlines()
            if path == self.user_md_path:
                # USER.md now holds facts in prose too, including the name
                # copied into Who and the phase. Keep its YAML and headings.
                front, sections = partner.parse_user_md("\n".join(lines))
                count = 0
                for heading, body in sections.items():
                    body_lines = body.splitlines()
                    kept_body = [ln for ln in body_lines if sel not in ln.lower()]
                    count += len(body_lines) - len(kept_body)
                    sections[heading] = "\n".join(kept_body)
                if count:
                    removed += count
                    vaultgit.atomic_write(path, partner.render_user_md(front, sections))
                continue
            kept = [ln for ln in lines
                    if not (ln.lstrip().startswith("- ") and sel in ln.lower())]
            if len(kept) != len(lines):
                removed += len(lines) - len(kept)
                vaultgit.atomic_write(path, "\n".join(kept).rstrip() + "\n")
        # episodic chunks that mention it are suppressed at recall, count them too
        suppressed = sum(1 for c in self.index.all() if sel in c.text.lower())
        today = datetime.date.today().isoformat()
        vaultgit.atomic_append(
            self.forgotten_path,
            f"### {today}  forgot: {selector}  — {why}\n")
        return removed + suppressed

    # -- inspect (§6.1 — what she knows, and why) -----------------------------------

    def inspect(self, selector: str = "") -> list[Memory]:
        """The audit surface: every matching memory with its source. The
        dashboard/debug view reads through this, never around it."""
        sel = selector.lower()
        out: list[Memory] = []
        if self.user_md_path.exists():
            for ln in self.user_md_path.read_text(encoding="utf-8").splitlines():
                if ln.lstrip().startswith("- ") and sel in ln.lower():
                    out.append(Memory(text=ln.lstrip("- ").strip(),
                                      source="soul/USER.md", kind="user_md"))
        if self.facts_path.exists():
            for ln in self.facts_path.read_text(encoding="utf-8").splitlines():
                if ln.lstrip().startswith("- ") and sel in ln.lower():
                    out.append(Memory(text=ln.lstrip("- ").strip(),
                                      source="memory/semantic/facts.md", kind="fact"))
        for c in self.index.all():
            if sel in c.text.lower():
                out.append(Memory(text=c.text,
                                  source=f"{c.source_path}:{c.source_span}",
                                  kind=c.kind, created_at=c.created_at,
                                  salience=c.salience))
        return out
