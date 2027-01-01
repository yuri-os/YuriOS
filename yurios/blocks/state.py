"""A block's state, and the guards between a model's answer and it (SPEC §41.3).

The model judges; the code keeps the books (§41, D1). An evaluation answers
with a *patch* — `{"stage": "friend", "trust": 48, "needs": [...],
"evidence": ["…"], "note": "…"}` — and nothing in it is written until it has
passed, in order:

    1 schema    a value outside the variable's declared type is dropped
    2 step      a stage moves at most `step`, a meter at most ±step
    3 regress   a lower stage is refused unless `regress: true`
    4 gates     each stage on the way up must satisfy its gate expression
    5 evidence  a stage move or a newly met flag needs a quote that is
                really in the material the run was shown
    6 approve   a stage listed under `approve:` is parked for you — going
                back to it as well as up

Every guard records a verdict, kept with the run, because "why won't she warm
up?" has no answer otherwise. Pure functions over dicts: the files are read and
written by the caller (`yurios.blocks.store`), the clock is passed in.
"""
from __future__ import annotations

import json
import math
import re
import secrets
from dataclasses import dataclass, field
from typing import Any

from yurios.kernel.modeljson import closed

from . import rules
from .spec import BlockSpec, Var

HISTORY_MAX = 60
AUTHORS = ("house", "card", "you", "her")
NOTE_MAX = 1200
TELL_MAX = 400
GOAL_MAX = 200
#: A quote shorter than this proves nothing — "ok" is in every journal.
EVIDENCE_MIN = 8


@dataclass
class Verdict:
    step: str
    ok: bool
    text: str

    def as_dict(self) -> dict:
        return {"step": self.step, "ok": self.ok, "text": self.text}


@dataclass
class Judgement:
    wanted: dict
    values: dict
    verdicts: list[Verdict] = field(default_factory=list)
    moves: list[dict] = field(default_factory=list)
    pending: dict | None = None
    evidence: list[str] = field(default_factory=list)
    note: str = ""
    extras: dict = field(default_factory=dict)

    @property
    def changed(self) -> bool:
        return bool(self.moves or self.pending or self.note or self.extras)

    def as_dict(self) -> dict:
        return {"wanted": self.wanted, "values": self.values,
                "verdicts": [v.as_dict() for v in self.verdicts],
                "moves": self.moves, "pending": self.pending,
                "evidence": self.evidence, "note": self.note,
                "extras": self.extras}


# ------------------------------------------------------------------ values


def initial_values(spec: BlockSpec) -> dict:
    return {name: (list(v.start) if isinstance(v.start, list) else v.start)
            for name, v in spec.state.items()}


def _coerce(var: Var, value: Any) -> tuple[bool, Any]:
    """(ok, value) — `value` as `var`'s type, or not ok."""
    if var.type in ("stage", "choice"):
        s = str(value).strip() if isinstance(value, (str, int, float)) else None
        return (s in var.values, s)
    if var.type == "meter":
        if isinstance(value, bool):
            return False, None
        try:
            n = float(value)
        except (TypeError, ValueError):
            return False, None
        if not math.isfinite(n):
            return False, None
        n = min(var.max, max(var.min, n))
        return True, int(n) if n == int(n) else round(n, 2)
    if var.type == "flags":
        if isinstance(value, str):
            value = [value]
        if not isinstance(value, (list, tuple)):
            return False, None
        return True, [x for x in var.values if x in {str(v) for v in value}]
    if var.type == "text":
        if not isinstance(value, (str, int, float)) or isinstance(value, bool):
            return False, None
        return True, str(value).strip()[:var.max_chars]
    return False, None


def normalise(spec: BlockSpec, values: dict | None) -> dict:
    """Stored values fitted to the block as it is *now* — a file edited since
    the state was written must not crash a turn or keep a value it no longer
    has (a renamed stage falls back to its start)."""
    out = initial_values(spec)
    for name, var in spec.state.items():
        if isinstance(values, dict) and name in values:
            ok, value = _coerce(var, values[name])
            if ok:
                out[name] = value
    return out


def new_state(spec: BlockSpec, *, author: str, now: float) -> dict:
    return {"version": 1, "author": author if author in AUTHORS else "you",
            "installed_at": now, "values": initial_values(spec),
            "ledger": {}, "history": [], "pending": None, "last": None,
            "owner": {"auto_apply": False, "panel": False}}


def fit(spec: BlockSpec, state: dict | None, *, now: float,
        author: str = "you") -> dict:
    """A loaded state file made whole: every key present, values normalised."""
    base = new_state(spec, author=author, now=now)
    if not isinstance(state, dict):
        return base
    for key in ("version", "author", "installed_at", "ledger", "history",
                "pending", "last", "owner"):
        if key in state and state[key] is not None:
            base[key] = state[key]
    if base["author"] not in AUTHORS:
        base["author"] = "you"
    if not isinstance(base["ledger"], dict):
        base["ledger"] = {}
    if not isinstance(base["history"], list):
        base["history"] = []
    if not isinstance(base["owner"], dict):
        base["owner"] = {"auto_apply": False, "panel": False}
    base["values"] = normalise(spec, state.get("values"))
    pending = base.get("pending")
    if pending is not None and (not isinstance(pending, dict)
                                or pending.get("var") not in spec.state):
        base["pending"] = None
    return base


def held(spec: BlockSpec, state: dict) -> bool:
    """Whether a person chose where she is, so her own runs leave it alone
    (§41.5). Kept with the owner switches; absent is auto. Only for a block
    that is a choice: one rewritten into an arc since is not frozen by it."""
    return bool(spec.pick and (state.get("owner") or {}).get("hold"))


def env(spec: BlockSpec, values: dict, stats: dict) -> dict:
    """What a gate reads: the stats, and every variable bare and as state.x."""
    out = dict(stats)
    for name in spec.state:
        out[name] = values.get(name)
        out[f"state.{name}"] = values.get(name)
    return out


# ------------------------------------------------------------- the answer


def answer_format(spec: BlockSpec, *, sources: tuple[str, ...] | None = None) -> dict:
    """The run's answer as a JSON Schema, for a route that can hold a model to
    one. Her local engine can, and then the shape is not hers to fumble: no
    bracket left off, no bulleted list where the object was due. A field
    requiring the user's words asks for an explicit decision, evidence
    first. Other variables keep the ordinary optional patch contract."""
    props: dict[str, Any] = {}
    for name, var in spec.state.items():
        if var.type in ("stage", "choice"):
            props[name] = {"type": "string", "enum": list(var.values)}
        elif var.type == "meter":
            props[name] = {"type": "number"}
        elif var.type == "flags":
            props[name] = {"type": "array",
                           "items": {"type": "string", "enum": list(var.values)}}
        else:
            props[name] = {"type": "string"}
    props["evidence"] = {"type": "array", "items": {"type": "string"}, "maxItems": 4}
    if sources is not None:
        if sources:
            props["evidence"] = {"type": "array", "maxItems": 1,
                                 "items": {"type": "string", "enum": list(sources)}}
        else:
            props["evidence"] = {"type": "array", "maxItems": 0,
                                 "items": {"type": "string"}}
    text = {"type": "string"}
    for key, write in (("note", "notes"), ("goal", "goals"), ("tell", "tell")):
        if write in spec.writes:
            props[key] = text
    for key, write, fields in (
            ("skill", "skills", ("name", "description", "content")),
            ("proposal", "soul_proposals", ("surface", "content", "reason"))):
        if write in spec.writes:
            props[key] = {"type": "object", "additionalProperties": False,
                          "required": list(fields),
                          "properties": {f: text for f in fields}}
    schema: dict[str, Any] = {"type": "object", "additionalProperties": False,
                              "properties": props}
    guarded = [name for name, var in spec.state.items() if var.require_user_quote]
    if guarded and "state" in spec.writes:
        first = {"evidence": props["evidence"]}
        if len(guarded) > 1:
            # State names start with a letter, so neither reserved word
            # can alias a field. One set of quotes supports one decision.
            first["_revise"] = {"type": "string", "enum": ["_hold", *guarded]}
        schema["properties"] = {**first, **props}
        schema["required"] = [*first, *guarded]
    return {"type": "json_schema", "json_schema": {
        "name": "block_run", "strict": False, "schema": schema}}


_FENCE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL)
_THINK = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def parse_output(text: str) -> dict:
    """The one JSON object a run answered with. Raises ValueError otherwise —
    an unparseable answer is a failed run, and a failed run changes nothing."""
    raw = _THINK.sub("", text or "").strip()
    candidates = [m.group(1) for m in _FENCE.finditer(raw)] + [raw]
    for chunk in candidates:
        start = chunk.find("{")
        while start != -1:
            depth = 0
            in_str = False
            esc = False
            for i in range(start, len(chunk)):
                c = chunk[i]
                if in_str:
                    if esc:
                        esc = False
                    elif c == "\\":
                        esc = True
                    elif c == '"':
                        in_str = False
                    continue
                if c == '"':
                    in_str = True
                elif c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        try:
                            obj = json.loads(chunk[start:i + 1])
                        except ValueError:
                            break
                        if isinstance(obj, dict):
                            return obj
                        break
            start = chunk.find("{", start + 1)
    for chunk in candidates:
        obj = closed(chunk)
        if obj is not None:
            return obj
    listed = _listed(raw)
    if listed:
        return listed
    raise ValueError("the answer had no JSON object in it")


_ITEM = re.compile(r"""[-*]\s+["'`]?([A-Za-z_][\w-]*)["'`]?\s*:\s*(\S.*)""")
_WORD = re.compile(r"[\w-]+")


def _listed(raw: str) -> dict:
    """An answer given as nothing but `- key: value` lines, or {}.

    The contract shows the keys as a list, and a small model sometimes answers
    in the shape it was shown. Each value is JSON or one bare word, and one line
    that is anything else makes the whole answer prose."""
    out: dict[str, Any] = {}
    for line in filter(None, (ln.strip() for ln in raw.splitlines())):
        hit = _ITEM.fullmatch(line)
        if hit is None:
            return {}
        key, value = hit.groups()
        try:
            out[key] = json.loads(value)
        except ValueError:
            if not _WORD.fullmatch(value):
                return {}
            out[key] = value
    return out


_NORM = re.compile(r"[\W_]+", re.UNICODE)


def _norm(text: str) -> str:
    return " " + _NORM.sub(" ", (text or "").lower()).strip() + " "


def _quotes(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw[:12]:
        if isinstance(item, dict):
            item = item.get("quote") or item.get("text") or ""
        if isinstance(item, str) and item.strip():
            q = re.sub(r"^\s*(ME|THEM)\s*:\s*", "", item.strip())
            out.append(q.strip().strip('"“”\'')[:400])
    return out


def verify_evidence(quotes: list[str], material: str) -> list[str]:
    """The quotes that are really in `material` — case, whitespace and
    punctuation forgiven, words not. The anti-hallucination guard: a stage move
    that cites nothing real does not happen."""
    hay = _norm(material)
    return [q for q in quotes
            if len(_norm(q).strip()) >= EVIDENCE_MIN and _norm(q) in hay]


# ------------------------------------------------------------- the guards


def judge(spec: BlockSpec, values: dict, patch: dict, *, stats: dict,
          material: str, user_lines: tuple[str, ...] = ()) -> Judgement:
    """Run the six guards over a patch. Never raises on a bad patch: what does
    not pass is a verdict, not an exception."""
    current = normalise(spec, values)
    new = {k: (list(v) if isinstance(v, list) else v) for k, v in current.items()}
    j = Judgement(wanted={}, values=new)
    quotes = _quotes(patch.get("evidence"))
    verified = verify_evidence(quotes, material)
    j.evidence = verified
    if quotes:
        j.verdicts.append(Verdict(
            "evidence", bool(verified),
            f"{len(verified)} of {len(quotes)} quote(s) found in what was read"))

    writes_state = "state" in spec.writes
    select_one = sum(v.require_user_quote for v in spec.state.values()) > 1
    stage_vars = []
    for name, var in spec.state.items():
        if name not in patch:
            continue
        j.wanted[name] = patch[name]
        if not writes_state:
            j.verdicts.append(Verdict("schema", False, f"{name}: not in writes"))
            continue
        ok, value = _coerce(var, patch[name])
        if not ok:
            j.verdicts.append(Verdict("schema", False,
                                      f"{name}: {patch[name]!r} is not a {var.type} "
                                      "value of this block — dropped"))
            continue
        if var.type == "stage":
            stage_vars.append((name, var, value))
            continue
        if var.require_user_quote and value != current[name]:
            if select_one and patch.get("_revise") != name:
                j.verdicts.append(Verdict("evidence", False,
                                          f"{name}: not selected for revision, held"))
                continue
            support = [q for q in verified
                       if any(verify_evidence([q], line) for line in user_lines)]
            supported = bool(support)
            j.verdicts.append(Verdict("evidence", supported,
                                      f"{name}: quote from THEM " +
                                      ("verified" if supported else "missing, held")))
            if not supported:
                continue
            # Keep field-specific provenance. A mixed block can have valid
            # quotes of her own for an unrelated stage in this same patch.
            j.moves.append({"var": name, "from": current[name], "to": value,
                            "user_quotes": support[:3]})
            j.values[name] = value
            continue
        _apply_simple(j, name, var, current[name], value, verified)

    stage_vars.sort(key=lambda item: item[0] != spec.gate_var)
    for name, var, value in stage_vars:
        _apply_stage(j, spec, name, var, current[name], value, verified, stats)

    for key in patch:
        if key == "_revise" and select_one:
            continue
        if key not in spec.state and key not in ("evidence", "note", "tell", "goal",
                                                 "skill", "proposal"):
            j.verdicts.append(Verdict("schema", False, f"{key}: not a variable "
                                      "of this block — ignored"))
    _extras(j, spec, patch)
    return j


def _apply_simple(j: Judgement, name: str, var: Var, old: Any, value: Any,
                  verified: list[str]) -> None:
    if var.type == "meter":
        target = value
        if var.step is not None and abs(float(value) - float(old)) > var.step:
            target = float(old) + (var.step if value > old else -var.step)
            target = min(var.max, max(var.min, target))
            target = int(target) if target == int(target) else round(target, 2)
            j.verdicts.append(Verdict("step", True, f"{name} {_n(old)}→{_n(value)} "
                                      f"clamped to {_n(target)} (step {_n(var.step)})"))
        if target != old:
            j.values[name] = target
            j.moves.append({"var": name, "from": old, "to": target})
        return
    if var.type == "flags":
        old_set = list(old or [])
        added = [x for x in value if x not in old_set]
        removed = [x for x in old_set if x not in value]
        if removed and not var.remove:
            j.verdicts.append(Verdict("regress", False, f"{name}: "
                                      f"{', '.join(removed)} stay met (flags are "
                                      "add-only here)"))
            removed = []
        if added and not verified:
            j.verdicts.append(Verdict("evidence", False, f"{name}: "
                                      f"+{', '.join(added)} refused — no quote "
                                      "found in what was read"))
            added = []
        result = [x for x in var.values if (x in old_set and x not in removed)
                  or x in added]
        if result != old_set:
            j.values[name] = result
            j.moves.append({"var": name, "from": old_set, "to": result})
            if added:
                j.verdicts.append(Verdict("evidence", True,
                                          f"{name}: +{', '.join(added)}"))
        return
    if value != old:
        j.values[name] = value
        j.moves.append({"var": name, "from": old, "to": value})


def _park(j: Judgement, name: str, frm: str, to: str, verified: list[str]) -> None:
    """A stage under `approve:` — waiting for you, with the quotes it moved on."""
    if j.pending is not None:
        j.verdicts.append(Verdict(
            "approve", False,
            f"{name} {frm}→{to} deferred — {j.pending['var']}→{j.pending['to']} "
            "is already waiting for your OK"))
        return
    j.pending = {"id": "bp-" + secrets.token_hex(6), "var": name,
                 "from": frm, "to": to, "evidence": list(verified)}
    j.verdicts.append(Verdict("approve", True, f"{to} parked — it waits for your OK"))


def _apply_stage(j: Judgement, spec: BlockSpec, name: str, var: Var, old: str,
                 value: str, verified: list[str], stats: dict) -> None:
    order = list(var.values)
    cur, want = order.index(old), order.index(value)
    if want == cur:
        j.verdicts.append(Verdict("step", True, f"{name} held at {old}"))
        return
    if want < cur:
        if not var.regress:
            j.verdicts.append(Verdict("regress", False, f"{name} {old}→{value} "
                                      "refused: this block never goes back"))
            return
        if cur - want > int(var.step or 1):
            want = cur - int(var.step or 1)
            j.verdicts.append(Verdict("step", True, f"{name} clamped to {order[want]}"))
        if not verified:
            j.verdicts.append(Verdict("evidence", False, f"{name} {old}→"
                                      f"{order[want]} refused: no quote found"))
            return
        # Back is still a stage she enters, and one under `approve:` is entered
        # only by a person whichever way she comes to it (§41.3) — the same
        # walk as the way up, one stage at a time, parking at the first that
        # waits for you. Gates are not asked: a gate is what a stage requires
        # before she may *reach* it, and asking it on the way down would hold
        # her above a stage whose requirements she no longer meets — trust
        # gone, kept at "close" because "friend" wants trust too.
        reached = cur
        for i in range(cur - 1, want - 1, -1):
            if order[i] in var.approve:
                _park(j, name, order[reached], order[i], verified)
                break
            reached = i
        if reached != cur:
            j.values[name] = order[reached]
            j.moves.append({"var": name, "from": old, "to": order[reached]})
        return
    step = int(var.step or 1)
    if want - cur > step:
        j.verdicts.append(Verdict("step", True, f"{name} {old}→{value} clamped "
                                  f"to {order[cur + step]} (step {step})"))
        want = cur + step
    if not verified:
        j.verdicts.append(Verdict("evidence", False, f"{name} {old}→{order[want]} "
                                  "refused: a stage moves only on a quote found in "
                                  "what was read"))
        return
    gate_env = env(spec, j.values, stats)
    reached = cur
    for i in range(cur + 1, want + 1):
        target = order[i]
        expr = spec.gates.get(target) if name == spec.gate_var else None
        if expr:
            try:
                ok = rules.holds(expr, gate_env)
            except rules.RuleError as e:
                ok = False
                expr = f"{expr} ({e})"
            if not ok:
                failing = [x for x in rules.explain(spec.gates[target], gate_env)
                           if not x["ok"]]
                why = "; ".join(f"{x['text']} (is {_n(x['value'])})"
                                for x in failing) or expr
                j.verdicts.append(Verdict("gate", False,
                                          f"{target} refused: {why}"))
                break
            j.verdicts.append(Verdict("gate", True, f"{target}: {spec.gates[target]}"))
        if target in var.approve:
            _park(j, name, order[reached], target, verified)
            break
        reached = i
    if reached != cur:
        j.values[name] = order[reached]
        j.moves.append({"var": name, "from": old, "to": order[reached]})


def _extras(j: Judgement, spec: BlockSpec, patch: dict) -> None:
    def text(key: str, limit: int) -> str:
        v = patch.get(key)
        return v.strip()[:limit] if isinstance(v, str) else ""

    for key, write, limit in (("note", "notes", NOTE_MAX), ("tell", "tell", TELL_MAX),
                              ("goal", "goals", GOAL_MAX)):
        value = text(key, limit)
        if not value:
            continue
        if write not in spec.writes:
            j.verdicts.append(Verdict("schema", False, f"{key}: dropped — "
                                      f"{write} is not in writes"))
            continue
        if key == "note":
            j.note = value
        else:
            j.extras[key] = value
    skill = patch.get("skill")
    if isinstance(skill, dict) and skill.get("name") and skill.get("content"):
        if "skills" in spec.writes:
            j.extras["skill"] = {
                "name": str(skill["name"])[:64],
                "description": str(skill.get("description") or "")[:300],
                "content": str(skill["content"])[:8000]}
        else:
            j.verdicts.append(Verdict("schema", False, "skill: dropped — skills "
                                      "is not in writes"))
    proposal = patch.get("proposal")
    if isinstance(proposal, dict) and proposal.get("content"):
        if "soul_proposals" in spec.writes:
            j.extras["proposal"] = {
                "surface": str(proposal.get("surface") or "PERSONA.md")[:40],
                "content": str(proposal["content"])[:40_000],
                "reason": str(proposal.get("reason") or "")[:400]}
        else:
            j.verdicts.append(Verdict("schema", False, "proposal: dropped — "
                                      "soul_proposals is not in writes"))


def _n(value: Any) -> str:
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


# ----------------------------------------------------------------- apply


def record(state: dict, j: Judgement, *, now: float, run: str = "",
           by: str = "run") -> dict:
    """Fold a judgement into a state dict (a copy). The history keeps every
    move with its evidence, newest last, bounded."""
    out = json.loads(json.dumps(state))
    out["values"] = j.values
    for move in j.moves:
        out["history"].append({"at": now, "by": by, "run": run, **move,
                               "evidence": j.evidence[:3]})
    if j.pending:
        out["pending"] = {**j.pending, "at": now, "run": run}
        out["history"].append({"at": now, "by": by, "run": run, "var": j.pending["var"],
                               "from": j.pending["from"], "to": j.pending["to"],
                               "parked": True, "evidence": j.evidence[:3]})
    out["history"] = out["history"][-HISTORY_MAX:]
    return out


def decide(spec: BlockSpec, state: dict, approve: bool, *, now: float) -> tuple[dict, dict | None]:
    """Your ruling on a parked stage. Returns (new state, the move or None)."""
    pending = state.get("pending")
    if not isinstance(pending, dict):
        raise KeyError("nothing is waiting for your OK")
    out = json.loads(json.dumps(state))
    out["pending"] = None
    var = spec.state.get(pending.get("var", ""))
    if var is None or pending.get("to") not in var.values:
        return out, None
    if not approve:
        out["history"].append({"at": now, "by": "you", "var": var.name,
                               "from": pending.get("from"), "to": pending["to"],
                               "declined": True})
        out["history"] = out["history"][-HISTORY_MAX:]
        return out, None
    old = out["values"].get(var.name)
    out["values"][var.name] = pending["to"]
    move = {"var": var.name, "from": old, "to": pending["to"]}
    out["history"].append({"at": now, "by": "you", **move, "approved": True,
                           "evidence": pending.get("evidence", [])[:3]})
    out["history"] = out["history"][-HISTORY_MAX:]
    return out, move


def set_values(spec: BlockSpec, state: dict, values: dict, *, now: float,
               hold: bool | None = None) -> tuple[dict, list[dict]]:
    """A person's edit — no guards, but the schema still holds (§41.7).

    Naming a `pick` variable's value chooses it, which holds it there against
    her own runs; `hold=False` gives the choice back to her (§41.5)."""
    if not isinstance(values, dict):
        raise ValueError("values: a mapping of variable to value")
    if hold is not None and not spec.pick:
        raise ValueError(f"hold: {spec.name} is not a choice between styles, "
                         "so there is nothing to hold")
    out = json.loads(json.dumps(state))
    moves: list[dict] = []
    for name, raw in values.items():
        var = spec.state.get(name)
        if var is None:
            raise ValueError(f"{name}: not a variable of {spec.name}")
        ok, value = _coerce(var, raw)
        if not ok:
            raise ValueError(f"{name}: {raw!r} is not a {var.type} value of it")
        old = out["values"].get(name)
        if value != old:
            out["values"][name] = value
            move = {"var": name, "from": old, "to": value}
            moves.append(move)
            out["history"].append({"at": now, "by": "you", **move})
    out["history"] = out["history"][-HISTORY_MAX:]
    if out.get("pending") and out["pending"].get("var") in values:
        out["pending"] = None
    if hold is None and spec.pick and spec.pick in values:
        hold = True
    if hold is not None:
        out["owner"]["hold"] = hold
    return out, moves
