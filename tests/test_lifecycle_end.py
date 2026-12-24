"""What happens when a long-lived part of a runtime ends (SPEC §10.6, §29.5).

Each of these ended quietly: a mind that died still reported "running", a Stop
closed the camera and the research desk under a mind still ticking, and a map
importer outlived the house that started it.
"""
from __future__ import annotations

import asyncio
import os
import sys

import pytest

from yurios.sim import WorldRegistry, WorldSupervisor
from yurios.sim import supervisor as supervisor_module
from yurios.world.main import create_app
from yurios.world.routes.health import _degradations

from .conftest import CannedChat, FakeEmbedder, FakeUtility


@pytest.fixture
def runtime(cfg, seeded_vault):
    app_cfg = cfg.model_copy(update={
        "mind_enabled": True, "vault_dir": seeded_vault, "tools_backend": "off",
        "embed_dim": FakeEmbedder.dim,
        "corpus_dir": seeded_vault.parent / "corpus",
        "trace_dir": seeded_vault.parent / "traces"})
    return create_app(app_cfg, chat_model=CannedChat(), utility_model=FakeUtility(),
                      embedder=FakeEmbedder(), manage_lifespan=False).state.rt


async def _until(condition, seconds: float = 5.0):
    async with asyncio.timeout(seconds):
        while not condition():
            await asyncio.sleep(0.01)


async def test_a_mind_that_dies_is_reported_and_can_be_started_again(runtime, monkeypatch):
    await runtime.start_async()
    try:
        assert runtime.mind_status == "running"
        assert not [d for d in _degradations(runtime) if d.startswith("mind")]

        # `run` survives a failed tick; a failure around one is what ends it.
        def broken():
            raise RuntimeError("the cadence is gone")
        monkeypatch.setattr(runtime.mind, "cadence", broken)
        runtime.mind.bus.wake.set()
        await _until(lambda: runtime.mind_status != "running")

        assert runtime.mind_status == "failed: RuntimeError: the cadence is gone"
        assert f"mind: {runtime.mind_status}" in _degradations(runtime)
        line = next(s for s in runtime.boot.snapshot()["services"] if s["key"] == "mind")
        assert line["state"] == "failed"
        assert runtime.world_driver_mode() == "schedule"

        monkeypatch.undo()
        await runtime.set_mind_enabled(True)
        assert runtime.mind_status == "running" and not runtime._mind_task.done()
    finally:
        await runtime.stop_async()


async def test_pausing_and_stopping_her_mind_are_not_failures(runtime):
    await runtime.start_async()
    await runtime.set_mind_enabled(False)
    await asyncio.sleep(0)
    assert runtime.mind_status == "paused"
    await runtime.set_mind_enabled(True)
    await runtime.stop_async()
    await asyncio.sleep(0)
    assert runtime.mind_status == "running"        # as it was when she was stopped


async def test_stop_ends_her_mind_before_it_closes_what_she_acts_through(runtime):
    await runtime.start_async()
    task, order = runtime._mind_task, []

    class Closes:
        def __init__(self, name, inner=None):
            self.name, self.inner = name, inner

        def __getattr__(self, attr):
            return getattr(self.inner, attr)

        async def close(self):
            order.append((self.name, task.done()))

        async def stop_all(self):
            order.append((self.name, task.done()))

    runtime.selfies = Closes("selfies", runtime.selfies)
    runtime.research = Closes("research", runtime.research)
    runtime.channels = Closes("channels", runtime.channels)
    await runtime.stop_async()
    assert sorted(order) == [("channels", True), ("research", True), ("selfies", True)]


@pytest.mark.skipif(os.name != "posix", reason="process groups")
async def test_stopping_the_house_ends_a_map_import(tmp_path, monkeypatch):
    """The importer runs in a session of its own, so only we can end it — and
    whatever it started."""
    pids = tmp_path / "pids"
    script = tmp_path / "importer.py"
    script.write_text(
        "import os, subprocess, sys, time\n"
        "kid = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
        f"open({str(pids)!r} + '.part', 'w').write(f'{{os.getpid()}} {{kid.pid}}')\n"
        f"os.rename({str(pids)!r} + '.part', {str(pids)!r})\n"
        "time.sleep(60)\n")
    real = asyncio.create_subprocess_exec

    async def importer(*argv, **kwargs):
        return await real(sys.executable, str(script), **kwargs)

    monkeypatch.setattr(supervisor_module, "resolve_node_bin", lambda configured: "node")
    monkeypatch.setattr(supervisor_module, "scaffold_world_project", lambda *a, **k: "map")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", importer)
    worlds = WorldSupervisor(WorldRegistry(tmp_path / "data"), engine_dir=tmp_path,
                             library_dir=tmp_path)
    job = worlds.submit_create_job(kind="real_place", name="Kyoto", lat=35.0, lon=135.7)
    try:
        await _until(pids.exists, 20)
        parent, child = map(int, pids.read_text().split())
    finally:
        await worlds.stop_all()

    def gone(pid: int) -> bool:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        return False

    assert gone(parent)
    await _until(lambda: gone(child))              # reaped by init, a moment later
    assert job.status == "failed" and job.error == "stopped before it finished"
