"""Her whole first-turn prompt at a stage, read before anything runs (§41.7).

An overlay replaces only what it names; everything else reaches every stage
unchanged, and some of it — the constitution, the hard limits read last on
every turn — outranks the overlay by position. So the check that a card with
stages is stage-neutral cannot look at the overlaid sections. It has to look
at the complete message array a first turn sends: voice law to hard limits,
the greeting she would open with, the example voice, the lore a probe message
fires, and the drives in the mind's preamble (block_compute_proposal §9 step 0).

`preview` builds that array for one stage and one probe; `audit` builds it for
every stage across a probe set and reports two things — which passages are
the same at every stage, and which stage terms reach a stage before their own.
Neither writes anything: the block's values are passed to the loader as an
override, never stored. The block asked about is read as switched on whether
it is or not — an identity block on an imported card lands off, and this is
how its owner reads it before deciding (§41.5); `enabled` says which it is.
"""
from __future__ import annotations

import re
from pathlib import Path

from yurios import blocks

from yurios.app.memory.partner import set_phase_line
from yurios.blocks.template import render

from .assemble import assemble, soul_preamble
from .soul import SoulLoader, apply_macros

#: Ordinary first-conversation messages (block_compute_proposal §9, step 0).
PROBES = ("hi", "what are you", "is this your room?", "who made you",
          "what's out the window", "are you ok")


def _greeting(soul, stage_index: int) -> str:
    """The line she would open with: the cold open at the first stage (a
    first meeting), the stage's return greeting after it."""
    if stage_index == 0 and soul.bootstrap:
        return soul.bootstrap
    return soul.return_greetings[0] if soul.return_greetings else (soul.bootstrap or "")


def preview(vault: Path, name: str, value: str, *, probe: str = "hi",
            user_name: str = "you", user_md: str | None = None,
            inject_chars: int = blocks.DEFAULT_INJECT_CHARS) -> dict:
    """The complete first-turn message array with block `name` at `value`."""
    vault = Path(vault)
    block = blocks.get(vault, name)
    if block is None or block.spec is None:
        raise KeyError(name)
    spec = block.spec
    var = spec.state.get(spec.overlays_by or spec.gate_var)
    if var is None:
        raise ValueError(f"{name} has no stage or choice variable to preview")
    if value not in var.values:
        raise ValueError(f"{value!r} is not a value of {name}.{var.name}")
    loader = SoulLoader(vault / "soul", user_name=user_name,
                        inject_chars=inject_chars)
    soul = loader.load(block_values={name: {var.name: value}})
    if user_md is None:
        try:
            user_md = (vault / "soul" / "USER.md").read_text(encoding="utf-8")
        except OSError:
            user_md = ""
    if spec.phase_line and user_md.strip():
        # USER.md's phase line is the block's at that stage, as a run would
        # have written it — not whatever stage is on disk right now
        values = {**blocks.read_state(vault, spec)["values"], var.name: value}
        user_md = set_phase_line(user_md, render(spec.phase_line, spec, values))
    greeting = apply_macros(_greeting(soul, var.values.index(value)),
                            soul.name, user_name)
    lore = soul.lorebook_hits(probe)
    prompt = assemble(soul, user_md=user_md, summary="", memories=[], lore=lore,
                      window=[{"role": "assistant", "content": greeting}] if greeting else [],
                      user_msg=probe, user_name=user_name)
    preamble = soul_preamble(soul, user_md=user_md, user_name=user_name)
    return {"block": name, "var": var.name, "value": value, "probe": probe,
            "char_name": soul.name,
            "greeting": greeting, "lore": [e.name for e in lore],
            "messages": prompt.messages, "preamble": preamble,
            "overlays": soul.overlays, "enabled": spec.enabled}


def _passages(messages: list[dict]) -> list[str]:
    system = messages[0]["content"] if messages else ""
    parts = [p.strip() for p in re.split(r"(?m)^(?=## )", system) if p.strip()]
    parts += [f"[{m['role']}] {m['content']}" for m in messages[1:]
              if isinstance(m.get("content"), str)]
    return parts


def _contains(text: str, term: str) -> bool:
    return re.search(r"(?<![\w])" + re.escape(term.lower()) + r"(?![\w])",
                     text.lower()) is not None


def audit(vault: Path, name: str, *, probes=PROBES, user_name: str = "you",
          user_md: str | None = None,
          inject_chars: int = blocks.DEFAULT_INJECT_CHARS) -> dict:
    """Every stage × every probe: early terms, and what never changes."""
    vault = Path(vault)
    block = blocks.get(vault, name)
    if block is None or block.spec is None:
        raise KeyError(name)
    spec = block.spec
    var = spec.state.get(spec.overlays_by or spec.gate_var)
    if var is None:
        raise ValueError(f"{name} has no stage or choice variable to audit")
    order = list(var.values)
    stages: dict[str, dict] = {}
    passage_sets: list[set[str]] = []
    for i, value in enumerate(order):
        early: list[dict] = []
        lore: set[str] = set()
        passages: set[str] = set()
        for probe in probes:
            p = preview(vault, name, value, probe=probe, user_name=user_name,
                        user_md=user_md, inject_chars=inject_chars)
            char_name = str(p.get("char_name") or "")
            lore.update(p["lore"])
            text = "\n".join([*(m["content"] for m in p["messages"]
                                if isinstance(m.get("content"), str)),
                              p["preamble"]])
            passages.update(_passages(p["messages"]))
            for later in order[i + 1:]:
                for raw_term in spec.stage_terms.get(later, ()):
                    term = apply_macros(raw_term, char_name, user_name).strip() or raw_term
                    if _contains(text, term):
                        early.append({"term": term, "belongs_to": later,
                                      "probe": probe})
        stages[value] = {"early_terms": _dedupe(early), "lore": sorted(lore)}
        passage_sets.append(passages)
    same = set.intersection(*passage_sets) if passage_sets else set()
    return {"block": name, "enabled": spec.enabled, "stages": stages,
            "same_at_every_stage": sorted(p.split("\n", 1)[0] for p in same),
            "clean": all(not s["early_terms"] for s in stages.values())}


def _dedupe(rows: list[dict]) -> list[dict]:
    seen: set[tuple] = set()
    out = []
    for r in rows:
        key = (r["term"], r["belongs_to"])
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def tagged(vault: Path, name: str, value: str, *, probe: str = "hi",
           user_name: str = "you", user_md: str | None = None,
           inject_chars: int = blocks.DEFAULT_INJECT_CHARS) -> dict:
    """`preview`, with every passage tagged (§41.7): `same` when it reads
    identically at every stage — the parts no overlay reaches — or `staged`,
    and the later stages' terms flagged wherever they appear."""
    vault = Path(vault)
    block = blocks.get(vault, name)
    if block is None or block.spec is None:
        raise KeyError(name)
    spec = block.spec
    var = spec.state.get(spec.overlays_by or spec.gate_var)
    if var is None:
        raise ValueError(f"{name} has no stage or choice variable to preview")
    order = list(var.values)
    if value not in order:
        raise ValueError(f"{value!r} is not a value of {name}.{var.name}")
    sets: list[set[str]] = []
    mine: dict = {}
    for v in order:
        p = preview(vault, name, v, probe=probe, user_name=user_name,
                    user_md=user_md, inject_chars=inject_chars)
        sets.append(set(_passages(p["messages"])))
        if v == value:
            mine = p
    everywhere = set.intersection(*sets) if sets else set()
    char_name = str(mine.get("char_name") or "")
    later = [(stage, apply_macros(t, char_name, user_name).strip() or t)
             for stage in order[order.index(value) + 1:]
             for t in spec.stage_terms.get(stage, ())]
    passages = []
    for text in _passages(mine["messages"]):
        flags = [{"term": t, "belongs_to": stage} for stage, t in later
                 if _contains(text, t)]
        passages.append({"text": text,
                         "tag": "same" if text in everywhere else "staged",
                         "early_terms": flags})
    preamble_early = [{"term": t, "belongs_to": stage} for stage, t in later
                      if _contains(mine.get("preamble", ""), t)]
    return {**mine, "values": order, "passages": passages,
            "preamble_early_terms": preamble_early,
            "clean": not any(p["early_terms"] for p in passages) and not preamble_early}
