"""Block files: the format, and a validator that teaches (SPEC §41.1).

A block is a folder in the Vault:

    vault/blocks/<name>/BLOCK.md          frontmatter + the evaluation prompt
    vault/blocks/<name>/overlays/<v>.md   optional, one per value of `overlays.by`

`BLOCK.md` is the night-job format grown a little (§21.2): YAML frontmatter
that says when it runs, what it reads, what it may write and what state it
keeps, over a body that *is* the evaluation prompt. The runner appends the
output contract in code, so a hand-edited body cannot break parsing.

Every refusal here is a sentence naming the fix, because the first person to
read one is usually a card author, and the second is her, through
`propose_block` (§41.6): a validator that says "invalid" teaches neither.
"""
from __future__ import annotations

import datetime
import math
import re
from dataclasses import dataclass, field
from typing import Any

import yaml

from yurios.characters.soulfiles import H2_RE, parse_md_text

from . import rules
from .stats import STAT_NAMES

BLOCKS_DIR = "blocks"
BLOCK_FILE = "BLOCK.md"
OVERLAYS_DIR = "overlays"
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
VALUE_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,47}$")
#: The largest file one block may carry — BLOCK.md or one overlay.
MAX_FILE_CHARS = 48_000
MAX_OVERLAYS = 16
MAX_VARS = 12
MAX_VALUES = 16

#: Everything a block may declare it writes (§41.5). The tier decides who has
#: to agree: desk writes are nobody's business per run; identity writes are
#: agreed to once, at install; `soul_proposals` asks every time.
WRITES = ("state", "notes", "goals", "skills", "research", "tell",
          "overlays", "phase", "soul_proposals")
IDENTITY_WRITES = frozenset({"overlays", "phase", "soul_proposals"})
#: What a block she drafts herself must wait for you on (§41.6). `tell` is
#: desk-tier for an installed block — it still goes through Gate 2 — but a
#: block that *starts* reaching out to you, or schedules autonomous `research`,
#: `skills`, or `goals` writes, is not one she gets to switch on without you.
NEEDS_OWNER = IDENTITY_WRITES | {"tell", "research", "skills", "goals"}


def owner_approval_reasons(spec: "BlockSpec") -> list[str]:
    """Capabilities in `spec` that require owner approval when self-proposed (§41.6).

    In addition to `NEEDS_OWNER` writes, declaring `inject` appends directly
    into Block 5a of every future system prompt, and `max_hands > 0` schedules
    autonomous tool loops on every trigger — both must wait for the owner.
    """
    asks = sorted(spec.writes & NEEDS_OWNER)
    if spec.inject is not None:
        asks.append("inject")
    if spec.max_hands > 0:
        asks.append("max_hands")
    return asks

VAR_TYPES = ("stage", "meter", "flags", "choice", "text")
SOUL_MODES = ("full", "brief", "off")
JOURNAL_MODES = ("since_last_run", "today", "none")
VISIBLE = ("panel", "debug")
#: The soul files an overlay may replace parts of (§41.4). Never CONSTITUTION
#: (§23.1), never USER/MEMORY (the partner model's and the consolidator's),
#: never BOOTSTRAP (the first line is always the first stage anyway).
OVERLAY_TARGETS = ("PERSONA.md", "SCENARIO.md", "EXAMPLES.md", "WORLD.md")
#: Headings an overlay may never replace: `## Learned` is what you approved
#: about her, and it survives every stage (§41.4).
PROTECTED_HEADINGS = {("PERSONA.md", "Learned")}

TOP_KEYS = ("name", "title", "description", "enabled", "subject", "trigger",
            "priority", "model", "soul", "thinking", "max_tokens", "max_hands",
            "max_runs_per_day", "reads", "writes", "state", "gates", "overlays",
            "phase", "inject", "visible", "stage_terms", "author")
TRIGGER_KEYS = ("turns", "every", "night", "min_gap", "once", "after",
                "on_signal", "manual")
READ_KEYS = ("journal", "journal_chars", "user_md", "state", "notes", "stats",
             "blocks", "facts")
INJECT_KEYS = ("label", "template", "notes_to_on_your_mind", "preference")

_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*([smhdw]?)\s*$")
_UNITS = {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
_FILE_HEADING = re.compile(r"^([A-Z][A-Z0-9_]*\.md)\s*#\s*(.+)$")


class BlockError(ValueError):
    """A block file that cannot be used, with the sentence that says why."""


def parse_duration(value: Any, what: str) -> float:
    """`90s`, `30m`, `12h`, `3d`, `1w`, or a bare number of seconds."""
    if isinstance(value, bool):
        raise BlockError(f"{what}: give a duration like 30m, 12h or 3d")
    if isinstance(value, (int, float)):
        seconds = float(value)
    else:
        m = _DURATION.match(str(value))
        if not m:
            raise BlockError(f"{what}: {value!r} is not a duration — "
                             "write it like 30m, 12h, 3d or 1w")
        seconds = float(m.group(1)) * _UNITS[m.group(2)]
    if not math.isfinite(seconds) or seconds <= 0:
        raise BlockError(f"{what}: a duration must be longer than zero")
    return seconds


def human_duration(seconds: float) -> str:
    for unit, size in (("w", 7 * 86400), ("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size and seconds % size == 0:
            return f"{int(seconds // size)}{unit}"
    if seconds >= 3600:
        return f"{seconds / 3600:.1f}h"
    return f"{int(seconds)}s"


def _when(value: Any) -> float:
    if isinstance(value, datetime.datetime):
        return value.timestamp()
    if isinstance(value, datetime.date):
        return datetime.datetime.combine(value, datetime.time(9, 0)).timestamp()
    try:
        return datetime.datetime.fromisoformat(str(value).strip()).timestamp()
    except ValueError:
        raise BlockError(f"trigger.once: {value!r} is not a date and time — "
                         "write it like 2026-12-10T09:00") from None


@dataclass
class Trigger:
    turns: int | None = None
    every: float | None = None
    night: bool = False
    min_gap: float = 900.0
    once: float | None = None
    after: float | None = None
    on_signal: tuple[str, ...] = ()
    manual: bool = False

    @property
    def one_off(self) -> bool:
        return self.once is not None or self.after is not None

    def summary(self) -> str:
        parts: list[str] = []
        if self.turns:
            parts.append(f"every {self.turns} turns")
        if self.every:
            parts.append(f"every {human_duration(self.every)}")
        if self.night:
            parts.append("nightly")
        if self.once is not None:
            parts.append("once at " + datetime.datetime.fromtimestamp(
                self.once).strftime("%Y-%m-%d %H:%M"))
        if self.after is not None:
            parts.append(f"once, {human_duration(self.after)} after install")
        if self.on_signal:
            parts.append("on " + ", ".join(self.on_signal))
        if not parts:
            parts.append("by hand only")
        return " · ".join(parts)


@dataclass
class Var:
    name: str
    type: str
    values: tuple[str, ...] = ()
    start: Any = None
    step: float | None = None
    regress: bool = False
    approve: tuple[str, ...] = ()
    min: float = 0.0
    max: float = 100.0
    remove: bool = False
    max_chars: int = 200
    require_user_quote: bool = False
    lines: dict[str, str] = field(default_factory=dict)

    def as_dict(self) -> dict:
        out: dict[str, Any] = {"name": self.name, "type": self.type}
        if self.type in ("stage", "flags", "choice"):
            out["values"] = list(self.values)
        if self.type == "stage":
            out.update(step=int(self.step or 1), regress=self.regress,
                       approve=list(self.approve), lines=dict(self.lines))
        if self.type == "meter":
            out.update(min=self.min, max=self.max, step=self.step)
        if self.type == "flags":
            out["remove"] = self.remove
        if self.type == "text":
            out["max_chars"] = self.max_chars
            if self.require_user_quote:
                out["require_user_quote"] = True
        out["start"] = self.start
        return out


@dataclass
class Reads:
    journal: str = "since_last_run"
    journal_chars: int = 8000
    user_md: bool = True
    state: bool = True
    notes: int = 1500
    stats: bool = True
    blocks: tuple[str, ...] = ()
    facts: bool = False


@dataclass
class Inject:
    label: str
    template: str
    notes_to_on_your_mind: int = 0
    preference: bool = False


@dataclass
class BlockSpec:
    name: str
    title: str
    description: str
    prompt: str
    front: dict
    enabled: bool = True
    subject: str = "character"
    trigger: Trigger = field(default_factory=Trigger)
    priority: float = 0.5
    model: str = "utility"
    soul: str = "brief"
    thinking: bool = False
    max_tokens: int = 900
    max_hands: int = 0
    max_runs_per_day: int = 4
    reads: Reads = field(default_factory=Reads)
    writes: frozenset[str] = frozenset({"state"})
    state: dict[str, Var] = field(default_factory=dict)
    gates: dict[str, str] = field(default_factory=dict)
    gate_var: str = ""
    overlays_by: str = ""
    overlays_target: str = "PERSONA.md"
    overlays_mode: str = "replace"  # replace | append (§41.4)
    phase_line: str = ""
    inject: Inject | None = None
    visible: str = "debug"
    #: stage value → phrases that may appear in her prompt only from that
    #: stage on (§41.4). The full-prompt test and the studio preview read it.
    stage_terms: dict[str, tuple[str, ...]] = field(default_factory=dict)

    @property
    def identity(self) -> bool:
        return bool(self.writes & IDENTITY_WRITES)

    @property
    def pick(self) -> str:
        """The variable a person may simply choose, or "" (§41.5): its value
        picks an overlay and no gate stands between the values, so they are
        options rather than the steps of an arc. Choosing one holds it."""
        return self.overlays_by if not self.gates else ""

    def var(self, name: str) -> Var | None:
        return self.state.get(name)

    def gate_names(self) -> set[str]:
        names = set(STAT_NAMES)
        for v in self.state.values():
            names.add(v.name)
            names.add(f"state.{v.name}")
        return names

    def summary(self) -> dict:
        return {
            "name": self.name, "title": self.title,
            "description": self.description, "enabled": self.enabled,
            "subject": self.subject, "trigger": self.trigger.summary(),
            "min_gap": human_duration(self.trigger.min_gap), "pick": self.pick,
            "priority": self.priority, "soul": self.soul,
            "max_hands": self.max_hands, "max_runs_per_day": self.max_runs_per_day,
            "writes": sorted(self.writes), "identity": self.identity,
            "state": [v.as_dict() for v in self.state.values()],
            "gates": dict(self.gates), "gate_var": self.gate_var,
            "overlays_by": self.overlays_by,
            "overlays_target": self.overlays_target,
            "phase": bool(self.phase_line), "visible": self.visible,
            "inject_label": self.inject.label if self.inject else "",
            "stage_terms": {k: list(v) for k, v in self.stage_terms.items()},
            "night": self.trigger.night,
        }


def _unknown(keys, allowed, where: str) -> None:
    extra = [k for k in keys if k not in allowed]
    if extra:
        raise BlockError(f"{where}: unknown key {extra[0]!r} — the keys are "
                         + ", ".join(allowed))


def _int(value: Any, what: str, lo: int, hi: int) -> int:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(float(value))):
        raise BlockError(f"{what} must be a whole number from {lo} to {hi}")
    n = int(value)
    if n != value or not lo <= n <= hi:
        raise BlockError(f"{what} must be a whole number from {lo} to {hi}")
    return n


def _values(raw: Any, what: str) -> tuple[str, ...]:
    if not isinstance(raw, list) or not raw:
        raise BlockError(f"{what}.values: list the values, e.g. "
                         "[stranger, acquaintance, friend]")
    if len(raw) > MAX_VALUES:
        raise BlockError(f"{what}.values: at most {MAX_VALUES}")
    out: list[str] = []
    for v in raw:
        s = str(v).strip()
        if not VALUE_RE.match(s):
            raise BlockError(f"{what}.values: {s!r} — a value is lowercase "
                             "letters, digits, - and _ (it can name an overlay file)")
        if s in out:
            raise BlockError(f"{what}.values: {s!r} is listed twice")
        out.append(s)
    return tuple(out)


def _parse_var(name: str, raw: Any) -> Var:
    where = f"state.{name}"
    if not re.match(r"^[a-z][a-z0-9_]{0,31}$", name):
        raise BlockError(f"{where}: a variable name is lowercase letters, "
                         "digits and _")
    if not isinstance(raw, dict):
        raise BlockError(f"{where}: give its type, e.g. {{type: meter, min: 0, "
                         "max: 100, start: 10, step: 12}")
    kind = raw.get("type")
    if kind not in VAR_TYPES:
        raise BlockError(f"{where}.type: one of {', '.join(VAR_TYPES)}")
    allowed = {"stage": ("type", "values", "start", "step", "regress", "approve", "lines"),
               "meter": ("type", "min", "max", "start", "step"),
               "flags": ("type", "values", "start", "remove"),
               "choice": ("type", "values", "start"),
               "text": ("type", "start", "max_chars", "require_user_quote")}[kind]
    _unknown(raw, allowed, where)
    var = Var(name=name, type=kind)
    if kind in ("stage", "flags", "choice"):
        var.values = _values(raw.get("values"), where)
    if kind == "stage":
        var.start = str(raw.get("start", var.values[0]))
        if var.start not in var.values:
            raise BlockError(f"{where}.start: {var.start!r} is not one of its values")
        var.step = _int(raw.get("step", 1), f"{where}.step", 1, len(var.values))
        var.regress = bool(raw.get("regress", False))
        approve = raw.get("approve", []) or []
        if not isinstance(approve, list):
            raise BlockError(f"{where}.approve: a list of values, e.g. [devoted]")
        for a in approve:
            if str(a) not in var.values:
                raise BlockError(f"{where}.approve: {a!r} is not one of its values")
        var.approve = tuple(str(a) for a in approve)
        lines = raw.get("lines", {}) or {}
        if not isinstance(lines, dict):
            raise BlockError(f"{where}.lines: one short line per value")
        for k, v in lines.items():
            if str(k) not in var.values:
                raise BlockError(f"{where}.lines: {k!r} is not one of its values")
            var.lines[str(k)] = str(v).strip()[:300]
    elif kind == "meter":
        for key in ("min", "max", "start", "step"):
            v = raw.get(key)
            if key in raw and v is None and key != "step":
                raise BlockError(f"{where}.{key} must be a finite number")
            if v is not None and (isinstance(v, bool) or not isinstance(v, (int, float))
                                  or not math.isfinite(float(v))):
                raise BlockError(f"{where}.{key} must be a finite number")
        raw_min = raw.get("min")
        raw_max = raw.get("max")
        raw_start = raw.get("start")
        var.min = float(0 if raw_min is None else raw_min)
        var.max = float(100 if raw_max is None else raw_max)
        if var.max <= var.min:
            raise BlockError(f"{where}: max must be above min")
        start = float(var.min if raw_start is None else raw_start)
        if not var.min <= start <= var.max:
            raise BlockError(f"{where}.start must be between min and max")
        var.start = int(start) if start == int(start) else start
        step = raw.get("step")
        var.step = float(step) if step is not None else None
        if var.step is not None and var.step <= 0:
            raise BlockError(f"{where}.step must be above zero")
    elif kind == "flags":
        flags = raw.get("start", []) or []
        if not isinstance(flags, list) or any(str(s) not in var.values for s in flags):
            raise BlockError(f"{where}.start: a list of its values (usually empty)")
        var.start = [str(s) for s in flags]
        var.remove = bool(raw.get("remove", False))
    elif kind == "choice":
        var.start = str(raw.get("start", var.values[0]))
        if var.start not in var.values:
            raise BlockError(f"{where}.start: {var.start!r} is not one of its values")
    else:
        var.max_chars = _int(raw.get("max_chars", 200), f"{where}.max_chars", 1, 2000)
        if not isinstance(raw.get("require_user_quote", False), bool):
            raise BlockError(f"{where}.require_user_quote: expected true or false")
        var.require_user_quote = raw.get("require_user_quote", False)
        var.start = str(raw.get("start", ""))[:var.max_chars]
    return var


def _parse_trigger(raw: Any) -> Trigger:
    if raw is None:
        raise BlockError("trigger: say when it runs, e.g. {turns: 12, every: 12h}, "
                         "{night: true}, {once: 2026-12-10T09:00} or {manual: true}")
    if not isinstance(raw, dict):
        raise BlockError("trigger: a mapping, e.g. {turns: 12, every: 12h, night: true}")
    _unknown(raw, TRIGGER_KEYS, "trigger")
    t = Trigger()
    if raw.get("turns") is not None:
        t.turns = _int(raw["turns"], "trigger.turns", 1, 10_000)
    if raw.get("every") is not None:
        t.every = parse_duration(raw["every"], "trigger.every")
        if t.every < 600:
            raise BlockError("trigger.every: at least 10m — a standing "
                             "evaluation is not a polling loop")
    t.night = bool(raw.get("night", False))
    if raw.get("min_gap") is not None:
        t.min_gap = parse_duration(raw["min_gap"], "trigger.min_gap")
    if raw.get("once") is not None:
        t.once = _when(raw["once"])
    if raw.get("after") is not None:
        t.after = parse_duration(raw["after"], "trigger.after")
    if t.once is not None and t.after is not None:
        raise BlockError("trigger: once and after are both one-offs — pick one")
    sig = raw.get("on_signal") or []
    if isinstance(sig, str):
        sig = [sig]
    if not isinstance(sig, list) or not all(
            isinstance(s, str) and re.match(r"^[a-z_]{1,40}$", s) for s in sig):
        raise BlockError("trigger.on_signal: a list of signal types, e.g. "
                         "[user_absent, handed]")
    t.on_signal = tuple(sig)
    t.manual = bool(raw.get("manual", False))
    if not (t.turns or t.every or t.night or t.one_off or t.on_signal or t.manual):
        raise BlockError("trigger: nothing in it fires — give turns, every, "
                         "night, once, after or on_signal (or manual: true "
                         "for a block you only run by hand)")
    return t


def _parse_reads(raw: Any) -> Reads:
    r = Reads()
    if raw is None:
        return r
    if not isinstance(raw, dict):
        raise BlockError("reads: a mapping, e.g. {journal: since_last_run, notes: 1500}")
    _unknown(raw, READ_KEYS, "reads")
    if "journal" in raw:
        j = raw["journal"]
        j = "none" if j is False else str(j)
        if j not in JOURNAL_MODES:
            raise BlockError(f"reads.journal: one of {', '.join(JOURNAL_MODES)}")
        r.journal = j
    if "journal_chars" in raw:
        r.journal_chars = _int(raw["journal_chars"], "reads.journal_chars", 500, 24_000)
    for key in ("user_md", "state", "stats", "facts"):
        if key in raw:
            setattr(r, key, bool(raw[key]))
    if "notes" in raw:
        n = raw["notes"]
        r.notes = 0 if n is False else (1500 if n is True else
                                        _int(n, "reads.notes", 0, 6000))
    if "blocks" in raw:
        b = raw["blocks"] or []
        if not isinstance(b, list) or not all(isinstance(x, str) and NAME_RE.match(x)
                                              for x in b):
            raise BlockError("reads.blocks: a list of other blocks' names")
        r.blocks = tuple(b)
    return r


def parse_block(text: str, name: str) -> BlockSpec:
    """Parse and validate one `BLOCK.md`. Raises `BlockError` with a sentence."""
    if not NAME_RE.match(name or ""):
        raise BlockError("a block name is lowercase letters, digits, - and _, "
                         "starting with a letter or digit (it becomes "
                         "vault/blocks/<name>/)")
    if not isinstance(text, str) or not text.strip():
        raise BlockError("BLOCK.md is empty — frontmatter between --- lines, "
                         "then the evaluation prompt")
    if len(text) > MAX_FILE_CHARS:
        raise BlockError(f"BLOCK.md is {len(text):,} characters; the ceiling is "
                         f"{MAX_FILE_CHARS:,}")
    cleaned = text.lstrip("\ufeff \t\r\n")
    if not cleaned.startswith("---"):
        raise BlockError("BLOCK.md starts with YAML frontmatter between --- lines")
    try:
        front, body = parse_md_text(cleaned)
    except yaml.YAMLError as e:
        raise BlockError(f"the frontmatter is not valid YAML: {e}") from None
    if not isinstance(front, dict) or not front:
        raise BlockError("BLOCK.md starts with YAML frontmatter between --- lines")
    _unknown(front, TOP_KEYS, "BLOCK.md")
    if front.get("name") is not None and str(front["name"]) != name:
        raise BlockError(f"name: the file says {front['name']!r} but lives in "
                         f"blocks/{name}/ — the folder is the name")
    prompt = body.strip()
    if len(prompt) < 40:
        raise BlockError("the body is the evaluation prompt — say what to read "
                         "and what to decide, in at least a sentence or two")
    spec = BlockSpec(name=name, title=str(front.get("title") or name).strip()[:120],
                     description=str(front.get("description") or "").strip()[:600],
                     prompt=prompt, front=front)
    spec.enabled = bool(front.get("enabled", True))
    subject = str(front.get("subject", "character"))
    if subject != "character":
        if subject == "world" or subject.startswith(("scene:", "entity:")):
            raise BlockError(f"subject: {subject} — world blocks run in the world "
                             "engine (SPEC §41.9), not in a character's mind")
        raise BlockError("subject: character (the default)")
    spec.trigger = _parse_trigger(front.get("trigger"))
    p = front.get("priority", 0.5)
    if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 <= p <= 1:
        raise BlockError("priority: a number from 0 to 1")
    spec.priority = float(p)
    model = str(front.get("model", "utility"))
    if model != "utility":
        raise BlockError("model: utility — a block runs on her utility model")
    soul = front.get("soul", "brief")
    soul = "off" if soul is False else ("full" if soul is True else str(soul))
    if soul not in SOUL_MODES:
        raise BlockError(f"soul: one of {', '.join(SOUL_MODES)}")
    spec.soul = soul
    spec.thinking = bool(front.get("thinking", False))
    spec.max_tokens = _int(front.get("max_tokens", 900), "max_tokens", 64, 8000)
    spec.max_hands = _int(front.get("max_hands", 0), "max_hands", 0, 16)
    spec.max_runs_per_day = _int(front.get("max_runs_per_day", 4),
                                 "max_runs_per_day", 1, 48)
    spec.reads = _parse_reads(front.get("reads"))
    writes = front.get("writes", ["state"])
    if isinstance(writes, str):
        writes = [writes]
    if not isinstance(writes, list):
        raise BlockError("writes: a list, e.g. [state, notes]")
    for w in writes:
        if w not in WRITES:
            raise BlockError(f"writes: {w!r} is not something a block can write — "
                             f"the writes are {', '.join(WRITES)}")
    spec.writes = frozenset(writes)

    raw_state = front.get("state") or {}
    if not isinstance(raw_state, dict):
        raise BlockError("state: a mapping of variable name to its type")
    if len(raw_state) > MAX_VARS:
        raise BlockError(f"state: at most {MAX_VARS} variables")
    for vname, vraw in raw_state.items():
        spec.state[str(vname)] = _parse_var(str(vname), vraw)
    if spec.state and "state" not in spec.writes:
        raise BlockError("state: declared, but writes does not include state — "
                         "add it, or the block can never change what it keeps")

    overlays = front.get("overlays")
    if overlays is not None:
        if not isinstance(overlays, dict):
            raise BlockError("overlays: {by: <variable>, target: PERSONA.md}")
        _unknown(overlays, ("by", "target", "mode"), "overlays")
        by = str(overlays.get("by", ""))
        var = spec.state.get(by)
        if var is None or var.type not in ("stage", "choice"):
            raise BlockError("overlays.by: the name of a stage or choice variable "
                             "of this block — its value picks overlays/<value>.md")
        target = str(overlays.get("target", "PERSONA.md"))
        if target not in OVERLAY_TARGETS:
            raise BlockError("overlays.target: one of " + ", ".join(OVERLAY_TARGETS)
                             + " — CONSTITUTION.md is never overlaid")
        mode = str(overlays.get("mode", "replace"))
        if mode not in ("replace", "append"):
            raise BlockError("overlays.mode: replace or append")
        if "overlays" not in spec.writes:
            raise BlockError("overlays: declared, but writes does not include "
                             "overlays — add it (it asks you once, at install)")
        spec.overlays_by, spec.overlays_target, spec.overlays_mode = by, target, mode
    elif "overlays" in spec.writes:
        raise BlockError("writes includes overlays but there is no overlays: "
                         "section — say {by: <variable>, target: PERSONA.md}")

    stage_vars = [v for v in spec.state.values() if v.type == "stage"]
    gate_var = spec.overlays_by if spec.overlays_by and \
        spec.state[spec.overlays_by].type == "stage" else (
            stage_vars[0].name if stage_vars else "")
    spec.gate_var = gate_var
    gates = front.get("gates") or {}
    if not isinstance(gates, dict):
        raise BlockError("gates: a mapping of stage value to its condition")
    if gates and not gate_var:
        raise BlockError("gates: there is no stage variable for them to guard")
    flags: list[str] = []
    flag_values: dict[str, tuple[str, ...]] = {}
    for v in spec.state.values():
        if v.type == "flags":
            flags.extend((v.name, f"state.{v.name}"))
            flag_values[v.name] = v.values
            flag_values[f"state.{v.name}"] = v.values
    for value, expr in gates.items():
        value = str(value)
        if value not in spec.state[gate_var].values:
            raise BlockError(f"gates.{value}: not a value of {gate_var}")
        try:
            rules.parse(str(expr), known=spec.gate_names(), flags=flags,
                        flag_values=flag_values)
        except rules.RuleError as e:
            raise BlockError(f"gates.{value}: {e}") from None
        spec.gates[value] = str(expr)

    phase = front.get("phase")
    if phase is not None:
        if "phase" not in spec.writes:
            raise BlockError("phase: declared, but writes does not include phase")
        if not isinstance(phase, dict):
            raise BlockError("phase: {line: \"{{state.stage}} — {{stage_line}}\"}")
        _unknown(phase, ("line",), "phase")
        line = phase.get("line")
        if not isinstance(line, str) or not line.strip():
            raise BlockError("phase: {line: \"{{state.stage}} — {{stage_line}}\"}")
        spec.phase_line = line.strip()[:300]
    elif "phase" in spec.writes:
        if not gate_var:
            raise BlockError("writes includes phase but there is no stage "
                             "variable to write into it")
        spec.phase_line = f"{{{{state.{gate_var}}}}} — {{{{stage_line}}}}"

    inject = front.get("inject")
    if inject is not None:
        if not isinstance(inject, dict):
            raise BlockError("inject: {label: WHERE YOU TWO ARE, template: ...}")
        _unknown(inject, INJECT_KEYS, "inject")
        template = inject.get("template")
        if not isinstance(template, str) or not template.strip():
            raise BlockError("inject.template: the text that reaches every prompt, "
                             "e.g. \"You and {{user}} are at: {{state.stage}}.\"")
        label = str(inject.get("label") or spec.title).strip().upper()[:60]
        notes = _int(inject.get("notes_to_on_your_mind", 0),
                     "inject.notes_to_on_your_mind", 0, 1200)
        preference = inject.get("preference", False)
        if not isinstance(preference, bool):
            raise BlockError("inject.preference: expected true or false")
        if preference and (not spec.state or not all(
                var.require_user_quote for var in spec.state.values())):
            raise BlockError("inject.preference: every field must require a user quote")
        spec.inject = Inject(label=label, template=template.strip()[:2000],
                             notes_to_on_your_mind=notes, preference=preference)
        _check_template(spec, spec.inject.template, "inject.template")
    if spec.phase_line:
        _check_template(spec, spec.phase_line, "phase.line")

    visible = str(front.get("visible", "debug"))
    if visible not in VISIBLE:
        raise BlockError("visible: panel (the chat's inner-life panel may show "
                         "it) or debug (the mind page only)")
    spec.visible = visible
    spec.stage_terms = _parse_terms(front.get("stage_terms"), spec)
    if spec.max_hands and not (spec.writes & {"notes", "research", "skills", "goals"}):
        raise BlockError("max_hands: hands need something to do — declare a write "
                         "they serve (notes, research, skills or goals)")
    return spec


def _parse_terms(raw: Any, spec: BlockSpec) -> dict[str, tuple[str, ...]]:
    """`{close: [...], devoted: [...]}` — or a bare list, meaning the top stage."""
    if raw is None or raw == [] or raw == {}:
        return {}
    var = spec.state.get(spec.gate_var) if spec.gate_var else None
    if var is None:
        raise BlockError("stage_terms: there is no stage variable for them to belong to")
    if isinstance(raw, list):
        raw = {var.values[-1]: raw}
    if not isinstance(raw, dict):
        raise BlockError("stage_terms: {stage: [phrases that belong to it]}, e.g. "
                         "{devoted: [\"I'm yours\"]}")
    out: dict[str, tuple[str, ...]] = {}
    for stage, terms in raw.items():
        if str(stage) not in var.values:
            raise BlockError(f"stage_terms.{stage}: not a value of {var.name}")
        if not isinstance(terms, list) or not all(isinstance(t, str) for t in terms):
            raise BlockError(f"stage_terms.{stage}: a list of phrases")
        out[str(stage)] = tuple(t.strip() for t in terms if t.strip())[:40]
    return out


_TPL_ANY = re.compile(r"\{\{(.*?)\}\}", re.DOTALL)
_TPL_VAR = re.compile(r"^\s*([#/]?)\s*([a-z_]+)(?:\.([a-z0-9_]+))?(?:\s+([a-z0-9_]+))?\s*$",
                      re.IGNORECASE)


def _check_template(spec: BlockSpec, template: str, where: str) -> None:
    open_sections: list[str] = []
    for raw in _TPL_ANY.finditer(template):
        m = _TPL_VAR.match(raw.group(1))
        if m is None:
            raise BlockError(f"{where}: {raw.group(0)} — a template can say {{{{user}}}}, "
                             "{{char}}, {{stage_line}} and {{state.<variable>}}")
        mark, head, sub, arg = m.groups()
        head = head.lower()
        if mark in ("#", "/"):
            if head not in ("unmet", "met") or sub is not None:
                raise BlockError(f"{where}: {{{{{mark}{head}}}}} — the sections are "
                                 "{{#unmet var}}…{{/unmet}} and {{#met var}}…{{/met}}")
            if mark == "#":
                v = spec.state.get(arg or "")
                if v is None or v.type != "flags":
                    raise BlockError(f"{where}: {{{{#{head} {arg}}}}} needs a flags "
                                     "variable")
                open_sections.append(head)
            else:
                if arg is not None or not open_sections or open_sections[-1] != head:
                    raise BlockError(f"{where}: {raw.group(0)} has no matching "
                                     f"{{{{#{head} var}}}}")
                open_sections.pop()
            continue
        if head in ("user", "char", "list", "stage_line") and sub is None and arg is None:
            continue
        if head == "state" and sub in spec.state and arg is None:
            continue
        raise BlockError(f"{where}: {raw.group(0)} — a template can say {{{{user}}}}, "
                         "{{char}}, {{stage_line}} and {{state.<variable>}}")
    if open_sections:
        raise BlockError(f"{where}: unclosed {{{{#{open_sections[-1]}}}}} — "
                         f"close it with {{{{/{open_sections[-1]}}}}}")


# ---------------------------------------------------------------- overlays


@dataclass
class Overlay:
    """One `overlays/<value>.md`: replacement sections and keys (§41.4).

    `sections` maps (file, heading) → text. A plain `## Manner` belongs to the
    block's target; `## SCENARIO.md#Alternate greeting — evening` names its
    file outright, which is how one stage carries its own greetings, example
    voice and lore without a file per soul file.
    """
    value: str
    front: dict
    sections: dict[tuple[str, str], str]

    def files(self) -> set[str]:
        return {f for f, _ in self.sections}


def parse_overlay(text: str, value: str, *, target: str = "PERSONA.md") -> Overlay:
    if not VALUE_RE.match(value or ""):
        raise BlockError(f"overlays/{value}.md: an overlay is named after the "
                         "value it is for")
    if len(text) > MAX_FILE_CHARS:
        raise BlockError(f"overlays/{value}.md is {len(text):,} characters; the "
                         f"ceiling is {MAX_FILE_CHARS:,}")
    try:
        front, body = parse_md_text(text or "")
    except yaml.YAMLError as e:
        raise BlockError(f"overlays/{value}.md: the frontmatter is not valid "
                         f"YAML: {e}") from None
    if not isinstance(front, dict):
        front = {}
    for k, v in front.items():
        if not isinstance(v, (str, int, float)):
            raise BlockError(f"overlays/{value}.md: frontmatter key {k!r} — an "
                             "overlay replaces a key with text")
    sections: dict[tuple[str, str], str] = {}
    matches = list(H2_RE.finditer(body))
    if body[:matches[0].start()].strip() if matches else body.strip():
        raise BlockError(f"overlays/{value}.md: text before the first ## heading "
                         "has nowhere to go — put it under the heading it replaces")
    for i, m in enumerate(matches):
        heading = m.group(1).strip()
        end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
        content = body[m.end():end].strip()
        fm = _FILE_HEADING.match(heading)
        fname, head = (fm.group(1), fm.group(2).strip()) if fm else (target, heading)
        if fname not in OVERLAY_TARGETS:
            raise BlockError(f"overlays/{value}.md: ## {heading} — an overlay can "
                             "replace parts of " + ", ".join(OVERLAY_TARGETS)
                             + "; CONSTITUTION.md is never overlaid")
        if (fname, head) in PROTECTED_HEADINGS:
            raise BlockError(f"overlays/{value}.md: ## {heading} — Learned is what "
                             "you approved about her and survives every stage")
        sections[(fname, head)] = content
    if not sections and not front:
        raise BlockError(f"overlays/{value}.md replaces nothing — give it a "
                         "## heading or a frontmatter key")
    return Overlay(value=value, front=dict(front), sections=sections)


def validate_files(name: str, files: dict[str, str]) -> tuple[BlockSpec, dict[str, Overlay]]:
    """A whole block from its files, `{"BLOCK.md": …, "overlays/x.md": …}`."""
    if BLOCK_FILE not in files:
        raise BlockError(f"{name}: a block folder needs a BLOCK.md")
    spec = parse_block(files[BLOCK_FILE], name)
    overlays: dict[str, Overlay] = {}
    for rel, text in files.items():
        if rel == BLOCK_FILE:
            continue
        value = overlay_value(rel)
        if value is None:
            raise BlockError(f"{name}/{rel}: a block folder holds BLOCK.md and "
                             "overlays/<value>.md, nothing else")
        if not spec.overlays_by:
            raise BlockError(f"{name}/{rel}: there is an overlay but BLOCK.md has "
                             "no overlays: section")
        if value not in spec.state[spec.overlays_by].values:
            raise BlockError(f"{name}/{rel}: {value!r} is not a value of "
                             f"{spec.overlays_by}")
        overlays[value] = parse_overlay(text, value, target=spec.overlays_target)
    if len(overlays) > MAX_OVERLAYS:
        raise BlockError(f"{name}: at most {MAX_OVERLAYS} overlays")
    return spec, overlays


def overlay_value(rel: str) -> str | None:
    m = re.match(r"^overlays/([a-z0-9][a-z0-9_-]{0,47})\.md$", rel or "")
    return m.group(1) if m else None


def valid_rel(rel: str) -> bool:
    """Whether `rel` is a path a block folder may hold."""
    return rel == BLOCK_FILE or overlay_value(rel) is not None


def validate_block_file(name: str, text: str) -> str:
    """"" when `text` is a usable BLOCK.md, else the sentence that says why."""
    try:
        parse_block(text, name)
    except BlockError as e:
        return str(e)
    return ""
