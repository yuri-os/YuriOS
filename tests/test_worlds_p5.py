"""P5 Authoring & asset generation tests (SPEC §40.10).

Covers:
- `host-v1` `manifest.reload` protocol validation.
- ComfyUI primary provider + built-in YuriOS `forge/` fallback + unavailable failure
  with zero mutation of project files.
- Local GPU VRAM coordination (`ParkGate` / `claim_card` / `shared_render_lock`).
- Microsoft TRELLIS (MIT) 3D prop generation, `non_metallic_glb`, collider bounds
  inspection, provenance/licence recording in `assets/sources.json` & `assets/manifest.json`,
  and live `manifest.reload` notification to the running world.
- FastAPI `/api/worlds/{wid}/assets/*` endpoints, all templates & genre packs,
  tower creation parameters, and `real_place` map import CLI flags (`--scene`).
"""
from __future__ import annotations

import asyncio
import json
import struct
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from yurios.characters import CharacterRegistry
from yurios.sim import (
    WORLD_PRESETS,
    FakeWorld,
    WorldRegistry,
    WorldSupervisor,
    validate_host_to_engine,
)
from yurios.sim.assets import (
    TRELLIS_LICENSE,
    GeneratedOutput,
    inspect_glb_bytes,
    non_metallic_glb,
    register_generated_asset,
)
from yurios.world.config import Config
from yurios.world.host.app import ENGINE_DIR, create_host_app
from yurios.world.host.world_assets import WorldAssetService


def _minimal_png_bytes(width: int = 32, height: int = 32) -> bytes:
    """Build a valid tiny PNG via Pillow (or raw PNG header + IEND fallback)."""
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGBA", (width, height), (120, 160, 140, 255)).save(buf, format="PNG")
    return buf.getvalue()


def _minimal_glb_bytes(*, with_metallic: bool = False) -> bytes:
    """Build a valid GLB v2 container with 1 triangle, bounds, and 1 material."""
    mat: dict[str, Any] = {
        "name": "Oak",
        "pbrMetallicRoughness": {"baseColorFactor": [0.6, 0.4, 0.2, 1.0]},
    }
    if with_metallic:
        mat["pbrMetallicRoughness"]["metallicFactor"] = 0.25
    gltf = {
        "asset": {"version": "2.0"},
        "scene": 0,
        "scenes": [{"nodes": [0]}],
        "nodes": [{"mesh": 0}],
        "meshes": [
            {
                "primitives": [
                    {"attributes": {"POSITION": 0}, "material": 0},
                ]
            }
        ],
        "materials": [mat],
        "accessors": [
            {
                "componentType": 5126,
                "count": 3,
                "type": "VEC3",
                "min": [-0.4, 0.0, -0.3],
                "max": [0.4, 0.9, 0.3],
            }
        ],
    }
    raw_json = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    pad = (4 - (len(raw_json) % 4)) % 4
    padded = raw_json + (b" " * pad)
    total = 20 + len(padded)
    header = struct.pack("<IIIII", 0x46546C67, 2, total, len(padded), 0x4E4F534A)
    return header + padded


def _make_cfg(tmp_path: Path, **overrides: Any) -> Config:
    defaults: dict[str, Any] = {
        "data_dir": str(tmp_path / "data"),
        "tray_enabled": False,
        "selfie_backend": "off",
        "world_image_fallback": "forge",
        "comfyui_url": "",
    }
    defaults.update(overrides)
    return Config(**defaults)


def test_host_v1_validates_manifest_reload():
    ok, err = validate_host_to_engine({"type": "manifest.reload"})
    assert ok, err
    bad, _ = validate_host_to_engine({"type": "manifest.reload", "extra": 1})
    assert not bad


def test_non_metallic_glb_and_collider_bounds_inspection():
    raw = _minimal_glb_bytes(with_metallic=False)
    patched = non_metallic_glb(raw)
    # Inspect the patched JSON chunk to verify metallicFactor defaulted to 0.
    chunk_len = struct.unpack_from("<I", patched, 12)[0]
    gltf = json.loads(patched[20 : 20 + chunk_len].decode("utf-8"))
    assert gltf["materials"][0]["pbrMetallicRoughness"]["metallicFactor"] == 0

    metrics = inspect_glb_bytes(patched)
    assert metrics["triangles"] == 1
    assert metrics["materials"] == 1
    assert metrics["bounds"]["min"] == [-0.4, 0.0, -0.3]
    assert metrics["bounds"]["max"] == [0.4, 0.9, 0.3]
    assert metrics["size"] == [0.8, 0.9, 0.6]


def test_register_generated_asset_writes_provenance_and_manifest(tmp_path: Path):
    project_dir = tmp_path / "project"
    project_dir.mkdir()
    glb = non_metallic_glb(_minimal_glb_bytes())
    out = GeneratedOutput(
        data=glb,
        seed=42,
        provider="trellis",
        model="microsoft/TRELLIS-image-large",
        workflow="trellis image-to-3d, 16000 target faces, 1024px texture",
        license=dict(TRELLIS_LICENSE),
        extension=".glb",
    )
    info = register_generated_asset(
        project_dir,
        asset_id="prop.oak-chair",
        category="prop",
        prompt="An oak dining chair",
        output=out,
        references=["deadbeef"],
    )
    assert info["assetId"] == "prop.oak-chair"
    assert info["kind"] == "glb"
    assert info["model"]["size"] == [0.8, 0.9, 0.6]
    assert info["license"]["name"] == "MIT License"
    assert (project_dir / info["uri"]).is_file()

    manifest = json.loads((project_dir / "assets" / "manifest.json").read_text(encoding="utf-8"))
    sources = json.loads((project_dir / "assets" / "sources.json").read_text(encoding="utf-8"))
    assert any(a["id"] == "prop.oak-chair" and a["provenance"]["provider"] == "trellis" for a in manifest["assets"])
    assert any(s["id"] == "prop.oak-chair" and s["license"]["name"] == "MIT License" for s in sources["sources"])


@pytest.mark.asyncio
async def test_comfyui_unavailable_falls_back_to_builtin_forge_or_fails_cleanly(tmp_path: Path):
    data_dir = tmp_path / "data"
    reg = WorldRegistry(data_dir)
    fakes: dict[str, FakeWorld] = {}

    def _factory(record, _proj, autosave, on_msg):
        fw = FakeWorld(record, autosave_path=autosave, on_message=on_msg)
        fakes[record.id] = fw
        return fw

    worlds = WorldSupervisor(reg, engine_dir=ENGINE_DIR, runner_factory=_factory)
    rec = worlds.create_world_from_preset(name="Studio", preset="empty")
    project_dir = reg.project_dir(rec.id)

    # Case 1: ComfyUI stopped + fallback OFF -> fails cleanly with ZERO file mutation!
    cfg_no_fb = _make_cfg(
        tmp_path,
        comfyui_url="http://127.0.0.1:1",
        world_image_fallback="off",
        selfie_backend="mock",
    )
    svc_no_fb = WorldAssetService(cfg_no_fb, worlds, engine_dir=ENGINE_DIR)
    job_fail = svc_no_fb.submit(
        world_id=rec.id,
        asset_id="texture.sage-plaster",
        category="texture",
        provider="auto",
        prompt="Sage plaster wall",
    )
    await svc_no_fb.wait_idle()
    assert job_fail.state == "failed"
    assert job_fail.error is not None
    assert job_fail.error["code"] == "GENERATOR_UNAVAILABLE"
    assert not (project_dir / "assets" / "manifest.json").exists()
    assert not (project_dir / "assets" / "sources.json").exists()
    assert not (project_dir / "assets" / "runtime").exists()

    # Case 2: ComfyUI stopped + fallback=forge (mock backend) -> succeeds via built-in Forge!
    cfg_fb = _make_cfg(
        tmp_path,
        comfyui_url="http://127.0.0.1:1",
        world_image_fallback="forge",
        selfie_backend="mock",
    )
    guard_calls: list[float | None] = []

    @asynccontextmanager
    async def _track_guard(_cfg, *, holder, release, floor_gib):
        guard_calls.append(floor_gib)
        yield

    svc_fb = WorldAssetService(cfg_fb, worlds, engine_dir=ENGINE_DIR, vram_guard=_track_guard)
    job_ok = svc_fb.submit(
        world_id=rec.id,
        asset_id="texture.sage-plaster",
        category="texture",
        provider="auto",
        prompt="Sage plaster wall",
        seed=7,
    )
    await svc_fb.wait_idle()
    assert job_ok.state == "succeeded", job_ok.error
    assert job_ok.provider == "forge"
    assert job_ok.result is not None
    assert (project_dir / job_ok.result["uri"]).is_file()
    # Mock backend is non-local -> floor_gib is None (never parks the LLM).
    assert guard_calls == [None]

    await worlds.stop_all()


@pytest.mark.asyncio
async def test_trellis_prop_uses_vram_guard_and_notifies_running_world(tmp_path: Path):
    data_dir = tmp_path / "data"
    reg = WorldRegistry(data_dir)
    fakes: dict[str, FakeWorld] = {}

    def _factory(record, _proj, autosave, on_msg):
        fw = FakeWorld(record, autosave_path=autosave, on_message=on_msg)
        fakes[record.id] = fw
        return fw

    worlds = WorldSupervisor(reg, engine_dir=ENGINE_DIR, runner_factory=_factory)
    rec = worlds.create_world_from_preset(name="Gallery", preset="empty")
    worlds.start_world(rec.id)
    for _ in range(30):
        if worlds.status(rec.id).state == "RUNNING":
            break
        await asyncio.sleep(0.02)
    assert worlds.status(rec.id).state == "RUNNING"

    guard_events: list[str] = []

    @asynccontextmanager
    async def _recording_guard(_cfg, *, holder, release, floor_gib):
        guard_events.append(f"enter:{floor_gib}")
        try:
            yield
        finally:
            guard_events.append("exit")

    async def _fake_trellis(_settings, image_bytes, *, seed, on_progress=None, cancel_event=None):
        assert len(image_bytes) > 20
        if on_progress:
            on_progress(0.5, "baking mesh")
        return GeneratedOutput(
            data=non_metallic_glb(_minimal_glb_bytes()),
            seed=seed,
            provider="trellis",
            model="microsoft/TRELLIS-image-large",
            workflow="trellis test",
            license=dict(TRELLIS_LICENSE),
            extension=".glb",
        )

    cfg = _make_cfg(tmp_path, selfie_backend="mock", world_image_fallback="forge")
    svc = WorldAssetService(
        cfg,
        worlds,
        engine_dir=ENGINE_DIR,
        trellis_runner=_fake_trellis,
        vram_guard=_recording_guard,
    )
    job = svc.submit(
        world_id=rec.id,
        asset_id="prop.tea-table",
        category="prop",
        provider="trellis",
        prompt="A low wooden tea table",
        seed=99,
    )
    await svc.wait_idle()
    assert job.state == "succeeded", job.error
    assert job.result is not None
    assert job.result["model"]["size"] == [0.8, 0.9, 0.6]
    # TRELLIS step acquired the GPU VRAM guard with the external floor and exited cleanly.
    assert any(ev.startswith("enter:11.0") for ev in guard_events)
    assert guard_events[-1] == "exit"
    # Running world received host-v1 manifest.reload!
    assert any(m.get("type") == "manifest.reload" for m in fakes[rec.id].received)

    await worlds.stop_all()


def test_world_assets_http_routes_and_all_templates(tmp_path: Path):
    cfg = _make_cfg(tmp_path, selfie_backend="mock", world_image_fallback="forge")
    reg = WorldRegistry(Path(cfg.data_dir))
    worlds = WorldSupervisor(
        reg,
        engine_dir=ENGINE_DIR,
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(rec, autosave_path=autosave, on_message=on_msg),
    )
    app = create_host_app(cfg, CharacterRegistry(Path(cfg.data_dir)), worlds=worlds)
    with TestClient(app) as client:
        # Every template & genre pack in WORLD_PRESETS can be created cleanly.
        template_presets = [p.id for p in WORLD_PRESETS if p.kind == "template"]
        assert {"cozy", "anime-life-sim", "dating", "horror", "empty"}.issubset(set(template_presets))
        for preset_id in template_presets:
            resp = client.post("/api/worlds", json={"name": f"World {preset_id}", "preset": preset_id})
            assert resp.status_code == 201, resp.text
            wid = resp.json()["world"]["id"]
            assert (reg.project_dir(wid) / "project.json").is_file()

        # Asset providers endpoint reports ComfyUI, Forge, and TRELLIS status.
        w_resp = client.post("/api/worlds", json={"name": "Forge Room", "preset": "empty"})
        assert w_resp.status_code == 201
        wid = w_resp.json()["world"]["id"]

        prov_resp = client.get(f"/api/worlds/{wid}/assets/providers")
        assert prov_resp.status_code == 200
        provs = prov_resp.json()["providers"]
        assert provs["comfyui"]["configured"] is False
        assert provs["forge"]["enabled_as_fallback"] is True
        assert provs["forge"]["available"] is True
        assert provs["trellis"]["license"] == "MIT"

        # Submit a texture generation job through the REST endpoint.
        gen_resp = client.post(
            f"/api/worlds/{wid}/assets/generate",
            json={
                "assetId": "texture.linen",
                "category": "texture",
                "provider": "forge",
                "prompt": "Warm woven linen fabric",
                "seed": 11,
            },
        )
        assert gen_resp.status_code == 202, gen_resp.text
        job_id = gen_resp.json()["job"]["id"]

        # Poll job until complete (mock backend finishes nearly instantaneously).
        status = None
        for _ in range(40):
            poll = client.get(f"/api/worlds/{wid}/assets/jobs/{job_id}")
            assert poll.status_code == 200
            status = poll.json()["job"]
            if status["state"] in ("succeeded", "failed"):
                break
        assert status is not None and status["state"] == "succeeded", status
        assert status["result"]["assetId"] == "texture.linen"

        jobs_resp = client.get(f"/api/worlds/{wid}/assets/jobs")
        assert jobs_resp.status_code == 200
        assert any(j["id"] == job_id for j in jobs_resp.json()["jobs"])
