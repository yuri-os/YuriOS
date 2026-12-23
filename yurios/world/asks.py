"""What is waiting on you, in the chat as well as the panel (SPEC §41.7, §23.2).

A block stage parked for your OK, and an edit to who she is that she queued,
are both questions only you can answer. The inner-life panel lists them under
"she asks"; a tab you have to open is too far away for a question, so each one
is also a row in the chat column — `role: "ask"`, with the same answers — that
a reload redraws, and that says what you answered once you have.

Like a tool notice (§7.3) it is a record on the page and never something she
said: it is never admitted to a prompt's window (`ConversationLog.said` and the
`w` flag), never filed in the inbox, and the channels forward only `assistant`
lines, so it never leaves on one.

Reconciled rather than hooked. What is waiting lives in two places — each
block's state file and `state/pending_edits.json` — written from half a dozen
sites (a block run, a goal step's `propose_edit`, a reply's, her
`propose_block`, housekeeping, a person's state edit), so `sync()` compares
what is waiting now with the asks already in the chat: it posts what is new and
settles what has gone. Where an answer's outcome is known — the block route, the
loop consuming your ruling — `settle()` says it; anything that went another way
(withdrawn, superseded, the block switched off or deleted) is settled as no
longer waiting.
"""
from __future__ import annotations

import datetime
import logging
import threading
import uuid
from pathlib import Path
from typing import Callable

from yurios import blocks

log = logging.getLogger(__name__)

#: The row's role in the conversation log. Not one of `SPOKEN_ROLES`.
ROLE = "ask"

#: Quotes a block's ask carries: the same three the panel shows.
EVIDENCE_MAX = 3

#: The changed lines an edit's ask carries, so approving it from the chat is
#: not approving blind. The panel holds the whole file.
DIFF_MAX = 40


def _key(kind: str, ref: str) -> str:
    return f"{kind}:{ref}"


def _file(surface: str) -> str:
    return surface.rsplit("/", 1)[-1] or surface


def block_ask(spec, pending: dict) -> dict:
    """A parked stage, as the chat row carries it."""
    return {"kind": "block", "ref": str(pending["id"]), "block": spec.name,
            "title": spec.title, "var": pending.get("var"),
            "from": pending.get("from"), "to": pending.get("to"),
            "evidence": [str(q) for q in (pending.get("evidence") or [])][:EVIDENCE_MAX]}


def edit_ask(entry: dict) -> dict:
    """A queued edit to who she is (or a block of hers that would change it)."""
    ask = {"kind": "edit", "ref": str(entry["id"]),
           "surface": str(entry.get("surface") or ""),
           "reason": str(entry.get("reason") or ""),
           "diff": [str(x) for x in (entry.get("diff") or [])][:DIFF_MAX]}
    if entry.get("kind") == "block":
        ask["block"] = str(entry.get("block") or "")
        ask["asks_for"] = [str(x) for x in (entry.get("asks_for") or [])]
    return ask


def ask_text(ask: dict) -> str:
    """The one line the row says — what a client without the card shows."""
    if ask["kind"] == "block":
        frm = f" (from {ask['from']})" if ask.get("from") else ""
        return f"{ask.get('title') or ask.get('block')}: she thinks she has " \
               f"reached {ask.get('to')}{frm}."
    reason = f" — {ask['reason']}" if ask.get("reason") else ""
    if ask.get("block"):
        return f"She'd like a block of her own, {ask['block']}{reason}"
    return f"She'd like to change {_file(ask.get('surface', ''))}{reason}"


class Asks:
    """One character's asks: what is waiting on you, kept in step with her chat.

    Thread-safe: `sync` reads a handful of small files, so callers on the event
    loop run it through `asyncio.to_thread`; publishing is thread-safe
    (`EventHub.publish`) and the conversation log has its own lock.
    """

    def __init__(self, *, vault_dir: Path | None, chatlog, transcript: list[dict],
                 hub, clock, ring_size: int,
                 edits: Callable[[], list[dict]] | None = None,
                 blocks_enabled: bool | Callable[[], bool] = True,
                 transcript_lock: threading.RLock | None = None):
        self.vault_dir = Path(vault_dir) if vault_dir else None
        self.chatlog = chatlog
        self.transcript = transcript
        self.hub = hub
        self.clock = clock
        self.ring_size = ring_size
        # The edit queue as the panel reads it (`SelfEdit.pending_view`), or
        # nothing: with her mind off there is no one to rule an edit through.
        self.edits = edits or (lambda: [])
        self._blocks_enabled = (blocks_enabled if callable(blocks_enabled)
                                else (lambda v=bool(blocks_enabled): v))
        self._transcript_lock = transcript_lock or threading.RLock()
        self._lock = threading.Lock()
        self._open: dict[str, dict] | None = None     # key → the row, unsettled

    # ------------------------------------------------------------- reading

    def waiting(self) -> dict[str, dict]:
        """Everything waiting on you right now, keyed `kind:ref`."""
        out: dict[str, dict] = {}
        if self.vault_dir is not None and self._blocks_enabled():
            now = self.clock.now()
            for b in blocks.load(self.vault_dir):
                spec = b.spec
                if spec is None or not spec.enabled:
                    continue          # the panel does not ask about it either
                pending = blocks.read_state(self.vault_dir, spec, now=now).get("pending")
                if isinstance(pending, dict) and pending.get("id"):
                    ask = block_ask(spec, pending)
                    out[_key("block", ask["ref"])] = ask
        for entry in self.edits():
            if entry.get("id"):
                ask = edit_ask(entry)
                out[_key("edit", ask["ref"])] = ask
        return out

    def _seed(self) -> dict[str, dict]:
        """The asks already in the chat and not yet answered — read from the
        log once, then kept here, so a restart neither asks twice nor forgets
        a row it posted before it went down."""
        if self._open is None:
            self._open = {}
            known: set[str | None] = set()
            with self._transcript_lock:
                snapshot = list(self.transcript)
            for row in [*self.chatlog.entries(), *snapshot]:
                if row.get("role") != ROLE or row.get("id") in known:
                    continue
                known.add(row.get("id"))
                ask = row.get("ask") or {}
                if not row.get("answer") and ask.get("kind") and ask.get("ref"):
                    self._open[_key(ask["kind"], ask["ref"])] = row
        return self._open

    # ------------------------------------------------------------- writing

    def sync(self) -> None:
        """Post what is newly waiting; settle what no longer is."""
        with self._lock:
            open_ = self._seed()
            try:
                now = self.waiting()
            except Exception:                         # noqa: BLE001
                # A half-written block or queue file must not take the chat
                # with it; the next sync sees the finished one.
                log.warning("couldn't read what is waiting on you", exc_info=True)
                return
            for key, ask in now.items():
                if key not in open_:
                    open_[key] = self._post(ask)
            for key in [k for k in open_ if k not in now]:
                self._answer(open_.pop(key), {"outcome": "gone"})

    def settle(self, kind: str, ref: str, outcome: str, **detail) -> None:
        """You answered: `outcome` is `yes` or `no`, said where it landed."""
        with self._lock:
            row = self._seed().pop(_key(kind, str(ref)), None)
            if row is not None:
                self._answer(row, {"outcome": outcome, **detail})

    def _now_iso(self) -> str:
        return datetime.datetime.fromtimestamp(self.clock.now()).isoformat(
            timespec="seconds")

    def _post(self, ask: dict) -> dict:
        entry = {"id": uuid.uuid4().hex[:8], "role": ROLE, "text": ask_text(ask),
                 "ts": self._now_iso(), "ask": ask}
        with self._transcript_lock:
            self.transcript.append(entry)
            del self.transcript[:-self.ring_size]
        self.chatlog.add(entry)
        self.hub.publish("message", entry)
        return entry

    def _answer(self, row: dict, answer: dict) -> None:
        answer = {**answer, "at": self._now_iso()}
        with self._transcript_lock:
            for line in self.transcript:
                if line.get("id") == row.get("id"):
                    line["answer"] = answer
        row["answer"] = answer
        self.chatlog.settle(row["id"], answer)
        self.hub.publish("ask_settled", {"id": row["id"], "answer": answer})
