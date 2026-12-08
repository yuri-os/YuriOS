"""A mind's tick never fsyncs on the event loop (SPEC §15.4, §16.1, §19, §24.2).

A host is one process: every character's room, and the view socket of every
World on the node, run on one event loop. An fsync costs a tenth of a second
on a slow disk (an NTFS mount measured 35–115 ms), and a tick used to make
three of them on the loop as a matter of course, and four more when you walked
into or out of her earshot in a World. The World view froze each time, then
jumped to where you already were.

The check is by thread rather than by source, so it also catches an fsync
reached indirectly, through a helper that does not say it writes.
"""
from __future__ import annotations

import os
import threading

from yurios.mind.util import StateFile, read_json

from .conftest import make_mind


def _watch_fsync(monkeypatch) -> tuple[list[int], list[int]]:
    """Record every fsync as made on this (the loop's) thread or another."""
    loop_thread = threading.get_ident()
    on_loop: list[int] = []
    off_loop: list[int] = []
    real = os.fsync

    def watched(fd):
        (on_loop if threading.get_ident() == loop_thread else off_loop).append(fd)
        return real(fd)

    monkeypatch.setattr(os, "fsync", watched)
    return on_loop, off_loop


async def test_walking_in_and_out_of_her_earshot_fsyncs_nothing_on_the_loop(
        cfg, seeded_vault, monkeypatch):
    rig = make_mind(cfg, seeded_vault)
    on_loop, off_loop = _watch_fsync(monkeypatch)

    for _ in range(2):
        # What WorldBridge posts as you walk up to her, and as she moves.
        rig.mind.bus.post("user_present", {"viewers": 0, "spatial": True},
                          source="world")
        rig.mind.bus.post("user_nearby", {"world": "lakeside-cottage",
                                          "unit": "cottage", "who": "Grant"},
                          source="world")
        rig.mind.bus.post("world_arrived", {"place": "the dock",
                                            "location": {"room": "outside"},
                                            "world": "lakeside-cottage"},
                          source="world")
        await rig.mind.tick()
        rig.mind.bus.post("user_absent", {}, source="world")
        await rig.mind.tick()

    assert on_loop == [], f"{len(on_loop)} fsync(s) ran on the event loop"
    # …and the durable state is still written durably, just elsewhere.
    assert off_loop, "the tick wrote no state at all"
    engine = read_json(rig.mind.state_path, {})
    assert engine["bus_offset"] == rig.mind.offset == len(rig.mind.bus)
    world = read_json(seeded_vault / "world" / "state.json", {})
    assert world["user_present"] is False
    assert world["location"] == {"room": "outside"}


def test_a_state_file_lands_the_newest_save_and_loads_it_back(tmp_path):
    """Saves return before the write, so a reader must not see an older one
    over a newer one, and a mind rebuilt in-process must read the last."""
    path = tmp_path / "state" / "engine.json"
    first = StateFile(path)
    for n in range(50):
        first.save({"n": n})
    assert StateFile(path).load() == {"n": 49}
    first.flush()
    assert read_json(path) == {"n": 49}
