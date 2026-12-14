"""World asset generation primitives, GLB/image inspection, and provenance (SPEC §40.10).

Pure ``yurios.sim`` module (imports no ``yurios.world`` or ``yurios.forge`` so
layering stays strictly ``world -> sim``). Owns:

- ComfyUI Qwen-Image workflow construction & HTTP client (primary image/texture provider).
- Microsoft TRELLIS (MIT) local image-to-3D subprocess worker invocation & GLB
  non-metallic post-processing + bounds/triangle inspection for Rapier colliders.
- Seamless texture tiling helper.
- Atomic, failure-safe registration into a world project's ``assets/sources.json``
  and ``assets/manifest.json`` with full provenance and licence metadata.
"""
from __future__ import annotations

import asyncio
import hashlib
import io
import json
import math
import os
import re
import signal
import struct
import tempfile
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import aiohttp

from .registry import _atomic_write_json

AssetCategory = Literal["image", "texture", "prop"]
AssetJobState = Literal["queued", "running", "succeeded", "failed", "cancelled"]

_ASSET_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
MAX_GLB_BYTES = 20 * 1024 * 1024
DEFAULT_PROP_MAX_TRIANGLES = 20_000
DEFAULT_PROP_MAX_MATERIALS = 8
DEFAULT_PROP_MAX_TEXTURES = 8

QWEN_IMAGE_LICENSE: dict[str, Any] = {
    "name": "Made with Qwen-Image (Apache-2.0)",
    "url": "https://huggingface.co/Qwen/Qwen-Image",
    "status": "open",
    "allowRedistribution": True,
    "allowCommercial": True,
    "allowViolent": None,
}

TRELLIS_LICENSE: dict[str, Any] = {
    "name": "MIT License",
    "url": "https://github.com/microsoft/TRELLIS/blob/main/LICENSE",
    "credit": "Generated with Microsoft TRELLIS (MIT License).",
    "status": "terms",
    "allowRedistribution": True,
    "allowCommercial": True,
    "allowViolent": True,
}


def forge_license(backend_name: str, model_name: str = "") -> dict[str, Any]:
    label = f"Generated with YuriOS Forge ({backend_name}" + (f": {model_name}" if model_name else "") + ")"
    return {
        "name": label,
        "status": "terms",
        "allowRedistribution": True,
        "allowCommercial": None,
        "allowViolent": None,
    }


class AssetGenerationError(RuntimeError):
    """Typed failure matching the engine's asset-pipeline error codes."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True, slots=True)
class ComfySettings:
    url: str = ""
    unet: str = "qwen-image-Q4_K_M.gguf"
    lora: str = "Qwen-Image-Lightning-8steps-V1.0.safetensors"
    clip: str = "qwen_2.5_vl_7b_fp8_scaled.safetensors"
    vae: str = "qwen_image_vae.safetensors"
    steps: int = 8
    shift: float = 3.1
    poll_s: float = 1.0


@dataclass(frozen=True, slots=True)
class TrellisSettings:
    worker: Path
    python: str = ""
    setup: str = ""
    model: str = "microsoft/TRELLIS-image-large"
    faces: int = 16_000
    texture_size: int = 1024
    min_free_gb: float = 10.0


@dataclass(slots=True)
class GeneratedOutput:
    data: bytes
    seed: int
    provider: str
    model: str
    workflow: str
    license: dict[str, Any]
    version: str = "1"
    extension: str = ".png"


@dataclass(slots=True)
class AssetJobRecord:
    id: str
    world_id: str
    asset_id: str
    category: AssetCategory
    provider: str
    prompt: str
    seed: int
    references: list[str] = field(default_factory=list)
    state: AssetJobState = "queued"
    progress: float = 0.0
    stage: str = ""
    result: dict[str, Any] | None = None
    error: dict[str, str] | None = None
    created_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    updated_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "id": self.id,
            "worldId": self.world_id,
            "assetId": self.asset_id,
            "category": self.category,
            "provider": self.provider,
            "prompt": self.prompt,
            "seed": self.seed,
            "state": self.state,
            "progress": round(float(self.progress), 3),
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
        }
        if self.stage:
            out["stage"] = self.stage
        if self.result is not None:
            out["result"] = dict(self.result)
        if self.error is not None:
            out["error"] = dict(self.error)
        return out


def validate_asset_id(asset_id: str) -> str:
    cleaned = asset_id.strip()
    if cleaned in (".", "..") or not _ASSET_ID_RE.fullmatch(cleaned):
        raise AssetGenerationError("BAD_PARAMS", f"invalid assetId {asset_id!r}")
    return cleaned


def texture_prompt(prompt: str) -> str:
    return (
        f"{prompt.strip()}. A seamless tileable surface texture seen straight on, "
        "filling the whole frame edge to edge, evenly and softly lit, "
        "no shadows, no perspective, no objects, no text."
    )


def reference_prompt(prompt: str) -> str:
    return (
        f"{prompt.strip()}. A single object, product photo, three-quarter front view from slightly above, "
        "the whole object visible and centred, isolated on a plain pure white background, "
        "soft even studio lighting, no other objects, no shadows on the background."
    )


def qwen_image_workflow(prompt: str, seed: int, size: int, settings: ComfySettings) -> dict[str, Any]:
    """Build ComfyUI API workflow matching ``@yuri3d/adapter-generator-comfyui``."""
    use_lora = bool(settings.lora.strip())
    model_ref: list[Any] = ["2", 0] if use_lora else ["1", 0]
    graph: dict[str, Any] = {
        "1": {"class_type": "UnetLoaderGGUF", "inputs": {"unet_name": settings.unet}},
        "3": {"class_type": "ModelSamplingAuraFlow", "inputs": {"model": model_ref, "shift": settings.shift}},
        "4": {"class_type": "CLIPLoader", "inputs": {"clip_name": settings.clip, "type": "qwen_image"}},
        "5": {"class_type": "VAELoader", "inputs": {"vae_name": settings.vae}},
        "6": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["4", 0], "text": prompt}},
        "7": {"class_type": "CLIPTextEncode", "inputs": {"clip": ["4", 0], "text": ""}},
        "8": {"class_type": "EmptySD3LatentImage", "inputs": {"width": size, "height": size, "batch_size": 1}},
        "9": {
            "class_type": "KSampler",
            "inputs": {
                "model": ["3", 0],
                "positive": ["6", 0],
                "negative": ["7", 0],
                "latent_image": ["8", 0],
                "seed": seed,
                "steps": max(1, int(settings.steps)),
                "cfg": 1,
                "sampler_name": "euler",
                "scheduler": "simple",
                "denoise": 1,
            },
        },
        "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["5", 0]}},
        "11": {"class_type": "SaveImage", "inputs": {"images": ["10", 0], "filename_prefix": "yuri3d/generated"}},
    }
    if use_lora:
        graph["2"] = {
            "class_type": "LoraLoaderModelOnly",
            "inputs": {"model": ["1", 0], "lora_name": settings.lora, "strength_model": 1},
        }
    return graph


def _refusal_error(body: dict[str, Any]) -> AssetGenerationError:
    node_errors = body.get("node_errors")
    details: list[str] = []
    if isinstance(node_errors, dict):
        for node in node_errors.values():
            if isinstance(node, dict) and isinstance(node.get("errors"), list):
                for err in node["errors"]:
                    if isinstance(err, dict):
                        msg = f"{err.get('message', '')} {err.get('details', '')}".strip()
                        if msg:
                            details.append(msg)
    raw_err = body.get("error")
    err_obj: dict[str, Any] = raw_err if isinstance(raw_err, dict) else {}
    top_msg = str(err_obj.get("message") or "").strip()
    top_type = str(err_obj.get("type") or "").strip()
    combined = "; ".join(p for p in [top_msg, *details] if p) or "no reason given"
    if re.search(r"not in list|does not exist|missing_node_type", f"{combined} {top_type}", re.I):
        return AssetGenerationError("GENERATOR_UNAVAILABLE", f"ComfyUI is missing a model or node: {combined}")
    return AssetGenerationError("BAD_WORKFLOW", f"ComfyUI refused the request: {combined}")


MAX_COMFY_IMAGE_BYTES = 64 * 1024 * 1024
COMFY_MAX_WAIT_S = 600.0
TRELLIS_MAX_WAIT_S = 900.0
TRELLIS_STDERR_TAIL_BYTES = 16 * 1024


def _validate_comfy_url(raw: str) -> str:
    url = raw.strip().rstrip("/")
    if not url:
        return ""
    parts = urlsplit(url)
    if (parts.scheme.lower() not in ("http", "https") or not parts.hostname
            or parts.username is not None or parts.password is not None
            or any(ch.isspace() for ch in url)):
        raise AssetGenerationError(
            "GENERATOR_UNAVAILABLE",
            "COMFYUI_URL must be an http:// or https:// URL without credentials",
        )
    return url


class ComfyUIClient:
    """Async ComfyUI client configured from house ``COMFYUI_URL`` (SPEC §40.10)."""

    def __init__(self, settings: ComfySettings) -> None:
        self.settings = settings
        self.base_url = settings.url.strip().rstrip("/")

    def configured(self) -> bool:
        return bool(self.base_url)

    def _checked_url(self) -> str:
        url = _validate_comfy_url(self.base_url)
        if not url:
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                "ComfyUI is not configured. Set COMFYUI_URL in House Settings (.env).",
            )
        return url

    async def check(self, *, timeout_s: float = 5.0) -> None:
        base_url = self._checked_url()
        timeout = aiohttp.ClientTimeout(total=timeout_s)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(f"{base_url}/system_stats", allow_redirects=False) as resp:
                    if resp.status != 200:
                        raise AssetGenerationError(
                            "GENERATOR_UNAVAILABLE",
                            f"ComfyUI at {base_url} answered HTTP {resp.status}",
                        )
        except AssetGenerationError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                f"ComfyUI is not running at {base_url}: {exc}",
            ) from exc

    async def free(self) -> None:
        """Ask ComfyUI to unload models and release GPU VRAM before another worker runs."""
        if not self.base_url:
            return
        try:
            base_url = _validate_comfy_url(self.base_url)
        except AssetGenerationError:
            return
        timeout = aiohttp.ClientTimeout(total=5.0)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{base_url}/free",
                    json={"unload_models": True, "free_memory": True},
                    allow_redirects=False,
                ) as _resp:
                    pass
        except Exception:
            pass

    async def generate(
        self,
        prompt: str,
        *,
        category: Literal["image", "texture"],
        seed: int,
        size: int = 512,
        on_progress: Callable[[float, str], None] | None = None,
        cancel_event: asyncio.Event | None = None,
    ) -> GeneratedOutput:
        await self.check()
        draw_size = 1024 if category == "texture" else max(256, min(size, 1024))
        framed = texture_prompt(prompt) if category == "texture" else reference_prompt(prompt)
        workflow = qwen_image_workflow(framed, seed, draw_size, self.settings)
        client_id = str(uuid.uuid4())
        asked_id = str(uuid.uuid4())
        timeout = aiohttp.ClientTimeout(total=300.0)
        if on_progress:
            on_progress(0.1, "submitting to ComfyUI")

        async with aiohttp.ClientSession(timeout=timeout) as session:
            try:
                async with session.post(
                    f"{self.base_url}/prompt",
                    json={"prompt": workflow, "client_id": client_id, "prompt_id": asked_id},
                ) as resp:
                    body = await resp.json(content_type=None)
                    if resp.status != 200 or not isinstance(body, dict) or not body.get("prompt_id"):
                        raise _refusal_error(body if isinstance(body, dict) else {})
                    prompt_id = str(body["prompt_id"])
            except AssetGenerationError:
                raise
            except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                raise AssetGenerationError("GENERATOR_UNAVAILABLE", f"ComfyUI unreachable: {exc}") from exc

            if on_progress:
                on_progress(0.3, "drawing")

            deadline = time.monotonic() + COMFY_MAX_WAIT_S
            while True:
                if time.monotonic() > deadline:
                    try:
                        await session.post(f"{self.base_url}/queue", json={"delete": [prompt_id]}, allow_redirects=False)
                        await session.post(f"{self.base_url}/interrupt", json={"prompt_id": prompt_id}, allow_redirects=False)
                    except Exception:
                        pass
                    raise AssetGenerationError("GENERATION_FAILED", "ComfyUI generation timed out")
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        await session.post(f"{self.base_url}/queue", json={"delete": [prompt_id]}, allow_redirects=False)
                        await session.post(f"{self.base_url}/interrupt", json={"prompt_id": prompt_id}, allow_redirects=False)
                    except Exception:
                        pass
                    raise AssetGenerationError("CANCELLED", "Generation was cancelled")

                try:
                    async with session.get(f"{self.base_url}/history/{prompt_id}", allow_redirects=False) as hist_resp:
                        hist = await hist_resp.json(content_type=None)
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                    raise AssetGenerationError("GENERATOR_UNAVAILABLE", f"ComfyUI disconnected: {exc}") from exc

                entry = hist.get(prompt_id) if isinstance(hist, dict) else None
                if isinstance(entry, dict):
                    raw_status = entry.get("status")
                    status: dict[str, Any] = raw_status if isinstance(raw_status, dict) else {}
                    state_str = status.get("status_str")
                    if state_str == "error":
                        reason = "no reason given"
                        for item in status.get("messages") or []:
                            if isinstance(item, list) and len(item) >= 2 and item[0] == "execution_error" and isinstance(item[1], dict):
                                reason = str(item[1].get("exception_message") or reason).strip()
                                break
                        raise AssetGenerationError("GENERATION_FAILED", f"ComfyUI failed: {reason}")
                    if state_str == "success" or status.get("completed"):
                        raw_outputs = entry.get("outputs")
                        outputs: dict[str, Any] = raw_outputs if isinstance(raw_outputs, dict) else {}
                        image_info: dict[str, Any] | None = None
                        for out in outputs.values():
                            if isinstance(out, dict) and isinstance(out.get("images"), list) and out["images"]:
                                cand = out["images"][0]
                                if isinstance(cand, dict):
                                    image_info = cand
                                    break
                        if image_info is None:
                            raise AssetGenerationError("GENERATION_FAILED", "ComfyUI finished without saving an image")
                        params = {
                            "filename": str(image_info.get("filename") or ""),
                            "subfolder": str(image_info.get("subfolder") or ""),
                            "type": str(image_info.get("type") or "output"),
                        }
                        if on_progress:
                            on_progress(0.9, "downloading image")
                        async with session.get(f"{self.base_url}/view", params=params, allow_redirects=False) as img_resp:
                            if img_resp.status != 200:
                                raise AssetGenerationError(
                                    "GENERATION_FAILED",
                                    f"Could not fetch ComfyUI image: HTTP {img_resp.status}",
                                )
                            buf = bytearray()
                            async for chunk in img_resp.content.iter_chunked(65536):
                                if len(buf) + len(chunk) > MAX_COMFY_IMAGE_BYTES:
                                    raise AssetGenerationError(
                                        "GENERATION_FAILED",
                                        "ComfyUI returned an image larger than the 64 MiB limit",
                                    )
                                buf.extend(chunk)
                            raw = bytes(buf)
                        final_bytes = (
                            await asyncio.to_thread(make_tileable_png, raw, size=size)
                            if category == "texture" else raw
                        )
                        return GeneratedOutput(
                            data=final_bytes,
                            seed=seed,
                            provider="comfyui",
                            model=self.settings.unet,
                            workflow=f"qwen-image {category}, {self.settings.steps} steps",
                            license=dict(QWEN_IMAGE_LICENSE),
                            extension=".png",
                        )

                await asyncio.sleep(max(0.05, self.settings.poll_s))


def _centre_weight(n: int) -> Any:
    """Per-pixel weight along one axis: 1 at the centre, falling smoothly to 0 at both edges."""
    import numpy as np

    t = (np.arange(n, dtype=np.float32) + 0.5) / n
    tri = 1.0 - np.abs(2.0 * t - 1.0)
    return tri * tri * (3.0 - 2.0 * tri)


def make_tileable_png(data: bytes, *, size: int = 512) -> bytes:
    """Resize a surface texture and make it wrap seamlessly in both axes, as a PNG.

    Four copies of the picture are blended: as drawn, and rolled by half its width, half
    its height, and both. Each copy is weighted to zero exactly where it has a seam — the
    unrolled copy at the picture's own edges, a rolled copy across its middle — so the
    result has no seam inside and its left/right and top/bottom edges continue into each
    other. CPU-bound: callers on the event loop run it through ``asyncio.to_thread``.
    """
    try:
        import numpy as np
        from PIL import Image
    except ImportError:
        return data

    try:
        with Image.open(io.BytesIO(data)) as opened:
            img = opened.convert("RGB")
        target = max(64, min(int(size), 1024))
        if img.size != (target, target):
            img = img.resize((target, target), Image.Resampling.LANCZOS)
        arr = np.asarray(img, dtype=np.float32)
        h, w = arr.shape[:2]
        wx = _centre_weight(w)[None, :, None]
        wy = _centre_weight(h)[:, None, None]
        rolled_x = np.roll(arr, w // 2, axis=1)
        rolled_y = np.roll(arr, h // 2, axis=0)
        rolled_xy = np.roll(rolled_x, h // 2, axis=0)
        out_arr = (
            wx * wy * arr
            + (1.0 - wx) * wy * rolled_x
            + wx * (1.0 - wy) * rolled_y
            + (1.0 - wx) * (1.0 - wy) * rolled_xy
        )
        out = io.BytesIO()
        Image.fromarray(np.clip(out_arr + 0.5, 0, 255).astype(np.uint8), "RGB").save(out, format="PNG")
        return out.getvalue()
    except Exception:
        return data


def image_extension(data: bytes) -> str:
    """The file extension for picture bytes, by the signatures the engine's ``inspectImage`` accepts."""
    if data[:4] == b"\x89PNG":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:9] == b"W":
        return "webp"
    raise AssetGenerationError("UNSUPPORTED_IMAGE", "A generated picture must be a PNG, JPEG or WebP")


def inspect_image_bytes(data: bytes) -> dict[str, int]:
    """Validate PNG/JPEG/WEBP bytes and return ``{width, height}``."""
    if len(data) < 24:
        raise AssetGenerationError("INVALID_IMAGE", "Image output is empty or truncated")
    image_extension(data)
    # Fast PNG header check (works even without Pillow).
    if data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR":
        width, height = struct.unpack(">II", data[16:24])
        if width <= 0 or height <= 0:
            raise AssetGenerationError("INVALID_IMAGE", "PNG has non-positive dimensions")
        return {"width": int(width), "height": int(height)}
    try:
        from PIL import Image

        with Image.open(io.BytesIO(data)) as img:
            w, h = img.size
            if w <= 0 or h <= 0:
                raise AssetGenerationError("INVALID_IMAGE", "Image has non-positive dimensions")
            return {"width": int(w), "height": int(h)}
    except AssetGenerationError:
        raise
    except Exception as exc:
        raise AssetGenerationError("INVALID_IMAGE", f"Unreadable image bytes: {exc}") from exc


def non_metallic_glb(data: bytes) -> bytes:
    """Ensure every glTF material defaults ``metallicFactor`` to 0.0 (not PBR default 1.0)."""
    if len(data) < 20:
        raise AssetGenerationError("NOT_GLB", "GLB file is too short")
    magic, version, total_len, chunk_len, chunk_type = struct.unpack_from("<IIIII", data, 0)
    if magic != 0x46546C67 or version != 2 or chunk_type != 0x4E4F534A or 20 + chunk_len > len(data):
        raise AssetGenerationError("NOT_GLB", "Invalid GLB header or JSON chunk")
    if total_len != len(data):
        raise AssetGenerationError("NOT_GLB", "GLB declared length does not match file size")
    try:
        gltf = json.loads(data[20 : 20 + chunk_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssetGenerationError("NOT_GLB", f"GLB JSON chunk failed to parse: {exc}") from exc
    if not isinstance(gltf, dict):
        raise AssetGenerationError("NOT_GLB", "GLB JSON chunk must be an object")

    changed = False
    for mat in gltf.get("materials") or []:
        if isinstance(mat, dict):
            pbr = mat.setdefault("pbrMetallicRoughness", {})
            if isinstance(pbr, dict) and "metallicFactor" not in pbr:
                pbr["metallicFactor"] = 0
                changed = True
    if not changed:
        return data

    encoded = json.dumps(gltf, separators=(",", ":")).encode("utf-8")
    pad = (4 - (len(encoded) % 4)) % 4
    padded = encoded + (b" " * pad)
    rest = data[20 + chunk_len :]
    new_total = 20 + len(padded) + len(rest)
    header = struct.pack("<IIIII", magic, version, new_total, len(padded), chunk_type)
    return header + padded + rest


_ALLOWED_REQUIRED_EXTENSIONS = frozenset({"KHR_materials_unlit", "KHR_texture_transform", "KHR_mesh_quantization"})
_ALLOWED_GLB_IMAGE_TYPES = frozenset({"image/png", "image/jpeg", "image/webp"})
_LARGEST_MODEL_METRES = 200.0
_SMALLEST_MODEL_METRES = 0.01


def _round4(value: float) -> float:
    """JavaScript's ``Math.round(v * 10000) / 10000``, so metrics match the engine's bit for bit."""
    return math.floor(value * 10000 + 0.5) / 10000


def _mat_multiply(a: list[float], b: list[float]) -> list[float]:
    out = [0.0] * 16
    for c in range(4):
        for r in range(4):
            out[c * 4 + r] = sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4))
    return out


def _padded(value: Any, defaults: tuple[float, ...]) -> list[float]:
    items = value if isinstance(value, list) else []
    return [float(items[i]) if i < len(items) and items[i] is not None else d for i, d in enumerate(defaults)]


def _local_matrix(node: dict[str, Any]) -> list[float]:
    matrix = node.get("matrix")
    if isinstance(matrix, list) and len(matrix) == 16:
        return [float(v) for v in matrix]
    tx, ty, tz = _padded(node.get("translation"), (0.0, 0.0, 0.0))
    x, y, z, w = _padded(node.get("rotation"), (0.0, 0.0, 0.0, 1.0))
    sx, sy, sz = _padded(node.get("scale"), (1.0, 1.0, 1.0))
    return [
        (1 - 2 * (y * y + z * z)) * sx, 2 * (x * y + z * w) * sx, 2 * (x * z - y * w) * sx, 0.0,
        2 * (x * y - z * w) * sy, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z + x * w) * sy, 0.0,
        2 * (x * z + y * w) * sz, 2 * (y * z - x * w) * sz, (1 - 2 * (x * x + y * y)) * sz, 0.0,
        tx, ty, tz, 1.0,
    ]


def _world_matrices(gltf: dict[str, Any]) -> dict[int, list[float]]:
    """Every node reachable from the default scene, with its world matrix, in visiting order."""
    nodes = gltf.get("nodes") or []
    out: dict[int, list[float]] = {}

    def visit(index: Any, parent: list[float]) -> None:
        if not isinstance(index, int) or not 0 <= index < len(nodes) or index in out:
            return
        node = nodes[index] if isinstance(nodes[index], dict) else {}
        world = _mat_multiply(parent, _local_matrix(node))
        out[index] = world
        for child in node.get("children") or []:
            visit(child, world)

    scenes = gltf.get("scenes") or []
    raw_scene = gltf.get("scene")
    scene_index = raw_scene if isinstance(raw_scene, int) else 0
    scene = scenes[scene_index] if 0 <= scene_index < len(scenes) and isinstance(scenes[scene_index], dict) else {}
    identity = [1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0, 0, 0, 0, 0, 1.0]
    for root in scene.get("nodes") or []:
        visit(root, identity)
    return out


def inspect_glb_bytes(data: bytes) -> dict[str, Any]:
    """Validate a static GLB prop and return the engine's ``ModelMetrics`` (SPEC §40.10).

    Mirrors ``inspectGlb`` in ``engine/packages/asset-pipeline``: the same refusals, the
    same default budget, and bounds taken over every scene node's world transform — so a
    prop this accepts is one the engine's importer accepts with identical metrics.
    ``tests/test_worlds_p5.py`` runs the engine's importer over the output to hold that.
    """
    if len(data) > MAX_GLB_BYTES:
        raise AssetGenerationError("TOO_LARGE", f"GLB exceeds {MAX_GLB_BYTES} byte limit")
    if len(data) < 20:
        raise AssetGenerationError("NOT_GLB", "File is too short to be a GLB container")
    magic, version, total_len, chunk_len, chunk_type = struct.unpack_from("<IIIII", data, 0)
    if magic != 0x46546C67 or version != 2 or total_len != len(data) or chunk_type != 0x4E4F534A:
        raise AssetGenerationError("NOT_GLB", "File is not a valid GLB v2 container")
    if 20 + chunk_len > len(data):
        raise AssetGenerationError("NOT_GLB", "GLB JSON chunk is truncated")
    try:
        gltf = json.loads(data[20 : 20 + chunk_len].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssetGenerationError("NOT_GLB", f"GLB JSON chunk does not parse: {exc}") from exc
    if not isinstance(gltf, dict):
        raise AssetGenerationError("NOT_GLB", "GLB JSON chunk must be an object")

    for section in ("buffers", "images"):
        for item in gltf.get(section) or []:
            if isinstance(item, dict) and item.get("uri") is not None:
                raise AssetGenerationError("EXTERNAL_RESOURCE", "GLB must embed all buffers and images")

    raw_extensions = gltf.get("extensions")
    extensions: dict[str, Any] = raw_extensions if isinstance(raw_extensions, dict) else {}
    if extensions.get("VRM") or extensions.get("VRMC_vrm"):
        raise AssetGenerationError("IS_VRM", "This is a VRM, so import it as a character")
    if extensions.get("VRMC_vrm_animation"):
        raise AssetGenerationError("IS_VRMA", "This is a VRMA, so import it as a clip")
    if gltf.get("skins"):
        raise AssetGenerationError("RIGGED_MODEL", "Rigged GLB models cannot be placed in a scene")
    unsupported = [n for n in gltf.get("extensionsRequired") or [] if n not in _ALLOWED_REQUIRED_EXTENSIONS]
    if unsupported:
        raise AssetGenerationError("UNSUPPORTED_EXTENSION", f"Requires unsupported extensions: {', '.join(map(str, unsupported))}")
    for image in gltf.get("images") or []:
        mime = image.get("mimeType") if isinstance(image, dict) else None
        if mime and mime not in _ALLOWED_GLB_IMAGE_TYPES:
            raise AssetGenerationError("UNSUPPORTED_IMAGE", f"Image type {mime} is not supported")

    accessors = gltf.get("accessors") or []
    meshes = gltf.get("meshes") or []
    nodes = gltf.get("nodes") or []

    def accessor(index: Any) -> dict[str, Any] | None:
        if isinstance(index, int) and 0 <= index < len(accessors) and isinstance(accessors[index], dict):
            return accessors[index]
        return None

    triangles = 0
    primitives = 0
    lo = [math.inf, math.inf, math.inf]
    hi = [-math.inf, -math.inf, -math.inf]
    for index, world in _world_matrices(gltf).items():
        mesh_index = nodes[index].get("mesh") if isinstance(nodes[index], dict) else None
        mesh = meshes[mesh_index] if isinstance(mesh_index, int) and 0 <= mesh_index < len(meshes) else None
        if not isinstance(mesh, dict):
            continue
        for prim in mesh.get("primitives") or []:
            prim = prim if isinstance(prim, dict) else {}
            primitives += 1
            raw_attrs = prim.get("attributes")
            attrs: dict[str, Any] = raw_attrs if isinstance(raw_attrs, dict) else {}
            position = accessor(attrs.get("POSITION"))
            if position is None or not isinstance(position.get("min"), list) or not isinstance(position.get("max"), list):
                raise AssetGenerationError("NO_BOUNDS", "A primitive has no POSITION bounds, which glTF requires")
            if prim.get("indices") is not None:
                count = (accessor(prim.get("indices")) or {}).get("count", 0)
            else:
                count = position.get("count", 0)
            triangles += int(count or 0) // 3
            pmin = _padded(position["min"], (0.0, 0.0, 0.0))
            pmax = _padded(position["max"], (0.0, 0.0, 0.0))
            for x in (pmin[0], pmax[0]):
                for y in (pmin[1], pmax[1]):
                    for z in (pmin[2], pmax[2]):
                        for axis in range(3):
                            value = world[axis] * x + world[axis + 4] * y + world[axis + 8] * z + world[axis + 12]
                            lo[axis] = min(lo[axis], value)
                            hi[axis] = max(hi[axis], value)
    if primitives == 0:
        raise AssetGenerationError("NO_GEOMETRY", "GLB has no geometry in its scene")

    largest = max(hi[0] - lo[0], hi[1] - lo[1], hi[2] - lo[2])
    if not math.isfinite(largest) or largest > _LARGEST_MODEL_METRES or largest < _SMALLEST_MODEL_METRES:
        raise AssetGenerationError("WRONG_SCALE", f"The model is {largest} m at its largest, so its units are probably wrong")
    materials = len(gltf.get("materials") or [])
    textures = len(gltf.get("textures") or [])
    for name, value, limit in (
        ("triangles", triangles, DEFAULT_PROP_MAX_TRIANGLES),
        ("materials", materials, DEFAULT_PROP_MAX_MATERIALS),
        ("textures", textures, DEFAULT_PROP_MAX_TEXTURES),
    ):
        if value > limit:
            raise AssetGenerationError("OVER_BUDGET", f"The model has {value} {name}, over its budget of {limit}")
    return {
        "triangles": triangles,
        "primitives": primitives,
        "materials": materials,
        "textures": textures,
        "bounds": {"min": [_round4(v) for v in lo], "max": [_round4(v) for v in hi]},
    }


def available_memory_gb() -> float:
    """Return available system memory in GiB (Linux ``/proc/meminfo`` first)."""
    try:
        text = Path("/proc/meminfo").read_text(encoding="utf-8")
        match = re.search(r"^MemAvailable:\s+(\d+)\s+kB", text, re.M)
        if match:
            return int(match.group(1)) / (1024 * 1024)
    except OSError:
        pass
    try:
        pages = os.sysconf("SC_AVPHYS_PAGES")
        page_size = os.sysconf("SC_PAGE_SIZE")
        if pages > 0 and page_size > 0:
            return (pages * page_size) / (1024**3)
    except (ValueError, OSError, AttributeError):
        pass
    return 16.0


def trellis_unavailable_reason(settings: TrellisSettings) -> str | None:
    """Why TRELLIS cannot run on this install, from configuration alone; ``None`` when it can try."""
    if not settings.python.strip():
        return "TRELLIS is not configured. Set TRELLIS_PYTHON in House Settings (.env)."
    if not settings.worker.is_file():
        return f"TRELLIS worker script missing at {settings.worker}"
    return None


def trellis_preflight(
    settings: TrellisSettings,
    *,
    memory_gb_probe: Callable[[], float] = available_memory_gb,
) -> None:
    """Refuse a TRELLIS job that cannot run, before any GPU work is spent on it (SPEC §40.10)."""
    reason = trellis_unavailable_reason(settings)
    if reason is not None:
        raise AssetGenerationError("GENERATOR_UNAVAILABLE", reason)
    free_gb = float(memory_gb_probe())
    if free_gb < settings.min_free_gb:
        raise AssetGenerationError(
            "GENERATOR_UNAVAILABLE",
            f"TRELLIS needs about {settings.min_free_gb:.1f} GB free RAM ({free_gb:.1f} GB available).",
        )


async def run_trellis_worker(
    settings: TrellisSettings,
    image_bytes: bytes,
    *,
    seed: int,
    faces: int | None = None,
    texture_size: int | None = None,
    on_progress: Callable[[float, str], None] | None = None,
    cancel_event: asyncio.Event | None = None,
    memory_gb_probe: Callable[[], float] = available_memory_gb,
) -> GeneratedOutput:
    """Invoke the local Microsoft TRELLIS (MIT) worker subprocess into a temp dir."""
    trellis_preflight(settings, memory_gb_probe=memory_gb_probe)

    target_faces = max(500, min(int(faces or settings.faces), 19_500))
    tex_size = max(256, min(int(texture_size or settings.texture_size), 2048))

    with tempfile.TemporaryDirectory(prefix="yurios-trellis-") as tmp:
        tmp_path = Path(tmp)
        in_path = tmp_path / "reference.png"
        out_path = tmp_path / "model.glb"
        in_path.write_bytes(image_bytes)

        worker_args = [
            str(settings.worker.resolve()),
            "--image", str(in_path),
            "--output", str(out_path),
            "--model", settings.model,
            "--faces", str(target_faces),
            "--texture-size", str(tex_size),
            "--seed", str(seed),
        ]
        setup_path = settings.setup.strip()
        if setup_path:
            if not Path(setup_path).is_absolute() or not Path(setup_path).is_file():
                raise AssetGenerationError(
                    "GENERATOR_UNAVAILABLE",
                    f"TRELLIS_SETUP must be an existing absolute file path: {setup_path!r}",
                )
            cmd = [
                "bash",
                "-c",
                'source "$0" >/dev/null 2>&1 && exec "$@"',
                setup_path,
                settings.python.strip(),
                *worker_args,
            ]
        else:
            cmd = [settings.python.strip(), *worker_args]

        popen_kwargs: dict[str, Any] = {}
        if os.name == "posix":
            popen_kwargs["start_new_session"] = True
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                **popen_kwargs,
            )
        except OSError as exc:
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                f"Could not start TRELLIS worker ({settings.python}): {exc}",
            ) from exc

        reported_error: AssetGenerationError | None = None
        stderr_tail = bytearray()

        async def _read_stderr() -> None:
            assert proc.stderr is not None
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    break
                stderr_tail.extend(chunk)
                if len(stderr_tail) > TRELLIS_STDERR_TAIL_BYTES:
                    del stderr_tail[:-TRELLIS_STDERR_TAIL_BYTES]

        async def _kill_tree() -> None:
            try:
                if os.name == "posix" and proc.pid:
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except ProcessLookupError:
                return
            try:
                await asyncio.wait_for(proc.wait(), timeout=5.0)
            except asyncio.TimeoutError:
                try:
                    if os.name == "posix" and proc.pid:
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()

        async def _read_stdout() -> None:
            nonlocal reported_error
            assert proc.stdout is not None
            while True:
                line = await proc.stdout.readline()
                if not line:
                    break
                text = line.decode("utf-8", errors="replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict):
                    if isinstance(msg.get("error"), dict):
                        err = msg["error"]
                        reported_error = AssetGenerationError(
                            str(err.get("code") or "GENERATION_FAILED"),
                            str(err.get("message") or "TRELLIS worker failed"),
                        )
                    elif on_progress and isinstance(msg.get("progress"), (int, float)):
                        on_progress(
                            max(0.0, min(1.0, float(msg["progress"]))),
                            str(msg.get("stage") or "generating 3D mesh"),
                        )

        stderr_task = asyncio.create_task(_read_stderr())
        stdout_task = asyncio.create_task(_read_stdout())

        deadline = time.monotonic() + TRELLIS_MAX_WAIT_S
        try:
            while proc.returncode is None:
                if time.monotonic() > deadline:
                    await _kill_tree()
                    raise AssetGenerationError("GENERATION_FAILED", "TRELLIS generation timed out")
                if cancel_event is not None and cancel_event.is_set():
                    await _kill_tree()
                    raise AssetGenerationError("CANCELLED", "TRELLIS generation cancelled")
                try:
                    await asyncio.wait_for(proc.wait(), timeout=0.25)
                except asyncio.TimeoutError:
                    continue
        finally:
            await asyncio.gather(stderr_task, stdout_task, return_exceptions=True)

        if reported_error is not None:
            raise reported_error
        if proc.returncode != 0 or not out_path.is_file():
            tail = bytes(stderr_tail).decode("utf-8", errors="replace").strip()[-800:]
            raise AssetGenerationError(
                "GENERATION_FAILED",
                f"TRELLIS worker exited with code {proc.returncode}" + (f": {tail}" if tail else ""),
            )

        glb_bytes = non_metallic_glb(out_path.read_bytes())
        inspect_glb_bytes(glb_bytes)
        return GeneratedOutput(
            data=glb_bytes,
            seed=seed,
            provider="trellis",
            model=settings.model,
            workflow=f"trellis image-to-3d, {target_faces} target faces, {tex_size}px texture",
            license=dict(TRELLIS_LICENSE),
            version=f"1-{target_faces}f-{tex_size}px",
            extension=".glb",
        )


def find_reference_bytes(
    project_dir: Path,
    library_dir: Path | None,
    ref_key: str,
) -> bytes | None:
    """Locate a reference PNG by sha256 or assetId across project and library manifests."""
    roots = [project_dir] + ([library_dir] if library_dir is not None else [])
    for root in roots:
        manifest_path = root / "assets" / "manifest.json"
        if not manifest_path.is_file():
            continue
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for entry in manifest.get("assets") or []:
            if not isinstance(entry, dict):
                continue
            if entry.get("sha256") == ref_key or entry.get("id") == ref_key:
                uri = str(entry.get("uri") or "")
                if not uri:
                    continue
                candidate = (root / uri).resolve()
                try:
                    candidate.relative_to(root.resolve())
                except ValueError:
                    continue
                if candidate.is_file():
                    return candidate.read_bytes()
    return None


def _sha256_hex(data: bytes | str) -> str:
    raw = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(raw).hexdigest()


def _described_by(record: dict[str, Any]) -> dict[str, Any]:
    """The library fields a source gives its manifest entry (the engine's ``describedBy``)."""
    out: dict[str, Any] = {}
    if record.get("label"):
        out["label"] = record["label"]
    if record.get("category"):
        out["category"] = record["category"]
    if record.get("tags"):
        out["tags"] = record["tags"]
    return out


def _read_registry_json(path: Path, *, expect: type, what: str) -> Any:
    """Read ``sources.json`` (an array) or ``manifest.json`` (an object), refusing a broken one.

    A file that is there but unreadable is never replaced: overwriting it would drop
    every asset it listed, so the job fails instead and the project is left as it was.
    """
    if not path.is_file():
        return None
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AssetGenerationError("BAD_REGISTRY", f"{what} could not be read ({exc}); nothing was changed") from exc
    if not isinstance(value, expect):
        raise AssetGenerationError("BAD_REGISTRY", f"{what} is not in the engine's format; nothing was changed")
    return value


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    fd, tmp_file = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_file, path)
    finally:
        try:
            os.unlink(tmp_file)
        except FileNotFoundError:
            pass


def register_generated_asset(
    project_dir: Path,
    *,
    asset_id: str,
    category: AssetCategory,
    prompt: str,
    output: GeneratedOutput,
    references: list[str] | None = None,
) -> dict[str, Any]:
    """Validate and register a generated asset into ``assets/sources.json`` and ``assets/manifest.json``.

    Writes exactly what ``engine/packages/asset-pipeline``'s job service writes (SPEC §40.10):
    ``sources.json`` is the engine's array of ``AssetSource``, the file is named by its
    content under ``assets/runtime/generated/<id>/`` so it never replaces an earlier one,
    the replaced source is kept in ``revisions``, and the manifest entry is the one the
    engine's importer would build from that source. Nothing is touched until the payload
    validates, and a failed write puts back whatever had been written.
    """
    clean_id = validate_asset_id(asset_id)
    metrics: dict[str, Any] | None
    if category == "prop":
        metrics = inspect_glb_bytes(output.data)
        kind, ext, shelf = "glb", "glb", "Furniture/Generated"
        image_info: dict[str, int] | None = None
    else:
        image_info = inspect_image_bytes(output.data)
        metrics = None
        kind, ext = "image", image_extension(output.data)
        shelf = "Textures/Generated" if category == "texture" else "References/Generated"

    assets_dir = project_dir / "assets"
    sources_path = assets_dir / "sources.json"
    manifest_path = assets_dir / "manifest.json"
    sources: list[Any] = _read_registry_json(sources_path, expect=list, what="assets/sources.json") or []
    manifest: dict[str, Any] = _read_registry_json(manifest_path, expect=dict, what="assets/manifest.json") or {
        "schemaVersion": 1,
        "assets": [],
    }
    if not isinstance(manifest.get("assets"), list):
        raise AssetGenerationError("BAD_REGISTRY", "assets/manifest.json has no assets list; nothing was changed")

    digest = _sha256_hex(output.data)
    index = next((i for i, s in enumerate(sources) if isinstance(s, dict) and s.get("id") == clean_id), -1)
    existing: dict[str, Any] | None = sources[index] if index >= 0 else None
    if existing is not None and existing.get("kind") != kind:
        raise AssetGenerationError(
            "WRONG_KIND", f"{clean_id} is a {existing.get('kind')}, so a {category} cannot replace it",
        )

    provider_version = str(output.version)
    identity: dict[str, Any] = {"assetId": clean_id, "category": category, "prompt": prompt, "seed": int(output.seed)}
    if references:
        identity["references"] = list(references)
    provenance: dict[str, Any] = {
        "provider": output.provider,
        "providerVersion": provider_version,
        "requestHash": _sha256_hex(json.dumps(
            {"identity": identity, "provider": output.provider, "version": provider_version},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False,
        )),
        "seed": int(output.seed),
    }
    if prompt:
        provenance["promptHash"] = _sha256_hex(prompt)
    if references:
        provenance["referenceHashes"] = list(references)
    if output.model:
        provenance["model"] = output.model
    if output.workflow:
        provenance["workflow"] = output.workflow

    def result(file: str, *, reused: bool) -> dict[str, Any]:
        return {
            "assetId": clean_id,
            "kind": kind,
            "file": file,
            "sha256": digest,
            "uri": f"assets/{file}",
            "bytes": len(output.data),
            "provider": output.provider,
            "license": dict(output.license),
            "provenance": provenance,
            "reusedOutput": reused,
            **({"model": metrics} if metrics is not None else {"image": image_info}),
        }

    if existing is not None and existing.get("sha256") == digest:
        return result(str(existing.get("file")), reused=True)

    file_rel = f"runtime/generated/{clean_id}/{digest[:16]}.{ext}"
    generated_root = (assets_dir / "runtime" / "generated").resolve()
    target = (assets_dir / file_rel).resolve()
    if target.parent.parent != generated_root:
        raise AssetGenerationError("BAD_ASSET_ID", f"{clean_id} cannot be used in a path")

    label = (clean_id.split(".", 1)[-1].replace("-", " ").replace("_", " ").strip().title() or clean_id)[:80]
    previous = {k: v for k, v in (existing or {}).items() if k != "revisions"}
    revisions = [*((existing or {}).get("revisions") or []), previous] if existing is not None else []
    source_entry: dict[str, Any] = {
        "id": clean_id,
        "kind": kind,
        "file": file_rel,
        "sha256": digest,
        "source": f"Generated by {output.provider} {provider_version}",
        **(_described_by(existing) if existing is not None else {"label": label, "category": shelf}),
        "license": dict(output.license),
        "provenance": provenance,
        **({"revisions": revisions} if revisions else {}),
    }
    manifest_entry: dict[str, Any] = {
        "id": clean_id,
        "kind": kind,
        "uri": f"assets/{file_rel}",
        "sha256": digest,
        "bytes": len(output.data),
        "source": source_entry["source"],
        **_described_by(source_entry),
        "license": dict(output.license),
        **({"model": metrics} if metrics is not None else {}),
        "provenance": provenance,
    }

    next_sources = list(sources)
    if index >= 0:
        next_sources[index] = source_entry
    else:
        next_sources.append(source_entry)
    next_assets = list(manifest["assets"])
    at = next((i for i, a in enumerate(next_assets) if isinstance(a, dict) and a.get("id") == clean_id), -1)
    if at >= 0:
        next_assets[at] = manifest_entry
    else:
        next_assets.append(manifest_entry)
    next_manifest = {**manifest, "assets": next_assets}

    before = {path: (path.read_bytes() if path.is_file() else None) for path in (sources_path, manifest_path)}
    wrote_file = not target.is_file()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        if wrote_file:
            _atomic_write_bytes(target, output.data)
        _atomic_write_json(sources_path, next_sources)
        _atomic_write_json(manifest_path, next_manifest)
    except BaseException:
        for path, old in before.items():
            try:
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    _atomic_write_bytes(path, old)
            except OSError:
                pass
        if wrote_file:
            target.unlink(missing_ok=True)
        raise
    return result(file_rel, reused=False)
