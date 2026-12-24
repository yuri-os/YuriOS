"""A character's blocks as files a person edits (SPEC §41.1, §41.7).

The runtime's routes (`world/routes/blocks.py`, while she runs) and the
host's (`world/host/blocks.py`, with her stopped too) are two doors onto the
same folder, so the operations live here once: validate the whole block
before any byte lands, write through her running vault when there is one (so
the write marks it dirty and the next commit is honest), and stamp who did it.

Validation is `blocks.spec`'s, never a second opinion: a folder this accepts
is one the runner and the soul reader will load.
"""
from __future__ import annotations

import asyncio
import io
import logging
import zipfile
from pathlib import Path

from yurios import blocks
from yurios.blocks.spec import (BLOCK_FILE, MAX_FILE_CHARS, MAX_OVERLAYS,
                                NAME_RE, BlockError, valid_rel)
from yurios.blocks.state import set_values
from yurios.blocks.store import read_files, state_path, state_text

log = logging.getLogger("world.blocks")

#: One import upload. A block is a few kilobytes of prompt; anything near
#: this is not one.
MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_IMPORT_TOTAL_BYTES = 8 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 256


class NotABlock(LookupError):
    pass


def check_name(name: str) -> str:
    if not NAME_RE.match(name or ""):
        raise BlockError("a block name is lowercase letters, digits, - and _, "
                         "starting with a letter or digit (it becomes "
                         "vault/blocks/<name>/)")
    return name


def _writer(mind):
    if mind is None:
        return None
    return lambda rel, text: mind.vault.write(rel, text)


def save(vault: Path, name: str, files: dict[str, str], *, now: float,
         author: str = "you", mind=None) -> tuple[blocks.BlockSpec, bool]:
    """Write the whole folder. A new block is stamped with `author`; an
    existing one keeps its state and its stamp — editing a card's block does
    not make it yours, and does not reset where she is in it."""
    check_name(name)
    vault = Path(vault)
    created = not (blocks.root(vault) / name / BLOCK_FILE).is_file()
    if created:
        spec = blocks.install(vault, name, files, author=author, now=now,
                              writer=_writer(mind))
    else:
        spec = blocks.write_block(vault, name, files, writer=_writer(mind))
        if not spec.enabled and state_path(vault, name).is_file():
            state = blocks.read_state(vault, spec, now=now)
            if state.get("pending") is not None:
                state["pending"] = None
                _write_state(vault, name, state, mind)
    sync_phase(vault, spec, mind=mind, now=now)
    return spec, created


def save_one(vault: Path, name: str, rel: str, text: str, *, now: float,
             mind=None) -> blocks.BlockSpec:
    """One file of an existing block, validated as part of the whole."""
    check_name(name)
    if not valid_rel(rel):
        raise BlockError(f"{rel}: a block holds BLOCK.md and overlays/<value>.md, "
                         "nothing else")
    files = read_files(Path(vault), name)
    if not files:
        raise NotABlock(name)
    files[rel] = text
    spec, _ = save(vault, name, files, now=now, mind=mind)
    return spec


def remove(vault: Path, name: str, rel: str | None = None, *, now: float,
           mind=None) -> bool:
    """The whole block (and its state), or one overlay file of it."""
    check_name(name)
    vault = Path(vault)
    if rel is None:
        gone = blocks.delete_block(vault, name)
        if gone and mind is not None:
            mind.vault.mark_dirty()
        return gone
    if rel == BLOCK_FILE:
        raise BlockError("BLOCK.md is the block — delete the block instead")
    files = read_files(vault, name)
    if rel not in files:
        return False
    del files[rel]
    save(vault, name, files, now=now, mind=mind)
    if mind is not None:
        mind.vault.mark_dirty()
    return True


def toggle(vault: Path, name: str, enabled: bool, *, now: float, mind=None) -> None:
    files = read_files(Path(vault), check_name(name))
    if BLOCK_FILE not in files:
        raise NotABlock(name)
    files[BLOCK_FILE] = blocks.set_enabled(files[BLOCK_FILE], enabled)
    save(vault, name, files, now=now, mind=mind)    # syncs the phase line on


def set_owner(vault: Path, name: str, switches: dict, *, now: float,
              mind=None) -> dict:
    """The owner-only switches (§41.5): only a person, through these routes,
    sets them — a block's file and a card never can."""
    block = blocks.get(Path(vault), check_name(name))
    if block is None or block.spec is None:
        raise NotABlock(name)
    state = blocks.read_state(Path(vault), block.spec, now=now)
    for key in ("auto_apply", "panel"):
        if key in switches:
            state["owner"][key] = bool(switches[key])
    _write_state(vault, name, state, mind)
    return state["owner"]


def set_state(vault: Path, name: str, values: dict, *, now: float,
              hold: bool | None = None) -> tuple[dict, list]:
    """A person's edit with no mind running: the same schema check
    `BlockEngine.set_state` runs, straight to the file."""
    block = blocks.get(Path(vault), check_name(name))
    if block is None or block.spec is None:
        raise NotABlock(name)
    state = blocks.read_state(Path(vault), block.spec, now=now)
    new, moves = set_values(block.spec, state, values, now=now, hold=hold)
    _write_state(vault, name, new, None)
    if any(m["var"] == block.spec.gate_var for m in moves):
        sync_phase(vault, block.spec, mind=None, now=now)
    return new, moves


async def person_sets(vault: Path, name: str, values: dict, *, now: float,
                      hold: bool | None = None, mind=None, hub=None,
                      asks=None) -> dict:
    """A person's edit, whole: the state, the journal line when she is there
    to keep one, and the commit. The mind page's route and the house's both
    come through here, so a style chosen in either is the same edit."""
    if mind is not None and getattr(mind, "blocks", None) is not None:
        res = mind.blocks.set_state(name, values, hold=hold, publish=False)
        for line in res["journal"]:
            await mind.journal.write(line)
        state, moves = res["state"], res["moves"]
    else:
        state, moves = set_state(vault, name, values, now=now, hold=hold)
    what = "; ".join(f"{m['var']} {_said(m['to'])}" for m in moves) or "nothing new"
    message = (f"blocks: you left {name} to her" if hold is False and not moves
               else f"blocks: you set {name} — {what}")
    await commit(vault, mind, message, name=name, hub=hub, asks=asks)
    return {"name": name, "state": state, "moves": moves}


def _said(value) -> str:
    """A value as the history says it: a flags list as `[a, b]`, not a repr."""
    return "[" + ", ".join(map(str, value)) + "]" if isinstance(value, list) else str(value)


def sync_phase(vault: Path, spec, *, mind=None, now: float) -> None:
    """`blocks.sync_phase`, through her running vault when she has one."""
    writer = None
    if mind is not None:
        def writer(rel: str, text: str) -> None:
            mind.vault.write(rel, text, gate=True)
    blocks.sync_phase(Path(vault), spec, now=now, writer=writer)


def _write_state(vault: Path, name: str, state: dict, mind) -> None:
    if mind is not None:
        mind.vault.write(f"state/blocks/{name}.json", state_text(state))
    else:
        blocks.write_state(Path(vault), name, state)


async def commit(vault: Path, mind, message: str, *, name: str = "",
                 hub=None, asks=None, publish: bool = True) -> None:
    """A person did this, so it is filed now (AGENTS: the line is what the
    message names) — through her running vault when she has one — and said
    on the one bus as a `block` event (§41.7), so every room showing her
    blocks redraws rather than polls. `hub` is the runtime's: a character
    whose mind is off still has rooms open. `asks` is hers too
    (world/asks.py): an edit that cleared or replaced a parked stage, or
    switched its block off, takes the question out of her chat as well."""
    hub = hub if hub is not None else getattr(mind, "hub", None)
    if publish and hub is not None:
        hub.publish("block", {"name": name, "change": message, "by": "you"})
    try:
        if mind is not None:
            mind.vault.mark_dirty()
            await asyncio.to_thread(mind.vault.commit_if_dirty, message, now=True)
        else:
            from yurios.app import vaultgit
            await asyncio.to_thread(vaultgit.commit, Path(vault), message, now=True)
    except Exception:  # noqa: BLE001 — the write already landed
        log.exception("could not commit %s", message)
    if asks is not None:
        try:
            await asyncio.to_thread(asks.sync)
        except Exception:  # noqa: BLE001 — the chat catches up on her next tick
            log.warning("couldn't bring the chat's asks up to date", exc_info=True)


# ------------------------------------------------------------- moving them


def zip_blocks(vault: Path, names: list[str]) -> bytes:
    """`<name>/BLOCK.md`, `<name>/overlays/*.md` — never state, never notes:
    where she is in a block is hers and yours, not the design's (§41.8)."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in names:
            for rel, text in sorted(read_files(Path(vault), name).items()):
                archive.writestr(f"{name}/{rel}", text)
    return buffer.getvalue()


def read_upload(data: bytes, filename: str) -> dict[str, dict[str, str]]:
    """Blocks from one upload: a zip of `<name>/BLOCK.md` folders, or a bare
    BLOCK.md (named after its file, `slow-burn.md` → slow-burn).

    Bounded as it is read, not as the archive claims: a member's declared size
    is the uploader's word, so each one is streamed against what is left of
    the budget, and the first byte past it refuses the whole upload."""
    if len(data) > MAX_IMPORT_BYTES:
        raise BlockError(f"{filename} is larger than an import may be")
    out: dict[str, dict[str, str]] = {}
    if not data.startswith(b"PK"):
        text = data.decode("utf-8", errors="replace")
        stem = Path(filename).stem.lower()
        name = blocks.front_name(text) or (stem if stem != "block" else "imported")
        out[name] = {BLOCK_FILE: text}
        return out
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members) > MAX_ARCHIVE_MEMBERS:
                raise BlockError(f"{filename} holds too many files to be blocks")
            for info in members:
                if info.is_dir():
                    continue
                parts = Path(info.filename).parts
                if len(parts) < 2:
                    continue
                name, rel = parts[0], "/".join(parts[1:])
                if not NAME_RE.match(name) or not valid_rel(rel):
                    continue
                if info.flag_bits & 1:
                    raise BlockError(f"{filename} is encrypted, and blocks are not")
                folder = out.setdefault(name, {})
                if len(folder) > MAX_OVERLAYS:
                    raise BlockError(f"{name}: more files than a block may hold")
                limit = min(MAX_FILE_CHARS * 4, MAX_IMPORT_TOTAL_BYTES - total)
                content = bytearray()
                with archive.open(info) as stream:
                    while chunk := stream.read(min(65536, limit - len(content) + 1)):
                        content.extend(chunk)
                        if len(content) > limit:
                            raise BlockError(f"{filename} expands past what an "
                                             "import may be")
                total += len(content)
                folder[rel] = content.decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError, EOFError) as e:
        raise BlockError(f"{filename} is not a zip archive that can be read") from e
    return out
