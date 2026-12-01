"""Her own VRM body — the file that makes a character a 3D character (SPEC §6.8).

Every VRM room used to wear the one bundled `web/models/avatar.vrm`, so a
character could choose a Live2D rig of her own but never a 3D one. This is the
other half: one `.vrm` per character, kept in her own folder
(`CharacterPaths.body_vrm`) so it travels when she is copied, cloned or
archived, and served back to her rooms by the host.

A `.vrm` is a binary glTF (GLB) whose JSON names a VRM extension, so the check
reads only what it has to — the 12-byte header and the JSON chunk behind it —
and never the megabytes of mesh and texture after them. That is enough to tell
a real VRM from a renamed `.glb`, a picture, or a truncated upload, and it is
cheap enough to run every time a room asks what she is wearing.
"""
from __future__ import annotations

import json
import os
import struct
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

#: The ceiling on one upload. VRoid exports are typically 10–40 MB; a high-poly
#: commissioned model with 4K textures can reach ~100.
MAX_VRM_BYTES = 128 * 1024 * 1024

#: The ceiling on the JSON chunk alone — a real one is well under a megabyte.
MAX_JSON_BYTES = 32 * 1024 * 1024

_MAGIC = b"glTF"
_CHUNK_JSON = 0x4E4F534A          # "JSON", little-endian
_CHUNK_SIZE = 1024 * 1024


@dataclass(frozen=True, slots=True)
class VrmInfo:
    version: str                  # "0.x" (UniVRM's `VRM`) or "1.0" (`VRMC_vrm`)
    title: str                    # the model's own name, from its meta; may be ""
    size: int                     # bytes on disk
    height: float | None = None      # total model height in metres (SPEC §40.5)
    eye_height: float | None = None  # eye elevation above feet in metres (SPEC §40.5)


def _node_world_y(nodes: list[object]) -> dict[int, float]:
    """Compute approximate world-space Y for each glTF node from translation chains."""
    count = len(nodes)
    parents: dict[int, int] = {}
    local_y: dict[int, float] = {}
    for idx, node in enumerate(nodes):
        if not isinstance(node, dict):
            continue
        t = node.get("translation")
        if isinstance(t, list) and len(t) >= 2 and isinstance(t[1], (int, float)):
            local_y[idx] = float(t[1])
        else:
            m = node.get("matrix")
            if isinstance(m, list) and len(m) == 16 and isinstance(m[13], (int, float)):
                local_y[idx] = float(m[13])
            else:
                local_y[idx] = 0.0
        children = node.get("children")
        if isinstance(children, list):
            for child in children:
                if isinstance(child, int) and 0 <= child < count:
                    parents[child] = idx

    world_y: dict[int, float] = {}

    def resolve(idx: int) -> float:
        if idx in world_y:
            return world_y[idx]
        seen: set[int] = set()
        cur = idx
        total = 0.0
        while cur not in seen:
            seen.add(cur)
            total += local_y.get(cur, 0.0)
            parent = parents.get(cur)
            if parent is None:
                break
            cur = parent
        world_y[idx] = total
        return total

    for idx in range(count):
        resolve(idx)
    return world_y


def _mesh_y_bounds(doc: dict[str, object]) -> tuple[float, float] | None:
    """Read min/max Y across POSITION accessors without touching the binary chunk."""
    meshes = doc.get("meshes")
    accessors = doc.get("accessors")
    if not isinstance(meshes, list) or not isinstance(accessors, list):
        return None
    min_y: float | None = None
    max_y: float | None = None
    for mesh in meshes:
        if not isinstance(mesh, dict):
            continue
        primitives = mesh.get("primitives")
        if not isinstance(primitives, list):
            continue
        for prim in primitives:
            if not isinstance(prim, dict):
                continue
            attrs = prim.get("attributes")
            if not isinstance(attrs, dict):
                continue
            pos_idx = attrs.get("POSITION")
            if not isinstance(pos_idx, int) or not (0 <= pos_idx < len(accessors)):
                continue
            acc = accessors[pos_idx]
            if not isinstance(acc, dict):
                continue
            lo = acc.get("min")
            hi = acc.get("max")
            if isinstance(lo, list) and len(lo) >= 2 and isinstance(lo[1], (int, float)):
                val = float(lo[1])
                min_y = val if min_y is None else min(min_y, val)
            if isinstance(hi, list) and len(hi) >= 2 and isinstance(hi[1], (int, float)):
                val = float(hi[1])
                max_y = val if max_y is None else max(max_y, val)
    if min_y is None or max_y is None or max_y <= min_y:
        return None
    return min_y, max_y


def _humanoid_bones(ext: dict[str, object], version: str) -> dict[str, int]:
    """Map VRM humanoid bone name -> glTF node index for VRM 0.x or 1.0."""
    humanoid = ext.get("humanoid")
    if not isinstance(humanoid, dict):
        return {}
    raw = humanoid.get("humanBones")
    bones: dict[str, int] = {}
    if version == "1.0" and isinstance(raw, dict):
        for name, spec in raw.items():
            if isinstance(name, str) and isinstance(spec, dict) and isinstance(spec.get("node"), int):
                bones[name] = spec["node"]
    elif isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, dict) and isinstance(entry.get("bone"), str) and isinstance(entry.get("node"), int):
                bones[entry["bone"]] = entry["node"]
    return bones


def _extract_metrics(doc: dict[str, object], ext: dict[str, object], version: str) -> tuple[float | None, float | None]:
    """Extract `(height, eye_height)` in metres strictly from the glTF JSON chunk (SPEC §40.5)."""
    nodes = doc.get("nodes")
    world_y = _node_world_y(nodes) if isinstance(nodes, list) else {}
    bones = _humanoid_bones(ext, version)
    mesh_bounds = _mesh_y_bounds(doc)

    foot_candidates = [
        world_y[bones[name]]
        for name in ("leftToes", "rightToes", "leftFoot", "rightFoot")
        if name in bones and bones[name] in world_y
    ]
    foot_y = mesh_bounds[0] if mesh_bounds is not None else (min(foot_candidates) if foot_candidates else 0.0)

    eye_y: float | None = None
    eye_candidates = [
        world_y[bones[name]]
        for name in ("leftEye", "rightEye")
        if name in bones and bones[name] in world_y
    ]
    if eye_candidates:
        eye_y = sum(eye_candidates) / len(eye_candidates)
    elif "head" in bones and bones["head"] in world_y:
        offset_y = 0.08
        fp = ext.get("firstPerson")
        if isinstance(fp, dict):
            off = fp.get("firstPersonBoneOffset")
            if isinstance(off, dict) and isinstance(off.get("y"), (int, float)):
                offset_y = float(off["y"])
        eye_y = world_y[bones["head"]] + offset_y

    eye_height: float | None = None
    if eye_y is not None:
        raw_eye = eye_y - foot_y
        if 0.4 <= raw_eye <= 3.0:
            eye_height = round(raw_eye, 3)

    height: float | None = None
    if mesh_bounds is not None:
        raw_h = mesh_bounds[1] - mesh_bounds[0]
        if 0.5 <= raw_h <= 3.5:
            height = round(raw_h, 3)
    elif eye_height is not None:
        height = round(min(3.5, max(0.5, eye_height / 0.92)), 3)

    if eye_height is None and height is not None:
        eye_height = round(height * 0.92, 3)

    return height, eye_height


def inspect(stream: BinaryIO, size: int) -> VrmInfo:
    """What the VRM in `stream` (of `size` bytes) is; ValueError when it is not one."""
    head = stream.read(20)
    if len(head) < 20 or head[:4] != _MAGIC:
        raise ValueError("that file is not a VRM model (no glTF binary header)")
    version, length, chunk_len, chunk_type = struct.unpack("<IIII", head[4:20])
    if version != 2:
        raise ValueError(f"that is a glTF version {version} file; a VRM is glTF 2")
    if length != size:
        raise ValueError("that VRM file is truncated or padded "
                         f"({size} bytes on disk, {length} in its header)")
    if chunk_type != _CHUNK_JSON or chunk_len > min(MAX_JSON_BYTES, size - 20):
        raise ValueError("that VRM file's JSON chunk is missing or malformed")
    try:
        doc = json.loads(stream.read(chunk_len).decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("that VRM file's JSON chunk does not parse") from exc
    extensions = doc.get("extensions") if isinstance(doc, dict) else None
    extensions = extensions if isinstance(extensions, dict) else {}
    if isinstance(extensions.get("VRMC_vrm"), dict):
        ext = extensions["VRMC_vrm"]
        meta = ext.get("meta")
        height, eye_height = _extract_metrics(doc, ext, "1.0")
        return VrmInfo("1.0", _text(meta, "name"), size, height=height, eye_height=eye_height)
    if isinstance(extensions.get("VRM"), dict):
        ext = extensions["VRM"]
        meta = ext.get("meta")
        height, eye_height = _extract_metrics(doc, ext, "0.x")
        return VrmInfo("0.x", _text(meta, "title"), size, height=height, eye_height=eye_height)
    raise ValueError("that is a glTF model but not a VRM — export it as .vrm "
                     "(VRoid Studio, or UniVRM in Unity)")


def _text(meta: object, key: str) -> str:
    value = meta.get(key) if isinstance(meta, dict) else None
    return value.strip()[:120] if isinstance(value, str) else ""


def read_info(path: Path) -> VrmInfo | None:
    """The VRM at `path`, or None when there is none (or it no longer reads as one)."""
    try:
        size = path.stat().st_size
        with path.open("rb") as stream:
            return inspect(stream, size)
    except (OSError, ValueError):
        return None


def store(source: BinaryIO, path: Path) -> VrmInfo:
    """Copy an upload into `path`, checked first, replacing her old body atomically.

    Streamed through a temporary file beside the destination, so a 100 MB model
    is never held in memory and a refused or failed upload leaves the body she
    had untouched. Raises ValueError for a file over the ceiling or not a VRM.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".upload-", suffix=".vrm", dir=path.parent)
    tmp = Path(tmp_name)
    try:
        size = 0
        with os.fdopen(fd, "wb") as out:
            while chunk := source.read(_CHUNK_SIZE):
                size += len(chunk)
                if size > MAX_VRM_BYTES:
                    raise ValueError(f"that VRM is over the {MAX_VRM_BYTES // (1024 * 1024)} MB "
                                     "a body may be")
                out.write(chunk)
        with tmp.open("rb") as check:
            info = inspect(check, size)
        os.replace(tmp, path)
        return info
    finally:
        tmp.unlink(missing_ok=True)
