"""One block, described from its files alone (SPEC §41.7).

Every surface that lists blocks — the mind page, the settings tab, the studio,
the inner-life panel — reads this row, so none of them can disagree about
what a block is, what state it holds or why a gate is shut. It needs no mind:
the settings tab works with her stopped, and a stopped character's gates are
still the same arithmetic on the same journal. A running mind adds only what
it alone knows (due now, next run, backoff), in `BlockEngine.status`.
"""
from __future__ import annotations

from pathlib import Path

from . import rules
from . import stats as bstats
from .state import env
from .store import Block, read_notes, read_state

#: Write tiers, in the words the UI uses (§41.5).
_WRITE_WORDS = {"state": "its own state", "notes": "notes", "goals": "goals",
                "skills": "skills", "research": "research",
                "tell": "one line to you", "overlays": "persona overlays",
                "phase": "phase line", "soul_proposals": "soul proposals"}


def writes_words(writes) -> list[str]:
    order = list(_WRITE_WORDS)
    return [_WRITE_WORDS[w] for w in sorted(writes, key=order.index)]


def gates(block: Block, values: dict, stats: dict) -> dict:
    """Each gate's comparisons and what they read, for "why not yet"."""
    spec = block.spec
    if spec is None:
        return {}
    e = env(spec, values, stats)
    out = {}
    for value, expr in spec.gates.items():
        # `holds` is the expression's own answer, never "every part is true":
        # `user.has_name or user.evidence >= 3` is open with one part false.
        try:
            parts = rules.explain(expr, e)
            holds = rules.holds(expr, e)
        except rules.RuleError as err:
            parts = [{"text": expr, "value": None, "ok": False, "error": str(err)}]
            holds = False
        out[value] = {"expr": expr, "parts": parts, "holds": holds}
    return out


def describe(vault: Path, block: Block, now: float) -> dict:
    """The row: spec, state, stats, gates, notes, overlays — never a write."""
    row: dict = {"name": block.name, "ok": block.ok, "error": block.error,
                 "files": sorted(block.files)}
    spec = block.spec
    if spec is None:
        return row
    state = read_state(vault, spec, now=now)
    stats = bstats.compute(vault, now, ledger=state["ledger"],
                           installed_at=state["installed_at"])
    row.update(spec=spec.summary(), enabled=spec.enabled, identity=spec.identity,
               writes_words=writes_words(spec.writes),
               author=state["author"], owner=state["owner"],
               state=state, stats=stats,
               gates=gates(block, state["values"], stats),
               overlays=sorted(block.overlays),
               notes=read_notes(vault, block.name)[-3000:])
    return row


def panel_rows(vault: Path, blocks: list[Block], now: float) -> list[dict]:
    """What the chat's inner-life panel may show (§41.7): a block's stage when
    the block says `visible: panel` *and* the owner switched it on — some
    arcs are better unseen — and every parked stage, which always waits on you."""
    out = []
    for b in blocks:
        spec = b.spec
        if spec is None or not spec.enabled:
            continue
        state = read_state(vault, spec, now=now)
        shown = spec.visible == "panel" and bool(state["owner"].get("panel"))
        var = spec.gate_var or spec.overlays_by
        pending = state.get("pending")
        if not shown and not pending:
            continue
        out.append({"name": spec.name, "title": spec.title,
                    "label": spec.inject.label.capitalize() if spec.inject else spec.title,
                    "value": state["values"].get(var) if (shown and var) else None,
                    "line": (spec.state[var].lines.get(str(state["values"].get(var)), "")
                             if shown and var else ""),
                    "pending": pending})
    return out
