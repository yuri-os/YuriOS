"""The decisions and Context runs behind one stored goal (SPEC §24.4)."""
from __future__ import annotations

from collections import Counter
from pathlib import Path
from typing import Iterator

from yurios.mind.goals import FILED_BY, OPEN_STATES, PARENTED
from yurios.mind.hands import HANDS, TELL, parse_intent, telling_text
from yurios.mind.util import jsonl_reverse

from . import debug
from .debug_graph import parse_goal, when


def _retained(record, name: str) -> Iterator[dict]:
    for path in debug.generations(debug.source(record, name)):
        yield from jsonl_reverse(path)


def _goal_ticks(record, goals: dict, owners: set[str]) -> dict[str, dict]:
    # Old reach-outs put the full goal title in the gate decision and only
    # its first 50 characters in DECIDE. Never join on a prefix or a shared title.
    counts = Counter(g["text"] for g in goals.values())
    titles = {goals[i]["text"]: i for i in owners if counts[goals[i]["text"]] == 1}
    ticks: dict[str, dict] = {}
    for row in _retained(record, "ticks"):
        tid = row.get("tick_id")
        if not tid or tid in ticks:
            continue
        acted = row.get("acted") or {}
        gate = row.get("interrupt") or {}
        owner = acted.get("goal")
        inferred = not owner
        if not owner:
            intention = (row.get("decided") or {}).get("intention") or ""
            kind, _, subject = intention.partition(":")
            if kind in ("goal", "tool_step"):
                title = gate.get("goal") or subject
                # A 50-character intention could be a longer goal's prefix.
                if gate.get("goal") or len(subject) < 50:
                    owner = titles.get(title)
        if owner in owners:
            ticks[tid] = {"id": tid, "owner": owner, "ts": row.get("ts"),
                          "result": acted.get("result"), "outcome": gate.get("outcome"),
                          "inferred": inferred,
                          "told": acted.get("tool") == TELL and acted.get("verdict") == "ok"}
    return ticks


def _legacy_message(row: dict, tick: dict, goal: dict) -> bool:
    """Match an executed tell from the parent to this child's filing or revision."""
    called = when(row.get("ts"))
    created = when(goal["created"])
    ended = when(tick["ts"])
    if called is None or created is None or ended is None:
        return False
    closed = when(goal["meta"].get("closed"))
    filed = called <= created <= ended
    revised = created <= called and (called <= closed if closed is not None else goal["state"] in OPEN_STATES)
    if not (filed or revised) or row.get("kind") != "goal_work":
        return False
    intent = parse_intent(row.get("completion") or "", allowed=(*HANDS, TELL))
    return intent.tool == TELL and not intent.fumbled and telling_text(intent.args) == goal["meta"]["say"]


def goal_record(record, goal_id: str) -> dict | None:
    goals = {g["id"]: g for g in debug.goals(record)["items"]}
    goal = goals.get(goal_id)
    if goal is None:
        return None
    provenance = goal["provenance"]
    parent_id = provenance.partition(":")[2] if provenance.startswith(PARENTED) else ""
    parent = goals.get(parent_id) if parent_id != goal_id else None
    owners = {goal_id, parent_id} if parent else {goal_id}
    ticks = _goal_ticks(record, goals, owners)

    meta = goal["meta"]
    source_id = meta.get("source_prompt_id")
    # The work in scope when it was filed (SPEC §24.4): a tick or a turn, by
    # its corr_id. Goals filed before the stamp existed have none.
    filing = meta.get(FILED_BY) if isinstance(meta.get(FILED_BY), dict) else None
    filing_corr = (filing or {}).get("corr_id")
    filing_ids: set[str] = set()
    legacy = "source_prompt_id" not in meta and provenance.startswith("told:") and meta.get("say")
    created = when(goal.get("created"))
    writer = None
    candidates = []
    calls: dict[str, dict] = {}
    for row in _retained(record, "prompts"):
        pid = row.get("id")
        if not pid or pid in calls:
            continue
        tick = ticks.get(row.get("tick_id") or "")
        owner = row.get("goal_id") or (tick and tick["owner"])
        filed_here = bool(filing_corr) and row.get("corr_id") == filing_corr
        if owner not in owners and pid != source_id and not filed_here:
            continue
        call = {k: row.get(k) for k in ("id", "kind", "model", "ts", "tick_id")}
        call.update(owner=owner, at=when(row.get("at") or row.get("ts")),
                    step=tick["result"] if tick else None,
                    inferred=bool(not row.get("goal_id") and tick and tick["inferred"]))
        calls[pid] = call
        if filed_here:
            filing_ids.add(pid)
        if pid == source_id:
            writer = call
        elif legacy and tick and tick["told"] and owner == parent_id and _legacy_message(row, tick, goal):
            candidates.append(call)
    if len(candidates) == 1:
        writer = candidates[0]

    # A sibling can be filed later by this same parent. Its writing calls
    # belong on that sibling's record, not in the lead-up to this one.
    cutoff = writer["at"] if writer else created
    ordered = sorted(calls.values(), key=lambda c: (c["at"] or 0, c["id"]))
    parent_calls = [c for c in ordered if c is not writer and parent and c["owner"] == parent_id
                    and c["at"] is not None and cutoff is not None and c["at"] <= cutoff]
    decisions = sorted((t for t in ticks.values() if t["owner"] == goal_id),
                       key=lambda t: (when(t["ts"]) or 0, t["id"]))
    desk = parse_goal(goal, Path(record.paths.vault))["desk"]
    # The whole tick or turn, not only what came before the filing: a chat
    # turn's prompt row is written when the turn commits, after the tool call
    # inside it filed the goal. What another panel already shows stays there.
    shown = {c["id"] for c in parent_calls} | ({writer["id"]} if writer else set())
    keep = filing_ids - shown
    filed = {**filing, "calls": [c for c in ordered if c["id"] in keep]} if filing else None
    return {"goal": goal, "desk": desk or None,
            "writer": writer, "writer_inferred": bool(writer and not source_id),
            "filed": filed,
            "parent": {"id": parent_id, "text": parent["text"]} if parent else None,
            "parent_calls": parent_calls, "decisions": decisions,
            "calls": [c for c in ordered if c is not writer and c["owner"] == goal_id]}
