"""The reference pages in `docs/` describe the build, so the build checks them.

`docs/configuration.md` calls itself the complete `.env` reference and
`docs/api.md` lists the routes and the event bus. Both drifted silently for
weeks: 36 shipped knobs had no row anywhere, three defaults disagreed with
the code, about ten published event types and a whole route family (Worlds)
were missing, and two whitepaper citations pointed at a predecessor build's
section numbers. Nothing failed, because nothing looked.

This file looks. Each test reads the code for the facts (the typed config,
the route decorators, the `hub.publish` calls, SPEC.md's section numbers) and
asks the page to account for every one of them. It checks *coverage*, not
prose — a row may say anything, but it has to exist, and a default it states
has to be the one the code ships.
"""
from __future__ import annotations

import ast
import os
import re
from pathlib import Path

from yurios.envfile import HIDDEN
from yurios.world.config import Config

ROOT = Path(__file__).resolve().parents[1]
DOCS = ROOT / "docs"


def _read(name: str) -> str:
    return (DOCS / name).read_text(encoding="utf-8")


# --- configuration -------------------------------------------------------------

#: Prefixes whose detail lives on another page, which configuration.md points
#: to by name ("the full table is in The mind → the knobs", "QWEN_*, SOVITS_*
#: are in Voice"). A key with one of these prefixes may be documented there.
DELEGATED = {("MIND_", "IDLE_"): "mind.md", ("QWEN_", "SOVITS_"): "voice.md"}


def _documented_keys(text: str) -> set[str]:
    """Every `KEY` a page names, including the `A_B_C` / `_D` shorthand.

    `TOOL_RATE_TIMER` / `_GOAL` names TOOL_RATE_GOAL (the suffix replaces the
    last word) and `SELFIE_LOCAL_HIRES` / `_SCALE` names
    SELFIE_LOCAL_HIRES_SCALE (it extends the key), so both readings count.
    `KEY=value` lines in an ini block count too.
    """
    found: set[str] = set(re.findall(r"^#?\s*([A-Z][A-Z0-9_]+)=", text, re.M))
    for line in text.splitlines():
        base = None
        for token in re.findall(r"`([A-Z][A-Z0-9_]+|_[A-Z0-9_]+)`", line):
            if token.startswith("_"):
                if base:
                    found.add(base + token)
                    found.add(base.rsplit("_", 1)[0] + token)
            else:
                base = token
                found.add(token)
    return found


def test_every_config_key_is_documented():
    conf = _documented_keys(_read("configuration.md"))
    delegated = {prefixes: _documented_keys(_read(page))
                 for prefixes, page in DELEGATED.items()}
    missing = []
    for name in Config.model_fields:
        key = name.upper()
        if name in HIDDEN or key in conf:
            continue
        if any(key.startswith(prefixes) and key in keys
               for prefixes, keys in delegated.items()):
            continue
        missing.append(key)
    assert not missing, (
        "config keys with no row in docs/configuration.md (or, for MIND_/IDLE_ "
        "and QWEN_/SOVITS_, on the page it delegates to):\n  " + "\n  ".join(missing))


def test_host_set_fields_are_named_as_such():
    """The fields the settings table hides are still listed, so a reader who
    finds one in the code learns why it is not theirs to set."""
    conf = _read("configuration.md")
    unnamed = sorted(n.upper() for n in HIDDEN if f"`{n.upper()}`" not in conf)
    assert not unnamed, f"configuration.md does not name the host-set fields {unnamed}"


def _shipped_env() -> dict[str, str]:
    """The values `.env.example` ships active — what a fresh install runs."""
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    out: dict[str, str] = {}
    for m in re.finditer(r"^([A-Z][A-Z0-9_]+)=([^\n#]*)", text, re.M):
        out.setdefault(m.group(1), m.group(2).strip())
    return out


def _norm(value: object) -> str:
    if isinstance(value, bool):
        value = str(value).lower()
    if isinstance(value, os.PathLike):
        value = "./" + os.fspath(value)
    text = str(value).strip().strip("\"'")
    try:
        number = float(text)
    except ValueError:
        return text.lower()
    return repr(int(number)) if number == int(number) else repr(number)


EMPTY_MARKS = ("*(empty)*", "*(unset)*", "blank", "*(auto)*")


def test_documented_defaults_are_the_shipped_ones():
    """A row's Default cell names the code's default, and also the value
    `.env.example` ships when a fresh install runs something else — as
    `10` in `.env.example`, `2` in code."""
    shipped = _shipped_env()
    wrong = []
    for page in sorted(DOCS.glob("*.md")):
        for n, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
            m = re.match(r"\|\s*`([A-Z][A-Z0-9_]+)`\s*\|\s*([^|]*?)\s*\|", line)
            if not m:
                continue
            key, cell = m.groups()
            field = Config.model_fields.get(key.lower())
            if field is None:
                continue
            stated = {_norm(t) for t in re.findall(r"`([^`]*)`", cell)}
            if any(mark in cell for mark in EMPTY_MARKS):
                stated.add("")
            if not stated:          # prose ("generated by the installer"), not a value
                continue
            want = {_norm(field.default)}
            if shipped.get(key):
                want.add(_norm(shipped[key]))
            if not want <= stated:
                wrong.append(f"{page.name}:{n}: {key} says {cell!r}; "
                             f"code {field.default!r}, .env.example {shipped.get(key)!r}")
    assert not wrong, "defaults that are not the shipped ones:\n  " + "\n  ".join(wrong)


# --- the HTTP API --------------------------------------------------------------

#: What `python -m yurios.world` serves on :8768: the world package, the
#: settings router it mounts, and the owner sign-in. `yurios/app/routes` is the
#: standalone brain app's and is not mounted here.
ROUTE_SOURCES = (*sorted((ROOT / "yurios" / "world").rglob("*.py")),
                 ROOT / "yurios" / "desktop" / "routes" / "settings.py",
                 ROOT / "yurios" / "security.py")

#: Routes documented by their concrete forms rather than their pattern.
DOCUMENTED_AS_CONCRETE = {
    "/api/memory/{}": "the memory router's {operation} is /preview and /apply",
}

_VERBS = {"get", "post", "put", "delete", "patch", "websocket", "api_route"}


def _routes() -> list[tuple[str, str]]:
    found = []
    for path in ROUTE_SOURCES:
        source = path.read_text(encoding="utf-8")
        prefix = m.group(1) if (m := re.search(r'APIRouter\(prefix="([^"]+)"', source)) else ""
        for node in ast.walk(ast.parse(source)):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for deco in node.decorator_list:
                if (isinstance(deco, ast.Call) and isinstance(deco.func, ast.Attribute)
                        and deco.func.attr in _VERBS and deco.args
                        and isinstance(deco.args[0], ast.Constant)
                        and isinstance(route := deco.args[0].value, str)):
                    found.append((f"{path.relative_to(ROOT)}:{node.lineno}", prefix + route))
    return found


def _shape(route: str) -> str:
    """A path with its parameters erased, so `{id}`, `{character_id}` and
    `{wid}` all read as `{}` — the doc's names need not be the code's."""
    return re.sub(r"\{[^}]*\}", "{}", route.split("?")[0]).rstrip("/") or "/"


def test_every_route_is_documented():
    """api.md names each route in full, or by a `…/` suffix of at least two
    path segments (`…/debug/ticks`, `…/skills/{name}`), or falls under one of
    its static mounts."""
    doc = _read("api.md")
    shapes = {_shape(p) for p in re.findall(r"`(?:[A-Z|\\]+ )?((?:/|…/)[^`\s]*)`", doc)}
    full = {s for s in shapes if s.startswith("/")}
    suffixes = {s[1:] for s in shapes if s.startswith("…/") and s.count("/") >= 2}
    static = re.search(r"^\| (`/assets/`.*?) \| static \|$", doc, re.M)
    mounts = re.findall(r"`(/[^`]+/)`", static.group(1)) if static else []
    missing = []
    for where, route in _routes():
        shape = _shape(route)
        if shape.endswith("index.html") or shape in DOCUMENTED_AS_CONCRETE:
            continue
        if shape in full or re.sub(r"^/api/characters/\{\}", "/api", shape) in full:
            continue
        if any(shape.endswith(suffix) for suffix in suffixes):
            continue
        if any(route.startswith(m) for m in mounts):
            continue
        missing.append(f"{route}  ({where})")
    assert not missing, "routes docs/api.md does not list:\n  " + "\n  ".join(sorted(missing))


def test_every_published_event_is_documented():
    """Every event type put on a hub has a name a client can look up."""
    doc = _read("api.md")
    published: dict[str, str] = {}
    for path in sorted((ROOT / "yurios").rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        for m in re.finditer(r"""\.publish\(\s*["']([a-z_]+)["']""", text):
            published.setdefault(m.group(1), str(path.relative_to(ROOT)))
    missing = [f"{name}  ({where})" for name, where in sorted(published.items())
               if f"`{name}`" not in doc]
    assert not missing, "event types docs/api.md does not name:\n  " + "\n  ".join(missing)


# --- citations and the index ---------------------------------------------------

def _spec_sections() -> tuple[set[str], set[str]]:
    """Every section SPEC.md declares (headings and inline, as
    test_spec_citations reads them), and the superseded ones."""
    text = (ROOT / "SPEC.md").read_text(encoding="utf-8")
    sections = set(re.findall(r"§(\d+(?:\.\d+)*)", text))
    superseded = {m.group(1) for m in re.finditer(
        r"^#{2,4}\s*§(\d+(?:\.\d+)*)\b.*superseded", text, re.M | re.I)}
    return sections, superseded


def test_doc_spec_citations_resolve():
    """A bare `§n` in the docs means this SPEC. A predecessor build's carries
    its `B1`/`B2`/`B4` prefix, and the engine's own spec says `engine §n`."""
    sections, superseded = _spec_sections()
    pages = [p for p in sorted(DOCS.glob("*.md"))
             if p.name not in ("spec-map.md", "test-map.md")] + [ROOT / "README.md"]
    bad = []
    for page in pages:
        for n, line in enumerate(page.read_text(encoding="utf-8").splitlines(), 1):
            for m in re.finditer(r"(?<![A-Za-z0-9])(B[124] |engine )?(?:SPEC )?§\s?"
                                 r"(\d+(?:\.\d+)*)", line):
                if m.group(1):
                    continue
                section = m.group(2)
                if section not in sections:
                    bad.append(f"{page.relative_to(ROOT)}:{n}: §{section} does not exist")
                elif section in superseded:
                    bad.append(f"{page.relative_to(ROOT)}:{n}: §{section} is superseded")
    assert not bad, "doc citations that do not resolve:\n  " + "\n  ".join(bad)


def test_docs_index_links_every_page():
    index = _read("README.md")
    unlinked = sorted(p.name for p in DOCS.glob("*.md")
                      if p.name != "README.md" and f"]({p.name}" not in index)
    assert not unlinked, f"docs/README.md does not link {unlinked}"
