"""The derived retrieval index (SPEC §2.1) — a rebuildable cache, gitignored.

One SQLite database at `vault/memory/index/chunks.db`, one row per embedded
chunk, schema exactly as B1 §4.3. Search is a flat numpy cosine scan over the
stored vectors — the spec's sanctioned FAISS/numpy-flat alternative, which at
one-user-at-human-cadence scale is instant and dependency-free. `sqlite-vec`
ANN is a drop-in *inside this class* if a Vault ever grows past that.

The markdown is authoritative; if the index and the files disagree, rebuild
the index (`scripts/reindex.py`).
"""
from __future__ import annotations

import logging
import sqlite3
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

import numpy as np

log = logging.getLogger(__name__)

SCHEMA = """
CREATE TABLE IF NOT EXISTS chunk(
  id          TEXT PRIMARY KEY,
  kind        TEXT,             -- 'turn' | 'summary'
  source_path TEXT,             -- which .md file it came from (traceability, B1 §4.3)
  source_span TEXT,             -- line range within that file
  text        TEXT,
  embedding   BLOB,             -- vector(EMBED_DIM), float32
  created_at  TEXT,             -- ISO-8601 UTC
  salience    REAL
);
-- provenance: which embedder built these vectors, so a backend/model swap that
-- keeps the same dim (e.g. ollama→lm_studio nomic, both 768-d) is detectable and
-- can trigger an auto-rebuild instead of silently drifting recall (§4.3).
CREATE TABLE IF NOT EXISTS meta(
  key   TEXT PRIMARY KEY,
  value TEXT
);
"""


@dataclass
class Chunk:
    id: str
    kind: str
    source_path: str
    source_span: str
    text: str
    embedding: np.ndarray
    created_at: str
    salience: float
    similarity: float = 0.0  # filled by search()


class ChunkIndex:
    """One connection, shared across threads under `_lock`.

    A character is not built on the thread that goes on to use her: since
    `CharacterHost.start` runs `create_app` through `asyncio.to_thread`, the
    index is opened on a pool worker and then read from the event loop on every
    turn, and from other workers on the paths that write memory. sqlite3's
    default same-thread check turns that into a `ProgrammingError` on the first
    recall, so the check is off and this lock is what replaces it — it keeps the
    execute/commit pairs below atomic, which the check never did anyway.
    """

    def __init__(self, db_path: Path, dim: int):
        self.db_path = Path(db_path)
        self.dim = dim
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # re-entrant: __init__ takes the lock and then calls get_embedder_id,
        # which takes it again.
        self._lock = threading.RLock()
        self._db = sqlite3.connect(self.db_path, check_same_thread=False)
        with self._lock:
            self._db.executescript(SCHEMA)
            self._db.commit()
            # snapshot at open, BEFORE any upsert re-stamps it — the startup freshness
            # check (app/main.py) compares this to the configured embedder (§4.3).
            self.stored_embedder_id = self.get_embedder_id()
        #: The rows were built by another embedder and could not be rebuilt yet.
        #: They can be neither searched nor added to, and are kept until they can.
        self.stale = False

    def get_embedder_id(self) -> str | None:
        """The embedder fingerprint that built these vectors, or None if unknown
        (a legacy index from before provenance was tracked)."""
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key = 'embedder_id'").fetchone()
        return row[0] if row else None

    def set_embedder_id(self, value: str) -> None:
        """Stamp the fingerprint of the embedder these vectors were built with."""
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('embedder_id', ?)",
                (value,))
            self._db.commit()

    # What the Vault's files say and these rows do not yet. A chat held while
    # memory search was off, on hold or out of reach is written to the journal
    # and nowhere else (SPEC §2.4, §44.6).

    def behind(self) -> str:
        """The mark `mark_behind` left, or "" when nothing is missing."""
        with self._lock:
            row = self._db.execute(
                "SELECT value FROM meta WHERE key = 'behind'").fetchone()
        return row[0] if row else ""

    def mark_behind(self, day: str) -> None:
        """Something written on `day` (YYYY-MM-DD) has no row. The earliest day
        stands; the mark itself is new each time, so `caught_up` cannot clear
        one it has not seen."""
        with self._lock:
            since = min(day, self.behind().partition(" ")[0] or day)
            self._db.execute(
                "INSERT OR REPLACE INTO meta(key, value) VALUES ('behind', ?)",
                (f"{since} {uuid.uuid4().hex}",))
            self._db.commit()

    def caught_up(self, mark: str) -> bool:
        """Clear `mark`. False when more has gone missing since it was read."""
        with self._lock:
            done = self._db.execute(
                "DELETE FROM meta WHERE key = 'behind' AND value = ?", (mark,)).rowcount
            self._db.commit()
            return bool(done) or not self.behind()

    def _blob(self, embedding: list[float]) -> bytes:
        vec = np.asarray(embedding, dtype=np.float32)
        assert vec.shape == (self.dim,), \
            f"embedding is {vec.shape[0]}-d, index is {self.dim}-d (EMBED_DIM, §3.1)"
        return vec.tobytes()

    def upsert(self, *, id: str, kind: str, source_path: str, source_span: str,
               text: str, embedding: list[float], created_at: str,
               salience: float = 1.0) -> None:
        blob = self._blob(embedding)
        with self._lock:
            self._db.execute(
                "INSERT OR REPLACE INTO chunk VALUES (?,?,?,?,?,?,?,?)",
                (id, kind, source_path, source_span, text, blob, created_at, salience))
            self._db.commit()

    def search(self, query_vec: list[float], limit: int) -> list[Chunk]:
        """Cosine similarity over every row (flat scan), top `limit`."""
        with self._lock:
            rows = self._db.execute("SELECT * FROM chunk").fetchall()
        if not rows:
            return []
        q = np.asarray(query_vec, dtype=np.float32)
        q = q / (np.linalg.norm(q) or 1.0)
        chunks: list[Chunk] = []
        for (cid, kind, spath, span, text, blob, created, salience) in rows:
            v = np.frombuffer(blob, dtype=np.float32)
            v = v / (np.linalg.norm(v) or 1.0)
            chunks.append(Chunk(cid, kind, spath, span, text,
                                v, created, salience,
                                similarity=float(np.dot(q, v))))
        chunks.sort(key=lambda c: c.similarity, reverse=True)
        return chunks[:limit]

    def get(self, id: str) -> Chunk | None:
        """One row by id, or None — what re-filing an exchange starts from
        (SPEC §39.3): where its journal line is, and when it was said."""
        with self._lock:
            row = self._db.execute("SELECT * FROM chunk WHERE id = ?",
                                   (id,)).fetchone()
        if row is None:
            return None
        cid, kind, spath, span, text, blob, created, salience = row
        return Chunk(cid, kind, spath, span, text,
                     np.frombuffer(blob, dtype=np.float32), created, salience)

    def all(self) -> list[Chunk]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM chunk").fetchall()
        return [Chunk(cid, kind, spath, span, text,
                      np.frombuffer(blob, dtype=np.float32), created, salience)
                for (cid, kind, spath, span, text, blob, created, salience) in rows]

    def remove_blocked(self, blocked) -> None:
        """Remove superseded vectors without rebuilding unrelated history."""
        with self._lock:
            rows = self._db.execute("SELECT id, text FROM chunk").fetchall()
            self._db.executemany("DELETE FROM chunk WHERE id=?",
                                 [(uid,) for uid, text in rows if blocked(text)])
            self._db.commit()

    def drop(self, source_path: str, text: str) -> None:
        """Remove what one file said in these words."""
        with self._lock:
            self._db.execute("DELETE FROM chunk WHERE source_path = ? AND text = ?",
                             (source_path, text))
            self._db.commit()

    def count(self) -> int:
        with self._lock:
            return self._db.execute("SELECT COUNT(*) FROM chunk").fetchone()[0]

    def replace(self, rows: list[tuple[dict, list[float]]], embedder_id: str | None) -> None:
        """These rows and their vectors instead of all the others, stamped with
        the embedder that made them: how reindex.py rebuilds from the .md files
        (§4.3). One transaction, so a crash leaves the old index or the new one."""
        with self._lock:
            with self._db:
                self._db.execute("DELETE FROM chunk")
                self._db.executemany(
                    "INSERT OR REPLACE INTO chunk VALUES (?,?,?,?,?,?,?,?)",
                    [(row["id"], row["kind"], row["source_path"], row["source_span"],
                      row["text"], self._blob(vector), row["created_at"], row["salience"])
                     for row, vector in rows])
                if embedder_id:
                    self._db.execute("INSERT OR REPLACE INTO meta(key, value) "
                                     "VALUES ('embedder_id', ?)", (embedder_id,))
            if embedder_id:
                self.stored_embedder_id = embedder_id
            self.stale = False

    def close(self) -> None:
        with self._lock:
            self._db.close()


def embed_rows(index: ChunkIndex, embedder, texts: list[str],
               day: str) -> list[list[float]] | None:
    """Vectors for rows about to be written, or None when there are none to be
    had: memory search is off or on hold, or its server is away.

    Never the caller's failure. What the rows say is in the Vault's files, which
    are the truth, so the write goes on without them and the index is marked
    behind from `day` for `reindex.catch_up` to fill in. Blocking."""
    if not getattr(embedder, "disabled", False) and not index.stale:
        try:
            return embedder.embed(texts)
        except Exception as e:  # noqa: BLE001 — the files are the truth, not the index
            log.warning("memory search is unavailable (%s: %s). What was just written is in "
                        "the journal and will be indexed later", type(e).__name__, e)
    index.mark_behind(day)
    return None


def query_vector(embedder, text: str) -> list[float]:
    """The vector to search with. An embedder with permissions to keep tells a
    search for a reply apart from a new memory (`activity.Memory`)."""
    ask = getattr(embedder, "embed_query", None)
    return ask(text) if ask is not None else embedder.embed([text])[0]
