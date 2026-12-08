"""Offline P2 tests: VRM metrics, voice-stack sharing, combined presence, WorldBridge, tower expansion, and sanctuary redirect (SPEC §40.5–§40.7)."""
from __future__ import annotations

import asyncio
import io
import json
import struct
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from yurios.characters import (
    CharacterPaths,
    CharacterRecord,
    CharacterRegistry,
    DisplayMetadata,
    LifecycleFlags,
    vrmbody,
)
from yurios.characters.bodylib import BodyLibrary
from yurios.desktop.voice.backends.fakes import FakeBrain
from yurios.kernel.clock import VirtualClock
from yurios.sim import FakeWorld, WorldRegistry, WorldSupervisor
from yurios.world.boot import BootBoard
from yurios.world.config import Config
from yurios.world.host import create_host_app
from yurios.world.main import Runtime
from yurios.world.voicestack import SharedVoicePool, VoiceStack

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def _make_glb(doc: dict[str, Any]) -> bytes:
    """Build a minimal valid glTF 2.0 binary (GLB) containing only the JSON chunk."""
    raw_json = json.dumps(doc).encode("utf-8")
    pad = (-len(raw_json)) % 4
    padded = raw_json + (b" " * pad)
    total_len = 12 + 8 + len(padded)
    header = struct.pack("<4sII", b"glTF", 2, total_len)
    chunk_hdr = struct.pack("<II", len(padded), 0x4E4F534A)
    return header + chunk_hdr + padded


def test_vrmbody_extracts_height_and_eye_height_for_vrm0_and_vrm1(tmp_path: Path) -> None:
    """SPEC §40.5: vrmbody.inspect reads height & eye_height strictly from the glTF JSON chunk."""
    vrm1 = _make_glb({
        "asset": {"version": "2.0"},
        "nodes": [
            {"name": "root", "translation": [0, 0, 0], "children": [1, 2]},
            {"name": "foot", "translation": [0, 0.05, 0]},
            {"name": "head", "translation": [0, 1.44, 0], "children": [3]},
            {"name": "leftEye", "translation": [0.03, 0.07, 0.05]},
        ],
        "accessors": [
            {"type": "VEC3", "min": [-0.3, 0.0, -0.2], "max": [0.3, 1.64, 0.2]},
        ],
        "meshes": [
            {"primitives": [{"attributes": {"POSITION": 0}}]},
        ],
        "extensions": {
            "VRMC_vrm": {
                "meta": {"name": "Yuri VRM1"},
                "humanoid": {
                    "humanBones": {
                        "leftFoot": {"node": 1},
                        "head": {"node": 2},
                        "leftEye": {"node": 3},
                    },
                },
            },
        },
    })
    info1 = vrmbody.inspect(io.BytesIO(vrm1), len(vrm1))
    assert info1.version == "1.0"
    assert info1.title == "Yuri VRM1"
    assert info1.height == pytest.approx(1.64, abs=0.01)
    assert info1.eye_height == pytest.approx(1.51, abs=0.01)

    vrm0 = _make_glb({
        "asset": {"version": "2.0"},
        "nodes": [
            {"name": "hips", "translation": [0, 0.9, 0], "children": [1]},
            {"name": "head", "translation": [0, 0.52, 0]},
        ],
        "extensions": {
            "VRM": {
                "meta": {"title": "Legacy VRM0"},
                "humanoid": {
                    "humanBones": [
                        {"bone": "head", "node": 1},
                    ],
                },
                "firstPerson": {
                    "firstPersonBoneOffset": {"x": 0.0, "y": 0.06, "z": 0.0},
                },
            },
        },
    })
    info0 = vrmbody.inspect(io.BytesIO(vrm0), len(vrm0))
    assert info0.version == "0.x"
    assert info0.eye_height == pytest.approx(1.48, abs=0.01)
    assert info0.height is not None and 1.55 <= info0.height <= 1.66

    # BodyLibrary persists metrics on upload and returns them on resolve.
    lib = BodyLibrary(tmp_path / "bodies", live2d_vendor_dir=tmp_path / "l2d", vrm_bundled=tmp_path / "missing.vrm")
    entry = lib.add_vrm(io.BytesIO(vrm1), "yuri.vrm")
    assert entry.height == pytest.approx(1.64, abs=0.01)
    assert entry.eye_height == pytest.approx(1.51, abs=0.01)
    reloaded = lib.resolve("vrm", entry.id)
    assert reloaded.height == pytest.approx(1.64, abs=0.01)
    assert reloaded.eye_height == pytest.approx(1.51, abs=0.01)


def test_shared_voice_pool_reuses_identical_stt_vad_tts_across_characters(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """SPEC §40.7: VoiceStack shares STT/VAD and identical TTS weights across characters via SharedVoicePool."""
    from yurios.world import voicestack as vs

    calls = {"tts": 0, "stt": 0, "vad": 0}

    def fake_tts(_cfg: Any) -> tuple[object, str]:
        calls["tts"] += 1
        return object(), "fake-tts"

    def fake_stt(_cfg: Any) -> tuple[object, str]:
        calls["stt"] += 1
        return object(), "fake-stt"

    def fake_vad(_cfg: Any) -> tuple[object, str]:
        calls["vad"] += 1
        return object(), "fake-vad"

    monkeypatch.setattr(vs, "build_tts", fake_tts)
    monkeypatch.setattr(vs, "build_stt", fake_stt)
    monkeypatch.setattr(vs, "build_vad", fake_vad)

    pool = SharedVoicePool()
    cfg_a = Config(data_dir=tmp_path, voice_preload=False, mask_latency=False, tts_backend="fake", stt_backend="fake", vad_backend="fake")
    cfg_b = Config(data_dir=tmp_path, voice_preload=False, mask_latency=False, tts_backend="fake", stt_backend="fake", vad_backend="fake")

    stack_a = VoiceStack(cfg_a, BootBoard(who="a"), pool=pool)
    stack_b = VoiceStack(cfg_b, BootBoard(who="b"), pool=pool)

    stack_a.load()
    stack_b.load()

    # Exact same model objects reused — 1 build per role, never N.
    assert calls == {"tts": 1, "stt": 1, "vad": 1}
    assert stack_a.tts is stack_b.tts
    assert stack_a.stt is stack_b.stt
    assert stack_a.vad is stack_b.vad
    assert pool.stats() == {"stt": 1, "vad": 1, "tts": 1}

    # Unloading A keeps B's shared models alive in the pool.
    stack_a.unload()
    assert pool.stats() == {"stt": 1, "vad": 1, "tts": 1}

    # Unloading B drops the last reference cleanly.
    stack_b.unload()
    assert pool.stats() == {"stt": 0, "vad": 0, "tts": 0}


def test_combined_spatial_and_non_world_presence_transitions_only(tmp_path: Path) -> None:
    """SPEC §40.7: effective_present = (non_world_viewers > 0) OR spatial_near; signals fire only on transitions."""
    clock = VirtualClock(1000.0)
    cfg = Config(data_dir=tmp_path, vault_dir=tmp_path / "vault", mind_enabled=False, voice_preload=False, selfie_backend="off", search_backend="off")
    rt = Runtime(cfg, brain=FakeBrain(), clock=clock)
    posted: list[str] = []
    orig_post = rt.signals.post

    def spy_post(type_: str, payload: dict[str, Any] | None = None, *, source: str = "system") -> Any:
        posted.append(type_)
        return orig_post(type_, payload, source=source)

    rt.signals.post = spy_post  # type: ignore[method-assign]

    async def scenario() -> None:
        # 1. Spatial presence alone triggers user_present.
        rt.set_spatial_presence(True)
        assert rt.effective_present is True
        assert posted == ["user_present"]

        # 2. A non-world viewer joining while spatially near does NOT double-fire user_present.
        q = rt.hub.subscribe(viewer=True, body=True)
        rt.on_viewer_connected()
        assert posted == ["user_present"]

        # 3. Walking away in 3D while the non-world viewer is still open does NOT fire user_absent.
        rt.set_spatial_presence(False)
        assert rt.effective_present is True
        assert posted == ["user_present"]

        # 4. Closing the non-world viewer finally transitions effective_present True -> False.
        rt.hub.unsubscribe(q)
        rt.on_viewer_disconnected()
        assert rt.effective_present is False
        assert posted == ["user_present", "user_absent"]

    asyncio.run(scenario())


def _seed_character(registry: CharacterRegistry, data_dir: Path, cid: str, name: str) -> CharacterRecord:
    paths = CharacterPaths.under(data_dir / "characters" / cid)
    paths.vault.mkdir(parents=True, exist_ok=True)
    rec = CharacterRecord(
        id=cid,
        display=DisplayMetadata(name=name, description="resident"),
        paths=paths,
        lifecycle=LifecycleFlags(enabled=False, autostart=False, review_required=False),
    )
    registry.add(rec)
    return rec


def test_p2_residents_presentation_relay_auto_expand_and_sanctuary_redirect(tmp_path: Path) -> None:
    """SPEC §40.6–§40.7: 3 residents + presentation relay + >8 tower expansion + arrival + sanctuary redirect."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    base = Config(
        data_dir=data_dir,
        vault_dir=data_dir / "vault",
        mind_enabled=False,
        voice_preload=False,
        selfie_backend="off",
        search_backend="off",
        tray_enabled=False,
    )
    char_reg = CharacterRegistry(data_dir)
    for idx in range(10):
        _seed_character(char_reg, data_dir, f"char-{idx}", f"Resident {idx}")

    fake_worlds: dict[str, FakeWorld] = {}

    def make_fake(rec: Any, _proj: Path, autosave: Path, on_msg: Any) -> FakeWorld:
        fw = FakeWorld(rec, port=41001, autosave_path=autosave, on_message=on_msg)
        fake_worlds[rec.id] = fw
        return fw

    worlds = WorldSupervisor(
        WorldRegistry(data_dir),
        engine_dir=ENGINE_DIR,
        max_running_worlds=2,
        runner_factory=make_fake,
    )
    app = create_host_app(base, registry=char_reg, worlds=worlds)

    with TestClient(app) as client:
        # 1. Create a House Tower world.
        res = client.post("/api/worlds", json={"name": "Tower", "preset": "house-tower", "start": True})
        assert res.status_code == 201
        wid = res.json()["world"]["id"]

        # Wait briefly for FakeWorld to reach RUNNING.
        for _ in range(30):
            st = client.get(f"/api/worlds/{wid}").json()["world"]
            if st["state"] == "RUNNING":
                break
        assert st["state"] == "RUNNING"
        fw = fake_worlds[wid]

        # 2. Assign 3 residents via API; verify auto-assigned distinct units and resident.add sent.
        units_assigned: list[str] = []
        for cid in ("char-0", "char-1", "char-2"):
            r = client.put(f"/api/characters/{cid}/residence", json={"world": wid})
            assert r.status_code == 200
            unit = r.json()["residence"]["unit"]
            assert unit.startswith("unit-")
            units_assigned.append(unit)
        assert len(set(units_assigned)) == 3
        assert set(fw.residents) == {"char-0", "char-1", "char-2"}
        assert all(fw.resident_meta[c].get("vrmUrl") for c in ("char-0", "char-1", "char-2"))

        # 3. Sanctuary redirect for resident vs ?desktop=1 (the retired room's ?legacy=1 is gone).
        redir = client.get("/characters/char-0/sanctuary/", follow_redirects=False)
        assert redir.status_code == 307
        assert redir.headers["location"] == f"/worlds/{wid}/?resident=char-0"

        desktop = client.get("/characters/char-0/sanctuary/?desktop=1", follow_redirects=False)
        assert desktop.status_code != 307

        legacy = client.get("/characters/char-0/sanctuary/?legacy=1", follow_redirects=False)
        assert legacy.status_code == 307
        assert legacy.headers["location"] == f"/worlds/{wid}/?resident=char-0"

        # 4. Arrival API forwards user.arrive + user.focus to the engine.
        arr = client.post(f"/api/worlds/{wid}/arrive", json={"actor_id": "char-1"})
        assert arr.status_code == 200 and arr.json()["ok"] is True
        assert any(a.get("actorId") == "char-1" for a in fw.arrivals)
        assert fw.focused_actor == "char-1"

        # 5. Attach a live fake runtime for char-0 and verify VrmController -> host-v1 presentation relay
        #    AND spatial presence without counting as a non-world viewer.
        from types import SimpleNamespace

        rt0 = Runtime(
            Config(data_dir=data_dir, vault_dir=data_dir / "characters" / "char-0" / "vault", mind_enabled=False, voice_preload=False, selfie_backend="off", search_backend="off"),
            brain=FakeBrain(),
        )
        app.state.host.apps["char-0"] = SimpleNamespace(state=SimpleNamespace(rt=rt0))
        # Trigger resident sync through the server's event loop via PUT residence so the relay attaches on-loop.
        client.put("/api/characters/char-0/residence", json={"world": wid, "unit": units_assigned[0]})
        assert rt0.hub.viewers == 0  # relay never counts as human presence!

        rt0.controller.set_expression("tender", 0.8, 3000)
        # Give the relay task a tick on the TestClient's event loop.
        for _ in range(10):
            client.get(f"/api/worlds/{wid}")
            if any(p.get("actorId") == "char-0" and p.get("op") == "expression" for p in fw.presentations):
                break
        assert any(
            p.get("actorId") == "char-0" and p.get("op") == "expression" and p.get("params", {}).get("name") == "tender"
            for p in fw.presentations
        )

        # Engine reports user walking near char-0 with 1 non-freecam view -> spatial presence True.
        fw.set_user_state(near=["char-0"], unit=units_assigned[0], freecam=False, active_views=1)
        assert rt0.spatial_present is True
        assert rt0.effective_present is True

        # Freecam drops spatial presence immediately.
        fw.set_user_state(near=["char-0"], unit=units_assigned[0], freecam=True, active_views=1)
        assert rt0.spatial_present is False
        assert rt0.effective_present is False

        # 6. >8 resident expansion test: assign all 10 characters; tower expands past 8 units
        #    while active spawned residents remain bounded by max_active_residents=8.
        for idx in range(3, 10):
            r = client.put(f"/api/characters/char-{idx}/residence", json={"world": wid})
            assert r.status_code == 200
            assert r.json()["residence"]["unit"]

        world_after = client.get(f"/api/worlds/{wid}").json()["world"]
        assert len(world_after["assigned_residents"]) == 10
        assert len(world_after["units"]) >= 10
        assert len(world_after["active_residents"]) == 8
        assert len(world_after["dormant_residents"]) == 2
        assert len(fw.residents) == 8


def test_a_unit_carried_over_from_another_world_is_refused(tmp_path: Path) -> None:
    """SPEC §40.7: a named unit must be one of the World's own — a penthouse is not a cottage's."""
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    base = Config(data_dir=data_dir, vault_dir=data_dir / "vault", mind_enabled=False, voice_preload=False,
                  selfie_backend="off", search_backend="off", tray_enabled=False)
    char_reg = CharacterRegistry(data_dir)
    _seed_character(char_reg, data_dir, "char-0", "Mika")
    worlds = WorldSupervisor(
        WorldRegistry(data_dir), engine_dir=ENGINE_DIR, max_running_worlds=2,
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(rec, port=41001, autosave_path=autosave, on_message=on_msg),
    )
    with TestClient(create_host_app(base, registry=char_reg, worlds=worlds)) as client:
        wid = client.post("/api/worlds", json={"name": "Lakeside Cottage", "preset": "cottage"}).json()["world"]["id"]
        refused = client.put("/api/characters/char-0/residence", json={"world": wid, "unit": "penthouse"})
        assert refused.status_code == 409
        assert "cottage" in refused.json()["detail"]
        assert char_reg.get("char-0").residence.world == ""
        bulk = client.put(f"/api/worlds/{wid}/residents", json={"residents": [{"id": "char-0", "unit": "penthouse"}]})
        assert bulk.status_code == 409
        moved = client.put("/api/characters/char-0/residence", json={"world": wid, "unit": "cottage"})
        assert moved.json()["residence"] == {"world": wid, "unit": "cottage"}


def _home_host(tmp_path: Path, names: dict[str, str]) -> tuple[Any, CharacterRegistry, WorldSupervisor]:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    base = Config(data_dir=data_dir, vault_dir=data_dir / "vault", mind_enabled=False, voice_preload=False,
                  selfie_backend="off", search_backend="off", tray_enabled=False)
    char_reg = CharacterRegistry(data_dir)
    for cid, name in names.items():
        _seed_character(char_reg, data_dir, cid, name)
    worlds = WorldSupervisor(
        WorldRegistry(data_dir), engine_dir=ENGINE_DIR, max_running_worlds=2,
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(rec, port=41001, autosave_path=autosave, on_message=on_msg),
    )
    return create_host_app(base, registry=char_reg, worlds=worlds), char_reg, worlds


def test_entering_a_character_who_lives_nowhere_moves_her_into_a_cottage(tmp_path: Path) -> None:
    """SPEC §40.7: her sanctuary is a World. One who lives in none is given a free Lakeside Cottage,
    or a new one — the first "Lakeside Cottage", a later one named for her — and stays there."""
    app, char_reg, worlds = _home_host(tmp_path, {"char-0": "Mika", "char-1": "Noor", "char-2": "Ada"})
    with TestClient(app) as client:
        first = client.get("/characters/char-0/sanctuary/", follow_redirects=False)
        assert first.status_code == 307
        assert first.headers["location"] == "/worlds/lakeside-cottage/?resident=char-0"
        made = worlds.registry.get("lakeside-cottage")
        assert made is not None and made.preset == "cottage" and made.name == "Lakeside Cottage"
        assert char_reg.get("char-0").residence.world == "lakeside-cottage"
        assert char_reg.get("char-0").residence.unit == "cottage"

        # Entering her again finds her home, and makes nothing.
        again = client.get("/characters/char-0/sanctuary", follow_redirects=False)
        assert again.headers["location"] == "/worlds/lakeside-cottage/?resident=char-0"
        assert [w.id for w in worlds.registry.list()] == ["lakeside-cottage"]

        # A cottage nobody lives in is used before another is made.
        spare = client.post("/api/worlds", json={"name": "Spare Cottage", "preset": "cottage"}).json()["world"]["id"]
        moved_in = client.get("/characters/char-1/sanctuary/", follow_redirects=False)
        assert moved_in.headers["location"] == f"/worlds/{spare}/?resident=char-1"

        # Every cottage taken: a new one, named for her.
        named = client.get("/characters/char-2/sanctuary/", follow_redirects=False)
        ada = char_reg.get("char-2").residence.world
        assert named.headers["location"] == f"/worlds/{ada}/?resident=char-2"
        assert worlds.registry.get(ada).name == "Ada's Cottage"
        assert len(worlds.registry.list()) == 3


def test_two_entries_at_once_make_her_one_home(tmp_path: Path) -> None:
    """Two tabs opened on her together must not make two cottages (one lock over finding and making)."""
    app, char_reg, worlds = _home_host(tmp_path, {"char-0": "Mika"})
    with TestClient(app) as client:
        async def both() -> list[str]:
            home = app.state.world_home
            return list(await asyncio.gather(home(char_reg.get("char-0")), home(char_reg.get("char-0"))))

        first, second = client.portal.call(both)
        assert first == second == "lakeside-cottage"
        assert [w.id for w in worlds.registry.list()] == ["lakeside-cottage"]


def test_the_desktop_window_places_nobody(tmp_path: Path) -> None:
    """`?desktop=1` is her body on the desktop (SPEC §6.5): it neither redirects nor makes a home."""
    app, char_reg, worlds = _home_host(tmp_path, {"char-0": "Mika"})
    with TestClient(app) as client:
        desktop = client.get("/characters/char-0/sanctuary/?desktop=1", follow_redirects=False)
        assert desktop.status_code != 307
        assert char_reg.get("char-0").residence.world == ""
        assert worlds.registry.list() == []


def test_a_home_that_cannot_be_made_opens_her_text_room(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """No World to show (here, no cottage can be made): the room with no body (§6.7), never an error page."""
    app, char_reg, worlds = _home_host(tmp_path, {"char-0": "Mika"})

    def no_library(**_kwargs: Any) -> Any:
        raise ValueError("engine library project.json missing")

    monkeypatch.setattr(worlds, "create_world_from_preset", no_library)
    with TestClient(app) as client:
        fallback = client.get("/characters/char-0/sanctuary/", follow_redirects=False)
        assert fallback.status_code == 307
        assert fallback.headers["location"] == "/characters/char-0/text/"
        assert char_reg.get("char-0").residence.world == ""
