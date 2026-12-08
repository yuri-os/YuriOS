"""SPEC §40.5: a World nobody has edited follows its preset's scene; an edited one keeps its own."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

from yurios.sim import FakeWorld, WorldRegistry, WorldSupervisor
from yurios.sim.registry import PRESET_STAMP, follow_preset, scaffold_world_project

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"


def _library(root: Path, *, walls: str = "logs", trim: str = "#ffffff") -> Path:
    """A library project with one cottage scene, as small as the scaffold needs."""
    library = root / "library"
    (library / "scenes").mkdir(parents=True, exist_ok=True)
    (library / "project.json").write_text(json.dumps({
        "schemaVersion": 1,
        "scenes": {"cottage": "scenes/cottage.scene.json"},
        "materials": {"trim": {"color": trim}},
    }), encoding="utf-8")
    (library / "scenes" / "cottage.scene.json").write_text(json.dumps({"id": "cottage", "walls": walls}), encoding="utf-8")
    return library


def _scene(project: Path) -> dict:
    return json.loads((project / "scenes" / "cottage.scene.json").read_text(encoding="utf-8"))


def _materials(project: Path) -> dict:
    return json.loads((project / "project.json").read_text(encoding="utf-8"))["materials"]


def _make(tmp_path: Path, library: Path) -> Path:
    project = tmp_path / "worlds" / "home" / "project"
    scaffold_world_project(project, world_id="home", name="Home", preset_id="cottage", engine_dir=ENGINE_DIR, library_dir=library)
    return project


def test_an_unedited_world_takes_its_presets_new_scene_and_materials(tmp_path: Path) -> None:
    library = _library(tmp_path)
    project = _make(tmp_path, library)
    assert (project.parent / PRESET_STAMP).is_file()
    assert not follow_preset(project, preset_id="cottage", library_dir=library)

    _library(tmp_path, walls="logs, jointed at the corners", trim="#e9dfca")
    assert follow_preset(project, preset_id="cottage", library_dir=library)
    assert _scene(project)["walls"] == "logs, jointed at the corners"
    assert _materials(project) == {"trim": {"color": "#e9dfca"}}
    # Its name stays its own, and a second preset change is followed as well.
    assert json.loads((project / "project.json").read_text(encoding="utf-8"))["name"] == "Home"
    _library(tmp_path, walls="logs, again")
    assert follow_preset(project, preset_id="cottage", library_dir=library)
    assert _scene(project)["walls"] == "logs, again"


def test_an_edited_world_keeps_its_own_scene_and_materials(tmp_path: Path) -> None:
    library = _library(tmp_path)
    project = _make(tmp_path, library)
    scene_file = project / "scenes" / "cottage.scene.json"
    scene_file.write_text(json.dumps({"id": "cottage", "walls": "painted blue by her"}), encoding="utf-8")
    _library(tmp_path, walls="logs, jointed")
    assert not follow_preset(project, preset_id="cottage", library_dir=library)
    assert _scene(project)["walls"] == "painted blue by her"

    # Materials count as an edit too.
    project2 = tmp_path / "other" / "project"
    scaffold_world_project(project2, world_id="other", name="Other", preset_id="cottage", engine_dir=ENGINE_DIR, library_dir=library)
    proj = json.loads((project2 / "project.json").read_text(encoding="utf-8"))
    proj["materials"]["moss"] = {"color": "#336633"}
    (project2 / "project.json").write_text(json.dumps(proj), encoding="utf-8")
    _library(tmp_path, walls="logs, later")
    assert not follow_preset(project2, preset_id="cottage", library_dir=library)
    assert "moss" in _materials(project2)


def test_a_world_made_before_stamps_follows_only_if_never_edited(tmp_path: Path) -> None:
    library = _library(tmp_path)
    plain = _make(tmp_path, library)
    (plain.parent / PRESET_STAMP).unlink()
    edited = tmp_path / "edited" / "project"
    scaffold_world_project(edited, world_id="edited", name="Edited", preset_id="cottage", engine_dir=ENGINE_DIR, library_dir=library)
    (edited.parent / PRESET_STAMP).unlink()
    # The engine backs a project up under .yuri3d/backups before it edits it; its render cache beside that is no edit.
    (edited / ".yuri3d" / "backups" / "2026-12-07T23-58-00-000Z").mkdir(parents=True)
    (plain / ".yuri3d" / "render-v1").mkdir(parents=True)
    _library(tmp_path, walls="logs, jointed")
    assert follow_preset(plain, preset_id="cottage", library_dir=library)
    assert _scene(plain)["walls"] == "logs, jointed"
    assert (plain.parent / PRESET_STAMP).is_file()
    assert not follow_preset(edited, preset_id="cottage", library_dir=library)
    assert _scene(edited)["walls"] == "logs"
    # A tower YuriOS lays out itself is never taken for unedited.
    assert not follow_preset(plain, preset_id="new-york", library_dir=library)


async def test_a_world_takes_its_presets_scene_when_it_starts(tmp_path: Path) -> None:
    library = _library(tmp_path)
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    registry = WorldRegistry(data_dir)
    worlds = WorldSupervisor(
        registry, engine_dir=ENGINE_DIR, library_dir=library, max_running_worlds=1,
        runner_factory=lambda rec, _p, autosave, on_msg: FakeWorld(rec, port=41011, autosave_path=autosave, on_message=on_msg),
    )
    record = worlds.create_world_from_preset(name="Home", preset="cottage")
    _library(tmp_path, walls="logs, jointed")
    worlds.start_world(record.id)
    for _ in range(200):
        if worlds.status(record.id).state == "RUNNING":
            break
        await asyncio.sleep(0.01)
    try:
        assert worlds.status(record.id).state == "RUNNING"
        assert _scene(registry.project_dir(record.id))["walls"] == "logs, jointed"
    finally:
        await worlds.stop_all()
