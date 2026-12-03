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
import time
import json
import shutil
import struct
import subprocess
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
    read_scene_units,
    resolve_node_bin,
    validate_host_to_engine,
)
from yurios.sim.assets import (
    QWEN_IMAGE_LICENSE,
    TRELLIS_LICENSE,
    AssetGenerationError,
    GeneratedOutput,
    inspect_glb_bytes,
    make_tileable_png,
    non_metallic_glb,
    register_generated_asset,
)
from yurios.world.config import Config
from yurios.world.host.app import ENGINE_DIR, create_host_app
from yurios.world.host.world_assets import BuiltInForgeImageProvider, WorldAssetService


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
    # Exactly the engine's ModelMetrics keys: its manifest schema refuses anything else.
    assert set(metrics) == {"triangles", "primitives", "materials", "textures", "bounds"}
    assert metrics["primitives"] == 1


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
    assert info["model"]["bounds"] == {"min": [-0.4, 0.0, -0.3], "max": [0.4, 0.9, 0.3]}
    assert info["license"]["name"] == "MIT License"
    assert (project_dir / info["uri"]).is_file()
    # Content-addressed, under the engine's generated-asset folder.
    assert info["uri"] == f"assets/runtime/generated/prop.oak-chair/{info['sha256'][:16]}.glb"

    manifest = json.loads((project_dir / "assets" / "manifest.json").read_text(encoding="utf-8"))
    sources = json.loads((project_dir / "assets" / "sources.json").read_text(encoding="utf-8"))
    # sources.json is the engine's plain array of AssetSource, `file` relative to assets/.
    assert isinstance(sources, list)
    [source] = [s for s in sources if s["id"] == "prop.oak-chair"]
    assert source["file"] == info["file"] and source["sha256"] == info["sha256"]
    assert source["license"]["name"] == "MIT License"
    [entry] = [a for a in manifest["assets"] if a["id"] == "prop.oak-chair"]
    provenance = entry["provenance"]
    assert set(provenance) <= {"provider", "providerVersion", "requestHash", "promptHash",
                               "referenceHashes", "seed", "artProfile", "model", "workflow"}
    assert provenance["provider"] == "trellis" and provenance["providerVersion"] and provenance["requestHash"]
    assert provenance["referenceHashes"] == ["deadbeef"] and provenance["seed"] == 42
    assert "image" not in entry and "size" not in entry["model"]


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
    assert job.result["model"]["bounds"] == {"min": [-0.4, 0.0, -0.3], "max": [0.4, 0.9, 0.3]}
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
        for _ in range(200):
            poll = client.get(f"/api/worlds/{wid}/assets/jobs/{job_id}")
            assert poll.status_code == 200
            status = poll.json()["job"]
            if status["state"] in ("succeeded", "failed"):
                break
            time.sleep(0.02)   # the job runs on a worker thread; give it the time
        assert status is not None and status["state"] == "succeeded", status
        assert status["result"]["assetId"] == "texture.linen"

        jobs_resp = client.get(f"/api/worlds/{wid}/assets/jobs")
        assert jobs_resp.status_code == 200
        assert any(j["id"] == job_id for j in jobs_resp.json()["jobs"])


# --- the engine is the judge of what a generated asset looks like (SPEC §40.10) -------------


def _node_or_skip() -> str:
    node = resolve_node_bin()
    if node is None:
        pytest.skip("Node >=22.18 is not installed")
    return node


def _engine_loads(node: str, project_dir: Path, library_dir: Path, scene: str = "") -> None:
    """Load a world project with the engine's own loader, as world-host does at start and reload."""
    script = """
      import { loadProject } from '@yuri3d/runtime/node';
      const [dir, scene, lib] = process.argv.slice(1);
      await loadProject(dir, scene || undefined, undefined, { libraryDir: lib });
    """
    result = subprocess.run(
        [node, "--input-type=module", "-e", script, str(project_dir), scene, str(library_dir)],
        cwd=ENGINE_DIR, capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stderr[-2000:]


def _glb(gltf: dict[str, Any]) -> bytes:
    raw = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    padded = raw + b" " * ((4 - len(raw) % 4) % 4)
    return struct.pack("<IIIII", 0x46546C67, 2, 20 + len(padded), len(padded), 0x4E4F534A) + padded


def _transformed_glb() -> bytes:
    """A prop whose bounds only come out right through its node hierarchy's world transforms."""
    gltf = json.loads(_minimal_glb_bytes()[20:].decode("utf-8").rstrip())
    gltf["scenes"] = [{"nodes": [0]}]
    gltf["nodes"] = [
        {"translation": [1.0, 0.25, -2.0], "scale": [2.0, 2.0, 2.0], "children": [1]},
        {"mesh": 0, "rotation": [0.0, 0.7071068, 0.0, 0.7071068]},
    ]
    return non_metallic_glb(_glb(gltf))


def _output(data: bytes, provider: str = "forge", **extra: Any) -> GeneratedOutput:
    return GeneratedOutput(
        data=data, seed=extra.pop("seed", 5), provider=provider, model="m", workflow="w",
        license=dict(TRELLIS_LICENSE if provider == "trellis" else QWEN_IMAGE_LICENSE), **extra,
    )


def _jpeg_bytes() -> bytes:
    import io

    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (40, 30), (200, 120, 90)).save(buf, format="JPEG")
    return buf.getvalue()


def test_generated_assets_are_what_the_engine_imports_and_loads(tmp_path: Path):
    """Python writes the registry; the engine's importer, run over the same sources.json,
    must build the identical manifest, and the engine's loader must accept the project.
    This is the contract that broke once: every generated asset made its world unloadable."""
    node = _node_or_skip()
    reg = WorldRegistry(tmp_path / "data")
    worlds = WorldSupervisor(reg, engine_dir=ENGINE_DIR, runner_factory=lambda r, _p, a, o: FakeWorld(r, autosave_path=a, on_message=o))
    rec = worlds.create_world_from_preset(name="Contract", preset="empty")
    project = reg.project_dir(rec.id)

    texture = make_tileable_png(_minimal_png_bytes(96, 96), size=128)
    register_generated_asset(project, asset_id="texture.sage", category="texture", prompt="sage plaster", output=_output(texture))
    register_generated_asset(project, asset_id="reference.chair", category="image", prompt="a chair", output=_output(_jpeg_bytes()))
    register_generated_asset(project, asset_id="prop.chair", category="prop", prompt="a chair",
                             output=_output(_transformed_glb(), "trellis", version="1-16000f-1024px"),
                             references=["reference.chair"])
    # A second take of the same prop becomes the current one and files the first as a revision.
    register_generated_asset(project, asset_id="prop.chair", category="prop", prompt="a chair",
                             output=_output(non_metallic_glb(_minimal_glb_bytes()), "trellis", seed=6))

    copy = tmp_path / "engine-import"
    shutil.copytree(project / "assets", copy / "assets")
    (copy / "assets" / "manifest.json").unlink()
    imported = subprocess.run([node, "tools/import-assets.ts", str(copy)], cwd=ENGINE_DIR,
                              capture_output=True, text=True, timeout=120)
    assert imported.returncode == 0, imported.stdout + imported.stderr
    ours = json.loads((project / "assets" / "manifest.json").read_text(encoding="utf-8"))
    theirs = json.loads((copy / "assets" / "manifest.json").read_text(encoding="utf-8"))
    assert theirs == ours

    _engine_loads(node, project, worlds.library_dir)


def test_transformed_prop_bounds_follow_the_node_hierarchy():
    metrics = inspect_glb_bytes(_transformed_glb())
    # Child turns the [-0.4..0.4] x [0..0.9] x [-0.3..0.3] box a quarter about Y; parent doubles it and moves it.
    assert metrics["bounds"]["min"] == pytest.approx([0.4, 0.25, -2.8], abs=1e-3)
    assert metrics["bounds"]["max"] == pytest.approx([1.6, 2.05, -1.2], abs=1e-3)


def test_registry_keeps_history_and_never_overwrites_what_it_cannot_read(tmp_path: Path):
    project = tmp_path / "project"
    project.mkdir()
    first = register_generated_asset(project, asset_id="texture.wall", category="texture", prompt="a",
                                     output=_output(_minimal_png_bytes(32, 32)))
    second = register_generated_asset(project, asset_id="texture.wall", category="texture", prompt="b",
                                      output=_output(_minimal_png_bytes(48, 48)))
    assert first["uri"] != second["uri"]
    assert (project / first["uri"]).is_file() and (project / second["uri"]).is_file()
    sources = json.loads((project / "assets" / "sources.json").read_text(encoding="utf-8"))
    assert [s["sha256"] for s in sources[0]["revisions"]] == [first["sha256"]]
    manifest = json.loads((project / "assets" / "manifest.json").read_text(encoding="utf-8"))
    assert [a["sha256"] for a in manifest["assets"]] == [second["sha256"]]

    again = register_generated_asset(project, asset_id="texture.wall", category="texture", prompt="b",
                                     output=_output(_minimal_png_bytes(48, 48)))
    assert again["reusedOutput"] is True and again["uri"] == second["uri"]

    with pytest.raises(AssetGenerationError) as wrong:
        register_generated_asset(project, asset_id="texture.wall", category="prop", prompt="c",
                                 output=_output(non_metallic_glb(_minimal_glb_bytes()), "trellis"))
    assert wrong.value.code == "WRONG_KIND"

    (project / "assets" / "sources.json").write_text("{not json", encoding="utf-8")
    snapshot = {p: p.read_bytes() for p in (project / "assets").rglob("*") if p.is_file()}
    with pytest.raises(AssetGenerationError) as broken:
        register_generated_asset(project, asset_id="texture.floor", category="texture", prompt="d",
                                 output=_output(_minimal_png_bytes(64, 64)))
    assert broken.value.code == "BAD_REGISTRY"
    assert {p: p.read_bytes() for p in (project / "assets").rglob("*") if p.is_file()} == snapshot

    clean_project = tmp_path / "clean-project"
    clean_project.mkdir()
    for bad_id in (".", ".."):
        with pytest.raises(AssetGenerationError) as escape:
            register_generated_asset(clean_project, asset_id=bad_id, category="image", prompt="e",
                                     output=_output(_minimal_png_bytes()))
        assert escape.value.code == "BAD_PARAMS"
    assert not (clean_project / "assets").exists()


def test_texture_wraps_without_a_seam():
    """A left-to-right, top-to-bottom ramp is the worst case: its edges are as far apart as can be."""
    import io

    import numpy as np
    from PIL import Image

    n = 256
    ramp = np.linspace(0, 255, n)
    arr = np.stack([np.tile(ramp, (n, 1)), np.tile(ramp[:, None], (1, n)), np.full((n, n), 128.0)], -1)
    buf = io.BytesIO()
    Image.fromarray(arr.astype(np.uint8)).save(buf, format="PNG")
    out = np.asarray(Image.open(io.BytesIO(make_tileable_png(buf.getvalue(), size=n))).convert("RGB")).astype(float)

    def worst_step(a: Any, axis: int) -> float:
        wrapped = np.concatenate([a, a.take([0], axis=axis)], axis=axis)  # the edge as the next tile sees it
        return float(np.abs(np.diff(wrapped, axis=axis)).mean(axis=2).max())

    # The input jumps by 255 at the wrap; the output's worst step anywhere, wrap included, is a few levels.
    assert worst_step(out, 1) < 6
    assert worst_step(out, 0) < 6


@pytest.mark.asyncio
async def test_prop_job_refuses_before_any_gpu_work_when_trellis_is_missing(tmp_path: Path):
    reg = WorldRegistry(tmp_path / "data")
    worlds = WorldSupervisor(reg, engine_dir=ENGINE_DIR, runner_factory=lambda r, _p, a, o: FakeWorld(r, autosave_path=a, on_message=o))
    rec = worlds.create_world_from_preset(name="No Trellis", preset="empty")
    cfg = _make_cfg(tmp_path, selfie_backend="mock", world_image_fallback="forge", trellis_python="")

    renders: list[str] = []

    class CountingForge(BuiltInForgeImageProvider):
        async def generate(self, prompt, **kwargs):  # type: ignore[override]
            renders.append(prompt)
            return await super().generate(prompt, **kwargs)

    guards: list[float | None] = []

    @asynccontextmanager
    async def _guard(_cfg, *, holder, release, floor_gib):
        guards.append(floor_gib)
        yield

    svc = WorldAssetService(cfg, worlds, engine_dir=ENGINE_DIR, forge_provider=CountingForge(cfg), vram_guard=_guard)
    status = svc.provider_status()["trellis"]
    assert status["configured"] is False and "TRELLIS_PYTHON" in status["reason"]

    job = svc.submit(world_id=rec.id, asset_id="prop.shelf", category="prop", provider="trellis", prompt="oak shelf")
    await svc.wait_idle()
    assert job.state == "failed" and job.error is not None
    assert job.error["code"] == "GENERATOR_UNAVAILABLE"
    assert renders == [] and guards == []
    assert not (reg.project_dir(rec.id) / "assets").exists()


def test_tower_layout_is_refused_rather_than_ignored(tmp_path: Path):
    cfg = _make_cfg(tmp_path)
    reg = WorldRegistry(Path(cfg.data_dir))
    worlds = WorldSupervisor(reg, engine_dir=ENGINE_DIR, runner_factory=lambda r, _p, a, o: FakeWorld(r, autosave_path=a, on_message=o))
    app = create_host_app(cfg, CharacterRegistry(Path(cfg.data_dir)), worlds=worlds)
    with TestClient(app) as client:
        for body, needle in (
            ({"preset": "new-york", "floors": 3}, "House Tower"),
            ({"preset": "house-tower", "units_per_floor": 8}, "2..6"),
            ({"preset": "house-tower", "floors": 21}, "1..20"),
            ({"preset": "house-tower", "floors": "three"}, "whole number"),
            ({"preset": "house-tower", "floors": 2.5}, "whole number"),
        ):
            resp = client.post("/api/worlds", json={"name": "Refused", **body})
            assert resp.status_code == 400, (body, resp.text)
            assert needle in resp.json()["detail"], (body, resp.text)
        assert not (reg.data_root / "worlds" / "refused").exists()


def test_tower_is_built_to_the_layout_asked_for(tmp_path: Path):
    node = _node_or_skip()
    reg = WorldRegistry(tmp_path / "data")
    worlds = WorldSupervisor(reg, engine_dir=ENGINE_DIR, node_bin=node,
                             runner_factory=lambda r, _p, a, o: FakeWorld(r, autosave_path=a, on_message=o))
    rec = worlds.create_world_from_preset(name="Three By Two", preset="house-tower", floors=3, units_per_floor=2)
    units = read_scene_units(reg.project_dir(rec.id), "house-tower")
    flats = [u for u in units if u["id"] != "penthouse"]
    assert len(flats) == 6
    floors: dict[Any, int] = {}
    for unit in flats:
        floors[unit.get("floor")] = floors.get(unit.get("floor"), 0) + 1
    assert sorted(floors.values()) == [2, 2, 2]
    _engine_loads(node, reg.project_dir(rec.id), worlds.library_dir, "house-tower")
