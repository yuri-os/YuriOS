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
import os
import re
import struct
import tempfile
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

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
    if not _ASSET_ID_RE.fullmatch(cleaned):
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


class ComfyUIClient:
    """Async ComfyUI client configured from house ``COMFYUI_URL`` (SPEC §40.10)."""

    def __init__(self, settings: ComfySettings) -> None:
        self.settings = settings
        self.base_url = settings.url.strip().rstrip("/")

    def configured(self) -> bool:
        return bool(self.base_url)

    async def check(self, *, timeout_s: float = 5.0) -> None:
        if not self.base_url:
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                "ComfyUI is not configured. Set COMFYUI_URL in House Settings (.env).",
            )
        timeout = aiohttp.ClientTimeout(total=timeout_s)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(f"{self.base_url}/system_stats") as resp:
                    if resp.status != 200:
                        raise AssetGenerationError(
                            "GENERATOR_UNAVAILABLE",
                            f"ComfyUI at {self.base_url} answered HTTP {resp.status}",
                        )
        except AssetGenerationError:
            raise
        except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                f"ComfyUI is not running at {self.base_url}: {exc}",
            ) from exc

    async def free(self) -> None:
        """Ask ComfyUI to unload models and release GPU VRAM before another worker runs."""
        if not self.base_url:
            return
        timeout = aiohttp.ClientTimeout(total=5.0)
        try:
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.post(
                    f"{self.base_url}/free",
                    json={"unload_models": True, "free_memory": True},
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

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    try:
                        await session.post(f"{self.base_url}/queue", json={"delete": [prompt_id]})
                        await session.post(f"{self.base_url}/interrupt", json={"prompt_id": prompt_id})
                    except Exception:
                        pass
                    raise AssetGenerationError("CANCELLED", "Generation was cancelled")

                try:
                    async with session.get(f"{self.base_url}/history/{prompt_id}") as hist_resp:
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
                        async with session.get(f"{self.base_url}/view", params=params) as img_resp:
                            if img_resp.status != 200:
                                raise AssetGenerationError(
                                    "GENERATION_FAILED",
                                    f"Could not fetch ComfyUI image: HTTP {img_resp.status}",
                                )
                            raw = await img_resp.read()
                        final_bytes = make_tileable_png(raw, size=size) if category == "texture" else raw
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


def make_tileable_png(data: bytes, *, size: int = 512) -> bytes:
    """Resize and seamlessly cross-blend edges of a surface texture into a PNG."""
    try:
        from PIL import Image
    except ImportError:
        return data

    try:
        with Image.open(io.BytesIO(data)) as opened:
            img = opened.convert("RGBA")
            target = max(64, min(int(size), 1024))
            if img.size != (target, target):
                img = img.resize((target, target), Image.Resampling.LANCZOS)
            w, h = img.size
            # Offset by half and blend seams smoothly along both axes.
            shifted = Image.new("RGBA", (w, h))
            hw, hh = w // 2, h // 2
            shifted.paste(img.crop((hw, hh, w, h)), (0, 0))
            shifted.paste(img.crop((0, hh, hw, h)), (w - hw, 0))
            shifted.paste(img.crop((hw, 0, w, hh)), (0, h - hh))
            shifted.paste(img.crop((0, 0, hw, hh)), (w - hw, h - hh))
            # Soft radial-like diamond alpha mask: keep original center, blend seam margins.
            mask = Image.new("L", (w, h), 0)
            px = mask.load()
            if px is not None:
                for y in range(h):
                    dy = abs((y + 0.5) / h - 0.5) * 2.0
                    for x in range(w):
                        dx = abs((x + 0.5) / w - 0.5) * 2.0
                        d = max(dx, dy)
                        # Inner 55% = original shifted center; outer 45% fades smoothly into unshifted.
                        t = 0.0 if d <= 0.55 else min(1.0, (d - 0.55) / 0.45)
                        px[x, y] = int(round(t * 255))
            blended = Image.composite(img, shifted, mask)
            out = io.BytesIO()
            blended.save(out, format="PNG")
            return out.getvalue()
    except Exception:
        return data


def inspect_image_bytes(data: bytes) -> dict[str, int]:
    """Validate PNG/JPEG/WEBP bytes and return ``{width, height}``."""
    if len(data) < 24:
        raise AssetGenerationError("INVALID_IMAGE", "Image output is empty or truncated")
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


def inspect_glb_bytes(data: bytes) -> dict[str, Any]:
    """Validate a GLB container and extract collider bounds + mesh metrics (SPEC §40.10)."""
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

    accessors = gltf.get("accessors") or []
    meshes = gltf.get("meshes") or []
    triangles = 0
    min_pt = [float("inf"), float("inf"), float("inf")]
    max_pt = [float("-inf"), float("-inf"), float("-inf")]

    for mesh in meshes:
        if not isinstance(mesh, dict):
            continue
        for prim in mesh.get("primitives") or []:
            if not isinstance(prim, dict):
                continue
            raw_attrs = prim.get("attributes")
            attrs: dict[str, Any] = raw_attrs if isinstance(raw_attrs, dict) else {}
            pos_idx = attrs.get("POSITION")
            idx_idx = prim.get("indices")
            if isinstance(idx_idx, int) and 0 <= idx_idx < len(accessors):
                count = int((accessors[idx_idx] or {}).get("count", 0))
                triangles += count // 3
            elif isinstance(pos_idx, int) and 0 <= pos_idx < len(accessors):
                count = int((accessors[pos_idx] or {}).get("count", 0))
                triangles += count // 3
            if isinstance(pos_idx, int) and 0 <= pos_idx < len(accessors):
                acc = accessors[pos_idx] or {}
                lo = acc.get("min")
                hi = acc.get("max")
                if isinstance(lo, list) and len(lo) == 3 and isinstance(hi, list) and len(hi) == 3:
                    for i in range(3):
                        min_pt[i] = min(min_pt[i], float(lo[i]))
                        max_pt[i] = max(max_pt[i], float(hi[i]))

    if not all(v != float("inf") and v != float("-inf") for v in (*min_pt, *max_pt)):
        min_pt = [-0.5, 0.0, -0.5]
        max_pt = [0.5, 1.0, 0.5]

    size = [round(max(0.01, max_pt[i] - min_pt[i]), 4) for i in range(3)]
    return {
        "triangles": int(triangles),
        "materials": len(gltf.get("materials") or []),
        "textures": len(gltf.get("textures") or []),
        "bounds": {
            "min": [round(min_pt[0], 4), round(min_pt[1], 4), round(min_pt[2], 4)],
            "max": [round(max_pt[0], 4), round(max_pt[1], 4), round(max_pt[2], 4)],
        },
        "size": size,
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
    if not settings.python.strip():
        raise AssetGenerationError(
            "GENERATOR_UNAVAILABLE",
            "TRELLIS is not configured. Set TRELLIS_PYTHON in House Settings (.env).",
        )
    if not settings.worker.is_file():
        raise AssetGenerationError(
            "GENERATOR_UNAVAILABLE",
            f"TRELLIS worker script missing at {settings.worker}",
        )
    free_gb = float(memory_gb_probe())
    if free_gb < settings.min_free_gb:
        raise AssetGenerationError(
            "GENERATOR_UNAVAILABLE",
            f"TRELLIS needs about {settings.min_free_gb:.1f} GB free RAM ({free_gb:.1f} GB available).",
        )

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
        if settings.setup.strip():
            cmd = [
                "bash",
                "-c",
                'source "$0" >/dev/null 2>&1 && exec "$@"',
                settings.setup.strip(),
                settings.python.strip(),
                *worker_args,
            ]
        else:
            cmd = [settings.python.strip(), *worker_args]

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except OSError as exc:
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                f"Could not start TRELLIS worker ({settings.python}): {exc}",
            ) from exc

        reported_error: AssetGenerationError | None = None
        stderr_chunks: list[bytes] = []

        async def _read_stderr() -> None:
            assert proc.stderr is not None
            while True:
                chunk = await proc.stderr.read(4096)
                if not chunk:
                    break
                stderr_chunks.append(chunk)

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

        try:
            while proc.returncode is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=5.0)
                    except asyncio.TimeoutError:
                        proc.kill()
                        await proc.wait()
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
            tail = b"".join(stderr_chunks).decode("utf-8", errors="replace").strip()[-800:]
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


def register_generated_asset(
    project_dir: Path,
    *,
    asset_id: str,
    category: AssetCategory,
    prompt: str,
    output: GeneratedOutput,
    references: list[str] | None = None,
) -> dict[str, Any]:
    """Validate and atomically register a generated asset into ``sources.json`` and ``manifest.json``.

    Never touches any project file until the payload validates cleanly (SPEC §40.10).
    """
    clean_id = validate_asset_id(asset_id)
    if category == "prop":
        metrics = inspect_glb_bytes(output.data)
        kind = "glb"
        file_name = "model.glb"
        shelf_category = "Furniture/Generated"
    else:
        metrics = inspect_image_bytes(output.data)
        kind = "image"
        file_name = "texture.png" if category == "texture" else "reference.png"
        shelf_category = "Textures/Generated" if category == "texture" else "References/Generated"

    digest = hashlib.sha256(output.data).hexdigest()
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    rel_uri = f"assets/runtime/generated/{clean_id}/{file_name}"
    target_file = project_dir / rel_uri
    target_file.parent.mkdir(parents=True, exist_ok=True)

    # Atomic binary write for the asset itself.
    fd, tmp_file = tempfile.mkstemp(dir=target_file.parent, prefix=f".{file_name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(output.data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_file, target_file)
    finally:
        try:
            os.unlink(tmp_file)
        except FileNotFoundError:
            pass

    provenance: dict[str, Any] = {
        "provider": output.provider,
        "version": output.version,
        "prompt": prompt,
        "seed": int(output.seed),
        "model": output.model,
        "workflow": output.workflow,
        "createdAt": now_iso,
    }
    if references:
        provenance["references"] = list(references)

    label = clean_id.split(".", 1)[-1].replace("-", " ").replace("_", " ").strip().title() or clean_id
    entry: dict[str, Any] = {
        "id": clean_id,
        "kind": kind,
        "uri": rel_uri,
        "sha256": digest,
        "bytes": len(output.data),
        "source": f"Generated by {output.provider}",
        "label": label,
        "category": shelf_category,
        "license": dict(output.license),
        "provenance": provenance,
    }
    if kind == "glb":
        entry["model"] = metrics
    else:
        entry["image"] = metrics

    # Update assets/sources.json atomically.
    sources_path = project_dir / "assets" / "sources.json"
    sources_data: dict[str, Any] = {"schemaVersion": 1, "sources": []}
    if sources_path.is_file():
        try:
            loaded = json.loads(sources_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict) and isinstance(loaded.get("sources"), list):
                sources_data = loaded
        except (OSError, json.JSONDecodeError):
            pass
    source_record: dict[str, Any] = {
        "id": clean_id,
        "kind": kind,
        "file": rel_uri,
        "source": entry["source"],
        "label": label,
        "category": shelf_category,
        "license": dict(output.license),
        "provenance": provenance,
    }
    existing_sources = [s for s in sources_data["sources"] if not (isinstance(s, dict) and s.get("id") == clean_id)]
    existing_sources.append(source_record)
    sources_data["sources"] = existing_sources
    _atomic_write_json(sources_path, sources_data)

    # Update assets/manifest.json atomically.
    manifest_path = project_dir / "assets" / "manifest.json"
    manifest_data: dict[str, Any] = {"schemaVersion": 1, "assets": []}
    if manifest_path.is_file():
        try:
            loaded_m = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(loaded_m, dict) and isinstance(loaded_m.get("assets"), list):
                manifest_data = loaded_m
        except (OSError, json.JSONDecodeError):
            pass
    existing_assets = [a for a in manifest_data["assets"] if not (isinstance(a, dict) and a.get("id") == clean_id)]
    existing_assets.append(entry)
    manifest_data["assets"] = existing_assets
    _atomic_write_json(manifest_path, manifest_data)

    return {
        "assetId": clean_id,
        "kind": kind,
        "sha256": digest,
        "uri": rel_uri,
        "bytes": len(output.data),
        "provider": output.provider,
        "license": dict(output.license),
        "provenance": provenance,
        **({"model": metrics} if kind == "glb" else {"image": metrics}),
    }
