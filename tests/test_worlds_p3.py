"""Offline P3 tests: embodied mind perception, native MCP world tools, outcomes, schedule fallback, reflexes, and world weather (SPEC §40.8)."""
from __future__ import annotations

import asyncio
import json
import random
import shutil
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from tests.conftest import CannedChat, FakeEmbedder, make_mind
from yurios.characters.bodylib import BodyLibrary
from yurios.characters.models import (
    CharacterPaths,
    CharacterRecord,
    DisplayMetadata,
    LifecycleFlags,
    ResidenceBinding,
)
from yurios.characters.registry import CharacterRegistry
from yurios.kernel.clock import VirtualClock
from yurios.mind import handwork
from yurios.mind.policy import DORMANT, IDLE, appraise_signal
from yurios.mind.signals import SIGNAL_TYPES, Signal
from yurios.sim import FakeWorld, WorldLifecycle, WorldRecord, WorldRegistry, WorldSupervisor
from yurios.world.config import Config
from yurios.world.host.hosting import CharacterHost
from yurios.world.host.world_bridge import WorldBridge
from yurios.world.tools.client import ToolSpec, result_text
from yurios.world.tools.server import build_server


class _InMemoryMcpRunner:
    """Thin ToolRunner over FastMCP's in-memory session (zero subprocess, zero HTTP)."""

    def __init__(self, session) -> None:
        self._session = session
        self._specs: list[ToolSpec] = []

    async def start(self) -> list[ToolSpec]:
        listed = await self._session.list_tools()
        self._specs = [
            ToolSpec(
                name=t.name,
                description=t.description or "",
                schema=dict(t.inputSchema or {}),
            )
            for t in listed.tools
        ]
        return list(self._specs)

    async def call(self, tool: str, args: dict[str, Any]) -> str:
        res = await self._session.call_tool(tool, args)
        text = result_text(res)
        if getattr(res, "isError", False):
            raise RuntimeError(text)
        return text

    async def close(self) -> None:
        return None


def _base_cfg(tmp_path: Path, **extra: Any) -> Config:
    params: dict[str, Any] = {
        "_env_file": None,
        "data_dir": tmp_path / "data",
        "vault_dir": tmp_path / "vault",
        "tool_log_dir": tmp_path / "tool-logs",
        "trace_dir": tmp_path / "traces",
        "corpus_dir": tmp_path / "corpus",
        "tools_backend": "off",
        "stt_backend": "fake",
        "tts_backend": "fake",
        "vad_backend": "fake",
        "embed_backend": "fake",
        "mind_enabled": False,
        "chat_model": "NONE",
    }
    params.update(extra)
    return Config(**params)


def _resident_host(tmp_path: Path, seeded_vault: Path, clock: VirtualClock):
    """Build a CharacterHost + WorldSupervisor (FakeWorld) + WorldBridge for offline P3 tests."""
    cfg = _base_cfg(
        tmp_path,
        embed_dim=FakeEmbedder.dim,
        voice_preload=False,
        tray_enabled=False,
        selfie_backend="off",
        search_backend="off",
        chat_model="NONE",
        lmstudio_preload=False,
    )
    cfg.data_dir.mkdir(parents=True, exist_ok=True)
    reg = CharacterRegistry(cfg.data_dir)
    paths = CharacterPaths.under(cfg.data_dir / "characters" / "yuri")
    shutil.copytree(seeded_vault, paths.vault)
    rec = CharacterRecord(
        id="yuri",
        display=DisplayMetadata(name="Yuri", description="resident"),
        paths=paths,
        lifecycle=LifecycleFlags(enabled=True, autostart=False, review_required=False),
        residence=ResidenceBinding(world="house", unit="unit-20a"),
    )
    reg.add(rec)

    wreg = WorldRegistry(cfg.data_dir)
    wreg.add(
        WorldRecord(
            id="house",
            name="House Tower",
            project="worlds/house/project",
            scene="house-tower",
            lifecycle=WorldLifecycle(enabled=True, autostart=False),
        )
    )
    fakes: dict[str, FakeWorld] = {}

    def _spawn(wrec, _proj: Path, autosave: Path, on_msg):
        fw = FakeWorld(wrec, autosave_path=autosave, on_message=on_msg)
        fakes[wrec.id] = fw
        return fw

    supervisor = WorldSupervisor(
        wreg,
        engine_dir=Path(__file__).resolve().parent.parent / "engine",
        clock=clock,
        runner_factory=_spawn,
    )
    bodies = BodyLibrary(
        cfg.data_dir / "bodies",
        live2d_vendor_dir=tmp_path / "l2d",
        vrm_bundled=tmp_path / "vrm",
    )
    host = CharacterHost(cfg, reg, embedder=FakeEmbedder())
    bridge = WorldBridge(host, supervisor, bodies)
    return cfg, reg, host, supervisor, bridge, fakes


@pytest.mark.asyncio
async def test_mcp_world_tools_in_memory_contract_no_http(tmp_path: Path) -> None:
    """SPEC §7.5, §40.8: world tools are advertised only when world=True and validate purely in-memory."""
    off_srv = build_server(world=False, selfies=False, selfedit=False, goals=False)
    async with create_connected_server_and_client_session(off_srv._mcp_server) as s:
        off_names = {t.name for t in (await s.list_tools()).tools}
        for name in ("world_go_to", "world_approach", "world_use", "world_look_around"):
            assert name not in off_names

    on_srv = build_server(world=True, selfies=False, selfedit=False, goals=False)
    async with create_connected_server_and_client_session(on_srv._mcp_server) as s:
        on_runner = _InMemoryMcpRunner(s)
        on_specs = await on_runner.start()
        on_names = {sp.name for sp in on_specs}
        assert {"world_go_to", "world_approach", "world_use", "world_look_around"} <= on_names

        go = json.loads(await on_runner.call("world_go_to", {"place": "unit-21a"}))
        assert go["status"] == "queued"
        assert go["kind"] == "moveTo"
        assert go["target"] == "unit-21a"
        assert go["intent_id"].startswith("w-")

        home = json.loads(await on_runner.call("world_go_to", {"place": "home"}))
        assert home["kind"] == "goHome"

        approach = json.loads(await on_runner.call("world_approach", {"person": "Adia"}))
        assert approach["status"] == "queued"
        assert approach["kind"] == "approach"
        assert approach["target"] == "Adia"

        use = json.loads(await on_runner.call("world_use", {"object": "lift-call-20", "verb": "call"}))
        assert use["status"] == "queued"
        assert use["kind"] == "interact"
        assert use["target"] == "lift-call-20"
        assert use["verb"] == "call"

        look = json.loads(await on_runner.call("world_look_around", {}))
        assert look == {"status": "query", "kind": "look_around"}

        with pytest.raises(RuntimeError):
            await on_runner.call("world_go_to", {"place": "   "})


@pytest.mark.asyncio
async def test_perception_signals_situation_reflexes_and_weather_no_llm(
    cfg, seeded_vault, clock
) -> None:
    """SPEC §40.8: perception signals appraise with 0 LLM calls, situation derives residence/location/weather, reflexes use anchor."""
    for sig_type in ("world_arrived", "world_left", "intent_outcome", "user_nearby", "world_event", "world_closing"):
        assert sig_type in SIGNAL_TYPES

    rig = make_mind(
        cfg.model_copy(update={"world_resident": True, "mind_tools_enabled": False}),
        seeded_vault,
        clock,
        chat=CannedChat("unused"),
    )
    loop = rig.mind

    # 1. Set residence, perceived location, and world weather.
    loop.world.set_residence(world_id="house", world_name="House Tower", unit_id="unit-20a")
    loop.world.update_perception({
        "tick": 42,
        "location": {"building": "house-tower", "floor": 20, "unit": "unit-20a", "room": "Apt 20A"},
        "nearby_actors": [{"id": "player", "name": "User", "distance": 2.0}],
        "nearby_objects": [{"id": "unit-20a.window", "label": "window", "distance": 1.8, "verbs": ["go_to", "look_at"]}],
        "actions": ["moveTo", "approach", "interact", "goHome", "stop"],
        "heard": [],
    })
    loop.world.update_world_weather("storm")

    sit = loop.world.situation()
    assert "House Tower (unit-20a)" in sit
    assert "Apt 20A (unit-20a) on Floor 20" in sit
    assert "heavy rain" in sit.lower()

    # Closed-world / text-only context falls back to setting.md rather than world place.
    loop.world.observe(Signal("s0", "world_closing", "2026-01-01T00:00:00", {"detail": "stopped"}))
    loop.world.body_visible = lambda: False
    text_sit = loop.world.situation()
    assert "House Tower" not in text_sit
    loop.world.body_visible = lambda: True

    # 2. Blocked intent_outcome scores higher than done and reaches beliefs + journal with ZERO LLM calls.
    done_app = appraise_signal(Signal("s1", "intent_outcome", "2026-01-01T00:00:00", {"status": "done"}))
    fail_app = appraise_signal(Signal("s2", "intent_outcome", "2026-01-01T00:00:00", {"status": "blocked", "reason": "door locked"}))
    assert fail_app.score > done_app.score

    loop.bus.post("intent_outcome", {
        "intent_id": "w-99",
        "status": "blocked",
        "kind": "moveTo",
        "target": "unit-21a",
        "reason": "door locked",
    }, source="world")
    trace = await loop.tick()
    assert trace["acted"]["what"] == "noted"
    assert "blocked" in trace["acted"]["result"]
    assert any("door locked" in f.belief for f in loop.world.query("door locked"))

    # 3. REGULATE body reflexes use semantic `{anchor: "window"}` rather than hard-coded WINDOW_TARGET.
    q = loop.controller.hub.subscribe(viewer=False, body=False)
    loop.bus.post("user_present", {"spatial": True}, source="world")
    await loop.tick()
    loop.activity.state = IDLE
    loop._last_turn_end = clock.now() - 1000
    loop._next_body_act = 0.0

    class _FixedRng(random.Random):
        def choice(self, seq):
            return "rain_gaze" if "rain_gaze" in seq else seq[0]

    loop.rng = _FixedRng(0)
    loop._body_reflexes(clock.now())
    events = []
    while not q.empty():
        events.append(q.get_nowait())
    loop.controller.hub.unsubscribe(q)
    assert any(e.get("type") == "avatar" and e.get("op") == "look_at" and e.get("anchor") == "window" for e in events)
    assert not any(e.get("type") == "avatar" and e.get("op") == "look_at" and isinstance(e.get("target"), dict) for e in events)


@pytest.mark.asyncio
async def test_world_tools_end_to_end_dispatch_hydration_and_handwork(
    cfg, seeded_vault, clock
) -> None:
    """SPEC §7.5, §40.8: ToolBrain + mind/handwork hydrate world_look_around in-process and dispatch intents over host-v1."""
    resident_cfg = cfg.model_copy(update={
        "world_resident": True,
        # Her body is in a running World — what `Runtime.attach_world_hands` says
        # when the bridge wires her; this rig wires the brain directly.
        "world_embodied": True,
        "mind_tools_enabled": True,
        "mind_tool_allowlist": "world_look_around,world_go_to,world_approach,world_use",
    })

    class _ScriptedChat:
        def __init__(self, turns: list[str]) -> None:
            self._turns = list(turns)
            self.seen: list[list[dict[str, Any]]] = []

        async def stream(self, messages, **_kw):
            self.seen.append(list(messages))
            line = self._turns.pop(0) if self._turns else "done."
            for tok in line.split(" "):
                yield tok + " "

        async def complete(self, messages, **_kw):
            return self._turns.pop(0) if self._turns else "done."

    dispatched: list[dict[str, Any]] = []
    scripted = _ScriptedChat([
        'Let me check. [[world_look_around {}]]',
        'I see Adia nearby, and I will head to unit-21a. [[world_go_to {"place": "unit-21a"}]]',
        'On my way to unit-21a.',
    ])
    rig = make_mind(
        resident_cfg,
        seeded_vault,
        clock,
        chat=scripted,
    )
    loop = rig.mind
    loop.world.set_residence(world_id="house", world_name="House Tower", unit_id="unit-20a")
    loop.world.update_perception({
        "tick": 10,
        "location": {"building": "house-tower", "floor": 20, "unit": "unit-20a", "room": "Apt 20A"},
        "nearby_actors": [{"id": "adia", "name": "Adia", "distance": 3.2}],
        "nearby_objects": [{"id": "unit-20a.window", "label": "window", "distance": 2.0, "verbs": ["go_to", "look_at"]}],
        "actions": ["moveTo", "approach", "interact"],
        "heard": [],
    })
    loop.world.update_world_weather("rain")

    srv = build_server(world=True, selfies=False, selfedit=False, goals=False)
    async with create_connected_server_and_client_session(srv._mcp_server) as s:
        runner = _InMemoryMcpRunner(s)
        specs = await runner.start()
        loop.brain.set_tools(runner, specs)
        loop.brain.set_world_hands(dispatched.append, loop.world.perception_snapshot)
        for name in ("world_look_around", "world_go_to", "world_approach", "world_use"):
            loop.brain.guard.allow(name, 12)

        # 1. ToolBrain._execute hydrates world_look_around synchronously from WorldModelStore.
        sid = loop.brain.resolve_session(None)
        reply_chunks = [tok async for tok in loop.brain.stream_reply(sid, "look around and go to unit-21a")]
        reply = "".join(reply_chunks)
        assert "unit-21a" in reply
        assert len(dispatched) == 1
        assert dispatched[0]["kind"] == "moveTo"
        assert dispatched[0]["target"] == "unit-21a"

        # 2. Mind goal step invokes world_look_around & world_go_to via mind/handwork.dispatch.
        reach_look = await handwork.dispatch(loop, "world_look_around", {}, goal_id="g1")
        assert reach_look.verdict == "ok"
        looked = json.loads(reach_look.result)
        assert looked["status"] == "ok"
        assert looked["location"]["unit"] == "unit-20a"
        assert looked["weather"] == "rain"
        assert looked["nearby_actors"][0]["name"] == "Adia"

        reach_go = await handwork.dispatch(loop, "world_go_to", {"place": "window"}, goal_id="g1")
        assert reach_go.verdict == "ok"
        assert len(dispatched) == 2
        assert dispatched[1]["target"] == "window"


@pytest.mark.asyncio
async def test_bridge_outcomes_budget_exhaustion_and_schedule_fallback(
    tmp_path: Path, seeded_vault, clock: VirtualClock
) -> None:
    """SPEC §40.8: WorldBridge routes perception/outcomes/weather and switches driver to 'schedule' when mind is off, DORMANT, or budget-exhausted."""
    cfg, reg, host, supervisor, bridge, fakes = _resident_host(tmp_path, seeded_vault, clock)
    try:
        # 1. With MIND_ENABLED=false, WorldBridge spawns resident directly in 'schedule' driver mode.
        await host.start("yuri")
        rt = host.runtime("yuri")
        assert rt is not None
        assert rt.cfg.world_resident is True
        assert rt.world_driver_mode() == "schedule"

        supervisor.start_world("house")
        for _ in range(30):
            if supervisor.status("house").state == "RUNNING":
                break
            await asyncio.sleep(0.01)
        await bridge.sync_world_residents("house")

        fw = fakes["house"]
        assert fw.resident_drivers.get("yuri") == "schedule"

        # 2. Attach a real MindLoop to prove external -> schedule handoff on budget exhaustion & DORMANT.
        rig = make_mind(
            cfg.model_copy(update={"world_resident": True, "mind_enabled": True, "mind_daily_tokens": 100}),
            seeded_vault,
            clock,
            chat=CannedChat("ok"),
        )
        loop = rig.mind
        rt.mind = loop
        rt.mind_status = "running"
        await bridge.sync_world_residents("house")
        await asyncio.sleep(0.02)
        assert fw.resident_drivers.get("yuri") == "external"

        # Repeated 1 Hz `user` heartbeats MUST NOT re-trigger `sync_world_residents` / `resident.add` storms!
        adds_before = sum(1 for m in fw.received if m.get("type") == "resident.add")
        for _ in range(5):
            fw.advance(30)
        await asyncio.sleep(0.02)
        adds_after = sum(1 for m in fw.received if m.get("type") == "resident.add")
        assert adds_after == adds_before

        # World weather flows from FakeWorld -> WorldBridge -> WorldModelStore (no per-character rain op).
        fw.set_weather("rain")
        await asyncio.sleep(0.01)
        assert loop.world.world_weather == "rain"
        assert rt.controller.scene_state()["rain"] is None

        # Dispatching a blocked intent delivers intent_outcome(blocked) onto rt.signals!
        fw.blocked_targets.add("unit-21a")
        await fw.send({"type": "intent", "id": "w-blk", "actorId": "yuri", "kind": "moveTo", "target": "unit-21a"})
        await asyncio.sleep(0.01)
        batch, _ = rt.signals.next(0)
        assert any(s.type == "intent_outcome" and s.payload.get("status") == "blocked" for s in batch)

        # Exhaust budget -> REGULATE switches driver to 'schedule'!
        loop.budget.debit("x" * 600, "y" * 600)
        assert loop.budget.pressure() >= 1.0
        await loop.tick()
        await asyncio.sleep(0.02)
        assert fw.resident_drivers.get("yuri") == "schedule"

        # DORMANT also keeps 'schedule'.
        loop.activity.state = DORMANT
        assert loop.desired_world_driver() == "schedule"

        # Stopping the world posts world_closing signal to resident.
        await supervisor.stop_world("house")
        batch2, _ = rt.signals.next(0)
        assert any(s.type == "world_closing" for s in batch2)
    finally:
        await bridge.close()
        await supervisor.stop_all()
        await host.stop_all()


@pytest.mark.asyncio
async def test_a_resident_is_told_her_world_is_home_over_her_cards_room(cfg, seeded_vault, clock) -> None:
    """SPEC §2.5, §40.8: a running World names itself, says what it is, and outranks the card's room."""
    rig = make_mind(
        cfg.model_copy(update={"world_resident": True, "mind_tools_enabled": False}),
        seeded_vault, clock, chat=CannedChat("unused"),
    )
    world = rig.mind.world
    world.set_residence(world_id="lakeside-cottage", world_name="Lakeside Cottage", unit_id="cottage",
                        about="Log cabin in a woodland clearing above a lake.")
    world.update_perception({"tick": 1, "location": {"building": "cottage", "floor": 0, "unit": "cottage",
                                                     "room": "Lakeside Cottage"}})
    sit = world.situation()
    assert "You live in Lakeside Cottage (cottage): log cabin in a woodland clearing above a lake." in sit
    assert "Right now you are in Lakeside Cottage (cottage)." in sit  # a one-storey home has no Floor 0
    assert "Lakeside Cottage is your home now" in sit
    assert "SCENARIO" in sit
    assert "whatever you or the SCENARIO said earlier" in sit
    world.update_world_weather("cloudy")
    assert "The sky outside is overcast. It is not raining; the glass is dry." in world.situation()

    world.update_perception({"tick": 2, "location": {"building": "cottage", "room": "outside"}})
    assert "Right now you are outside, out of doors." in world.situation()

    # The World closing takes the line away with it: the card's room is hers again.
    world.observe(Signal("s0", "world_closing", "2026-01-01T00:00:00", {"detail": "stopped"}))
    world.body_visible = lambda: False
    assert "is your home now" not in world.situation()
