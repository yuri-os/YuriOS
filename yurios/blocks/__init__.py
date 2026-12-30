"""Blocks: authored change over time (SPEC §41).

A block is a standing evaluation — a prompt on a trigger that reads what
happened and keeps state — whose state can select authored overlays over her
persona and render a short block into every prompt. The slow-burn character is
the first one: a stranger who becomes close over weeks, through stages with
gates the model cannot argue past.

This is a low package. It imports `yaml`, the standard library and
`characters.soulfiles` (the one markdown parser), and nothing above it, because
`app/core/soul.py` reads overlays through it, `app/memory/partner.py` asks it
who owns the phase line, and the card exporter reads its folders — three layers
that must not reach into `mind`, where the runs happen (`mind/blockwork.py`).
"""
from __future__ import annotations

from .overlay import OverlayReader, OverlaySet
from .spec import (BLOCK_FILE, BLOCKS_DIR, IDENTITY_WRITES, NAME_RE, NEEDS_OWNER,
                   OVERLAY_TARGETS, WRITES, BlockError, BlockSpec, Overlay,
                   owner_approval_reasons, parse_block, parse_overlay, valid_rel,
                   validate_block_file, validate_files)
from .store import (DEFAULT_INJECT_CHARS, LIBRARY, Block, delete_block, ensure_dir,
                    front_name, get, injects, install, library, library_files, load,
                    on_your_mind, overlay_set, owned_slots, phase_line, prompt_injects, read_files,
                    read_state, root, runs_on, set_enabled, set_name, sync_phase,
                    write_block, write_state)

__all__ = [
    "BLOCK_FILE", "BLOCKS_DIR", "DEFAULT_INJECT_CHARS", "IDENTITY_WRITES", "LIBRARY",
    "NAME_RE", "NEEDS_OWNER", "OVERLAY_TARGETS", "WRITES", "Block", "BlockError",
    "BlockSpec", "Overlay", "OverlayReader", "OverlaySet", "delete_block",
    "ensure_dir", "front_name", "get", "injects", "install", "library", "library_files",
    "load", "on_your_mind", "overlay_set", "owned_slots", "owner_approval_reasons",
    "parse_block", "parse_overlay",
    "phase_line", "prompt_injects", "read_files", "read_state", "root", "runs_on", "set_enabled",
    "set_name", "sync_phase", "valid_rel", "validate_block_file", "validate_files",
    "write_block", "write_state",
]
