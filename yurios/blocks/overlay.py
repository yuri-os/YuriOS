"""Overlays in the soul reader (SPEC §41.4).

PERSONA.md stays the base — the character with no history — and a block's
current value selects authored replacement text for named sections and keys.
The substitution happens *inside* the reader `SoulLoader` resolves `soul.yaml`
through, so the turn, the greeting, every mind prompt and the studio preview
get the staged persona from one code path: a mind prompt carrying a different
self from the chat is the failure §22.4 exists to stop.

Card export reads the soul with a plain `SoulReader` and never sees an overlay,
which is what keeps "a card starts the relationship at zero" true (§28.1).
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from yurios.characters.soulfiles import SoulReader

from .spec import Overlay


@dataclass
class Active:
    block: str
    value: str
    overlay: Overlay
    priority: float
    mode: str = "replace"


class OverlaySet:
    """The overlays in force, lowest priority first so the highest wins a tie."""

    def __init__(self, active: list[Active] | None = None):
        self.active = sorted(active or [], key=lambda a: (a.priority, a.block))

    def __bool__(self) -> bool:
        return bool(self.active)

    def merge_front(self, fname: str, front: dict, *, target_of) -> dict:
        out = dict(front or {})
        for a in self.active:
            if target_of(a.block) == fname:
                out.update(a.overlay.front)
        return out

    def merge_sections(self, fname: str, sections: dict[str, str]) -> dict[str, str]:
        out = dict(sections)
        for a in self.active:
            mine = [(h, t) for (f, h), t in a.overlay.sections.items() if f == fname]
            if not mine:
                continue
            if a.mode == "append":
                # Additive overlay (§41.4): layer on top of the character's
                # authored sections without replacing them or wiping EXAMPLES.md.
                for heading, text in mine:
                    existing = out.get(heading, "").strip()
                    out[heading] = f"{existing}\n\n{text.strip()}" if existing else text
                continue
            if fname == "EXAMPLES.md" and any(
                h.lower().startswith("example") for h, _ in mine
            ):
                # Example voice is replaced whole by whichever overlay wins: a
                # stranger's exchanges (or a lower-priority overlay's) beside
                # the active one teach the model an average of the two.
                out = {h: t for h, t in out.items()
                       if not h.lower().startswith("example")}
            for heading, text in mine:
                out[heading] = text
        return out

    def provenance(self) -> dict[tuple[str, str], str]:
        """(file, heading) → "block:value", for the preview's tags."""
        out: dict[tuple[str, str], str] = {}
        for a in self.active:
            for key in a.overlay.sections:
                out[key] = f"{a.block}:{a.value}"
        return out

    def keys(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for a in self.active:
            for k in a.overlay.front:
                out[k] = f"{a.block}:{a.value}"
        return out


class OverlayReader(SoulReader):
    """A `SoulReader` that resolves through the overlays in force."""

    def __init__(self, folder: Path, overlays: OverlaySet, *,
                 targets: dict[str, str] | None = None,
                 forbidden: frozenset[str] = frozenset()):
        super().__init__(folder, forbidden=forbidden)
        self.overlays = overlays
        self._targets = dict(targets or {})

    def _load(self, fname: str) -> None:
        if fname in self._front:
            return
        super()._load(fname)
        self._front[fname] = self.overlays.merge_front(
            fname, self._front[fname],
            target_of=lambda block: self._targets.get(block, "PERSONA.md"))
        self._sections[fname] = self.overlays.merge_sections(
            fname, self._sections[fname])
