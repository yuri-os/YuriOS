"""Blocks on disk: the folders, the state files, the notes (SPEC §41.1).

    vault/blocks/<name>/BLOCK.md, overlays/*.md   versioned, travels on a card
    vault/state/blocks/<name>.json                committed, never travels
    vault/workspace/blocks/<name>/notes.md        her desk: untracked

Everything here is read through a cache keyed on the files' (mtime, size),
because `SoulLoader.load()` asks for the overlays on every turn by design (§5)
and a turn must not parse YAML it parsed a second ago.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from yurios.characters.soulfiles import H2_RE, parse_md_text, split_sections

from .overlay import Active, OverlaySet
from .spec import (BLOCK_FILE, BLOCKS_DIR, NAME_RE, OVERLAYS_DIR, BlockError,
                   BlockSpec, Overlay, valid_rel, validate_files)
from .state import fit
from .template import render

log = logging.getLogger("blocks")

STATE_DIR = "state/blocks"
NOTES_DIR = "workspace/blocks"
LIBRARY = Path(__file__).parent / "library"
#: The house ceiling on what all blocks together add to a prompt (§41.4).
DEFAULT_INJECT_CHARS = 600

README = """\
# Blocks

A block is a standing evaluation: a prompt that runs on a trigger (every N
turns, every few hours, nightly, once), reads what happened, and keeps state —
a stage, a meter, flags, notes. What its state selects can change who she is
(an overlay over PERSONA.md), and what it renders reaches every prompt.

    <name>/BLOCK.md            frontmatter (trigger, reads, writes, state,
                               gates, overlays, inject) over the prompt
    <name>/overlays/<v>.md     replacement sections while the value is <v>

The model judges; the code keeps the books. Its answer is a patch that passes
six guards — schema, step, regress, gates, evidence, approve — before anything
is written. State lives in state/blocks/<name>.json and never leaves with a
card. See SPEC §41 and the Blocks section of the mind page.
"""


@dataclass
class Block:
    name: str
    spec: BlockSpec | None
    overlays: dict[str, Overlay] = field(default_factory=dict)
    error: str = ""
    files: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        return self.spec is not None

    @property
    def enabled(self) -> bool:
        return self.spec is not None and self.spec.enabled


def enabled_specs(blocks: list[Block]) -> list[tuple[Block, BlockSpec]]:
    """Each enabled block with its spec — the pair every reader of a loaded
    folder wants, with the "does not load" case already taken out."""
    return [(b, b.spec) for b in blocks if b.spec is not None and b.spec.enabled]


def in_force(blocks: list[Block], override: dict | None = None
             ) -> list[tuple[Block, BlockSpec]]:
    """`enabled_specs`, plus — for a preview — each block it asks about, even
    while switched off. A block unticked at a card's review, or switched off
    since, is one its owner may read before switching it back on: skipped,
    every stage read as the base persona and the stage-term audit passed a
    card it had never seen (§41.7)."""
    named = set(override or ())
    return [(b, b.spec) for b in blocks
            if b.spec is not None and (b.spec.enabled or b.name in named)]


_CACHE: dict[str, tuple[tuple, list[Block]]] = {}


def root(vault: Path) -> Path:
    return Path(vault) / BLOCKS_DIR


def ensure_dir(vault: Path) -> Path:
    """Write the folder and its README on first sight (§21.2's rule): a
    feature nobody can see in the Vault is one nobody will use."""
    r = root(vault)
    if not r.exists():
        r.mkdir(parents=True, exist_ok=True)
        (r / "README.md").write_text(README, encoding="utf-8")
    return r


def _listing(vault: Path) -> tuple:
    r = root(vault)
    if not r.is_dir():
        return ()
    out = []
    try:
        for d in sorted(r.iterdir()):
            if not d.is_dir() or not NAME_RE.match(d.name):
                continue
            for p in [d / BLOCK_FILE, *sorted((d / OVERLAYS_DIR).glob("*.md"))]:
                try:
                    st = p.stat()
                except OSError:
                    continue
                out.append((d.name, p.relative_to(d).as_posix(),
                            st.st_mtime_ns, st.st_size))
    except OSError:
        return ()
    return tuple(out)


def read_files(vault: Path, name: str) -> dict[str, str]:
    """A block's own files, `{"BLOCK.md": …, "overlays/friend.md": …}`."""
    if not NAME_RE.match(name or ""):
        raise BlockError("a block name is lowercase letters, digits, - and _")
    d = root(vault) / name
    if not d.is_dir():
        return {}
    out: dict[str, str] = {}
    for p in [d / BLOCK_FILE, *sorted((d / OVERLAYS_DIR).glob("*.md"))]:
        if p.is_file() and not p.is_symlink():
            out[p.relative_to(d).as_posix()] = p.read_text(encoding="utf-8")
    return out


def load(vault: Path) -> list[Block]:
    """Every block folder, parsed. A broken one is listed with its error,
    never dropped silently and never the reason the others are not read."""
    vault = Path(vault)
    key = str(vault.resolve()) if vault.exists() else str(vault)
    listing = _listing(vault)
    hit = _CACHE.get(key)
    if hit is not None and hit[0] == listing:
        return hit[1]
    names = sorted({row[0] for row in listing})
    blocks: list[Block] = []
    for name in names:
        try:
            files = read_files(vault, name)
            spec, overlays = validate_files(name, files)
            blocks.append(Block(name, spec, overlays, files=tuple(files)))
        except (BlockError, OSError, UnicodeDecodeError) as e:
            blocks.append(Block(name, None, error=str(e),
                                files=tuple(r[1] for r in listing if r[0] == name)))
        except Exception as e:  # noqa: BLE001 — one broken folder must never break the roster
            log.warning("block %s failed to load", name, exc_info=True)
            blocks.append(Block(name, None, error=str(e) or type(e).__name__,
                                files=tuple(r[1] for r in listing if r[0] == name)))
    _CACHE[key] = (listing, blocks)
    return blocks


def get(vault: Path, name: str) -> Block | None:
    return next((b for b in load(vault) if b.name == name), None)


# -------------------------------------------------------------------- state


def state_path(vault: Path, name: str) -> Path:
    return Path(vault) / STATE_DIR / f"{name}.json"


def read_state(vault: Path, spec: BlockSpec, *, now: float | None = None) -> dict:
    """The block's state made whole. A block with no state file yet is at its
    start values; it was put there by a person, so `author` is you until an
    installer says otherwise."""
    path = state_path(vault, spec.name)
    raw = None
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = None
    if now is None:
        try:
            now = (root(vault) / spec.name / BLOCK_FILE).stat().st_mtime
        except OSError:
            now = 0.0
    return fit(spec, raw, now=now)


def runs_on(vault: Path, day: str) -> int:
    """Runs on `day` by every block together, off the state files as they lie —
    a block switched off or broken since still made its calls that day. What
    the house ceiling `MIND_BLOCK_RUNS_PER_DAY` counts (§41.2)."""
    total = 0
    for path in (Path(vault) / STATE_DIR).glob("*.json"):
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            total += int(((raw.get("ledger") or {}).get("runs") or {}).get(day, 0) or 0)
        except (OSError, ValueError, TypeError, AttributeError):
            continue
    return total


def state_text(state: dict) -> str:
    return json.dumps(state, ensure_ascii=False, indent=2) + "\n"


def write_state(vault: Path, name: str, state: dict, *, writer=None) -> None:
    """Atomically. `writer(rel, text)` is the mind's vault write when there is
    one (so the write dirties the commit); otherwise a plain atomic replace."""
    rel = f"{STATE_DIR}/{name}.json"
    text = state_text(state)
    if writer is not None:
        writer(rel, text)
        return
    atomic_write(Path(vault) / rel, text)


def atomic_write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# -------------------------------------------------------------------- notes


def notes_rel(name: str) -> str:
    return f"{NOTES_DIR}/{name}/notes.md"


def read_notes(vault: Path, name: str) -> str:
    try:
        return (Path(vault) / notes_rel(name)).read_text(encoding="utf-8")
    except OSError:
        return ""


_NOTE_DAY = re.compile(r"(?=^## \d{4}-\d{2}-\d{2}\b)", re.MULTILINE)


def _split_notes(text: str) -> list[str]:
    parts = [p for p in _NOTE_DAY.split(text) if p.strip()]
    if len(parts) > 1 or (parts and re.match(r"^## \d{4}-\d{2}-\d{2}\b", parts[0])):
        return parts
    return [p for p in re.split(r"(?=^## )", text, flags=re.MULTILINE) if p.strip()]


def append_note(vault: Path, name: str, day: str, note: str, *,
                keep_chars: int = 12_000) -> str:
    """One dated entry on the block's scratchpad, the oldest falling off past
    the cap — it is a working note, not an archive (the history is that)."""
    text = read_notes(vault, name)
    body = re.sub(r"(?m)^##(?=\s)", "###", note.strip())
    entry = f"## {day}\n\n{body}\n"
    text = (text.rstrip() + "\n\n" + entry) if text.strip() else entry
    if len(text) > keep_chars:
        parts = _split_notes(text)
        while len("".join(parts)) > keep_chars and len(parts) > 1:
            parts.pop(0)
        text = "".join(parts)
    path = Path(vault) / notes_rel(name)
    atomic_write(path, text)
    return text


def latest_note(vault: Path, name: str) -> tuple[str, str]:
    """(day, text) of the newest entry, or ("", "")."""
    text = read_notes(vault, name)
    parts = _split_notes(text)
    if not parts:
        return "", ""
    last = parts[-1]
    m = re.match(r"^## (.+)\n", last)
    day = m.group(1).strip() if m else ""
    body = last[m.end():] if m else last
    return day, body.strip()


# ----------------------------------------------------------- the prompt side


def _values(vault: Path, spec: BlockSpec, override: dict | None) -> dict:
    """A block's current values — or, for a preview, the ones asked about."""
    values = read_state(vault, spec)["values"]
    if override and isinstance(override.get(spec.name), dict):
        values = {**values, **override[spec.name]}
    return values


def overlay_set(vault: Path, override: dict | None = None
                ) -> tuple[OverlaySet, dict[str, str]]:
    """The overlays the enabled blocks' current values select, and each
    block's target file. `override` is `{block: {var: value}}` — the studio
    preview's "her at friend", which must never be a write; a block it names
    is read as switched on (`in_force`)."""
    active: list[Active] = []
    targets: dict[str, str] = {}
    for block, spec in in_force(load(vault), override):
        if not spec.overlays_by:
            continue
        value = str(_values(vault, spec, override).get(spec.overlays_by))
        overlay = block.overlays.get(value)
        targets[spec.name] = spec.overlays_target
        if overlay is not None:
            active.append(Active(spec.name, value, overlay, spec.priority,
                                 mode=spec.overlays_mode))
    return OverlaySet(active), targets


def injects(vault: Path, *, cap: int = DEFAULT_INJECT_CHARS,
            override: dict | None = None) -> list[tuple[str, str]]:
    """(label, text) per enabled block with an inject, highest priority first,
    capped together. Inside the cap it is never dropped on overflow, like
    USER.md (§7.2) — so the cap is the only thing that bounds it."""
    return [(label, text) for label, text, _ in prompt_injects(vault, cap=cap, override=override)]


def prompt_injects(vault: Path, *, cap: int = DEFAULT_INJECT_CHARS,
                   override: dict | None = None) -> list[tuple[str, str, bool]]:
    """Keep the placement flag while spending one shared character allowance."""
    out: list[tuple[str, str, bool]] = []
    left = max(0, int(cap))
    pairs = sorted(((b, spec) for b, spec in in_force(load(vault), override) if spec.inject),
                   key=lambda pair: (-pair[1].priority, pair[0].name))
    for _block, spec in pairs:
        if left <= 0:
            break
        inject = spec.inject
        if inject is None:
            continue
        text = render(inject.template, spec, _values(vault, spec, override))
        if not text:
            continue
        if len(text) > left:
            if inject.preference:
                # A clipped condition can reverse the meaning of a boundary.
                continue
            text = text[:left].rsplit(" ", 1)[0].rstrip(",;:") + "…"
        left -= len(text)
        out.append((inject.label, text, inject.preference))
    return out


def owned_slots(vault: Path) -> set[str]:
    """What an enabled block has taken over from the partner model (§41.4).
    Today only `phase`: USER.md's "Current relationship phase" line."""
    slots: set[str] = set()
    for _block, spec in enabled_specs(load(vault)):
        if "phase" in spec.writes:
            slots.add("phase")
    return slots


def phase_line(vault: Path) -> str:
    """The line the phase-owning block wants in USER.md, or ""."""
    for _block, spec in sorted(enabled_specs(load(vault)), key=lambda p: -p[1].priority):
        if spec.phase_line:
            return render(spec.phase_line, spec, read_state(vault, spec)["values"])
    return ""


def on_your_mind(vault: Path) -> list[str]:
    """One bounded line per block whose notes reach ON YOUR MIND (§34.5)."""
    lines: list[str] = []
    for block, spec in enabled_specs(load(vault)):
        if spec.inject is None:
            continue
        limit = spec.inject.notes_to_on_your_mind
        if limit <= 0:
            continue
        day, text = latest_note(vault, block.name)
        if not text:
            continue
        words = " ".join(text.split())
        if len(words) > limit:
            words = "…" + words[-limit:].split(" ", 1)[-1]
        lines.append(f"From your notes on {spec.title.lower()} ({day}): {words}")
    return lines


# ------------------------------------------------------------------ library


def library() -> list[dict]:
    """The bundled presets, parsed (§41.7)."""
    out: list[dict] = []
    if not LIBRARY.is_dir():
        return out
    for d in sorted(LIBRARY.iterdir()):
        if not d.is_dir() or not (d / BLOCK_FILE).is_file():
            continue
        files = library_files(d.name)
        try:
            spec, overlays = validate_files(d.name, files)
            out.append({**spec.summary(), "overlays": sorted(overlays),
                        "card": (d / "card").is_dir()})
        except BlockError as e:
            out.append({"name": d.name, "error": str(e)})
    return out


def library_files(name: str) -> dict[str, str]:
    if not NAME_RE.match(name or ""):
        raise BlockError("a block name is lowercase letters, digits, - and _")
    d = LIBRARY / name
    if not (d / BLOCK_FILE).is_file():
        raise KeyError(name)
    out = {BLOCK_FILE: (d / BLOCK_FILE).read_text(encoding="utf-8")}
    for p in sorted((d / OVERLAYS_DIR).glob("*.md")):
        out[f"{OVERLAYS_DIR}/{p.name}"] = p.read_text(encoding="utf-8")
    return out


# --------------------------------------------------------------- file writes


def write_block(vault: Path, name: str, files: dict[str, str], *,
                replace: bool = True, writer=None) -> BlockSpec:
    """Validate a whole block, then write it. `replace` removes overlay files
    the new set does not name — an edit that drops a stage drops its file."""
    spec, _ = validate_files(name, files)
    for rel in files:
        if not valid_rel(rel):
            raise BlockError(f"{name}/{rel}: not a path a block may hold")
    d = ensure_dir(vault) / name
    if replace and (d / OVERLAYS_DIR).is_dir():
        for p in (d / OVERLAYS_DIR).glob("*.md"):
            if f"{OVERLAYS_DIR}/{p.name}" not in files:
                p.unlink()
    for rel, text in files.items():
        if writer is not None:
            writer(f"{BLOCKS_DIR}/{name}/{rel}", text)
        else:
            atomic_write(d / rel, text)
    return spec


def delete_block(vault: Path, name: str, *, keep_state: bool = False) -> bool:
    import shutil
    if not NAME_RE.match(name or ""):
        raise BlockError("a block name is lowercase letters, digits, - and _")
    d = root(vault) / name
    if not d.is_dir():
        return False
    shutil.rmtree(d)
    if not keep_state:
        try:
            state_path(vault, name).unlink()
        except OSError:
            pass
    return True


def install(vault: Path, name: str, files: dict[str, str], *, author: str,
            now: float, writer=None) -> BlockSpec:
    """Write a block and stamp who put it there. The file's own claim is never
    trusted (§41.5): the installer — the library, a card import, you, her —
    says, and the stamp lives in the state file, which no card carries."""
    from .state import new_state
    spec = write_block(vault, name, files, writer=writer)
    path = state_path(vault, name)
    if path.exists():
        state = read_state(vault, spec, now=now)
        state["author"] = author
    else:
        state = new_state(spec, author=author, now=now)
        start = _phase_now(vault, spec)
        if start:
            # A block that takes over the phase line starts where the line
            # already stands, when that is one of its stages — installing the
            # stock arc on a relationship at mid must not reset it to early.
            state["values"][spec.gate_var] = start
    write_state(vault, name, state,
                writer=(lambda rel, text: writer(rel, text)) if writer else None)
    return spec


def _phase_now(vault: Path, spec: BlockSpec) -> str:
    """The stage USER.md's phase line names, if it is one of the block's."""
    if "phase" not in spec.writes or not spec.gate_var:
        return ""
    path = Path(vault) / "soul" / "USER.md"
    try:
        _, body = parse_md_text(path.read_text(encoding="utf-8"))
    except OSError:
        return ""
    line = split_sections(body).get("Current relationship phase", "").strip()
    word = re.split(r"[\s—:,.-]", line.lower(), maxsplit=1)[0] if line else ""
    return word if word in spec.state[spec.gate_var].values else ""


_FRONT = re.compile(r"^(\ufeff?\s*)---\s*\r?\n(.*?)\r?\n---\s*\r?\n", re.DOTALL)
_PHASE_WORD = re.compile(r"\b(early|mid|late)\b", re.IGNORECASE)


def set_enabled(text: str, enabled: bool) -> str:
    """BLOCK.md with its `enabled:` key set — the one frontmatter edit the
    settings switch makes, done on the text so nothing else in it moves."""
    m = _FRONT.match(text)
    if not m:
        raise BlockError("BLOCK.md starts with YAML frontmatter between --- lines")
    prefix, front = m.group(1), m.group(2)
    line = f"enabled: {'true' if enabled else 'false'}"
    if re.search(r"^enabled\s*:.*$", front, re.MULTILINE):
        front = re.sub(r"^enabled\s*:.*$", line, front, count=1, flags=re.MULTILINE)
    else:
        front = front + "\n" + line
    return f"{prefix}---\n{front}\n---\n" + text[m.end():]


def set_name(text: str, name: str) -> str:
    """Align an explicit `name:` frontmatter key with the folder `name`."""
    m = _FRONT.match(text)
    if not m:
        return text
    prefix, front = m.group(1), m.group(2)
    if not re.search(r"^name\s*:.*$", front, re.MULTILINE):
        return text
    front = re.sub(r"^name\s*:.*$", f"name: {name}", front, count=1,
                   flags=re.MULTILINE)
    return f"{prefix}---\n{front}\n---\n" + text[m.end():]


def front_name(text: str) -> str:
    """The explicit `name:` key in BLOCK.md frontmatter if valid, else ""."""
    try:
        front, _ = parse_md_text(text)
    except Exception:  # noqa: BLE001
        return ""
    if isinstance(front, dict) and front.get("name"):
        cand = str(front["name"]).strip()
        if NAME_RE.match(cand):
            return cand
    return ""


def _replace_phase_section(user_md: str, line: str) -> str:
    """Replace USER.md's `## Current relationship phase` section without
    reaching up into `yurios.app` (keeps `yurios.blocks` a low package)."""
    cleaned = " ".join((line or "").split())
    m = _FRONT.match(user_md)
    if m:
        prefix, front, body = m.group(1), m.group(2), user_md[m.end():]
        pm = _PHASE_WORD.search(cleaned)
        if pm:
            if re.search(r"^phase\s*:.*$", front, re.MULTILINE):
                front = re.sub(r"^phase\s*:.*$", f"phase: {pm.group(1).lower()}",
                               front, count=1, flags=re.MULTILINE)
            else:
                front = front + f"\nphase: {pm.group(1).lower()}"
        else:
            front = "\n".join(ln for ln in front.splitlines()
                              if not re.match(r"^phase\s*:", ln))
        head = f"{prefix}---\n{front}\n---\n"
    else:
        head, body = "", user_md
    matches = list(H2_RE.finditer(body))
    for i, hm in enumerate(matches):
        if hm.group(1).strip() == "Current relationship phase":
            end = matches[i + 1].start() if i + 1 < len(matches) else len(body)
            tail = body[end:]
            replacement = f"\n\n{cleaned}\n\n" if tail else f"\n\n{cleaned}\n"
            return head + body[:hm.end()] + replacement + tail
    sep = "\n\n" if body.strip() else "\n"
    return head + body.rstrip() + f"{sep}## Current relationship phase\n\n{cleaned}\n"


def sync_phase(vault: Path, spec: BlockSpec, *, now: float, writer=None) -> bool:
    """USER.md's phase line, as the highest-priority enabled block that owns it
    says it is (§41.4). A run writes it when a stage moves; this writes it when
    a block is added, edited or switched on — otherwise the partner model's
    line would stand until the first move, in a file the partner model no
    longer keeps. `writer(rel, text)` is her running vault's gated write."""
    if not (spec.enabled and "phase" in spec.writes and spec.phase_line):
        return False
    vault = Path(vault)
    line = phase_line(vault) or render(spec.phase_line, spec,
                                       read_state(vault, spec, now=now)["values"])
    path = vault / "soul" / "USER.md"
    if not line or not path.is_file():
        return False
    current = path.read_text(encoding="utf-8")
    updated = _replace_phase_section(current, line) if current.strip() else current
    if updated == current:
        return False
    if writer is not None:
        writer("soul/USER.md", updated)
    else:
        atomic_write(path, updated)
    return True
