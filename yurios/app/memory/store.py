"""MemoryStore — the ch. 19 contract, file-backed (SPEC §2.1).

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
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Awaitable, Callable, Protocol

import numpy as np

from yurios import blocks
from yurios.app import vaultgit
from yurios.app.conversation_style import Style
from yurios.app.memory import governance, partner, policy as gov
from yurios.kernel import correlate
from yurios.kernel.clock import Clock
from yurios.app.memory.index import Chunk, ChunkIndex, embed_rows, query_vector
from yurios.app.providers.admission import GaveWay

log = logging.getLogger("mvw.memory")

MMR_LAMBDA = 0.5  # §6.4 — relevance vs. diversity trade-off


def check_in_report(text: str) -> bool:
    """Recognise the scheduler's journal format, including older Vaults."""
    return bool(re.match(r"^reached out to (.+?) about missing \1: nothing from them for ", text))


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
    message_id: str = ""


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
        then = parse_created(self.created_at)
        return max((now - then).total_seconds() / 86400.0, 0.0)


def parse_created(value: str) -> datetime.datetime:
    """An index timestamp, always aware. Older ledgers wrote local naive times."""
    then = datetime.datetime.fromisoformat(value)
    return then if then.tzinfo else then.astimezone()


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
    def recall(self, query: str, k: int, leave_out: tuple[str, ...] = (), *,
               her_replies: bool = True) -> list[Memory]: ...
    async def arecall(self, query: str, k: int, leave_out: tuple[str, ...] = (), *,
                      her_replies: bool = True) -> list[Memory]: ...
    async def consolidate(self) -> ConsolidationReport: ...
    def forget(self, selector: str) -> int: ...
    def inspect(self, selector: str = "") -> list[Memory]: ...


# --- the file backend (§6) ------------------------------------------------------

def one_line(text: str) -> str:
    """One message per line in journals, indexed exchanges and deferred summaries."""
    return " / ".join(text.strip().splitlines())


class FileMemoryStore:
    def __init__(self, vault: Path, embedder, utility=None, *,
                 char_name: str = "yuri", user_name: str = "you",
                 embed_dim: int = 384,
                 retrieval_min_sim: float = 0.25,
                 half_life_days: float = 30.0,
                 utility_log=None):
        self.vault = Path(vault)
        self.clock = Clock()
        self.style = Style(self.vault)
        self.scoped: list[dict] = []
        self.on_change: Callable[[], None] = lambda: None
        governance.recover(self.vault)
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

        self.filter_quarantine(gov.Policy(self.vault))

    def filter_quarantine(self, policy: gov.Policy) -> None:
        kept = [q for q in self.quarantine.items if not policy.claim_blocked(q.get("text", ""))]
        if kept != self.quarantine.items:
            self.quarantine.items = kept
            self.quarantine._save()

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

    def directives(self, session: str = "") -> list[dict]:
        now = self.clock.now()
        return [row for row in gov.ledger(self.vault)["timed"] + self.scoped
                if (not row.get("expires") or row["expires"] > now)
                and (not row.get("session") or row["session"] == session)]

    def consume(self, ids: set[str]) -> None:
        if ids:
            with vaultgit.file_lock(self.user_md_path):
                self.scoped = [row for row in self.scoped if row["id"] not in ids]
            self.style.consume(ids)
            self.on_change()

    def _active_profile(self) -> str:
        return governance.clean_profile(gov.Policy(self.vault), self.read_user_md())

    def prompt_profile(self, session: str = "", *, reply: bool = True) -> str:
        profile = self._active_profile()
        active = [r["text"] for r in self.directives(session)
                  if reply or r["scope"] != "reply"]
        if active:
            profile += "\n\n## Temporary requests (only for now)\n" + "\n".join(
                f"- {line}" for line in active)
        return profile

    def read_summary(self) -> str:
        p = self.vault / "memory" / "summary.md"
        return self.without_forgotten(p.read_text(encoding="utf-8")) if p.exists() else ""

    def partner_evolution_pending(self) -> bool:
        """Whether USER.md contains learned state beyond a fresh card's seed."""
        current = self._active_profile()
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
        if record.message_id:
            with vaultgit.file_lock(self.user_md_path):
                governance.bind_exchange(self.vault, record.message_id, record.user_msg, record.reply)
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
                f"{tag}{who}: {one_line(user_msg)}  ⇄  {self.char_name}: ")

    def _journal_line(self, when: datetime.datetime, user_msg: str,
                      reply: str, *, speaker_name: str | None = None,
                      is_user: bool = True) -> str:
        return self._journal_prefix(
            when, user_msg, speaker_name=speaker_name, is_user=is_user
        ) + one_line(reply)

    def _exchange_text(self, record: Record, *, indexed: bool = False) -> str:
        """The index follows the journal and rebuild format, with one line per speaker."""
        speaker_name, _is_user = self._speaker_of(record)
        user, reply = record.user_msg, record.reply
        if indexed:
            user, reply = one_line(user), one_line(reply)
        return f"{speaker_name}: {user}\n{self.char_name}: {reply}"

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
            # Never indexed under this id: memory search was off when it was
            # said, or the index was rebuilt since. The journal has the line.
            rel, span, created = await asyncio.to_thread(self._refile_unindexed, record)
        else:
            created = datetime.datetime.fromisoformat(old.created_at)
            when = created.astimezone() if created.tzinfo else created
            rel = old.source_path
            span = await asyncio.to_thread(
                self._rewrite_journal_line, rel, when, record)
        text = self._exchange_text(record, indexed=True)
        vecs = await asyncio.to_thread(embed_rows, self.index, self.embedder, [text],
                                       Path(rel).stem)
        if vecs is None:
            if old is not None:
                # No vector for the new words, and the old ones are gone from
                # the conversation: she must not be reminded of them meanwhile.
                await asyncio.to_thread(self.index.drop, old.source_path, old.text)
            return WriteResult(journal_path=rel, chunks_indexed=0, user_md_ops=0, quarantined=0)
        vec = vecs[0]
        # A commit to the index syncs the disk several times: a worker (§15.4).
        await asyncio.to_thread(
            self.index.upsert,
            id=chunk_id, kind="turn", source_path=rel, source_span=span,
            text=text, embedding=vec, created_at=created.isoformat(),
            salience=old.salience if old is not None else 1.0)
        return WriteResult(journal_path=rel, chunks_indexed=1,
                           user_md_ops=0, quarantined=0)

    def _refile_unindexed(self, record: Record) -> tuple[str, str, datetime.datetime]:
        """`refile` for an exchange the index has no row of its own for: find its
        newest line by what the person said, looking back over the last two
        days, and rewrite it there. Appended when there is none.
        Returns (path, span, when it was said)."""
        speaker_name, is_user = self._speaker_of(record)
        now = record.ts.astimezone() if record.ts.tzinfo else record.ts
        for back in range(2):
            day = (now - datetime.timedelta(days=back)).strftime("%Y-%m-%d")
            path = self.vault / f"memory/episodic/{day}.md"
            if not path.exists():
                continue
            for line in reversed(path.read_text(encoding="utf-8").splitlines()):
                try:
                    when = datetime.datetime.strptime(f"{day} {line[4:9]}", "%Y-%m-%d %H:%M")
                except ValueError:
                    continue
                prefix = self._journal_prefix(when, record.user_msg,
                                              speaker_name=speaker_name, is_user=is_user)
                if not line.startswith(prefix):
                    continue
                rel = f"memory/episodic/{day}.md"
                span = self._rewrite_journal_line(rel, when, record)
                # A row from a rebuild or a catch-up still says the old reply.
                self.index.drop(rel, line.split("  ", 1)[1].replace("  ⇄  ", "\n"))
                return rel, span, when.astimezone()
        rel, span = self._journal_append(record)
        return rel, span, record.ts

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
        text = self._exchange_text(record, indexed=True)
        # Off the loop, loaded or not: a cold load is tens of seconds, a server
        # embedder can hold the call for its whole timeout, and this host is
        # holding every other character's room open while it runs (§2.4).
        # None is memory search off or away: the line above is indexed later,
        # and what she learns about you below does not need a vector.
        vecs = await asyncio.to_thread(embed_rows, self.index, self.embedder, [text],
                                       Path(rel).stem)
        if vecs is not None:
            await asyncio.to_thread(
                self.index.upsert,
                id=f"turn-{record.session_id}-{record.turn_index}",
                kind="turn", source_path=rel, source_span=span, text=text,
                embedding=vecs[0],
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

        return WriteResult(journal_path=rel, chunks_indexed=len(vecs or ()),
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

        policy = gov.Policy(self.vault)
        if (not _is_user or policy.blocked(exchange)
                or policy.exchange_blocked(record.user_msg, record.reply)):
            return 0, 0

        prior = governance.clean_profile(policy, self.read_user_md())

        def extract():
            return partner.extract_ops(self.utility, prior, exchange,
                                       user=speaker, companion=self.char_name)

        try:
            raw, ops = await (gives_way(extract) if gives_way is not None
                              else extract())
            when = record.ts.astimezone()
            line = self._journal_line(when, record.user_msg, record.reply, speaker_name=speaker)
            source = {"date": when.date().isoformat(), "journal": gov.digest(line),
                      "message": record.message_id, "hashes": gov.hashes(record.user_msg, record.reply),
                      "speaker": speaker}
            apply_now, quarantined = await asyncio.to_thread(
                self._file_ops, ops, exchange, source, prior,
                record.reply if partner.asks_to_forget(record.user_msg) else None)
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
        self, ops: list[partner.Op], exchange: str, source: dict | None = None,
        prior: str = "", forgetting: str | None = None,
    ) -> tuple[list[partner.Op], list[partner.Op]]:
        """Triage the extracted ops and write what lands: the quarantine,
        USER.md and the persona delta. Blocking: `remember` runs it on a worker.

        `forgetting` is her reply when they asked her to forget something: its
        removals land at once, and are decisions rather than edits (§6.7)."""
        with vaultgit.file_lock(self.user_md_path):
            # Forget may have run while the model was reading the exchange.
            stones = self.tombstones()
            policy = gov.Policy(self.vault, stones)
            if policy.blocked(exchange) or governance.clean_profile(policy, prior) != prior:
                return [], []
            # This very exchange excluded meanwhile: both its halves in one decision.
            if source and tuple(source["hashes"]) in policy.pairs:
                return [], []
            ops = [op for op in ops if policy.may_learn(op.text)]
            before = governance.clean_profile(policy, self.read_user_md())
            pinned = [t for _, t in governance.profile(before) if gov.normalized(t) in policy.protected]
            ops = [op for op in ops if not any(
                partner.same_slot(op.text, t, loose=op.op != "add", names=self.names)
                for t in pinned)]
            if forgetting is not None:
                for op in ops:
                    if op.op == "remove":
                        op.confidence = 1.0          # asked for, not inferred
            apply_now, quarantined = self.quarantine.triage(ops)
            gone = [op.text for op in apply_now if op.op == "remove" and op.text]
            sources = gov.ledger(self.vault)["sources"] if forgetting is not None else {}
            if apply_now:
                new_md = partner.apply_ops(
                    before, apply_now, self.names,
                    phase_owned=self.phase_owned())
                new_md = governance.preserve(self.vault, before, new_md)
                vaultgit.atomic_write(self.user_md_path, new_md)
                governance.extracted(self.vault, before, new_md, source, apply_now)
                self._record_persona_delta(new_md, apply_now)
                if forgetting is not None and gone:
                    after = {t for _, t in governance.profile(new_md)}
                    self._forget_claims(
                        gone, [t for _, t in governance.profile(before) if t not in after],
                        sources, forgetting, source or {})
                self.on_change()
        return apply_now, quarantined

    def _forget_claims(self, asked: list[str], removed: list[str], sources: dict,
                       reply: str, exchange: dict) -> None:
        """Make a forget said in chat hold as the review page's does (§6.7, §42.4).

        Taking the line out of USER.md was all it did, so the conversation that
        taught it was still recalled, she repeated it back, and the promise she
        had made to remember it was filed as a goal minutes later. Recorded as a
        decision, it keeps the claim and the exchanges that carry it out of every
        prompt. The request itself stays: it is what they said, and they may need
        to say it again."""
        claims = list(dict.fromkeys([*removed, *asked]))

        def says(text: str) -> bool:
            return any(partner.restates(text, c, self.names) for c in claims)

        facts = gov.read(self.facts_path)
        retired = list(dict.fromkeys(
            [*claims, *(t for _, _, t in gov.facts(facts) if says(t))]))
        spoken = [sources[k]["hashes"] for t in removed
                  if (k := gov.key("profile", t)) in sources and sources[k].get("hashes")]
        for chunk in self.index.all():
            head, cut, tail = chunk.text.partition(f"\n{self.char_name}: ")
            if chunk.kind == "turn" and cut and says(chunk.text):
                spoken.append(gov.hashes(head.partition(": ")[2], tail))
        spoken = [h for h in spoken if h != exchange.get("hashes")]
        if says(reply):
            spoken.append(gov.hashes(reply))
        date = datetime.datetime.fromtimestamp(self.clock.now()).astimezone().isoformat(
            timespec="seconds")
        data = gov.ledger(self.vault)
        for i, hashes in enumerate(dict.fromkeys(map(tuple, spoken or [()]))):
            data["history"].append(dict(
                id=gov.key("chat-forget", f"{date}{i}{claims[0]}"), fingerprint="",
                action="forget", date=date, old=claims[0], target="",
                retired=retired if i == 0 else [], hashes=list(hashes), replacement=""))
        gov.save(self.vault, data)
        kept = "".join(line for n, line in enumerate(facts.splitlines(keepends=True), 1)
                       if n not in {i for i, _, t in gov.facts(facts) if t in retired})
        if kept != facts:
            vaultgit.atomic_write(self.facts_path, kept)
        summary = self.vault / "memory" / "summary.md"
        if summary.exists():
            text = summary.read_text(encoding="utf-8")
            told = "\n".join(" ".join(s for s in re.split(r"(?<=[.!?])\s+", line) if not says(s))
                             for line in text.split("\n"))
            if told != text:
                vaultgit.atomic_write(summary, told)
        governance.withdraw(self.vault, retired)
        policy = gov.Policy(self.vault)
        self.filter_quarantine(policy)
        self.index.remove_blocked(policy.blocked)
        vaultgit.commit(self.vault, "memory: forget at owner request", now=True)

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

    async def _filing(self, bullets: list[str], utility) -> dict[str, str]:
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
            cached.update(await partner.classify_bullets(utility, fresh))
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

    async def evolve_partner(self, *, days_together: int = 0, utility=None) -> bool:
        """DREAM rewrite of USER.md (§2.1, §21, §40.9): one bullet per topic, phase
        from evidence, Who filled if it was still an empty slot. Returns True
        when the file changed.

        Async because the filing pass is a model call — one, off the hot path,
        which is what a DREAM is for. With no utility model the bullets stay in
        the sections they are in and the rest of the compact still runs.
        `utility` is the caller's own model, for a night that answers to the
        mind's daily tokens (§17.3); the store's otherwise.
        """
        utility = utility or self.utility
        current = self._active_profile()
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
        classified = await self._filing(bullets, utility)
        # The model call yields to edits and forget(). Merge against the file
        # as it stands now, and only reuse labels for unchanged bullets.
        changed, delta = await asyncio.to_thread(self._compact, days_together, classified)
        if delta is not None and self._eligible_delta(delta, gov.Policy(self.vault)):
            restated = await self._restated(delta.lines, utility)
            # The lock is a thread lock a memory decision holds across a git
            # commit: never wait for it on the event loop (§2.4).
            await asyncio.to_thread(self._write_delta, delta, restated)
        return changed

    def _eligible_delta(self, delta: partner.PersonaDelta, policy: gov.Policy) -> bool:
        active = {text for _, text in governance.profile(self.read_user_md())}
        return all(line in active and not policy.claim_blocked(line) for line in delta.lines)

    def _write_delta(self, delta: partner.PersonaDelta, restated: dict[str, str]) -> None:
        with vaultgit.file_lock(self.user_md_path):
            # An owner edit during the restatement may have retired a line.
            policy = gov.Policy(self.vault)
            if self._eligible_delta(delta, policy) and not any(
                    policy.claim_blocked(t) for t in restated.values()):
                partner.write_persona_delta(self.vault, delta, restated=restated)

    def _compact(self, days_together: int, classified: dict[str, str]):
        with vaultgit.file_lock(self.user_md_path):
            current = self._active_profile()
            if not current.strip():
                return False, None
            _, sections = partner.parse_user_md(current)
            classified = {b: classified[b] for b in partner.all_bullets(sections)
                          if b in classified}
            new_md, delta = partner.compact_user_md(
                current, days_together=days_together, classified=classified,
                names=self.names, phase_owned=self.phase_owned())
            new_md = governance.preserve(self.vault, current, new_md)
            changed = new_md != current
            if changed:
                vaultgit.atomic_write(self.user_md_path, new_md)
                governance.extracted(self.vault, current, new_md)
                self.on_change()
            return changed, delta

    async def _restated(self, lines: list[str], utility) -> dict[str, str]:
        """`restate_learned`, cached on the lines already restated in the
        pending delta — a night that learned one new direction pays for one
        line. A failed call restates nothing: those lines wait for the next
        night rather than reaching PERSONA.md in a note-taker's words."""
        known = partner.restated_lines(partner.read_persona_delta(self.vault) or {})
        fresh = [line for line in lines if line not in known]
        if fresh and utility is not None:
            persona_path = self.vault / "soul" / "PERSONA.md"
            try:
                persona = persona_path.read_text(encoding="utf-8")
            except OSError:
                persona = ""
            try:
                known.update(await partner.restate_learned(utility, fresh, persona))
            except Exception:
                log.exception("restating the learned lines failed — they wait "
                              "for the next night")
        return {line: known[line] for line in lines if line in known}

    # -- recall (§6.4, the hot path) ---------------------------------------------

    def _recency(self, created_at: str, now: datetime.datetime) -> float:
        """exp(-age_days / HALF_LIFE_DAYS) — old memories fade, never vanish."""
        try:
            age = (now - parse_created(created_at)).total_seconds() / 86400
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
        if self.index.stale or self.index.count() == 0:
            return False   # empty Vault ⇒ []; assembly proceeds on SOUL + USER.md alone
        # Weights still loading (SPEC §2.4): same as empty, not a freeze of the
        # event loop and not a failed turn.
        return bool(getattr(self.embedder, "ready", True))

    def recall(self, query: str, k: int = 6, leave_out: tuple[str, ...] = (), *,
               her_replies: bool = True) -> list[Memory]:
        """Blocking: embeds the query on this thread. For a worker or a script —
        anything on the event loop awaits `arecall` instead. `leave_out` names
        index rows this recall must not return — the exchange a reply said
        again is replacing (SPEC §39.2), which the first reply never saw.
        `her_replies=False` is for a prompt she answers from: an exchange comes
        back as the other person's half alone (§2.1)."""
        if not self._can_recall():
            return []
        q = self._query_vector(query)
        return [] if q is None else self._rank(q, k, leave_out, her_replies, query=query)

    def _query_vector(self, query: str) -> list[float] | None:
        """None when the embedder cannot answer. A memory server that is closed
        costs her this one search, never the reply (SPEC §2.4)."""
        try:
            return query_vector(self.embedder, query)
        except Exception as e:  # noqa: BLE001 — she talks without it
            log.warning("memory search is unavailable (%s: %s). She answers without it",
                        type(e).__name__, e)
            return None

    async def arecall(self, query: str, k: int = 6, leave_out: tuple[str, ...] = (), *,
                      her_replies: bool = True) -> list[Memory]:
        """`recall` for the event loop (SPEC §2.4). The embed is the one step
        that waits on something else — a server that is swapping models, or a
        torch forward pass — so it alone goes to a worker; ranking stays here."""
        if not self._can_recall():
            return []
        q = await asyncio.to_thread(self._query_vector, query)
        return [] if q is None else self._rank(q, k, leave_out, her_replies, query=query)

    @staticmethod
    def _is_echo_risk(query: str, user_half: str) -> bool:
        """Whether showing her old reply next to `query` risks verbatim
        parroting (§2.1): true when `query` is a near-copy or short routine
        match of what the user said in that earlier turn ("goodnight",
        "I'm home"). Substantive questions ("what did you name the cat?")
        are not echo-prone and keep her reply in declarative form."""
        def words(text: str) -> list[str]:
            return re.findall(r"[a-z0-9']+", text.lower())

        # Strip the leading "UserName: " prefix from stored turns.
        said = user_half.partition(": ")[2] if ": " in user_half else user_half
        qw, uw = words(query), words(said)
        if not qw or not uw:
            return False
        if qw == uw:
            return True
        qs, us = set(qw), set(uw)
        overlap = len(qs & us)
        if len(qw) <= 5 and len(uw) <= 5 and overlap / max(len(qs), len(us)) >= 0.6:
            return True
        return overlap / len(qs | us) >= 0.75

    def _as_memory_note(self, row: Chunk, query: str) -> Chunk:
        """Prepare a recalled exchange for a prompt she answers from (§2.1).

        - Non-turn rows (facts, summaries, journal acts) come back whole.
        - Echo-prone turns (routine greetings or near-identical user messages)
          strip her reply so small models do not parrot their old line verbatim.
        - Substantive turns keep her reply reframed as a single-line past-tense
          memory note rather than raw dialogue, preserving her memory of what
          she said/suggested without triggering few-shot completion copying.
        """
        if row.kind != "turn":
            return row
        theirs, sep, hers = row.text.partition(f"\n{self.char_name}: ")
        if not sep and "\n" in row.text:  # filed under a name she no longer has
            theirs, _, tail = row.text.partition("\n")
            hers = tail.partition(": ")[2] if ": " in tail else tail
        hers = hers.strip()
        if not hers or self._is_echo_risk(query, theirs):
            return replace(row, text=theirs)
        return replace(row, text=f"{theirs} (earlier you answered: {hers})")

    def _rank(self, q, k: int, leave_out: tuple[str, ...] = (),
              her_replies: bool = True, *, query: str = "") -> list[Memory]:
        now = datetime.datetime.now(datetime.UTC)
        # Without her half on routine lines, a month of goodnights is one
        # sentence: look further down so those copies don't use up the pool.
        rows = self.index.search(
            q, limit=k * (4 if her_replies else 16) + len(leave_out))
        rows = [r for r in rows if r.similarity >= self.retrieval_min_sim
                and r.id not in leave_out]
        # tombstoned memories are gone from every future prompt (§6.7)
        policy = gov.Policy(self.vault)
        rows = [r for r in rows if not policy.blocked(r.text)]
        if not her_replies:                # after the policy, which reads both halves
            origin = correlate.current()
            if origin and origin.kind == correlate.COMPOSE:
                rows = [r for r in rows if r.kind != "event" or not check_in_report(r.text)]
            rows = [self._as_memory_note(r, query) for r in rows]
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
            base = (r.text.partition(" (earlier you answered:")[0]
                    if not her_replies and r.kind == "turn" else r.text)
            key = " ".join(base.lower().split())
            if key not in seen:
                seen.add(key)
                unique.append(r)
        # Keep the blended sort (similarity * salience * recency, §6.4):
        # re-sorting by raw similarity here would evict recent/salient
        # memories before MMR ever sees them.
        unique = unique[:k * 4]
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
        return gov.selectors(self.vault)

    def without_forgotten(self, text: str, stones: list[str] | None = None) -> str:
        return gov.Policy(self.vault, stones).clean(text)

    def prompt_history(self, rows: list[dict]) -> list[dict]:
        """Filter the prompt's copy of recent speech, leaving scrollback intact.

        A raw reply can carry a multi-line tool call and its result. Omit a
        matching message whole so we never feed the model a partial call.
        """
        policy = gov.Policy(self.vault)
        if not policy.active:
            return rows

        def allowed(row: dict) -> bool:
            for key in ("content", "raw", "text"):
                text = row.get(key) or ""
                if policy.blocked(text):
                    return False
            return True

        keep = [allowed(row) for row in rows]
        # A short message is excluded only beside the other half of its exchange.
        # Check content, raw, and display text so chatlog.said() rows (which hold
        # raw + text, no content) match exclusions hashed from tagged raw replies.
        forms = [[val for key in ("content", "raw", "text")
                  if (val := row.get(key) or "")] for row in rows]
        for i in range(len(rows) - 1):
            if any(policy.paired(a, b) for a in forms[i] for b in forms[i + 1]):
                keep[i] = keep[i + 1] = False
        return [row for row, ok in zip(rows, keep) if ok]

    def forget(self, selector: str, why: str = "asked to forget") -> int:
        """Supersede-not-delete (→ ch. 15): remove matching lines from the
        working USER.md / facts.md, append a tombstone to forgotten.md, commit.
        The old value survives in `git log` (auditability) but is gone from
        every future prompt. Returns the count of memories superseded."""
        if not selector.strip() or len(selector.splitlines()) != 1:
            raise ValueError("Choose a single non-empty selector")
        with vaultgit.file_lock(self.user_md_path):
            before = self.read_user_md()
            removed = self._forget_locked(selector, why)
            governance.extracted(self.vault, before, self.read_user_md())
            governance.withdraw(self.vault, [t for _, t in governance.profile(before)
                                              if selector.lower() in t.lower()])
        self.on_change()
        vaultgit.commit(self.vault, "memory: forget at owner request", now=True)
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
        policy = gov.Policy(self.vault)
        for _, text in governance.profile(self.read_user_md()):
            if sel in text.lower() and not policy.claim_blocked(text):
                out.append(Memory(text=text, source="soul/USER.md", kind="user_md"))
        for _, _, text in gov.facts(gov.read(self.facts_path)):
            if sel in text.lower() and not policy.claim_blocked(text):
                out.append(Memory(text=text, source="memory/semantic/facts.md", kind="fact"))
        for c in self.index.all():
            if c.kind != "fact" and sel in c.text.lower() and not policy.blocked(c.text):
                out.append(Memory(text=c.text,
                                  source=f"{c.source_path}:{c.source_span}",
                                  kind=c.kind, created_at=c.created_at,
                                  salience=c.salience))
        return out
