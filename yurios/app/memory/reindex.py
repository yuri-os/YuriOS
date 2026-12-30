"""Rebuild `vault/memory/index/` from the .md files alone (SPEC §2.1).

The markdown is authoritative; the index is a derived cache. Rebuild it after
hand-editing journals, on a fresh clone of a Vault, or whenever the embedder that
built the vectors no longer matches the configured one (the startup freshness
check in app/main.py calls this automatically). `scripts/reindex.py` is the CLI.
`catch_up` is the small version, for the lines written while search was off.
"""
from __future__ import annotations

import re
from collections.abc import Callable, Iterator
from pathlib import Path

from yurios.app import vaultgit
from yurios.app.memory import policy as gov
from yurios.mind.journal import is_canonical_day

# one journal line = one embeddable event (§6.2 format)
EVENT_RE = re.compile(r"^### (\d{2}:\d{2})\s+(.*)$")


def rows(vault: Path, since: str = "") -> Iterator[dict]:
    """Every row the Vault's files call for, without its vector: the journal's
    lines from `since` (YYYY-MM-DD) on, then the facts and the summary."""
    policy = gov.Policy(vault)
    latest = '1970-01-01'

    for journal in sorted((vault / "memory" / "episodic").glob("*.md")):
        day = journal.stem  # YYYY-MM-DD
        if not is_canonical_day(day) or day < since:
            continue
        for lineno, line in enumerate(
                journal.read_text(encoding="utf-8").splitlines(), start=1):
            m = EVENT_RE.match(line)
            if not m:
                continue
            hhmm, text = m.groups()
            if policy.blocked(line):
                continue
            latest = max(latest, day)
            yield dict(
                id=f"reindex-{day}-{lineno}",
                kind="turn",
                source_path=f"memory/episodic/{journal.name}",
                source_span=f"{lineno}-{lineno}",
                text=text.replace("  ⇄  ", "\n"),
                created_at=f"{day}T{hhmm}:00+00:00",
                salience=1.0)

    for line_no, date, text in gov.facts(gov.read(vault / "memory/semantic/facts.md")):
        if policy.claim_blocked(text):
            continue
        latest = max(latest, date)
        yield dict(id=gov.key("fact", text), kind="fact",
                   source_path="memory/semantic/facts.md", source_span=f"{line_no}-{line_no}",
                   text=text, created_at=f"{date or '1970-01-01'}T23:59:00+00:00", salience=2.0)

    for row in gov.corrected_facts(vault):
        if not policy.claim_blocked(row["text"]):
            yield row

    summary = vault / "memory" / "summary.md"
    if text := policy.clean(gov.read(summary)).strip():
        yield dict(id="reindex-summary", kind="summary",
                   source_path="memory/summary.md", source_span="1-", text=text,
                   created_at=f"{latest}T23:59:00+00:00", salience=2.0)


def make_vectors(vault: Path, embedder,
                 stop: Callable[[], bool] = lambda: False) -> dict[str, list[float]]:
    """A vector for every text the Vault's files call for: the slow half of a
    rebuild, which writes nothing and so needs no lock. Blocking. `stop` is asked
    between rows."""
    made: dict[str, list[float]] = {}
    for row in rows(vault):
        if stop():
            raise InterruptedError("stopped partway")
        if row["text"] not in made:
            made[row["text"]] = embedder.embed([row["text"]])[0]
    return made


def swap_in(vault: Path, index, made: dict[str, list[float]], embedder_id: str | None) -> int:
    """Replace every row at once with the ones `made` has vectors for, and return
    how many. The quick half: no model is asked.

    The files are read again here, under the lock an owner's edits take, because
    they may have changed since. What was forgotten meanwhile stays forgotten.
    What was added has no vector, so the index is marked behind and `catch_up`
    fills it in."""
    with vaultgit.file_lock(vault / "soul" / "USER.md"):
        mark = index.behind()                # read first: anything later marks again
        have, missing = [], []
        for row in rows(vault):
            if (vector := made.get(row["text"])) is None:
                missing.append(row["created_at"][:10])
            else:
                have.append((row, vector))
        index.replace(have, embedder_id)
        if missing:
            index.mark_behind(min(missing))
        elif mark:
            index.caught_up(mark)
    return len(have)


def reindex(vault: Path, embedder=None, embed_dim: int | None = None,
            *, embedder_id: str | None = None, index=None,
            stop: Callable[[], bool] = lambda: False) -> int:
    """Wipe + rebuild. Returns the number of chunks indexed.

    Every vector is made before the first row goes. An embedder that fails
    partway, or whose server is not there at all, raises with the old index
    untouched (SPEC §2.4).

    `embedder`/`embed_dim` are injectable (tests, and the startup check passes the
    already-built ones); left None they come from the configured backend. `index`
    lets a caller reuse an open ChunkIndex (same SQLite connection) instead of
    opening a second one. `embedder_id` is stamped as the vectors' provenance so a
    later backend/model swap is detectable (§4.3). `stop` is asked between rows:
    a character being shut down does not wait for a whole journal."""
    from yurios.app.memory.index import ChunkIndex

    vault = Path(vault)
    if embedder is None:
        from yurios.app.config import Config
        from yurios.app.main import _default_embedder
        cfg = Config()
        embedder, embed_dim = _default_embedder(cfg), cfg.embed_dim
        embedder_id = embedder_id or _embedder_id(cfg)

    own_index = index is None
    if own_index:
        index = ChunkIndex(vault / "memory" / "index" / "chunks.db",
                           dim=embed_dim or embedder.dim)
    try:
        return swap_in(vault, index, make_vectors(vault, embedder, stop), embedder_id)
    finally:
        if own_index:
            index.close()


def _said(text: str) -> str:
    """A line as it is indexed when it is written, without the tag the journal
    puts on it: `[she] ` for her own, `[peer] ` for another resident's."""
    return text.removeprefix("[she] ").removeprefix("[peer] ").strip()


def catch_up(vault: Path, embedder, index, *, limit: int = 32) -> bool:
    """Index up to `limit` of the rows missed while memory search was off, on
    hold or out of reach (SPEC §44.6), and leave the ones already there alone.
    Blocking, and called again while it answers True.

    The mark goes only once nothing is missing, so a run cut short by a pause, a
    dead server or a restart carries on from where it stopped."""
    mark = index.behind()
    if not mark or index.stale:
        return False
    vault = Path(vault)
    have = {(chunk.source_path, _said(chunk.text)) for chunk in index.all()}
    added = 0
    for row in rows(vault, since=mark.partition(" ")[0]):
        if (row["source_path"], _said(row["text"])) in have:
            continue
        if added == limit:
            return True
        index.upsert(**row, embedding=embedder.embed([row["text"]])[0])
        added += 1
    return not index.caught_up(mark)


def _embedder_id(cfg) -> str:
    """The provenance fingerprint for a config's embedder: backend:model:dim.
    A change in any part means the stored vectors were built differently (§4.3)."""
    return f"{cfg.embed_backend}:{cfg.embed_model}:{cfg.embed_dim}"
