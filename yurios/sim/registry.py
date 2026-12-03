"""Atomic JSON persistence for ``DATA_DIR/worlds.json`` and world scaffolding (SPEC §40.5)."""
from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import WorldRecord, validate_world_id

WORLDS_SCHEMA_VERSION = 1


def _atomic_write_json(path: Path, value: Any) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    encoded = (json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode("utf-8")
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
        if hasattr(os, "O_DIRECTORY"):
            dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


@dataclass(frozen=True, slots=True)
class WorldPreset:
    id: str
    label: str
    kind: str  # "city" | "template"
    scene: str
    description: str
    source_kind: str  # "library" | "template"
    template_dir: str = ""


WORLD_PRESETS: tuple[WorldPreset, ...] = (
    WorldPreset(
        id="house-tower",
        label="House Tower (Manhattan)",
        kind="city",
        scene="house-tower",
        description="Shared residential tower in Manhattan with furnished apartments and auto-expanding floors.",
        source_kind="library",
    ),
    WorldPreset(
        id="new-york",
        label="New York (Manhattan)",
        kind="city",
        scene="new-york",
        description="Midtown Manhattan skyline and residential tower at dusk.",
        source_kind="library",
    ),
    WorldPreset(
        id="highrise",
        label="Hong Kong (Kowloon Highrise)",
        kind="city",
        scene="highrise",
        description="Kowloon penthouse tower with rooftop terrace and lift.",
        source_kind="library",
    ),
    WorldPreset(
        id="hallstatt",
        label="Hallstatt (Lakeside)",
        kind="city",
        scene="hallstatt",
        description="Alpine village by the lake with walkable streets.",
        source_kind="library",
    ),
    WorldPreset(
        id="apartment",
        label="Starter Apartment",
        kind="city",
        scene="apartment",
        description="Furnished interior apartment with bedroom, kitchen, and study.",
        source_kind="library",
    ),
    WorldPreset(
        id="cozy",
        label="Cozy Room",
        kind="template",
        scene="cozy-room",
        description="Warm painted cottage room template.",
        source_kind="template",
        template_dir="cozy",
    ),
    WorldPreset(
        id="anime-life-sim",
        label="Anime Life Sim Village",
        kind="template",
        scene="village",
        description="Day-loop village template with activities and shops.",
        source_kind="template",
        template_dir="anime-life-sim",
    ),
    WorldPreset(
        id="dating",
        label="Dating Route",
        kind="template",
        scene="dating-route",
        description="Branching story-scene template.",
        source_kind="template",
        template_dir="dating-sim",
    ),
    WorldPreset(
        id="horror",
        label="Atmospheric Horror",
        kind="template",
        scene="horror-room",
        description="Moody dark-room horror template.",
        source_kind="template",
        template_dir="survival-horror",
    ),
    WorldPreset(
        id="empty",
        label="Empty Plot",
        kind="template",
        scene="plot",
        description="Open buildable plot ready for authoring.",
        source_kind="library",
    ),
)

PRESET_BY_ID: dict[str, WorldPreset] = {p.id: p for p in WORLD_PRESETS}


def scaffold_world_project(
    project_dir: Path,
    *,
    world_id: str,
    name: str,
    preset_id: str,
    engine_dir: Path,
    library_dir: Path,
) -> str:
    """Create a lightweight world project under ``project_dir`` referencing ``library_dir``.

    Returns the entry scene ID to pass to ``world-host``. Shared assets and city
    map datasets are resolved through ``--library`` rather than copied per world
    (SPEC §40.5).
    """
    validate_world_id(world_id)
    preset = PRESET_BY_ID.get(preset_id)
    if preset is None:
        raise ValueError(f"unknown world preset: {preset_id}")

    project_dir.mkdir(parents=True, exist_ok=True)
    if preset.source_kind == "template":
        src = engine_dir / "templates" / preset.template_dir
        if not (src / "project.json").is_file():
            raise ValueError(f"template files missing for preset {preset_id}")
        shutil.copytree(src, project_dir, dirs_exist_ok=True)
        proj_path = project_dir / "project.json"
        proj = json.loads(proj_path.read_text(encoding="utf-8"))
        proj["id"] = world_id
        proj["name"] = name
        proj["entryScene"] = preset.scene
        _atomic_write_json(proj_path, proj)
        return preset.scene

    # Library-backed preset (new-york, highrise, hallstatt, apartment, plot).
    lib_proj_path = library_dir / "project.json"
    if not lib_proj_path.is_file():
        raise ValueError(f"engine library project.json missing at {lib_proj_path}")
    lib_proj = json.loads(lib_proj_path.read_text(encoding="utf-8"))
    scene_rel = lib_proj.get("scenes", {}).get(preset.scene)
    if not isinstance(scene_rel, str):
        raise ValueError(f"scene {preset.scene!r} not found in library project.json")

    src_scene_file = library_dir / scene_rel
    if not src_scene_file.is_file():
        raise ValueError(f"scene file missing: {src_scene_file}")
    dst_scene_file = project_dir / scene_rel
    dst_scene_file.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_scene_file, dst_scene_file)

    scene_data = json.loads(src_scene_file.read_text(encoding="utf-8"))
    new_proj: dict[str, Any] = {
        "schemaVersion": lib_proj.get("schemaVersion", 1),
        "id": world_id,
        "name": name,
        "entryScene": preset.scene,
        "scenes": {preset.scene: scene_rel},
        "assetManifest": lib_proj.get("assetManifest", "assets/manifest.json"),
        "seed": lib_proj.get("seed", 1),
    }
    if "artProfile" in lib_proj:
        new_proj["artProfile"] = lib_proj["artProfile"]
    if "artProfiles" in lib_proj:
        new_proj["artProfiles"] = dict(lib_proj["artProfiles"])
    if "materials" in lib_proj:
        new_proj["materials"] = dict(lib_proj["materials"])
    world_ref = scene_data.get("world") if isinstance(scene_data, dict) else None
    if isinstance(world_ref, dict) and isinstance(world_ref.get("id"), str):
        wid_ref = world_ref["id"]
        if wid_ref in lib_proj.get("worlds", {}):
            new_proj["worlds"] = {wid_ref: lib_proj["worlds"][wid_ref]}
    content_ref = scene_data.get("content") if isinstance(scene_data, dict) else None
    if isinstance(content_ref, str) and content_ref in lib_proj.get("content", {}):
        new_proj["content"] = {content_ref: lib_proj["content"][content_ref]}

    _atomic_write_json(project_dir / "project.json", new_proj)
    return preset.scene


def read_scene_units(project_dir: Path, scene_id: str) -> list[dict[str, Any]]:
    """Read authored ``units`` from a world project's scene JSON (SPEC §40.7)."""
    proj_path = project_dir / "project.json"
    if not proj_path.is_file():
        return []
    try:
        proj = json.loads(proj_path.read_text(encoding="utf-8"))
        scene_rel = proj.get("scenes", {}).get(scene_id) if isinstance(proj, dict) else None
        if not isinstance(scene_rel, str):
            return []
        scene_path = (project_dir / scene_rel).resolve()
        scene_path.relative_to(project_dir.resolve())
        if not scene_path.is_file():
            return []
        scene = json.loads(scene_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return []
    raw_units = scene.get("units") if isinstance(scene, dict) else None
    if not isinstance(raw_units, list):
        return []
    return [dict(u) for u in raw_units if isinstance(u, dict) and isinstance(u.get("id"), str)]


#: What the Create World wizard may ask of the House Tower, as ``tools/tower-builder.ts`` builds it.
TOWER_FLOORS_RANGE = (1, 20)
TOWER_UNITS_PER_FLOOR_RANGE = (2, 6)


def build_tower_layout(
    project_dir: Path,
    *,
    scene_id: str,
    floors: int,
    units_per_floor: int,
    engine_dir: Path,
    node_bin: str,
) -> list[str]:
    """Rebuild a House Tower scene with exactly ``floors`` x ``units_per_floor`` flats (SPEC §40.10).

    Runs ``engine/tools/make-house-tower.ts`` with that layout and lets it size the building
    around it (the residential floors sit below the duplex penthouse, which is one more unit).
    Raises ``ValueError`` when the layout is out of range or the builder cannot produce it —
    there is no offline approximation of a layout, so asking for one never silently yields
    another.
    """
    lo_f, hi_f = TOWER_FLOORS_RANGE
    lo_u, hi_u = TOWER_UNITS_PER_FLOOR_RANGE
    if not lo_f <= floors <= hi_f:
        raise ValueError(f"tower floors must be {lo_f}..{hi_f}, not {floors}")
    if not lo_u <= units_per_floor <= hi_u:
        raise ValueError(f"units per floor must be {lo_u}..{hi_u}, not {units_per_floor}")
    maker = engine_dir / "tools" / "make-house-tower.ts"
    fixture_dir = engine_dir / "examples" / "m0-fixture"
    source_dir = project_dir if (project_dir / "worlds").is_dir() else fixture_dir
    if not node_bin:
        raise ValueError("a custom tower layout needs Node >=22.18 (set YURIOS_NODE_BIN)")
    if not maker.is_file() or not (source_dir / "worlds").is_dir():
        raise ValueError("the tower builder or its city dataset is missing from this install")
    cmd = [
        node_bin, str(maker), str(source_dir),
        "--scene", scene_id,
        "--world", "new-york",
        "--theme", "manhattan-dusk",
        "--floors", str(floors),
        "--units-per-floor", str(units_per_floor),
        "--min-units", "0",
    ]
    if source_dir != project_dir:
        cmd += ["--out-dir", str(project_dir)]
    try:
        proc = subprocess.run(cmd, cwd=str(engine_dir), capture_output=True, text=True, timeout=180, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"the tower builder could not run: {exc}") from exc
    if proc.returncode != 0:
        tail = (proc.stderr or proc.stdout or "").strip()[-300:]
        raise ValueError(f"the tower builder failed (exit {proc.returncode}): {tail}")
    units = read_scene_units(project_dir, scene_id)
    expected = floors * units_per_floor + 1
    if len(units) != expected:
        raise ValueError(f"the tower builder made {len(units)} units, not the {expected} asked for")
    return [str(u["id"]) for u in units]


def expand_tower_units(
    project_dir: Path,
    *,
    scene_id: str,
    min_units: int,
    engine_dir: Path,
    node_bin: str = "",
) -> list[str]:
    """Auto-expand a tower world's residential units when >8 residents are assigned (SPEC §40.7).

    Prefers regenerating via ``engine/tools/make-house-tower.ts`` when Node and the
    world dataset are present; falls back to extending ``scene.units`` in place for
    lightweight/offline projects so unit assignment never fails.
    """
    existing = read_scene_units(project_dir, scene_id)
    if len(existing) >= min_units:
        return [str(u["id"]) for u in existing]

    maker = engine_dir / "tools" / "make-house-tower.ts"
    fixture_dir = engine_dir / "examples" / "m0-fixture"
    source_dir = project_dir if (project_dir / "worlds").is_dir() else (fixture_dir if (fixture_dir / "worlds").is_dir() else None)
    if node_bin and maker.is_file() and source_dir is not None and scene_id in ("house-tower", "new-york", "highrise"):
        try:
            tower_defaults = {
                "highrise": ("hong-kong", "kowloon-night", "34", "30"),
                "new-york": ("new-york", "manhattan-dusk", "40", "36"),
                "house-tower": ("new-york", "manhattan-dusk", "34", "30"),
            }
            world_arg, theme_arg, storeys_arg, home_arg = tower_defaults[scene_id]
            cmd = [
                node_bin,
                str(maker),
                str(source_dir),
                "--scene", scene_id,
                "--world", world_arg,
                "--theme", theme_arg,
                "--storeys", storeys_arg,
                "--home-storey", home_arg,
                "--floors", "0" if scene_id != "house-tower" else "2",
                "--min-units", str(min_units),
            ]
            if source_dir != project_dir:
                cmd += ["--out-dir", str(project_dir)]
            proc = subprocess.run(
                cmd,
                cwd=str(engine_dir),
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if proc.returncode == 0:
                updated = read_scene_units(project_dir, scene_id)
                if len(updated) >= min_units:
                    return [str(u["id"]) for u in updated]
        except (OSError, subprocess.SubprocessError):
            pass

    # Lightweight/offline fallback: append extra residential floor unit entries to scene JSON.
    proj_path = project_dir / "project.json"
    if not proj_path.is_file():
        return [str(u["id"]) for u in existing]
    try:
        proj = json.loads(proj_path.read_text(encoding="utf-8"))
        scene_rel = proj.get("scenes", {}).get(scene_id) if isinstance(proj, dict) else None
        if not isinstance(scene_rel, str):
            return [str(u["id"]) for u in existing]
        scene_path = (project_dir / scene_rel).resolve()
        scene_path.relative_to(project_dir.resolve())
        scene = json.loads(scene_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, json.JSONDecodeError):
        return [str(u["id"]) for u in existing]

    units = list(existing)
    used_ids = {str(u["id"]) for u in units}
    units_per_floor = 4
    base_floor = max((int(u.get("floor", 19)) for u in units), default=19) + 1
    needed = max(0, min_units - len(units))
    extra_floors = math.ceil(needed / units_per_floor)
    template = units[0] if units else None
    letters = "abcd"
    for f_off in range(extra_floors):
        floor_num = base_floor + f_off
        dy = (f_off + 1) * 3.3
        for idx, letter in enumerate(letters):
            uid = f"unit-{floor_num}{letter}"
            if uid in used_ids:
                continue
            used_ids.add(uid)
            if template is not None:
                bmin = template["bounds"]["min"]
                bmax = template["bounds"]["max"]
                arr = template["arrival"]
                spw = template["spawn"]
                dx = idx * 7.8
                anchors = {
                    k: [round(v[0] + dx, 3), round(v[1] + dy, 3), round(v[2], 3)]
                    for k, v in template.get("anchors", {}).items()
                    if isinstance(v, list) and len(v) == 3
                }
                units.append({
                    "id": uid,
                    "label": f"Apt {floor_num}{letter.upper()}",
                    "floor": floor_num,
                    "bounds": {
                        "min": [round(bmin[0] + dx, 3), round(bmin[1] + dy, 3), round(bmin[2], 3)],
                        "max": [round(bmax[0] + dx, 3), round(bmax[1] + dy, 3), round(bmax[2], 3)],
                    },
                    "arrival": [round(arr[0] + dx, 3), round(arr[1] + dy, 3), round(arr[2], 3)],
                    "spawn": [round(spw[0] + dx, 3), round(spw[1] + dy, 3), round(spw[2], 3)],
                    "anchors": anchors,
                })
            else:
                # Anchor offline fallback around the scene's controlled spawn rather than world origin.
                ctrl_id = scene.get("controlled")
                base_pos = [0.0, 0.0, 0.0]
                for ent in scene.get("entities") or []:
                    if isinstance(ent, dict) and ent.get("id") == ctrl_id:
                        pos = (ent.get("components") or {}).get("transform", {}).get("position")
                        if isinstance(pos, list) and len(pos) == 3:
                            base_pos = [float(pos[0]), float(pos[1]), float(pos[2])]
                            break
                y = round(base_pos[1], 3)
                x0 = round(base_pos[0] - 3.9 + idx * 0.5, 3)
                z0 = round(base_pos[2] - 6.0, 3)
                units.append({
                    "id": uid,
                    "label": f"Apt {floor_num}{letter.upper()}",
                    "floor": floor_num,
                    "bounds": {"min": [x0, y, z0], "max": [round(x0 + 7.8, 3), round(y + 3.0, 3), round(z0 + 12.0, 3)]},
                    "arrival": [round(base_pos[0], 3), round(y + 0.02, 3), round(base_pos[2], 3)],
                    "spawn": [round(base_pos[0] + 1.2, 3), round(y + 0.02, 3), round(base_pos[2], 3)],
                    "anchors": {
                        "door": [round(base_pos[0], 3), round(y + 0.02, 3), round(base_pos[2], 3)],
                        "bed": [round(base_pos[0] - 1.5, 3), round(y + 0.02, 3), round(base_pos[2] - 1.5, 3)],
                        "desk": [round(base_pos[0] + 1.5, 3), round(y + 0.02, 3), round(base_pos[2] - 1.0, 3)],
                        "seat": [round(base_pos[0], 3), round(y + 0.02, 3), round(base_pos[2] + 1.5, 3)],
                        "window": [round(base_pos[0], 3), round(y + 0.02, 3), round(base_pos[2] + 3.0, 3)],
                    },
                })
    scene["units"] = units
    _atomic_write_json(scene_path, scene)
    return [str(u["id"]) for u in units]


class WorldRegistry:
    """Atomic JSON registry of world records rooted at ``DATA_DIR/worlds.json`` (SPEC §40.5)."""

    def __init__(self, data_root: str | Path, filename: str = "worlds.json") -> None:
        self.data_root = Path(data_root).resolve()
        if Path(filename).name != filename:
            raise ValueError("registry filename must be a plain filename")
        self.path = self.data_root / filename
        self._records: dict[str, WorldRecord] = {}
        self.reload()

    def reload(self) -> None:
        if not self.path.exists():
            self._records = {}
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid world registry: {exc}") from exc
        if not isinstance(raw, dict) or raw.get("schema_version") != WORLDS_SCHEMA_VERSION:
            raise ValueError("unsupported world registry schema")
        entries = raw.get("worlds")
        if not isinstance(entries, list):
            raise ValueError("world registry 'worlds' must be a list")
        records: dict[str, WorldRecord] = {}
        for entry in entries:
            if not isinstance(entry, dict):
                raise ValueError("world registry entries must be objects")
            record = WorldRecord.from_dict(entry)
            if record.id in records:
                raise ValueError(f"duplicate world id: {record.id}")
            records[record.id] = record
        self._records = records

    def save(self) -> None:
        payload = {
            "schema_version": WORLDS_SCHEMA_VERSION,
            "worlds": [self._records[key].to_dict() for key in sorted(self._records)],
        }
        _atomic_write_json(self.path, payload)

    def list(self) -> list[WorldRecord]:
        return [self._records[key] for key in sorted(self._records)]

    def get(self, world_id: str) -> WorldRecord | None:
        return self._records.get(world_id)

    def require(self, world_id: str) -> WorldRecord:
        record = self.get(world_id)
        if record is None:
            raise KeyError(world_id)
        return record

    def add(self, record: WorldRecord) -> None:
        if record.id in self._records:
            raise ValueError(f"world already exists: {record.id}")
        self._records[record.id] = record
        try:
            self.save()
        except Exception:
            del self._records[record.id]
            raise

    def upsert(self, record: WorldRecord) -> None:
        self._records[record.id] = record
        try:
            self.save()
        except Exception:
            self.reload()
            raise

    def delete(self, world_id: str) -> WorldRecord | None:
        removed = self._records.pop(world_id, None)
        if removed is not None:
            self.save()
        return removed

    def world_dir(self, world_id: str) -> Path:
        validate_world_id(world_id)
        return self.data_root / "worlds" / world_id

    def project_dir(self, world_id: str) -> Path:
        record = self.get(world_id)
        if record is not None and record.project:
            candidate = (self.data_root / record.project).resolve()
            candidate.relative_to(self.data_root)
            return candidate
        return self.world_dir(world_id) / "project"

    def autosave_path(self, world_id: str) -> Path:
        return self.world_dir(world_id) / "saves" / "autosave.json"

    def backups_dir(self, world_id: str) -> Path:
        return self.world_dir(world_id) / "backups"
