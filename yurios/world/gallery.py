"""Her gallery (SPEC §7.6) — every picture she has taken, and what you made of it.

Nothing here renders anything. The shelf is already written by the time this
module is asked about it: `world/selfies.py` saves the PNG and the forge writes
the ledger line beside it (`forge/service.py::_write_provenance`), so a gallery
is a *reader* over `generations.jsonl` plus one append-only sidecar of its own.

Two rules, both borrowed from surfaces that already work here:

  * Paging is newest-first over the ledger (`mind/util.jsonl_page`), never a
    directory read into memory. The shelf grows forever, and the thousandth
    shot must cost what the tenth did. It is the same reason the panel loads
    nothing until you open the tab — a room you are not looking at should not
    be pulling a hundred PNGs down a socket.
  * A score is an append-only sidecar keyed by file name, exactly like the
    turn ratings in `app/corpus.py`. A judgement that arrives long after the
    thing it judges is never patched into the record of how that thing was
    made: `generations.jsonl` stays provenance, `ratings.jsonl` is opinion,
    the last line for a name wins, and `null` clears it again.

Why record quality at all. Her camera has a dozen knobs — backend, checkpoint,
sampler, the slot rows in her selfie library — and until now no way back from
"that one came out badly" to the settings that made it. A score lands beside
the seed and the prompt that produced it, so *which of these actually takes a
good picture* becomes a question the ledger can answer.
"""
from __future__ import annotations

import datetime
import json
import os
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any, Callable

from yurios.mind.util import jsonl_append, jsonl_page, jsonl_read, jsonl_reverse

#: The forge's own ledger — one line per render, in the shelf directory.
LEDGER = "generations.jsonl"
#: Ours, beside it — one line per rating, keyed by image name.
RATINGS = "ratings.jsonl"
#: …and every picture known to have reached them: the owner's word that they
#: saw it outside the chat (`by: user`), or the chat itself carrying it (`by:
#: chat`, written as it is posted) — so it is off her list of pictures not yet
#: sent for good, whatever the conversation log later trims (§18.2a).
SEEN = "seen.jsonl"

#: A page of tiles. Small on purpose: a thumbnail is the full-size PNG, and
#: twelve of them is already more than a 352px chat column shows at once.
DEFAULT_LIMIT = 12
MAX_LIMIT = 60

#: Out of ten, the way the ask was phrased. `None` is "no opinion", not zero.
SCORE_MIN, SCORE_MAX = 1, 10


class UnknownShot(ValueError):
    """A name that is not a file on this shelf."""


def resolve(directory: str | Path, name: str) -> Path:
    """One image on the shelf, by bare file name.

    The same pinning `/selfies/{name}` uses (routes/events.py): the shelf is
    flat, so anything whose parent is not the shelf is not on it — which covers
    every path a `..` could otherwise walk to.
    """
    base = Path(directory).resolve()
    path = (base / name).resolve()
    if not name or path.parent != base or not path.is_file():
        raise UnknownShot(name)
    return path


def _score(value: Any) -> int | None:
    """A stored score, or None for anything that isn't one — a hand-edited
    sidecar line should unrate a shot, never crash the panel that reads it."""
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if SCORE_MIN <= value <= SCORE_MAX else None


def ratings(directory: str | Path) -> dict[str, dict]:
    """Every rated image's current score: last line wins, `null` unrates.

    Read whole rather than paged. These lines are tiny, and a page of tiles
    needs scores for images from anywhere in the ledger — not just the newest
    page of it.
    """
    out: dict[str, dict] = {}
    for row in jsonl_read(Path(directory) / RATINGS):
        name = row.get("image")
        if not isinstance(name, str) or not name:
            continue
        score = _score(row.get("score"))
        if score is None:
            out.pop(name, None)
        else:
            out[name] = {"score": score, "rated_at": row.get("at"),
                         "by": row.get("by")}
    return out


def rate(directory: str | Path, name: str, score: int | None,
         *, by: str = "user") -> dict:
    """Record what you thought of one shot. Appends; never rewrites a line.

    Refuses a score for a name that is not on the shelf — a rating nothing can
    ever be joined back to is worse than no rating.
    """
    resolve(directory, name)
    if score is not None and _score(score) is None:
        raise ValueError(f"a score is {SCORE_MIN}–{SCORE_MAX}, "
                         f"or null to clear it")
    row = {"image": name, "score": score, "by": by,
           "at": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")}
    jsonl_append(Path(directory) / RATINGS, row)
    return row


def _utc_now(now: float | None) -> str:
    """The `at` a sidecar line carries: aware UTC seconds, as `rate` stamps."""
    moment = time.time() if now is None else now
    return datetime.datetime.fromtimestamp(moment, datetime.UTC) \
        .isoformat(timespec="seconds")


def _fold_seen(marks: dict[str, dict], row: dict) -> None:
    """One `seen.jsonl` line into the current marks, in file order.

    `seen: false` is the owner taking their own mark back — a wrong click in
    the gallery. It clears a mark of theirs and never a `chat` one: that the
    conversation carried a picture is a fact, not an opinion to retract.
    """
    name = row.get("image")
    if not isinstance(name, str) or not name:
        return
    if row.get("seen") is False:
        if marks.get(name, {}).get("by") != "chat":
            marks.pop(name, None)
        return
    if marks.get(name, {}).get("by") == "chat":
        return                          # the first delivery is the one to date
    marks[name] = {"at": row.get("at"), "by": row.get("by") or "user"}


def seen_marks(directory: str | Path) -> dict[str, dict]:
    """Every picture known to have reached them, and when and how: `{name:
    {"at", "by"}}`, `by` being `chat` or the owner's own word. Read whole, like
    the ratings — tiny lines, wanted for tiles anywhere in the ledger."""
    marks: dict[str, dict] = {}
    for row in jsonl_read(Path(directory) / SEEN):
        _fold_seen(marks, row)
    return marks


def _caption(row: dict) -> str:
    """Her line about the shot — her own words first, then the slots she named.

    The same order `selfies.py` announces a finished render in, so the tile and
    the sentence in the transcript describe the picture the same way.
    """
    chosen = row.get("template")
    if not isinstance(chosen, dict):
        return ""
    look = chosen.get("look")
    if look:
        return str(look)
    return ", ".join(str(value) for value in
                     (chosen.get("scene"), chosen.get("mood")) if value)


def _shot(base: Path, row: dict, scores: dict[str, dict],
          seen: dict[str, dict], unsent: dict[str, int]) -> dict:
    """One ledger line as a tile: the picture, how it was made, what you said.

    `url` stays the host-relative `/selfies/…` the transcript uses; the page
    maps it per character (web/shared/runtime.js), so a shelf listing never has
    to know which room it is being read in.
    """
    name = str(row.get("image") or "")
    rating = scores.get(name, {})
    try:
        size = (base / name).stat().st_size
    except OSError:
        size = 0
    return {"name": name, "url": f"/selfies/{name}", "caption": _caption(row),
            "created_at": row.get("created_at"), "backend": row.get("backend"),
            "model": row.get("model"), "seed": row.get("seed"),
            "prompt": row.get("prompt"), "negative": row.get("negative"),
            "selfie_id": row.get("selfie_id"), "corr_id": row.get("corr_id"),
            "bytes": size, "score": rating.get("score"),
            "rated_at": rating.get("rated_at"),
            "seen_at": seen.get(name, {}).get("at"),
            "seen_by": seen.get(name, {}).get("by"),
            # on her list of pictures not yet sent, and for how many more days
            # (§18.2a) — None when it is not on it
            "unsent_days_left": unsent.get(name)}


def page(directory: str | Path, *, page: int = 0,
         limit: int = DEFAULT_LIMIT,
         unsent: dict[str, int] | None = None, view: str = "all",
         anchor: str = "", direction: str = "next") -> dict:
    """One newest-first page of the shelf.

    A ledger line whose PNG has since been deleted is dropped *inside* the
    pager, so a removed image costs its page a hole rather than a broken tile —
    and the page after it is still a full page. A shelf with no ledger yet is
    an empty page, never a 404: a character who has taken no photographs has
    nothing to show, which is not an error.

    `unsent` is her list as `{name: days left}` (`Unsent.days_left`), passed in
    rather than read here: the list needs the conversation, and the reader that
    already follows it lives on the runtime.
    """
    base = Path(directory)
    page, limit = max(0, page), max(1, min(limit, MAX_LIMIT))
    scores = ratings(base)
    seen = seen_marks(base)
    unsent = unsent or {}

    def kept(row: dict) -> bool:
        name = row.get("image")
        if not isinstance(name, str) or not name or not (base / name).is_file():
            return False
        if view == "waiting":
            return name in unsent
        if view == "sent":
            return seen.get(name, {}).get("by") == "chat"
        if view == "seen":
            return name in seen and seen[name].get("by") != "chat"
        if view == "unrated":
            return name not in scores
        return True

    # A rating or delivery change can remove the current image from the
    # filter. Its position in the generation ledger stays fixed. Count the
    # remaining matches before it to locate the adjacent image's new page.
    target = None
    if anchor:
        before = 0
        for row in jsonl_reverse(base / LEDGER):
            if row.get("image") == anchor:
                position = before - 1 if direction == "previous" else before + int(kept(row))
                page, target = divmod(max(0, position), limit)
                break
            if kept(row):
                before += 1

    items, has_more, _ = jsonl_page(
        base / LEDGER, page=page, limit=limit, match=kept,
        shape=lambda row: _shot(base, row, scores, seen, unsent))
    # The count is the shelf itself, not the ledger: one directory scan, no
    # stat per row, and it agrees with the pager everywhere except for a PNG
    # that arrived without a provenance line — which the forge never writes.
    total = sum(1 for _ in base.glob("*.png")) if base.is_dir() else 0
    return {"items": items, "page": page, "limit": limit, "has_more": has_more,
            "total": total, "rated": len(scores),
            **({"target": items[target]["name"]} if target is not None and target < len(items) else {})}


# --------------------------------------------------- what she hasn't sent yet

#: How much of each picture's look her list quotes — enough to tell the raincheck
#: selfie from the window-seat one, not the whole paragraph she wrote.
UNSENT_CAPTION_CHARS = 160

#: How long a picture waits on her list. Past this it is old news rather than
#: something to send, and a list nothing ever takes away from only grows — it
#: stays in the gallery, and the owner can still send it from there by asking.
UNSENT_TTL_DAYS = 30


class Unsent:
    """The pictures she made that never reached the chat (SPEC §18.2a).

    Gate 2 and the goals that hold a picture are how a photograph normally
    travels, and both can lose one: a night job's hands name no goal, a goal
    closes before its render lands, a follow-up is let go of. On 6 Oct three
    of the night's shots sat in the gallery — two of them the best she had
    taken — and nothing anywhere said they existed. So the question is asked of
    the shelf itself: every render on it, less every one the conversation has
    ever carried. Whatever happened in between, that difference is the list.

    "Hers" is everything but the owner's own renders from the gallery page
    (`by: owner`); a ledger line from before `by` was recorded is hers.

    The conversation log is not a history, though: it keeps its newest
    `MAX_ENTRIES` lines and drops the rest, and on 30 Nov that had put 23
    pictures she sent in August and September back on this list. So every
    picture the chat carries is also written to `seen.jsonl` as it is posted
    (`by: chat`, `note_sent`), which nothing trims; the log is still read, for
    what was sent before that record existed. The owner can take one off by
    saying they have seen it elsewhere (`mark_seen`): most of what was
    stranded before this list existed had been looked at in the gallery.

    And nothing stays on it forever: a picture leaves after
    `UNSENT_TTL_DAYS`, counted from when it was made, and each line says how
    many days it has left. That bound is also what makes the log's trimming
    harmless for anything older than the record — what the log forgets is, on
    any but the chattiest install, already past its days.

    Three files, all append-only, each read from where the last read stopped —
    the ledger grows a line per render and the conversation one per sentence,
    so re-reading any per turn would cost more every day she lives. A file
    that got shorter was rewritten (the conversation compacts) and is read
    again from the top.
    """

    def __init__(self, shelf: str | Path, chat: str | Path | None,
                 *, now: Callable[[], float] = time.time):
        self.shelf = Path(shelf)
        self.chat = Path(chat) if chat else None
        self.now = now                          # the runtime's clock, injected
        self._lock = threading.Lock()
        self._shots: dict[str, dict] = {}       # image name -> ledger row
        self._sent: set[str] = set()            # image names the chat carried
        self._seen: dict[str, dict] = {}        # …and seen.jsonl's marks
        self._read_to = {"ledger": 0, "chat": 0, "seen": 0}

    def _tail(self, which: str, path: Path | None) -> tuple[list[dict], bool]:
        """The whole lines appended since the last read, and whether the file
        was rewritten (so what was learned from it before no longer holds)."""
        start = self._read_to[which]
        try:
            size = path.stat().st_size if path is not None else 0
        except OSError:
            size = 0
        reset = size < start
        if reset:
            start = self._read_to[which] = 0
        if path is None or size == start:
            return [], reset
        with path.open("rb") as f:
            f.seek(start)
            blob = f.read(size - start)
        end = blob.rfind(b"\n")
        if end < 0:                  # half a line, still being written
            return [], reset
        self._read_to[which] = start + end + 1
        rows = []
        for line in blob[:end].splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue             # a torn line, as every reader here skips
            if isinstance(row, dict):
                rows.append(row)
        return rows, reset

    def _refresh(self) -> None:
        rows, reset = self._tail("ledger", self.shelf / LEDGER)
        if reset:
            self._shots.clear()
        for row in rows:
            name = row.get("image")
            if isinstance(name, str) and name and row.get("by") != "owner":
                self._shots[name] = row
        rows, reset = self._tail("chat", self.chat)
        if reset:
            self._sent.clear()
        for row in rows:
            url = row.get("image_url")
            if isinstance(url, str) and url:
                self._sent.add(url.rsplit("/", 1)[-1])
        rows, reset = self._tail("seen", self.shelf / SEEN)
        if reset:
            self._seen.clear()
        for row in rows:
            _fold_seen(self._seen, row)

    def _days_left(self, row: dict, now: datetime.datetime) -> int | None:
        """Whole days before `row` leaves the list — 1 on its last day — or
        None once it has, or when it carries no date to count from. The ledger
        stamps local time, so `now` is local too."""
        try:
            made = datetime.datetime.fromisoformat(str(row.get("created_at")))
        except ValueError:
            return None
        if made.tzinfo is not None:
            made = made.astimezone().replace(tzinfo=None)
        left = datetime.timedelta(days=UNSENT_TTL_DAYS) - max(
            now - made, datetime.timedelta(0))
        if left <= datetime.timedelta(0):
            return None
        return min(UNSENT_TTL_DAYS, left.days + (1 if left.seconds or
                                                 left.microseconds else 0))

    def pictures(self) -> list[dict]:
        """Every one still unsent, oldest first, shaped for her prompt.

        `ref` is what she passes back: the render's own id, which is the one her
        notes and her tool results know it by — or, where two renders share one
        (a night re-run makes a second `dream-<day>`), the file's stem.
        """
        now = datetime.datetime.fromtimestamp(self.now())
        with self._lock:
            self._refresh()
            rows = []
            for name, row in self._shots.items():
                if name in self._sent or name in self._seen:
                    continue
                left = self._days_left(row, now)
                if left is not None:
                    rows.append({**row, "_days_left": left})
        if not rows:
            return []
        try:
            on_shelf = set(os.listdir(self.shelf))   # one scan, not a stat each
        except OSError:
            return []
        rows = [row for row in rows if row["image"] in on_shelf]
        ids = Counter(str(row.get("selfie_id") or "") for row in rows)
        out = []
        for row in rows:
            name = str(row["image"])
            sid = str(row.get("selfie_id") or "")
            caption = " ".join(_caption(row).split())
            if len(caption) > UNSENT_CAPTION_CHARS:
                caption = caption[:UNSENT_CAPTION_CHARS - 1].rstrip() + "…"
            when = str(row.get("created_at") or "")[:16].replace("T", " ")
            out.append({"ref": sid if sid and ids[sid] == 1 else Path(name).stem,
                        "name": name, "url": f"/selfies/{name}",
                        "selfie_id": sid,
                        # a line from before `kind` was recorded could be
                        # either camera's, and "picture" is true of both
                        "kind": "selfie" if row.get("kind") == "selfie"
                        else "picture",
                        "when": when, "caption": caption,
                        "days_left": row["_days_left"]})
        return out

    def days_left(self) -> dict[str, int]:
        """The list as `{image name: days left}`, for the gallery's tiles."""
        return {shot["name"]: shot["days_left"] for shot in self.pictures()}

    def find(self, ref: str) -> dict | None:
        """The unsent picture `ref` names — by the id her list shows, by the
        file's stem or name, or by a render id only if it names just one."""
        ref = (ref or "").strip()
        if not ref:
            return None
        shots = self.pictures()
        exact = [s for s in shots if ref in (s["ref"], s["name"],
                                             Path(s["name"]).stem)]
        if exact:
            return exact[-1]
        by_id = [s for s in shots if s["selfie_id"] == ref]
        return by_id[0] if len(by_id) == 1 else None


def mark_seen(directory: str | Path, names: list[str], *,
              by: str = "user", seen: bool = True,
              now: float | None = None) -> list[dict]:
    """Say the owner has seen these pictures, so she stops offering them — or,
    with `seen=False`, take that back (a wrong click; it never clears `chat`).

    Appends, like a rating, and refuses a name that is not on the shelf — a
    mark nothing can be joined back to is worse than none.
    """
    for name in names:
        resolve(directory, name)
    at = _utc_now(now)
    rows = [{"image": name, "by": by, "at": at, **({} if seen else
                                                    {"seen": False})}
            for name in names]
    for row in rows:
        jsonl_append(Path(directory) / SEEN, row)
    return rows


def note_sent(directory: str | Path, image_url: str | None, *,
              now: float | None = None) -> dict | None:
    """Record that the chat just carried one of her pictures (`by: chat`), or
    None when `image_url` is not one — an upload of yours, a stale link.

    Called from `post_message` for every line with a picture, which is every
    way one reaches the chat. Never raises: the line is going to the screen
    regardless, and a shelf that cannot be written to costs her list a stale
    entry, not you the message.
    """
    if not isinstance(image_url, str) or not image_url.startswith("/selfies/"):
        return None
    name = image_url.rsplit("/", 1)[-1]
    try:
        resolve(directory, name)
        row = {"image": name, "by": "chat", "at": _utc_now(now)}
        jsonl_append(Path(directory) / SEEN, row)
    except (UnknownShot, OSError):
        return None
    return row
