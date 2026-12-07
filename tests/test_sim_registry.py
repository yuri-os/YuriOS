"""Tests for ``WorldRegistry``, world scaffolding, and ``ResidenceBinding`` (SPEC §40.5)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from yurios.characters import (
    CharacterPaths,
    CharacterRecord,
    CharacterRegistry,
    DisplayMetadata,
    ResidenceBinding,
)
from yurios.sim import WorldRecord, WorldRegistry, new_world_id, scaffold_world_project

ENGINE_DIR = Path(__file__).resolve().parents[1] / "engine"
LIBRARY_DIR = ENGINE_DIR / "examples" / "m0-fixture"


def test_world_registry_atomic_roundtrip(tmp_path):
    reg = WorldRegistry(tmp_path)
    assert reg.list() == []

    rec = WorldRecord(
        id="new-york",
        name="New York",
        project="worlds/new-york/project",
        scene="new-york",
        preset="new-york",
        clock_mode="realtime",
        max_active_residents=8,
    )
    reg.add(rec)
    assert (tmp_path / "worlds.json").is_file()

    reloaded = WorldRegistry(tmp_path)
    got = reloaded.require("new-york")
    assert got.name == "New York"
    assert got.scene == "new-york"
    assert got.clock_mode == "realtime"
    assert got.max_active_residents == 8

    with pytest.raises(ValueError):
        reloaded.add(rec)

    assert reloaded.delete("new-york") is not None
    assert WorldRegistry(tmp_path).list() == []


def test_new_world_id_disambiguates_collisions():
    assert new_world_id("New York") == "new-york"
    assert new_world_id("New York", {"new-york"}) == "new-york-v2"
    assert new_world_id("New York", {"new-york", "new-york-v2"}) == "new-york-v3"


def test_scaffold_world_project_is_lightweight_and_references_library(tmp_path):
    project_dir = tmp_path / "worlds" / "ny" / "project"
    scene = scaffold_world_project(
        project_dir,
        world_id="ny",
        name="New York",
        preset_id="new-york",
        engine_dir=ENGINE_DIR,
        library_dir=LIBRARY_DIR,
    )
    assert scene == "new-york"
    proj = json.loads((project_dir / "project.json").read_text(encoding="utf-8"))
    assert proj["id"] == "ny"
    assert proj["entryScene"] == "new-york"
    assert proj["worlds"]["new-york"] == "worlds/new-york/world.json"
    # Shared assets and world chunks are NOT duplicated into the per-world project folder.
    assert not (project_dir / "assets").exists()
    assert not (project_dir / "worlds").exists()


def test_character_residence_binding_persists(tmp_path):
    reg = CharacterRegistry(tmp_path)
    paths = CharacterPaths.under(tmp_path / "characters" / "yuri")
    paths.root.mkdir(parents=True)
    rec = CharacterRecord(
        id="yuri",
        display=DisplayMetadata(name="Yuri"),
        paths=paths,
        residence=ResidenceBinding(world="new-york", unit="unit_1a"),
    )
    reg.add(rec)

    reloaded = CharacterRegistry(tmp_path).require("yuri")
    assert reloaded.residence.world == "new-york"
    assert reloaded.residence.unit == "unit_1a"
