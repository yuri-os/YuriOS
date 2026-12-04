"""Gate expressions (SPEC §41.3) — floors a block's model cannot argue past.

A block says when a stage may be entered as one line of a tiny language:

    stats.days_together >= 5 and trust >= 40
    count(needs) >= 3 or has(needs, kept_a_promise)
    not user.has_name

The grammar is comparisons, `and`, `or`, `not`, parentheses, numbers, quoted
strings, `true`/`false`, dotted names, and two functions over a flags variable:
`count(x)` and `has(x, value)`. It is parsed here by a recursive-descent parser
and evaluated over a plain dict. **Never `eval`** (§41, D7): a block file comes
off a card a stranger made, and the whole reason this is a language rather than
Python is that nothing in it can reach anything but the numbers it was handed.

A name the environment does not know is refused at parse time when the caller
passes `known`, with a sentence that lists what is known — the validator's
"a refusal teaches" rule (§34.2). At evaluation a missing name is a refusal
too, never a silent false: a gate that is false because `stats.days_togther`
is misspelled is a block that never moves and never says why.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Iterable, Mapping

#: Comparison operators, longest first so `>=` is not read as `>` then `=`.
_OPS = ("==", "!=", ">=", "<=", ">", "<")
_TOKEN = re.compile(r"""
    \s*(?:
      (?P<num>-?\d+(?:\.\d+)?)
    | (?P<str>"[^"\\]*"|'[^'\\]*')
    | (?P<op>==|!=|>=|<=|>|<)
    | (?P<punct>[(),])
    | (?P<name>[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)*)
    )""", re.VERBOSE)

#: The longest expression a block may write. A gate is one line; a paragraph
#: is a program, and this is not where programs go.
MAX_EXPR_CHARS = 400
FUNCTIONS = ("count", "has")
KEYWORDS = ("and", "or", "not", "true", "false")


class RuleError(ValueError):
    """An expression that does not parse, or names something unknown."""


@dataclass(frozen=True)
class Node:
    kind: str                   # num | str | bool | name | call | cmp | and | or | not
    value: Any = None           # literal, name, operator or function name
    args: tuple = ()


def _tokens(src: str) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    pos = 0
    src = src.rstrip()
    while pos < len(src):
        m = _TOKEN.match(src, pos)
        if not m or m.end() == pos:
            raise RuleError(f"can't read {src[pos:pos + 12].strip()!r} "
                            f"at character {pos + 1}")
        pos = m.end()
        kind = m.lastgroup or ""
        out.append((kind, m.group(kind)))
    return out


class _Parser:
    def __init__(self, src: str):
        self.src = src
        self.toks = _tokens(src)
        self.i = 0

    def peek(self) -> tuple[str, str] | None:
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self) -> tuple[str, str]:
        tok = self.peek()
        if tok is None:
            raise RuleError("the expression ends too soon")
        self.i += 1
        return tok

    def expect(self, text: str) -> None:
        tok = self.take()
        if tok[1] != text:
            raise RuleError(f"expected {text!r}, found {tok[1]!r}")

    def word(self, text: str) -> bool:
        tok = self.peek()
        if tok and tok[0] == "name" and tok[1] == text:
            self.i += 1
            return True
        return False

    def parse(self) -> Node:
        node = self.or_()
        extra = self.peek()
        if extra is not None:
            raise RuleError(f"unexpected {extra[1]!r} after a complete "
                            "expression — join conditions with `and` / `or`")
        return node

    def or_(self) -> Node:
        node = self.and_()
        while self.word("or"):
            node = Node("or", args=(node, self.and_()))
        return node

    def and_(self) -> Node:
        node = self.not_()
        while self.word("and"):
            node = Node("and", args=(node, self.not_()))
        return node

    def not_(self) -> Node:
        if self.word("not"):
            return Node("not", args=(self.not_(),))
        return self.cmp()

    def cmp(self) -> Node:
        left = self.term()
        tok = self.peek()
        if tok and tok[0] == "op":
            self.i += 1
            return Node("cmp", tok[1], (left, self.term()))
        return left

    def term(self) -> Node:
        kind, text = self.take()
        if kind == "num":
            return Node("num", float(text) if "." in text else int(text))
        if kind == "str":
            return Node("str", text[1:-1])
        if kind == "punct" and text == "(":
            node = self.or_()
            self.expect(")")
            return node
        if kind == "name":
            if text in ("true", "false"):
                return Node("bool", text == "true")
            if text in ("and", "or", "not"):
                raise RuleError(f"`{text}` needs something on its left")
            nxt = self.peek()
            if nxt and nxt[1] == "(":
                return self.call(text)
            return Node("name", text)
        raise RuleError(f"unexpected {text!r}")

    def call(self, fn: str) -> Node:
        if fn not in FUNCTIONS:
            raise RuleError(f"there is no function {fn}() — the two there are "
                            "count(flags) and has(flags, value)")
        self.expect("(")
        kind, target = self.take()
        if kind != "name":
            raise RuleError(f"{fn}() takes the name of a flags variable first")
        args: list[Node] = [Node("name", target)]
        if fn == "has":
            self.expect(",")
            kind, value = self.take()
            if kind == "str":
                value = value[1:-1]
            elif kind != "name":
                raise RuleError("has() takes a flag name second, e.g. "
                                "has(needs, kept_a_promise)")
            args.append(Node("str", value))
        self.expect(")")
        return Node("call", fn, tuple(args))


def parse(src: str, *, known: Iterable[str] | None = None,
          flags: Iterable[str] | None = None,
          flag_values: Mapping[str, Iterable[str]] | None = None) -> Node:
    """Parse one expression. With `known`, every bare name must be in it; with
    `flags`, every count()/has() target must be one of them; with `flag_values`,
    every has() value must be one of that variable's declared values."""
    if not isinstance(src, str) or not src.strip():
        raise RuleError("an empty expression gates nothing — write a "
                        "condition, e.g. stats.turns >= 25")
    if len(src) > MAX_EXPR_CHARS:
        raise RuleError(f"a gate is at most {MAX_EXPR_CHARS} characters")
    node = _Parser(src).parse()
    if known is not None or flags is not None or flag_values is not None:
        _check_names(node, set(known or ()), set(flags or ()),
                     {k: set(v) for k, v in (flag_values or {}).items()},
                     check_names=known is not None,
                     check_flags=flags is not None)
    return node


def _check_names(node: Node, known: set[str], flags: set[str],
                 flag_values: dict[str, set[str]], *,
                 check_names: bool, check_flags: bool) -> None:
    if node.kind == "name" and check_names and node.value not in known:
        shown = ", ".join(sorted(known)) or "nothing"
        raise RuleError(f"unknown name {node.value!r} — a gate can read: {shown}")
    if node.kind == "call":
        target = node.args[0].value
        if check_flags and target not in flags:
            raise RuleError(f"{node.value}({target}) — {target!r} is not a flags "
                            "variable of this block")
        if node.value == "has" and target in flag_values:
            wanted = node.args[1].value
            if wanted not in flag_values[target]:
                allowed = ", ".join(sorted(flag_values[target]))
                raise RuleError(f"has({target}, {wanted}) — {wanted!r} is not a value "
                                f"of {target} ({allowed})")
        return
    for child in node.args:
        if isinstance(child, Node):
            _check_names(child, known, flags, flag_values,
                         check_names=check_names, check_flags=check_flags)


def names(node: Node) -> set[str]:
    """Every bare name an expression reads (the validator's and the page's)."""
    if node.kind == "name":
        return {node.value}
    out: set[str] = set()
    for child in node.args:
        if isinstance(child, Node):
            out |= names(child)
    return out


def _lookup(env: dict, name: str) -> Any:
    if name in env:
        return env[name]
    raise RuleError(f"{name} has no value here")


def evaluate(node: Node, env: dict) -> Any:
    """The value of `node` over `env` — a flat dict of dotted names."""
    k = node.kind
    if k in ("num", "str", "bool"):
        return node.value
    if k == "name":
        return _lookup(env, node.value)
    if k == "not":
        return not truthy(evaluate(node.args[0], env))
    if k == "and":
        return truthy(evaluate(node.args[0], env)) and truthy(evaluate(node.args[1], env))
    if k == "or":
        return truthy(evaluate(node.args[0], env)) or truthy(evaluate(node.args[1], env))
    if k == "call":
        value = _lookup(env, node.args[0].value)
        items = list(value) if isinstance(value, (list, tuple, set)) else []
        if node.value == "count":
            return len(items)
        return node.args[1].value in items
    if k == "cmp":
        left = evaluate(node.args[0], env)
        right = evaluate(node.args[1], env)
        return _compare(node.value, left, right)
    raise RuleError(f"cannot evaluate {k}")


def _compare(op: str, left: Any, right: Any) -> bool:
    if op in ("==", "!="):
        same = (left == right) if not (isinstance(left, (int, float))
                                       and isinstance(right, (int, float))) \
            else float(left) == float(right)
        return same if op == "==" else not same
    try:
        a, b = float(left), float(right)
    except (TypeError, ValueError):
        raise RuleError(f"{left!r} {op} {right!r} compares a non-number") from None
    return {">": a > b, ">=": a >= b, "<": a < b, "<=": a <= b}[op]


def truthy(value: Any) -> bool:
    if isinstance(value, (list, tuple, set)):
        return bool(value)
    return bool(value)


def holds(src: str, env: dict) -> bool:
    """Parse and evaluate in one call. Raises RuleError like either half."""
    return truthy(evaluate(parse(src), env))


def render(node: Node) -> str:
    """An expression back as text — for the explanation lines."""
    k = node.kind
    if k == "num":
        return str(node.value)
    if k == "str":
        return f'"{node.value}"'
    if k == "bool":
        return "true" if node.value else "false"
    if k == "name":
        return node.value
    if k == "call":
        inner = ", ".join(render(a) if a.kind != "str" else a.value for a in node.args)
        return f"{node.value}({inner})"
    if k == "cmp":
        return f"{render(node.args[0])} {node.value} {render(node.args[1])}"
    if k == "not":
        return f"not {render(node.args[0])}"
    return f"({render(node.args[0])} {k} {render(node.args[1])})"


def explain(src: str, env: dict) -> list[dict]:
    """Every comparison in a gate with what it read and whether it holds.

    `[{"text": "stats.days_together >= 14", "value": 9, "ok": False}, …]` —
    the debug page's `days_together 9 ≥ 14 ✗`. Without it "why won't she warm
    up?" has no answer short of reading the state file and doing sums.
    """
    out: list[dict] = []

    def walk(node: Node) -> None:
        if node.kind in ("cmp", "call", "name", "bool", "not"):
            try:
                ok = truthy(evaluate(node, env))
            except RuleError as e:
                out.append({"text": render(node), "value": None, "ok": False,
                            "error": str(e)})
                return
            value = None
            if node.kind == "cmp":
                left = node.args[0]
                try:
                    value = evaluate(left, env)
                except RuleError:
                    value = None
            elif node.kind == "not":
                try:
                    value = evaluate(node.args[0], env)
                except RuleError:
                    value = None
            elif node.kind == "call" or node.kind == "name":
                try:
                    value = evaluate(node, env)
                except RuleError:
                    value = None
            out.append({"text": render(node), "value": value, "ok": ok})
            return
        for child in node.args:
            if isinstance(child, Node):
                walk(child)

    try:
        walk(parse(src))
    except RuleError as e:
        out.append({"text": src, "value": None, "ok": False, "error": str(e)})
    return out
