"""The block templates: inject text, the phase line, the evaluation prompt.

A mustache-shaped subset, rendered by code with no model (§41.4):

    {{state.stage}}                 a variable's value (flags: the met ones)
    {{stage_line}}                  the gate variable's `lines:` entry
    {{#unmet needs}}…{{list}}…{{/unmet}}   only when some flag is still unmet
    {{#met needs}}…{{list}}…{{/met}}       only when some flag is met

`{{user}}` and `{{char}}` are left in place for `apply_macros`, which every
prompt path already runs (§5.3) — rendering them here would be a second macro
engine with its own idea of the names.
"""
from __future__ import annotations

import re

from .spec import BlockSpec

_SECTION = re.compile(r"\{\{\s*#\s*(unmet|met)\s+([a-z0-9_]+)\s*\}\}(.*?)"
                      r"\{\{\s*/\s*\1\s*\}\}", re.DOTALL | re.IGNORECASE)
_STATE = re.compile(r"\{\{\s*state\.([a-z0-9_]+)\s*\}\}", re.IGNORECASE)
_STAGE_LINE = re.compile(r"\{\{\s*stage_line\s*\}\}", re.IGNORECASE)


def human(value: str) -> str:
    """`kept_a_promise` → `kept a promise`."""
    return str(value).replace("_", " ").replace("-", " ")


def show(value) -> str:
    if isinstance(value, list):
        return ", ".join(human(v) for v in value) or "none"
    if isinstance(value, float) and value == int(value):
        return str(int(value))
    return str(value)


def render(template: str, spec: BlockSpec, values: dict) -> str:
    def section(m: re.Match) -> str:
        kind, var, inner = m.group(1).lower(), m.group(2), m.group(3)
        v = spec.state.get(var)
        if v is None or v.type != "flags":
            return ""
        met = [x for x in (values.get(var) or []) if x in v.values]
        items = met if kind == "met" else [x for x in v.values if x not in met]
        if not items:
            return ""
        return inner.replace("{{list}}", ", ".join(human(x) for x in items))

    out = _SECTION.sub(section, template or "")
    out = _STATE.sub(lambda m: show(values.get(m.group(1), "")), out)
    line = ""
    if spec.gate_var:
        line = spec.state[spec.gate_var].lines.get(str(values.get(spec.gate_var)), "")
    out = _STAGE_LINE.sub(lambda _: line, out)
    out = re.sub(r"[ \t]+\n", "\n", out)
    return re.sub(r"\n{3,}", "\n\n", out).strip()
