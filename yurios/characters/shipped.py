"""The cards that ship with YuriOS, as the import dialog lists them (SPEC §30.8).

`cards/` at the top of the install holds ordinary card PNGs — the canonical
Yuri, the slow-burn Yuri that carries her arc, anything else the house put
there. The switchboard's import dialog lists them a page at a time, so a fresh
install can start one without first finding the file on disk and dragging it
back into the browser that already lives beside it.

Listing a card is reading it, not trusting it: each one goes through the same
strict parser an upload does (§30.1), and importing one goes through the same
importer, so it arrives under review like any other card (§30.3). A file the
parser refuses is still listed — with its reason, and nothing to import — so a
card dropped in the folder never just fails to appear.

Blocking file reads throughout: call these off the event loop.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .card import CardParseError, card_fields, parse_png_card

#: `cards/` beside `soul-src/`, in the install the server runs from. A wheel
#: install has neither, and the dialog then lists nothing.
CARDS_DIR = Path(__file__).resolve().parents[2] / "cards"

#: One page of the dialog's list; the pager appears only past it.
PAGE_SIZE = 10
#: The most a single request may ask for.
MAX_PAGE = 50
#: A card's notes are shown as a short excerpt, never whole.
NOTE_CHARS = 280
#: Bump when the thumbnail a card makes changes (it was trimmed of its
#: letterbox at 2): the browser keeps one for a day under its URL, so a new
#: kind needs a new URL or nobody sees it until tomorrow.
THUMB_VERSION = 2


def card_files(folder: Path | None = None) -> list[Path]:
    """Every `.png` directly in `folder`, in name order. Never recursive."""
    root = Path(folder or CARDS_DIR)
    try:
        found = [p for p in root.iterdir()
                 if p.suffix.lower() == ".png" and p.is_file() and not p.name.startswith(".")]
    except OSError:
        return []
    return sorted(found, key=lambda p: (p.name.casefold(), p.name))


def card_path(name: str, folder: Path | None = None) -> Path | None:
    """The shipped card called `name`, or None — only ever a file the listing names.

    Matched against the listing rather than joined onto the folder, so no name
    a client sends can reach a file outside it.
    """
    for path in card_files(folder):
        if path.name == name:
            return path
    return None


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def _excerpt(text: str, limit: int = NOTE_CHARS) -> str:
    flat = re.sub(r"\s+", " ", text).strip()
    if len(flat) <= limit:
        return flat
    cut = flat[:limit].rsplit(" ", 1)[0].rstrip(" ,;:—-")
    return f"{cut}…"


def describe(path: Path) -> dict[str, Any]:
    """What the dialog shows for one card: who she is, and what she carries."""
    row: dict[str, Any] = {"file": path.name, "name": path.stem, "thumb_v": ""}
    try:
        # the thumbnail URL's `?v=`: a replaced file or a new kind of thumbnail
        # is a new URL. A string, since nanoseconds overflow a JS number.
        row["thumb_v"] = f"{path.stat().st_mtime_ns}.{THUMB_VERSION}"
        parsed = parse_png_card(path)
    except (CardParseError, OSError) as exc:
        row["error"] = str(exc) or "not a character card"
        return row
    fields = card_fields(parsed.data)
    extensions = fields.get("extensions")
    yurios = extensions.get("yurios") if isinstance(extensions, Mapping) else None
    blocks = yurios.get("blocks") if isinstance(yurios, Mapping) else None
    tags = fields.get("tags")
    row.update({
        "name": _text(fields.get("name")) or path.stem,
        "creator": _text(fields.get("creator")),
        "version": _text(fields.get("character_version")),
        "tags": [t.strip() for t in tags if isinstance(t, str) and t.strip()]
                if isinstance(tags, list) else [],
        "note": _excerpt(_text(fields.get("creator_notes"))),
        # the arcs she brings (§41.8) — the thing two cards of one name differ by
        "blocks": sorted(str(name) for name in blocks) if isinstance(blocks, Mapping) else [],
    })
    if not _text(fields.get("name")):
        # the importer refuses a card with no name; say so before the click does
        row["error"] = "card has no character name"
    return row


def page(offset: int = 0, limit: int = PAGE_SIZE,
         folder: Path | None = None) -> dict[str, Any]:
    """One page of the shipped cards, with the total the pager needs.

    Only the page's own cards are parsed: the total is a directory listing, so
    a folder of hundreds costs what ten do.
    """
    files = card_files(folder)
    limit = max(1, min(int(limit), MAX_PAGE))
    offset = max(0, int(offset))
    return {"cards": [describe(path) for path in files[offset:offset + limit]],
            "total": len(files), "offset": offset, "limit": limit}
