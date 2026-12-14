"""Host API, SSE, HTTP proxy, bounded coalescing WS proxy, input lease, and event-loop tests (SPEC §40.4, §40.6)."""
from __future__ import annotations

import asyncio
import gzip
import json
from pathlib import Path

import aiohttp
from aiohttp import web
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from yurios.characters import (
    CharacterPaths,
    CharacterRecord,
    CharacterRegistry,
    DisplayMetadata,
    LifecycleFlags,
)
from yurios.kernel.clock import VirtualClock
from yurios.sim import (
    CoalescingViewQueue,
    FakeWorld,
    InputLeaseManager,
    MAX_CLIENT_VIEW_FRAME_BYTES,
    WorldRegistry,
    WorldSupervisor,
)
from yurios.world.config import Config
from yurios.world.host import create_host_app

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def _character(root: Path, cid: str) -> CharacterRecord:
    paths = CharacterPaths.under(root / "characters" / cid)
    paths.root.mkdir(parents=True)
    paths.portrait.write_bytes(b"portrait")
    return CharacterRecord(
        id=cid,
        display=DisplayMetadata(name=cid.title(), description="resident"),
        paths=paths,
        lifecycle=LifecycleFlags(enabled=False, autostart=False, review_required=False),
    )


def _fake_char_app(cfg, **kwargs):
    app = FastAPI()
    return app


def test_worlds_crud_residence_and_world_page_csp(tmp_path, monkeypatch):
    dist = tmp_path / "dist"
    (dist / "world").mkdir(parents=True)
    (dist / "world" / "index.html").write_text("<!doctype html><title>World</title>", encoding="utf-8")
    monkeypatch.setattr("yurios.world.host.hosting.create_app", _fake_char_app)
    monkeypatch.setattr("yurios.world.host.pages.DIST_DIR", dist)
    monkeypatch.setattr("yurios.world.host.app.DIST_DIR", dist)

    char_reg = CharacterRegistry(tmp_path)
    char_reg.add(_character(tmp_path, "yuri"))
    char_reg.add(_character(tmp_path, "mika"))

    world_reg = WorldRegistry(tmp_path)
    sup = WorldSupervisor(
        world_reg,
        engine_dir=ENGINE_DIR,
        clock=VirtualClock(),
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(rec, port=43100, autosave_path=autosave, on_message=on_msg),
    )
    app = create_host_app(Config(data_dir=tmp_path), char_reg, worlds=sup)

    with TestClient(app) as client:
        res = client.get("/api/worlds")
        assert res.status_code == 200
        assert res.json()["worlds"] == []
        assert any(p["id"] == "new-york" for p in res.json()["presets"])

        created = client.post("/api/worlds", json={"name": "New York", "preset": "new-york"})
        assert created.status_code == 201
        wid = created.json()["world"]["id"]
        assert wid == "new-york"
        assert created.json()["world"]["state"] == "STOPPED"

        # World page serves with no-cache and existing CSP permitting worker-src blob: + wasm-unsafe-eval.
        page = client.get(f"/worlds/{wid}/")
        assert page.status_code == 200
        assert page.headers["cache-control"] == "no-cache"
        csp = page.headers["content-security-policy"]
        assert "worker-src 'self' blob:" in csp
        assert "'wasm-unsafe-eval'" in csp

        # Stopped world serves project.json metadata only, blocks traversal and scene files.
        assert client.get(f"/worlds/{wid}/world/project.json").status_code == 200
        assert client.get(f"/worlds/{wid}/world/scenes/new-york.scene.json").status_code == 404
        assert client.get(f"/worlds/{wid}/world/../../worlds.json").status_code == 404

        # Patch clock_mode and assign residence (enforcing one-body-one-place).
        patched = client.patch(f"/api/worlds/{wid}", json={"clock_mode": "fixed", "fixed_hour": 19.5})
        assert patched.status_code == 200
        assert patched.json()["world"]["clock_mode"] == "fixed"

        moved = client.put("/api/characters/yuri/residence", json={"world": wid, "unit": "penthouse"})
        assert moved.status_code == 200
        assert moved.json()["residence"] == {"world": wid, "unit": "penthouse"}
        assert char_reg.require("yuri").residence.world == wid

        residents = client.get(f"/api/worlds/{wid}/residents").json()
        assert [r["id"] for r in residents["residents"]] == ["yuri"]

        # Create second world and move Yuri there -> removed from first world automatically.
        w2 = client.post("/api/worlds", json={"name": "Hallstatt", "preset": "hallstatt"}).json()["world"]["id"]
        client.put("/api/characters/yuri/residence", json={"world": w2, "unit": "unit_2b"})
        assert client.get(f"/api/worlds/{wid}/residents").json()["residents"] == []
        assert [r["id"] for r in client.get(f"/api/worlds/{w2}/residents").json()["residents"]] == ["yuri"]

        # Delete world clears residence bindings.
        assert client.delete(f"/api/worlds/{w2}").status_code == 200
        assert char_reg.require("yuri").residence.world == ""


def test_coalescing_queue_drops_stale_snapshots_but_preserves_control():
    q = CoalescingViewQueue()
    q.put_frame(json.dumps({"type": "welcome", "session": "s1"}))
    q.put_frame(json.dumps({"type": "snapshot", "snapshot": {"tick": 1}}))
    q.put_frame(json.dumps({"type": "snapshot", "snapshot": {"tick": 2}}))
    q.put_frame(json.dumps({"type": "snapshot", "snapshot": {"tick": 3}}))
    q.put_frame(json.dumps({"type": "lease", "active": True}), is_snapshot=False)
    q.close()

    async def drain():
        out = []
        while True:
            item = await q.get()
            if item is None:
                break
            out.append(json.loads(item))
        return out

    frames = asyncio.run(drain())
    assert [f["type"] for f in frames] == ["welcome", "lease", "snapshot"]
    assert frames[2]["snapshot"]["tick"] == 3
    assert q.dropped_snapshots == 2


def test_input_lease_manager_single_holder_transfer_and_promotion():
    mgr = InputLeaseManager()
    inbox: dict[str, list[dict]] = {"a": [], "b": []}

    assert mgr.register("a", lambda raw: inbox["a"].append(json.loads(raw))) is True
    assert mgr.register("b", lambda raw: inbox["b"].append(json.loads(raw))) is False
    assert mgr.is_holder("a") and not mgr.is_holder("b")
    assert inbox["a"][-1]["active"] is True
    assert inbox["b"][-1]["active"] is False

    changed, prev = mgr.claim("b")
    assert changed is True and prev == "a"
    assert mgr.is_holder("b") and not mgr.is_holder("a")
    assert inbox["a"][-1]["active"] is False
    assert inbox["b"][-1]["active"] is True

    # Disconnecting the holder promotes tab "a".
    assert mgr.unregister("b") is True
    assert mgr.is_holder("a")
    assert inbox["a"][-1]["active"] is True


@pytest.mark.asyncio
async def test_http_gzip_proxy_ws_lease_frame_cap_and_heartbeat(tmp_path, monkeypatch):
    """End-to-end proxy test against an in-process fake world-host (zero Node needed)."""
    received_inputs: list[tuple[str, dict]] = []
    view_ws_clients: list[web.WebSocketResponse] = []

    async def handle_bundle(request: web.Request) -> web.Response:
        raw = json.dumps([{"chunk": [0, 0]}]).encode("utf-8")
        if "gzip" in request.headers.get("Accept-Encoding", ""):
            return web.Response(
                body=gzip.compress(raw),
                content_type="application/json",
                headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
            )
        return web.Response(body=raw, content_type="application/json")

    async def handle_view_ws(request: web.Request) -> web.WebSocketResponse:
        if request.headers.get("X-View-Token") != "secret-view-tok":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse()
        await ws.prepare(request)
        cid = f"c{len(view_ws_clients)}"
        view_ws_clients.append(ws)
        await ws.send_str(json.dumps({"type": "welcome", "protocol": 1, "session": "s1"}))

        async def push_snapshots():
            for tick in range(1, 20):
                if ws.closed:
                    break
                await ws.send_str(json.dumps({"type": "snapshot", "snapshot": {"tick": tick}}))
                await asyncio.sleep(0.01)

        pusher = asyncio.create_task(push_snapshots())
        try:
            async for msg in ws:
                if msg.type == aiohttp.WSMsgType.TEXT:
                    received_inputs.append((cid, json.loads(msg.data)))
        finally:
            pusher.cancel()
        return ws

    upstream_app = web.Application()
    upstream_app.router.add_get("/world/worlds/new-york/chunks.bundle.json", handle_bundle)
    upstream_app.router.add_get("/view", handle_view_ws)
    runner = web.AppRunner(upstream_app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    upstream_port = site._server.sockets[0].getsockname()[1]  # type: ignore[union-attr]

    monkeypatch.setattr("yurios.world.host.hosting.create_app", _fake_char_app)
    char_reg = CharacterRegistry(tmp_path)
    world_reg = WorldRegistry(tmp_path)
    sup = WorldSupervisor(
        world_reg,
        engine_dir=ENGINE_DIR,
        clock=VirtualClock(),
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(
            rec, port=upstream_port, view_token="secret-view-tok", autosave_path=autosave, on_message=on_msg
        ),
    )
    sup.create_world_from_preset(name="New York", preset="new-york")
    sup.start_world("new-york")
    while sup.status("new-york").state != "RUNNING":
        await asyncio.sleep(0.005)

    app = create_host_app(Config(data_dir=tmp_path), char_reg, worlds=sup)

    # Start FastAPI on an ephemeral loopback port using uvicorn-free ASGI? Better: run
    # TestClient for HTTP + WS against the real aiohttp upstream, plus verify event-loop heartbeat!
    from starlette.testclient import TestClient as SyncClient

    # Measure event-loop responsiveness while streaming active 30 Hz WS traffic (SPEC §40.4).
    max_gap_s = 0.0
    stop_beat = asyncio.Event()

    async def heartbeat():
        nonlocal max_gap_s
        loop = asyncio.get_running_loop()
        last = loop.time()
        while not stop_beat.is_set():
            await asyncio.sleep(0.01)
            now = loop.time()
            max_gap_s = max(max_gap_s, now - last)
            last = now

    beat_task = asyncio.create_task(heartbeat())

    def _run_client_checks():
        with SyncClient(app) as client:
            # Gzipped chunks.bundle.json is preserved end-to-end.
            resp = client.get(
                "/worlds/new-york/world/worlds/new-york/chunks.bundle.json",
                headers={"Accept-Encoding": "gzip"},
            )
            assert resp.status_code == 200
            assert resp.json() == [{"chunk": [0, 0]}]

            # Two tabs: tab1 gets lease, tab2 spectates; tab2 input is ignored until lease.claim.
            with client.websocket_connect("/ws/worlds/new-york/view") as ws1:
                first_msgs = [json.loads(ws1.receive_text()) for _ in range(2)]
                lease1 = next(m for m in first_msgs if m["type"] == "lease")
                assert lease1["active"] is True

                with client.websocket_connect("/ws/worlds/new-york/view") as ws2:
                    tab2_msgs = [json.loads(ws2.receive_text()) for _ in range(2)]
                    lease2 = next(m for m in tab2_msgs if m["type"] == "lease")
                    assert lease2["active"] is False

                    # Tab 2 input is dropped while spectating.
                    ws2.send_text(json.dumps({"type": "input", "keys": ["back"]}))
                    # Tab 1 input passes through.
                    ws1.send_text(json.dumps({"type": "input", "keys": ["forward"]}))

                    # Tab 2 claims the lease -> keys flushed, tab 2 can drive.
                    ws2.send_text(json.dumps({"type": "lease.claim"}))
                    ws2.send_text(json.dumps({"type": "input", "keys": ["left"]}))

                    # Oversized >256 KB client frame is rejected cleanly (1009).
                    ws2.send_text("x" * (MAX_CLIENT_VIEW_FRAME_BYTES + 1024))
                    with pytest.raises(Exception):
                        while True:
                            ws2.receive_text()

    await asyncio.to_thread(_run_client_checks)
    stop_beat.set()
    await beat_task
    assert max_gap_s < 0.25, f"event loop stalled for {max_gap_s:.3f}s during WS proxy"

    # Verify upstream never received tab 2's pre-lease 'back' input, did receive tab 1's
    # 'forward', empty flush on lease transfer, and tab 2's post-lease 'left'.
    key_sequences = [msg["keys"] for _, msg in received_inputs if msg.get("type") == "input"]
    assert ["back"] not in key_sequences
    assert ["forward"] in key_sequences
    assert [] in key_sequences
    assert ["left"] in key_sequences

    await sup.stop_all()
    await runner.cleanup()


def test_worlds_routes_inherit_owner_access_middleware(tmp_path, monkeypatch):
    monkeypatch.setattr("yurios.world.host.hosting.create_app", _fake_char_app)
    char_reg = CharacterRegistry(tmp_path)
    world_reg = WorldRegistry(tmp_path)
    sup = WorldSupervisor(
        world_reg,
        engine_dir=ENGINE_DIR,
        clock=VirtualClock(),
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(rec, port=43200, autosave_path=autosave, on_message=on_msg),
    )
    cfg = Config(
        data_dir=tmp_path,
        host="0.0.0.0",
        owner_token="super-secret-owner-token-that-is-over-32-chars",
    )
    app = create_host_app(cfg, char_reg, worlds=sup)

    with TestClient(app) as client:
        assert client.get("/api/worlds").status_code == 401
        ok = client.get(
            "/api/worlds",
            headers={"Authorization": f"Bearer {cfg.owner_token}"},
        )
        assert ok.status_code == 200


def test_stopped_world_svg_asset_is_sandboxed_with_attachment_headers(tmp_path, monkeypatch):
    monkeypatch.setattr("yurios.world.host.hosting.create_app", _fake_char_app)
    char_reg = CharacterRegistry(tmp_path)
    char_reg.add(_character(tmp_path, "yuri"))
    world_reg = WorldRegistry(tmp_path)
    sup = WorldSupervisor(
        world_reg,
        engine_dir=ENGINE_DIR,
        runner_factory=lambda *args, **kwargs: FakeWorld(),
    )
    app = create_host_app(Config(data_dir=tmp_path, _env_file=None), char_reg, worlds=sup)
    with TestClient(app) as client:
        created = client.post(
            "/api/worlds",
            json={"name": "SvgTest", "template": "cozy-room", "autostart": False},
        )
        assert created.status_code == 201
        wid = created.json()["world"]["id"]
        svg_path = world_reg.project_dir(wid) / "icon.svg"
        svg_path.write_text("<svg xmlns='http://www.w3.org/2000/svg'><rect/></svg>", encoding="utf-8")
        resp = client.get(f"/worlds/{wid}/world/icon.svg")
        assert resp.status_code == 200
        assert resp.headers["x-content-type-options"] == "nosniff"
        assert resp.headers["content-security-policy"] == "default-src 'none'; sandbox"
        assert resp.headers["content-disposition"] == "attachment"


@pytest.mark.asyncio
async def test_world_asset_proxy_path_sanitization_edit_lease_and_hub_sticky_eviction(tmp_path, monkeypatch):
    """HIGH-10, HIGH-15, MED-10: proxy rejects traversal/query/fragment paths,
    edit.request/save.request are lease-gated, and finished jobs evict sticky keys."""
    from yurios.kernel.hub import EventHub
    from yurios.sim.proxy import is_lease_gated
    from yurios.world.host.worlds import _safe_proxy_asset_path

    # MED-10 path sanitization
    assert _safe_proxy_asset_path("assets/chair.glb") == "assets/chair.glb"
    for evil in ("../health", "a/../health", "/etc/passwd", "a\\b", "a?x=1", "a#frag", "a\x00b", ""):
        assert _safe_proxy_asset_path(evil) is None

    # HIGH-10 edit/save lease gating
    assert is_lease_gated({"type": "edit.request"})
    assert is_lease_gated({"type": "save.request"})

    # HIGH-15 EventHub.subscribe survives >256 sticky keys and clear_sticky evicts finished jobs
    hub = EventHub(max_queue=4)
    for i in range(300):
        hub.publish("world_job", {"i": i}, sticky=("world_job", f"j-{i}"))
    q = hub.subscribe()
    assert q.qsize() == 300
    hub.unsubscribe(q)
    for i in range(300):
        hub.clear_sticky(("world_job", f"j-{i}"))
    assert hub.sticky == {}

    # Supervisor evicts finished world jobs from hub.sticky
    world_reg = WorldRegistry(tmp_path)
    sup = WorldSupervisor(
        world_reg,
        engine_dir=ENGINE_DIR,
        clock=VirtualClock(),
        runner_factory=lambda *args, **kwargs: FakeWorld(),
    )
    job = sup.submit_create_job(kind="template", name="StickyTest", preset="no-such-preset")
    await asyncio.gather(*list(sup._job_tasks), return_exceptions=True)
    assert job.status == "failed"
    assert ("world_job", job.id) not in sup.hub.sticky
