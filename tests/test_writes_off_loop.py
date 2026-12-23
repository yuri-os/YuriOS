"""Nothing syncs the disk on the event loop (SPEC §15.4, §16.1, §19, §24.2).

A host is one process: every character's room, and the view socket of every
World on the node, run on one event loop. An fsync costs a tenth of a second
on a slow disk (an NTFS mount measured 35–115 ms), and an index commit makes
several. A tick used to make three of them on the loop as a matter of course,
four more when you walked into or out of her earshot in a World, and a chat
turn about eighteen. The World view froze each time, then jumped to where you
already were.

The checks are by thread rather than by source, so they also catch a sync
reached indirectly, through a helper that does not say it writes.
"""
from __future__ import annotations

import asyncio
import os
import threading
import time
import traceback

import pytest

from yurios.app.memory.index import ChunkIndex
from yurios.mind.policy import IDLE
from yurios.mind.util import StateFile, read_json

from .conftest import CannedChat, FakeEmbedder, FakeUtility, make_mind


def _on_a_loop() -> bool:
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return False
    return True


def _where() -> str:
    frames = traceback.extract_stack(limit=8)[:-2]
    return " <- ".join(f"{f.name}@{os.path.basename(f.filename)}:{f.lineno}"
                       for f in reversed(frames))


def _watch_syncs(monkeypatch) -> tuple[list[str], list[str], dict]:
    """Record every fsync and index commit as made on a loop's thread or not.

    The index is SQLite, which syncs from C, where patching `os.fsync` cannot
    see it: its writes are watched at the method instead.
    """
    on_loop: list[str] = []
    off_loop: list[str] = []
    armed = {"on": True}

    def note() -> None:
        if armed["on"]:
            (on_loop if _on_a_loop() else off_loop).append(_where())

    real_fsync = os.fsync

    def fsync(fd):
        note()
        return real_fsync(fd)

    real_upsert = ChunkIndex.upsert

    def upsert(self, **kw):
        note()
        return real_upsert(self, **kw)

    monkeypatch.setattr(os, "fsync", fsync)
    monkeypatch.setattr(ChunkIndex, "upsert", upsert)
    return on_loop, off_loop, armed


async def test_walking_in_and_out_of_her_earshot_syncs_nothing_on_the_loop(
        cfg, seeded_vault, monkeypatch):
    rig = make_mind(cfg, seeded_vault)
    on_loop, off_loop, _ = _watch_syncs(monkeypatch)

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

    assert on_loop == [], "synced on the event loop:\n" + "\n".join(on_loop)
    # …and the durable state is still written durably, just elsewhere.
    assert off_loop, "the tick wrote no state at all"
    engine = read_json(rig.mind.state_path, {})
    assert engine["bus_offset"] == rig.mind.offset == len(rig.mind.bus)
    world = read_json(seeded_vault / "world" / "state.json", {})
    assert world["user_present"] is False
    assert world["location"] == {"room": "outside"}


def _a_finished_day(vault) -> None:
    day = vault / "memory" / "episodic" / "2026-07-05.md"
    day.parent.mkdir(parents=True, exist_ok=True)
    day.write_text("### 09:00  Sam: remember I like tea ⇄ Yuri: I will\n",
                   encoding="utf-8")


def _settled(rt, turns: int, deadline: float) -> None:
    """Wait for the mind to have ticked over `turns` committed turns, and for
    that tick to have finished."""
    while time.monotonic() < deadline:
        sensed = [s["type"] for t in rt.mind.trace.tail(50) for s in t["sensed"]]
        if (sensed.count("turn_committed") >= turns and rt.mind._tick_task is None
                and rt.mind.offset == len(rt.mind.bus)):
            return
        time.sleep(0.02)
    raise AssertionError("the mind never ticked over the turn")


def test_a_chat_turn_and_the_tick_after_it_sync_nothing_on_the_loop(
        cfg, seeded_vault, monkeypatch):
    pytest.importorskip("fastapi")
    from starlette.testclient import TestClient

    from yurios.world.main import create_app

    app = create_app(
        cfg.model_copy(update={
            "tools_backend": "off", "vault_dir": seeded_vault,
            "embed_dim": FakeEmbedder.dim,
            "corpus_dir": seeded_vault.parent / "corpus",
            "trace_dir": seeded_vault.parent / "traces"}),
        # A promise, so the tick after the turn files a goal and journals it.
        chat_model=CannedChat("[happy] I'll remind you about the tea tomorrow "
                              "morning, promise."),
        utility_model=FakeUtility(), embedder=FakeEmbedder())
    on_loop, off_loop, armed = _watch_syncs(monkeypatch)
    armed["on"] = False
    with TestClient(app) as c:
        rt = c.app.state.rt
        deadline = time.monotonic() + 30
        # A new Vault's first turn adds the logs' lines to state/.gitignore,
        # once in its life; that is not what this guards.
        assert c.post("/api/chat", json={"text": "hi there",
                                          "channel": "browser"}).status_code == 200
        _settled(rt, 1, deadline)
        armed["on"] = True
        for n, text in enumerate(("how was your day?",
                                  "can you remind me about the tea tomorrow?"), 2):
            assert c.post("/api/chat", json={"text": text,
                                              "channel": "browser"}).status_code == 200
            _settled(rt, n, deadline)
        armed["on"] = False
        goals = [g.text for g in rt.mind.goals.all()]

    assert on_loop == [], "synced on the event loop:\n" + "\n".join(on_loop)
    assert off_loop, "the turns wrote nothing at all"
    assert goals, "the promise was never filed, so its writes went unwatched"
    day = sorted((seeded_vault / "memory" / "episodic").glob("*.md"))[-1]
    diary = day.read_text(encoding="utf-8")
    assert diary.count("how was your day?") == 1
    assert diary.count("remind me about the tea tomorrow?") == 1


async def _a_goal_step_a_message_and_a_night(rig, vault) -> None:
    """The three things the mind does that change the most files."""
    rig.mind.goals.add("work out the kettle question", kind="task", priority=0.9,
                       provenance="user:asked")
    rig.mind.activity.state = IDLE
    rig.mind.activity.last_user_msg = rig.mind._last_turn_end = \
        rig.clock.now() - 6 * 3600
    trace = await rig.mind.tick()
    assert trace["acted"]["what"] == "goal_work"

    rig.mind.goals.add("ask how it went", kind="reach_out", priority=0.95,
                       provenance="user:asked",
                       meta={"say": "How did it go?", "decided": True})
    for _ in range(4):
        await rig.mind.tick()
    assert [m["text"] for m in rig.post.proactive()] == ["How did it go?"]

    assert (await rig.mind.dream_now()).jobs


async def test_her_own_work_syncs_nothing_on_the_loop(cfg, seeded_vault, monkeypatch):
    """`goals.md` was rewritten on the loop a dozen times a step, and a night's
    ledgers with it."""
    rig = make_mind(cfg, seeded_vault)
    _a_finished_day(seeded_vault)
    on_loop, off_loop, _ = _watch_syncs(monkeypatch)
    await _a_goal_step_a_message_and_a_night(rig, seeded_vault)
    assert on_loop == [], "synced on the event loop:\n" + "\n".join(on_loop)
    assert off_loop
    # …and it is all on disk by the time the work is over, not merely queued.
    text = (seeded_vault / "goals.md").read_text(encoding="utf-8")
    assert "kettle" in text and "state: done" in text
    night = read_json(seeded_vault / "state" / "dream_jobs.json", {})
    assert night["jobs"]["consolidate"]["runs"] == 1
    assert read_json(seeded_vault / "state" / "dream_progress.json", {})[
        "consolidated_days"] == ["2026-07-05"]


async def test_a_slow_disk_does_not_stop_the_node_while_she_works(
        cfg, seeded_vault, monkeypatch):
    """The same work, on a disk that takes a while over every sync, with a
    heartbeat beside it standing in for everybody else's room."""
    rig = make_mind(cfg, seeded_vault)
    _a_finished_day(seeded_vault)
    slow = 0.15
    real = os.fsync

    def crawl(fd):
        time.sleep(slow)
        return real(fd)

    monkeypatch.setattr(os, "fsync", crawl)
    gaps = []

    async def heartbeat():
        last = time.monotonic()
        while True:
            await asyncio.sleep(0.005)
            now = time.monotonic()
            gaps.append(now - last)
            last = now

    beat = asyncio.create_task(heartbeat())
    started = time.monotonic()
    try:
        await _a_goal_step_a_message_and_a_night(rig, seeded_vault)
    finally:
        beat.cancel()
    assert time.monotonic() - started > 4 * slow, "nothing was slow"
    # One blocked sync is a gap of at least `slow`. Counted, so that one pause
    # of a loaded machine is not a failure.
    assert sum(g >= slow for g in gaps) <= 1, f"the loop stood still: {max(gaps):.2f}s"


async def test_a_goal_changed_on_the_loop_reads_back_at_once(cfg, seeded_vault):
    """The write is queued; the store's own next read must not miss it."""
    goals = make_mind(cfg, seeded_vault).mind.goals
    goal = goals.add("water the fern", provenance="user:asked")
    for n in range(20):
        goals.update(goal.id, meta={"steps": n})
        assert goals.get(goal.id).steps == n


def test_a_state_file_lands_the_newest_save_and_loads_it_back(tmp_path):
    """Saves return before the write, so a reader must not see an older one
    over a newer one, and an owner rebuilt in-process must read the last."""
    path = tmp_path / "state" / "engine.json"
    first = StateFile(path)
    for n in range(50):
        first.save({"n": n})
    assert StateFile(path).load() == {"n": 49}
    first.flush()
    assert read_json(path) == {"n": 49}


def test_appends_to_one_file_from_many_threads_keep_every_line(tmp_path):
    """The diary is appended by read-and-rewrite, from the turn's worker and
    the mind's at once; without the file's lock one rewrite drops the other's
    line."""
    from yurios.app import vaultgit

    path = tmp_path / "memory" / "episodic" / "2026-12-08.md"
    lines = [f"line {n}\n" for n in range(40)]
    threads = [threading.Thread(target=vaultgit.atomic_append, args=(path, line))
               for line in lines]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(path.read_text(encoding="utf-8").splitlines(keepends=True)) \
        == sorted(lines)
