"""One page of what is happening with her (SPEC §24.5).

`debug.py` reads one log at a time and `debug_graph.py` joins them all; both
answer somebody who already knows what they are looking for. This is the page
before that: what she is doing now, what is waiting on you, what her day held,
and which of the detailed views to open next.

Nothing here is a second reader. The counts, the acts and the ribbon are taken
from the joined graph the other views draw, so the overview and the Timeline
behind it cannot disagree, and everything else comes off the same state files
she reads. It adds no fact of its own: a stretch with no record in it is
reported as one with no heartbeat, never as rest.

It works with her stopped. What only a running mind knows (when the next tick
is, the live context meter) stays on the runtime's own surface.
"""
from __future__ import annotations

import datetime as dt
import re
from pathlib import Path
from typing import Any, Iterable

from yurios import blocks
from yurios.mind.util import day_of, read_json

from . import debug, debug_graph

Event = dict[str, Any]

#: The ranges the page offers, and how wide a column each is drawn with. All of
#: them fit the graph's own default week, which is what lets the two share it.
RANGES: dict[int, int] = {24: 3600, 72: 3 * 3600, 168: 6 * 3600}
GRAPH_DAYS = 7.0
#: With no record of any kind for this long (or three of her own heartbeats,
#: when her cadence is slower than that) the ribbon says so.
SILENT_S = 3600.0
#: Two messages further apart than this are two conversations.
TALK_GAP_S = 1800.0
#: Unprompted messages in a row, with no word back, before the page remarks on it.
UNANSWERED = 5
FEED_LIMIT = 14
OPEN_STATES = ("pending", "active", "waiting")

COUNTS = ("heard", "replied", "first", "decisions", "rest", "models", "hands",
          "photos")

#: What a tick was, by the first half of its intention. Anything not here is
#: her own upkeep: real, but not something she did.
ACT_KIND = {"tool_step": "goal", "muse": "free", "dream": "dream",
            "block": "block", "self_talk": "murmur"}


def day(record, *, hours: int, now: float, running: bool, settings: dict,
        caps: dict[str, int], capped: bool = True) -> dict:
    """The digest, for one of `RANGES`. Reads git and every log through the
    graph, so the host route calls it on a worker thread."""
    vault = Path(record.paths.vault)
    graph = debug_graph.graph(record, days=GRAPH_DAYS, **settings)
    step = RANGES[hours]
    since = first_edge(now - hours * 3600, step)
    events = [e for e in graph["events"] if e.get("t") is not None]
    inside = [e for e in events if since <= e["t"] <= now]
    activity = read_json(vault / "state" / "activity.json", {}) or {}
    engine = read_json(vault / "state" / "engine.json", {}) or {}
    goals = debug.goals(record)["items"]
    columns = buckets(inside, graph["rest_density"], since, now, step)
    rows = block_rows(vault, now)
    feed, upkeep = acts(inside, {row["name"]: row["title"] for row in rows})
    return {
        "name": settings["char_name"], "user": settings["user_name"],
        "hours": hours, "since": since, "until": now, "bucket_s": step,
        "running": running,
        "state": {"state": activity.get("state"),
                  "cadence_s": activity.get("cadence_s"),
                  "last_user_msg": activity.get("last_user_msg"),
                  "last_tick": engine.get("last_tick_ts"),
                  **entered(graph["activity"], activity.get("state"))},
        "ribbon": ribbon(graph, activity, since, now, running),
        "buckets": columns,
        "totals": {k: sum(c[k] for c in columns) for k in COUNTS},
        "said": last_said(events),
        "acts": feed, "upkeep": upkeep,
        "weighing": weighing(record, settings["act_threshold"]),
        "goals": open_goals(goals),
        "spend": spend(inside),
        "limits": limits(record, engine, caps, now, capped),
        "blocks": rows,
        "attention": attention(vault, inside, goals, rows),
    }


# --- the time axis ------------------------------------------------------------

def first_edge(t: float, step: int) -> float:
    """The first column edge at or after `t`, on the house's own clock: a day in
    six-hour columns breaks at midnight here, not at midnight in Greenwich."""
    at = dt.datetime.fromtimestamp(t)
    midnight = at.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    return midnight + -(-(t - midnight) // step) * step


def buckets(events: Iterable[Event], rest: list[dict], since: float, now: float,
            step: int) -> list[dict]:
    columns = [{"t": since + i * step, **dict.fromkeys(COUNTS, 0)}
               for i in range(int((now - since) // step) + 1)]

    def bump(t: float, name: str, n: int = 1) -> None:
        i = int((t - since) // step)
        if 0 <= i < len(columns):
            columns[i][name] += n

    for ev in events:
        kind = ev["kind"]
        if kind == "chat":
            bump(ev["t"], "heard" if ev.get("role") == "user"
                 else "first" if ev.get("proactive") else "replied")
        elif kind in _COUNTED:
            bump(ev["t"], _COUNTED[kind])
    for row in rest:
        bump(row["t"], "rest", row["n"])
    return columns


_COUNTED = {"tick": "decisions", "prompt": "models", "tool": "hands", "selfie": "photos"}


def entered(rows: list[dict], state: str | None) -> dict:
    """When she came into the state she is in, and what moved her there."""
    last = rows[-1] if rows else None
    if last is None or last.get("to") != state:
        return {"since": None, "reason": ""}
    return {"since": last["t"], "reason": last.get("reason") or ""}


def ribbon(graph: dict, activity: dict, since: float, now: float,
           running: bool) -> list[dict]:
    """Her state across the window, with the stretches nobody was home cut out.

    A process that is killed writes no transition, so the activity log alone
    would draw a night with the machine off as a night spent DORMANT."""
    rows = sorted((r for r in graph["activity"] if r.get("t") is not None),
                  key=lambda r: r["t"])
    proof = sorted({*(e["t"] for e in graph["events"] if e.get("t") is not None),
                    *(r["t"] for r in rows),
                    *(t for d in graph["rest_density"]
                      for t in (d.get("first_t"), d.get("last_t")) if t is not None)})
    if not proof:
        return []
    slowest = max((float(r.get("cadence_s") or 0) for r in rows), default=0.0)
    silent = max(SILENT_S, 3 * slowest)

    edges = [min(since, proof[0]), *proof, now]
    gaps = [(a, b) for a, b in zip(edges, edges[1:])
            if b - a > silent and b > since]
    if not running and (not gaps or gaps[-1][1] < now):
        gaps.append((proof[-1], now))              # stopped is stopped, however recently

    before = [r for r in rows if r["t"] <= since]
    later = [r for r in rows if r["t"] > since]
    state = (before[-1].get("to") if before else later[0].get("from") if later
             else None) or activity.get("state") or "?"
    spans: list[dict] = []
    at = since
    for row in [*later, None]:
        end = row["t"] if row else now
        cursor = at
        for a, b in gaps:
            a, b = max(a, cursor), min(b, end)
            if a >= b:
                continue
            _push(spans, cursor, a, state)
            _push(spans, a, b, "OFF")
            cursor = b
        _push(spans, cursor, end, state)
        if row:
            at, state = end, row.get("to") or state
    return spans


def _push(spans: list[dict], start: float, end: float, state: str) -> None:
    if end <= start:
        return
    if spans and spans[-1]["state"] == state and spans[-1]["to"] == start:
        spans[-1]["to"] = end
    else:
        spans.append({"from": start, "to": end, "state": state})


# --- what she did ---------------------------------------------------------------

_VOLATILE = re.compile(r"\bg-[0-9a-f]+\b|\d+")


def act_kind(ev: Event) -> str:
    """The group a decision belongs under, or "" for upkeep."""
    acted = ev["detail"]["acted"]
    if ev["bucket"] == "goal":
        return "reach" if acted.get("what") == "chat" else "quiet"
    return ACT_KIND.get(ev["bucket"], "")


def acts(events: list[Event], titles: dict[str, str]) -> tuple[list[dict], int]:
    """Newest first, with repeats folded: the same act done fifty times is one
    row that says fifty, not fifty rows that push the rest of her day off."""
    groups: dict[tuple, dict] = {}
    upkeep = 0
    for ev in sorted((e for e in events if e["kind"] == "tick"),
                     key=lambda e: e["t"], reverse=True):
        failed = ev["detail"]["acted"].get("what") == "error"
        kind = act_kind(ev)
        # a tick that gave way to the conversation did nothing (mind/loop.py)
        gave_way = str(ev["detail"]["acted"].get("result") or "").startswith("yielded:")
        if gave_way or not (kind or failed):
            upkeep += 1
            continue
        subject = debug_graph.intention_subject(ev["detail"]["intention"])
        subject = titles.get(subject, subject) if kind == "block" else subject
        said = ev["summary"]
        key = (kind, failed, subject if kind in ("goal", "block") else "",
               "" if kind == "goal" else _VOLATILE.sub("#", said).split(" (")[0][:48])
        group = groups.get(key)
        if group is None:
            groups[key] = {"id": ev["id"], "kind": kind or "upkeep", "t": ev["t"],
                           "first_t": ev["t"], "count": 1, "failed": failed,
                           "title": subject if kind in ("goal", "block") and subject else said,
                           "text": said if kind in ("goal", "block") and subject else "",
                           "why": ev["detail"].get("why") or ""}
        else:
            group["count"] += 1
            group["first_t"] = ev["t"]
    rows = [*groups.values(), *talks(events)]
    rows.sort(key=lambda r: r["t"], reverse=True)
    return rows[:FEED_LIMIT], upkeep


def talks(events: list[Event]) -> list[dict]:
    """Each conversation you started, as one row carrying your last line of it."""
    out: list[dict] = []
    for ev in sorted((e for e in events if e["kind"] == "chat" and e.get("role") == "user"),
                     key=lambda e: e["t"]):
        if out and ev["t"] - out[-1]["t"] <= TALK_GAP_S:
            out[-1].update(id=ev["id"], t=ev["t"], text=ev["summary"],
                           count=out[-1]["count"] + 1)
        else:
            out.append({"id": ev["id"], "kind": "talk", "t": ev["t"], "first_t": ev["t"],
                        "count": 1, "failed": False, "title": "Talked with you",
                        "text": ev["summary"], "why": ""})
    return out


def last_said(events: list[Event]) -> dict:
    """The last line from each side of the conversation."""
    out: dict[str, dict | None] = {"you": None, "her": None}
    for ev in reversed(events):
        if ev["kind"] != "chat":
            continue
        side = "you" if ev.get("role") == "user" else "her"
        if out[side] is None:
            out[side] = {"id": ev["id"], "t": ev["t"], "text": ev["summary"],
                         "proactive": bool(ev.get("proactive"))}
        if all(out.values()):
            break
    return out


def weighing(record, act_threshold: float) -> dict | None:
    """What APPRAISE scored on her latest tick, against the gate she uses."""
    rows = debug.ticks(record, limit=1)["items"]
    event = debug_graph.tick_event(rows[0], {}, {}, include_rest=True) if rows else None
    if event is None:
        return None
    detail = event["detail"]
    return {"id": event["id"], "t": event["t"], "gate": act_threshold,
            "chose": detail["intention"],
            "items": [a for a in detail["appraised"] if a["score"] is not None][:5]}


def open_goals(goals: list[dict]) -> list[dict]:
    out = []
    for goal in goals:
        if goal.get("state") not in OPEN_STATES:
            continue
        meta = goal.get("meta") or {}
        dispatched = meta.get("dispatched")
        out.append({"id": goal["id"], "title": goal["text"], "kind": goal["kind"],
                    "state": goal["state"], "due": goal.get("due") or "",
                    "from": goal.get("provenance") or "", "steps": meta.get("steps") or 0,
                    "waiting_on": (dispatched.get("tool") or "")
                    if goal["state"] == "waiting" and isinstance(dispatched, dict) else ""})
    return sorted(out, key=lambda g: g["due"] or "9999")


# --- what it cost, and against which limits ---------------------------------------

def spend(events: list[Event]) -> list[dict]:
    kinds: dict[str, dict] = {}
    for ev in events:
        if ev["kind"] != "prompt":
            continue
        row = kinds.setdefault(ev.get("prompt_kind") or "?", {"calls": 0, "tokens": 0})
        row["calls"] += 1
        debug.add_cache_counts(row, ev["detail"].get("prompt_cache"))
        row["tokens"] += (ev["detail"].get("tokens_in") or 0) \
            + (ev["detail"].get("tokens_out") or 0)
    return sorted(({"kind": k, **v} for k, v in kinds.items()),
                  key=lambda r: (-r["tokens"], -r["calls"]))


def limits(record, engine: dict, caps: dict[str, int], now: float,
           capped: bool = True) -> dict:
    """Today's three allowances. Each ledger is stamped with the day it counts
    and rolled only by its next use, so yesterday's figure is today's zero.

    `capped` is whether the token cap applies to the models she runs on; what a
    model on this machine answered is `local`, and never counts against it."""
    today = day_of(now)
    ledger = debug.budget(record)

    def used(row: Any, field: str) -> int:
        fresh = isinstance(row, dict) and row.get("date") == today
        return int(row.get(field) or 0) if fresh else 0

    return {
        "reach_outs": {"used": used(engine.get("interrupts"), "count"),
                       "cap": caps["reach_outs"]},
        "hands": {"used": used(engine.get("hand_spend"), "count"), "cap": caps["hands"]},
        "tokens": {"used": used(ledger, "spent_tokens"), "cap": caps["tokens"],
                   "local": used(ledger, "local_tokens"), "calls": used(ledger, "calls"),
                   "capped": capped},
    }


# --- what is changing her, and what wants you --------------------------------------

def block_rows(vault: Path, now: float) -> list[dict]:
    """Where each block that is switched on has got to (§41)."""
    out = []
    for block in blocks.load(vault):
        spec = block.spec
        if spec is None:
            out.append({"name": block.name, "title": block.name, "value": None, "line": "",
                        "at": None, "result": "", "pending": None,
                        "error": block.error or "this block does not parse"})
            continue
        if not spec.enabled:
            continue
        state = blocks.read_state(vault, spec, now=now)
        var = spec.gate_var or spec.overlays_by or next(iter(spec.state), "")
        value = state["values"].get(var) if var else None
        last = state.get("last") or {}
        out.append({"name": spec.name, "title": spec.title, "value": value,
                    "line": spec.state[var].lines.get(str(value), "") if var in spec.state else "",
                    "at": last.get("at"), "result": last.get("result") or "",
                    "pending": state.get("pending"), "error": ""})
    return out


def attention(vault: Path, events: list[Event], goals: list[dict], rows: list[dict]) -> list[dict]:
    """What a person should look at. `ask` waits on an answer from you; `warn`
    is something in the window that went wrong or ran away, with its count."""
    out: list[dict] = []

    def add(tone: str, title: str, detail: str, href: str) -> None:
        out.append({"tone": tone, "title": title, "detail": debug_graph.clip(detail, 180),
                    "href": href})

    edits = debug.pending_edits(vault)
    if edits:
        add("ask", f"{plural(len(edits), 'edit')} to who she is, waiting for your ruling",
            ", ".join(sorted({str(e.get("surface") or "SOUL") for e in edits
                              if isinstance(e, dict)})), "#/signals")
    for row in rows:
        if row["pending"]:
            add("ask", f"{row['title']}: a new stage is waiting for you",
                f"{row['pending'].get('from')} → {row['pending'].get('to')}", "#/blocks")
        elif row["error"]:
            add("warn", f"{row['title']}: this block cannot run", row["error"], "#/blocks")
    for goal in goals:
        meta = goal.get("meta") or {}
        question = meta.get("question")
        if goal.get("state") in OPEN_STATES and isinstance(question, dict) \
                and not meta.get("answer"):
            add("ask", "She asked you to choose", question.get("text") or goal["text"],
                f"#/goals/detail/{goal['id']}")

    run, longest = 0, 0
    for ev in events:
        if ev["kind"] == "chat":
            if ev.get("role") == "user":
                run = 0
            elif ev.get("proactive"):
                run += 1
                longest = max(longest, run)
    if longest >= UNANSWERED:
        add("warn", f"She wrote {longest} times in a row without an answer",
            f"{run} of them since you last wrote" if run
            else "You have written since", "#/timeline")

    failed = [e for e in events if e["kind"] == "tick"
              and e["detail"]["acted"].get("what") == "error"]
    if failed:
        add("warn", f"{plural(len(failed), 'decision')} could not be carried out",
            f"Latest: {failed[-1]['summary']}", failed[-1]["ref"])
    refused = [e for e in events if e["kind"] == "tool" and e.get("verdict") != "ok"]
    if refused:
        add("warn", f"{plural(len(refused), 'tool call')} failed or refused",
            f"Latest: {refused[-1]['title']}", refused[-1]["ref"])
    held = [e for e in events if e["kind"] == "utility" and e["detail"].get("quarantined")]
    if held:
        add("warn", f"{plural(len(held), 'memory write')} held back",
            "The small model's answer did not pass its checks", "#/economics")
    return out


def plural(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"
