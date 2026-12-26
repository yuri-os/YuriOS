"""VRAM-gated world asset generation service (SPEC §40.10).

Coordinates every local GPU generation job (external ComfyUI, built-in YuriOS
``yurios/forge/`` fallback, and local Microsoft TRELLIS worker) through
``yurios/world/vram.py``'s shared ``ParkGate``, ``shared_render_lock``, and
``claim_card`` so world authoring never OOMs against a resident chat LLM.
"""
from __future__ import annotations

import asyncio
import logging
import secrets
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from yurios.sim import WorldSupervisor
from yurios.sim.assets import (
    AssetCategory,
    AssetGenerationError,
    AssetJobRecord,
    ComfySettings,
    ComfyUIClient,
    GeneratedOutput,
    TrellisSettings,
    find_reference_bytes,
    forge_license,
    make_tileable_png,
    reference_prompt,
    register_generated_asset,
    run_trellis_worker,
    texture_prompt,
    trellis_preflight,
    trellis_unavailable_reason,
    validate_asset_id,
)
from yurios.world import vram

log = logging.getLogger("world.host.assets")

#: Free VRAM floor (GiB) assumed for external ComfyUI and TRELLIS workers when
#: deciding whether to park resident LM Studio / GGUF chat models.
_EXTERNAL_GPU_FLOOR_GIB = 11.0


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class BuiltInForgeImageProvider:
    """Thin adapter over YuriOS's built-in ``yurios/forge/`` image backends (SPEC §40.10).

    Supports ``diffusers`` (auto-sniffing SDXL / Krea 2 / Anima), ``krea2``,
    ``anima``, ``openrouter``, and ``mock`` without injecting any character
    identity into world texture or prop reference prompts.
    """

    def __init__(self, cfg: Any) -> None:
        self.cfg = cfg
        self._backend: Any = None
        self._backend_name: str = ""
        self._model_name: str = ""

    def configured_backend_name(self) -> str:
        return str(getattr(self.cfg, "selfie_backend", "off") or "off").strip().lower()

    def available(self) -> bool:
        name = self.configured_backend_name()
        if name in ("", "off"):
            return False
        if name == "openrouter":
            return bool(getattr(self.cfg, "openrouter_api_key", ""))
        if name in ("diffusers", "krea2", "anima"):
            return bool(getattr(self.cfg, "selfie_local_model", ""))
        return name == "mock"

    def _resolve_backend(self) -> tuple[Any, str, str]:
        if self._backend is not None:
            return self._backend, self._backend_name, self._model_name

        from yurios.forge.backends import make_backend
        from yurios.forge.backends.sniff import sniff_local_checkpoint_architecture

        name = self.configured_backend_name()
        if name in ("", "off"):
            raise AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                "Built-in YuriOS Forge is off (SELFIE_BACKEND=off). Configure COMFYUI_URL or enable SELFIE_BACKEND.",
            )

        if name == "openrouter":
            key = str(getattr(self.cfg, "openrouter_api_key", "") or "")
            if not key:
                raise AssetGenerationError("GENERATOR_UNAVAILABLE", "OPENROUTER_API_KEY is not set for Forge fallback")
            model = str(getattr(self.cfg, "selfie_model", "") or "bytedance-seed/seedream-4.5")
            backend = make_backend("openrouter", api_key=key, model=model)
            self._backend, self._backend_name, self._model_name = backend, "openrouter", model
        elif name in ("diffusers", "krea2", "anima"):
            ckpt = str(getattr(self.cfg, "selfie_local_model", "") or "")
            if not ckpt or not Path(ckpt).is_file():
                raise AssetGenerationError(
                    "GENERATOR_UNAVAILABLE",
                    "Local Forge checkpoint missing (set SELFIE_LOCAL_MODEL or COMFYUI_URL).",
                )
            routed = name
            if name == "diffusers":
                arch = sniff_local_checkpoint_architecture(ckpt)
                if arch in ("krea2", "anima"):
                    routed = arch
            if routed == "krea2":
                backend = make_backend(
                    "krea2",
                    shared=True,
                    model_path=ckpt,
                    device=getattr(self.cfg, "selfie_local_device", "cuda"),
                    steps=getattr(self.cfg, "selfie_krea2_steps", 28),
                    cfg=getattr(self.cfg, "selfie_krea2_cfg", 1.0),
                    cpu_offload=getattr(self.cfg, "selfie_local_cpu_offload", False),
                    hf_token=getattr(self.cfg, "hf_token", ""),
                )
            elif routed == "anima":
                backend = make_backend(
                    "anima",
                    shared=True,
                    model_path=ckpt,
                    device=getattr(self.cfg, "selfie_local_device", "cuda"),
                    steps=getattr(self.cfg, "selfie_local_steps", 28),
                    cfg=getattr(self.cfg, "selfie_local_cfg", 5.0),
                    cpu_offload=getattr(self.cfg, "selfie_local_cpu_offload", False),
                )
            else:
                backend = make_backend(
                    "diffusers",
                    shared=True,
                    model_path=ckpt,
                    device=getattr(self.cfg, "selfie_local_device", "cuda"),
                    steps=getattr(self.cfg, "selfie_local_steps", 28),
                    cfg=getattr(self.cfg, "selfie_local_cfg", 5.0),
                    hires=False,
                    cpu_offload=getattr(self.cfg, "selfie_local_cpu_offload", False),
                )
            if not backend.health():
                raise AssetGenerationError(
                    "GENERATOR_UNAVAILABLE",
                    f"Built-in Forge backend {routed!r} is not ready on this machine.",
                )
            self._backend, self._backend_name, self._model_name = backend, routed, Path(ckpt).name
        else:
            backend = make_backend(name)
            self._backend, self._backend_name, self._model_name = backend, name, name
        return self._backend, self._backend_name, self._model_name

    def resident_floor_gib(self) -> float | None:
        try:
            backend, _, _ = self._resolve_backend()
        except AssetGenerationError:
            return None
        floor = getattr(backend, "RESIDENT_FREE_GIB", None)
        return float(floor) if floor is not None else None

    def release(self) -> None:
        backend = self._backend
        if backend is None:
            return
        teardown = getattr(backend, "_teardown", None)
        if callable(teardown):
            teardown()
        vram.release_card(backend)

    async def generate(
        self,
        prompt: str,
        *,
        category: Literal["image", "texture"],
        seed: int,
        size: int = 512,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> GeneratedOutput:
        from yurios.forge.types import GenRequest

        backend, backend_name, model_name = self._resolve_backend()
        framed = texture_prompt(prompt) if category == "texture" else reference_prompt(prompt)
        side = max(256, min(int(size), 1024))
        req = GenRequest(prompt=framed, width=side, height=side, seed=seed)
        if on_progress:
            on_progress(0.35, f"rendering via YuriOS Forge ({backend_name})")
        result = await asyncio.to_thread(backend.generate, req)
        raw = bytes(result.data)
        final_bytes = await asyncio.to_thread(make_tileable_png, raw, size=side) if category == "texture" else raw
        used_seed = result.meta.get("seed") if isinstance(getattr(result, "meta", None), dict) else None
        return GeneratedOutput(
            data=final_bytes,
            seed=int(used_seed) if isinstance(used_seed, int) else seed,
            provider="forge",
            model=model_name or backend_name,
            workflow=f"yurios-forge {backend_name} {category}",
            license=forge_license(backend_name, model_name),
            extension=".png",
        )


@asynccontextmanager
async def default_vram_guard(
    cfg: Any,
    *,
    holder: object,
    release: Callable[[], None],
    floor_gib: float | None,
) -> AsyncIterator[None]:
    """Acquire ``shared_render_lock``, ``claim_card``, and ``LLMParker``/``ParkGate`` (SPEC §40.10)."""
    if floor_gib is None:
        # Hosted/non-GPU provider (e.g. openrouter / mock): never parks the LLM.
        yield
        return

    vram.cancel_idle_unload()
    async with vram.shared_render_lock():
        gate = vram.shared_gate()
        gate.bind(asyncio.get_running_loop())
        await asyncio.to_thread(vram.claim_card, holder, release)
        await gate.wait_idle()
        parker = vram.LLMParker(cfg, resident_free_gib=floor_gib, gate=gate)
        # Enter the synchronous LLMParker context off-loop so LM Studio HTTP
        # calls and VRAM polling never block FastAPI's event loop.
        cm = parker.parked()
        await asyncio.to_thread(cm.__enter__)
        try:
            yield
        finally:
            try:
                await asyncio.to_thread(cm.__exit__, None, None, None)
            except Exception:
                log.warning("world asset VRAM unpark failed", exc_info=True)
            vram.release_card(holder)


class WorldAssetService:
    """Host-level orchestrator for P5 world asset generation (SPEC §40.10)."""

    def __init__(
        self,
        cfg: Any,
        worlds: WorldSupervisor,
        *,
        engine_dir: Path,
        comfy_client: ComfyUIClient | None = None,
        forge_provider: BuiltInForgeImageProvider | None = None,
        trellis_runner: Callable[..., Any] | None = None,
        vram_guard: Callable[..., Any] | None = None,
    ) -> None:
        self.cfg = cfg
        self.worlds = worlds
        self.engine_dir = Path(engine_dir)
        self._comfy = comfy_client or ComfyUIClient(
            ComfySettings(
                url=str(getattr(cfg, "comfyui_url", "") or ""),
                unet=str(getattr(cfg, "comfyui_unet", "qwen-image-Q4_K_M.gguf") or "qwen-image-Q4_K_M.gguf"),
                lora=str(getattr(cfg, "comfyui_lora", "") or ""),
                clip=str(getattr(cfg, "comfyui_clip", "qwen_2.5_vl_7b_fp8_scaled.safetensors") or ""),
                vae=str(getattr(cfg, "comfyui_vae", "qwen_image_vae.safetensors") or ""),
                steps=int(getattr(cfg, "comfyui_steps", 8) or 8),
            )
        )
        self._forge = forge_provider or BuiltInForgeImageProvider(cfg)
        self._trellis_settings = TrellisSettings(
            worker=self.engine_dir / "tools" / "generators" / "trellis-worker.py",
            python=str(getattr(cfg, "trellis_python", "") or ""),
            setup=str(getattr(cfg, "trellis_setup", "") or ""),
            model=str(getattr(cfg, "trellis_model", "microsoft/TRELLIS-image-large") or "microsoft/TRELLIS-image-large"),
            faces=int(getattr(cfg, "trellis_faces", 16_000) or 16_000),
            texture_size=int(getattr(cfg, "trellis_texture_size", 1024) or 1024),
            min_free_gb=float(getattr(cfg, "trellis_min_free_gb", 10.0) or 10.0),
        )
        self._trellis_runner = trellis_runner
        self._vram_guard = vram_guard or default_vram_guard
        self._jobs: dict[str, AssetJobRecord] = {}
        self._cancels: dict[str, asyncio.Event] = {}
        self._tasks: set[asyncio.Task[None]] = set()
        self._job_lock = asyncio.Lock()

    def fallback_enabled(self) -> bool:
        return str(getattr(self.cfg, "world_image_fallback", "forge") or "forge").strip().lower() == "forge"

    def provider_status(self) -> dict[str, Any]:
        trellis_reason = trellis_unavailable_reason(self._trellis_settings)
        return {
            "comfyui": {
                "configured": self._comfy.configured(),
                "url": self._comfy.base_url,
            },
            "forge": {
                "enabled_as_fallback": self.fallback_enabled(),
                "backend": self._forge.configured_backend_name(),
                "available": self._forge.available(),
            },
            "trellis": {
                "configured": trellis_reason is None,
                **({"reason": trellis_reason} if trellis_reason else {}),
                "model": self._trellis_settings.model,
                "license": "MIT",
            },
        }

    def list_jobs(self, world_id: str | None = None) -> list[dict[str, Any]]:
        items = [j.to_dict() for j in self._jobs.values() if world_id is None or j.world_id == world_id]
        return items

    def get_job(self, job_id: str) -> AssetJobRecord | None:
        return self._jobs.get(job_id)

    def cancel_job(self, job_id: str) -> AssetJobRecord | None:
        job = self._jobs.get(job_id)
        if job is None:
            return None
        ev = self._cancels.get(job_id)
        if ev is not None:
            ev.set()
        if job.state == "queued":
            job.state = "cancelled"
            job.stage = "cancelled"
            job.updated_at = _now_iso()
            self._publish(job)
        return job

    def submit(
        self,
        *,
        world_id: str,
        asset_id: str,
        category: AssetCategory,
        provider: str,
        prompt: str,
        seed: int | None = None,
        references: list[str] | None = None,
        size: int = 512,
    ) -> AssetJobRecord:
        clean_id = validate_asset_id(asset_id)
        if category not in ("image", "texture", "prop"):
            raise AssetGenerationError("BAD_PARAMS", f"unsupported category {category!r}")
        prov = (provider or "auto").strip().lower()
        if prov not in ("auto", "comfyui", "forge", "trellis"):
            raise AssetGenerationError("BAD_PARAMS", f"unsupported provider {provider!r}")
        if category == "prop" and prov not in ("trellis", "auto"):
            raise AssetGenerationError("BAD_PARAMS", "3D props use the trellis provider")
        if category == "prop":
            prov = "trellis"
        clean_prompt = str(prompt or "").strip()
        refs = [str(r).strip() for r in (references or []) if str(r).strip()]
        if not clean_prompt and not refs:
            raise AssetGenerationError("BAD_PARAMS", "prompt or reference is required")

        job_id = f"asset-{secrets.token_hex(6)}"
        chosen_seed = int(seed) if seed is not None else secrets.randbelow(2**31 - 1) + 1
        job = AssetJobRecord(
            id=job_id,
            world_id=world_id,
            asset_id=clean_id,
            category=category,
            provider=prov,
            prompt=clean_prompt or clean_id,
            seed=chosen_seed,
            references=refs,
            state="queued",
            progress=0.0,
            stage="queued",
        )
        cancel_ev = asyncio.Event()
        self._jobs[job_id] = job
        self._cancels[job_id] = cancel_ev
        self._publish(job)

        task = asyncio.create_task(
            self._execute(job, cancel_ev, size=max(256, min(int(size or 512), 1024))),
            name=f"world-asset-{job_id}",
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return job

    async def wait_idle(self) -> None:
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def _execute(self, job: AssetJobRecord, cancel_ev: asyncio.Event, *, size: int) -> None:
        async with self._job_lock:
            if cancel_ev.is_set() or job.state == "cancelled":
                job.state = "cancelled"
                job.stage = "cancelled"
                job.updated_at = _now_iso()
                self._publish(job)
                return

            job.state = "running"
            job.progress = 0.05
            job.stage = "acquiring GPU gate"
            job.updated_at = _now_iso()
            self._publish(job)

            def on_progress(fraction: float, stage: str) -> None:
                job.progress = max(0.0, min(0.99, float(fraction)))
                job.stage = stage
                job.updated_at = _now_iso()
                self._publish(job)

            try:
                project_dir = self.worlds.registry.project_dir(job.world_id)
                if job.category == "prop":
                    output = await self._run_prop(job, project_dir, cancel_ev, on_progress)
                else:
                    output = await self._run_image(
                        job.prompt,
                        category=job.category,
                        requested_provider=job.provider,
                        seed=job.seed,
                        size=size,
                        cancel_ev=cancel_ev,
                        on_progress=on_progress,
                    )

                if cancel_ev.is_set():
                    raise AssetGenerationError("CANCELLED", "Generation cancelled")

                on_progress(0.96, "registering asset and provenance")
                registered = await asyncio.to_thread(
                    register_generated_asset,
                    project_dir,
                    asset_id=job.asset_id,
                    category=job.category,
                    prompt=job.prompt,
                    output=output,
                    references=job.references,
                )
                job.provider = output.provider
                job.result = registered
                job.state = "succeeded"
                job.progress = 1.0
                job.stage = "ready"
                job.error = None
                job.updated_at = _now_iso()
                self._publish(job)
                # Refresh the live world's asset manifest without restarting the simulation.
                try:
                    await self.worlds.reload_manifest(job.world_id)
                except Exception:
                    log.debug("world %s manifest reload failed after asset job", job.world_id, exc_info=True)
            except AssetGenerationError as exc:
                job.state = "cancelled" if exc.code == "CANCELLED" else "failed"
                job.stage = exc.code.lower()
                job.error = {"code": exc.code, "message": exc.message}
                job.updated_at = _now_iso()
                self._publish(job)
            except Exception as exc:  # noqa: BLE001
                log.warning("world asset job %s failed unexpectedly: %s", job.id, exc, exc_info=True)
                job.state = "failed"
                job.stage = "failed"
                job.error = {"code": "GENERATION_FAILED", "message": str(exc)}
                job.updated_at = _now_iso()
                self._publish(job)

    async def _run_image(
        self,
        prompt: str,
        *,
        category: Literal["image", "texture"],
        requested_provider: str,
        seed: int,
        size: int,
        cancel_ev: asyncio.Event,
        on_progress: Callable[[float, str], None],
    ) -> GeneratedOutput:
        # 1. Explicit Forge request
        if requested_provider == "forge":
            return await self._run_forge_image(prompt, category=category, seed=seed, size=size, on_progress=on_progress)

        # 2. Primary ComfyUI path (explicit "comfyui" or "auto")
        comfy_error: AssetGenerationError | None = None
        if self._comfy.configured():
            try:
                await self._comfy.check()
                holder = object()
                async with self._vram_guard(
                    self.cfg,
                    holder=holder,
                    release=lambda: None,
                    floor_gib=_EXTERNAL_GPU_FLOOR_GIB,
                ):
                    return await self._comfy.generate(
                        prompt,
                        category=category,
                        seed=seed,
                        size=size,
                        on_progress=on_progress,
                        cancel_event=cancel_ev,
                    )
            except AssetGenerationError as exc:
                if exc.code == "CANCELLED" or requested_provider == "comfyui":
                    raise
                comfy_error = exc
        else:
            comfy_error = AssetGenerationError(
                "GENERATOR_UNAVAILABLE",
                "ComfyUI is not configured (set COMFYUI_URL in House Settings).",
            )
            if requested_provider == "comfyui":
                raise comfy_error

        # 3. Auto fallback to built-in YuriOS Forge when enabled
        if self.fallback_enabled() and self._forge.available():
            on_progress(0.15, "ComfyUI unavailable — using built-in YuriOS Forge")
            return await self._run_forge_image(prompt, category=category, seed=seed, size=size, on_progress=on_progress)

        assert comfy_error is not None
        raise AssetGenerationError(
            "GENERATOR_UNAVAILABLE",
            f"{comfy_error.message} (and built-in YuriOS Forge fallback is unavailable)",
        )

    async def _run_forge_image(
        self,
        prompt: str,
        *,
        category: Literal["image", "texture"],
        seed: int,
        size: int,
        on_progress: Callable[[float, str], None],
    ) -> GeneratedOutput:
        # Resolving the backend can import torch and probe the GPU: keep it off the event loop.
        floor = await asyncio.to_thread(self._forge.resident_floor_gib)
        holder = self._forge._backend or self._forge
        async with self._vram_guard(
            self.cfg,
            holder=holder,
            release=self._forge.release,
            floor_gib=floor,
        ):
            return await self._forge.generate(
                prompt,
                category=category,
                seed=seed,
                size=size,
                on_progress=on_progress,
            )

    async def _run_prop(
        self,
        job: AssetJobRecord,
        project_dir: Path,
        cancel_ev: asyncio.Event,
        on_progress: Callable[[float, str], None],
    ) -> GeneratedOutput:
        # Step 0: refuse before any GPU work when TRELLIS cannot run here (SPEC §40.10), so a
        # missing worker never costs a parked chat model and a reference render first. An
        # injected runner is a test seam and brings its own idea of availability.
        if self._trellis_runner is None:
            await asyncio.to_thread(trellis_preflight, self._trellis_settings)

        # Step 1: resolve reference image (or generate one via ComfyUI -> Forge).
        image_bytes: bytes | None = None
        if job.references:
            image_bytes = await asyncio.to_thread(
                find_reference_bytes,
                project_dir,
                self.worlds.library_dir,
                job.references[0],
            )
            if image_bytes is None:
                raise AssetGenerationError(
                    "BAD_PARAMS",
                    f"Reference image {job.references[0]!r} not found in world manifest",
                )
        else:
            on_progress(0.08, "generating reference image for TRELLIS")
            ref_out = await self._run_image(
                job.prompt,
                category="image",
                requested_provider="auto",
                seed=job.seed,
                size=512,
                cancel_ev=cancel_ev,
                on_progress=lambda frac, stg: on_progress(0.08 + frac * 0.17, f"reference: {stg}"),
            )
            image_bytes = ref_out.data

        # Step 2: free ComfyUI VRAM, acquire ParkGate + card-claim, and run TRELLIS (MIT).
        await self._comfy.free()
        holder = object()
        async with self._vram_guard(
            self.cfg,
            holder=holder,
            release=lambda: None,
            floor_gib=_EXTERNAL_GPU_FLOOR_GIB,
        ):
            runner = self._trellis_runner or run_trellis_worker
            return await runner(
                self._trellis_settings,
                image_bytes,
                seed=job.seed,
                on_progress=lambda frac, stg: on_progress(0.25 + frac * 0.70, stg),
                cancel_event=cancel_ev,
            )

    def _publish(self, job: AssetJobRecord) -> None:
        key = ("world_asset_job", job.id)
        if job.state in ("succeeded", "failed", "cancelled"):
            # Evict finished jobs from sticky replay and cancel registry (HIGH-15).
            self.worlds.hub.clear_sticky(key)
            self.worlds.hub.publish("world_asset_job", {"job": job.to_dict()})
            self._cancels.pop(job.id, None)
            terminal = [jid for jid, j in self._jobs.items()
                        if j.state in ("succeeded", "failed", "cancelled")]
            for jid in terminal[:-64]:
                self._jobs.pop(jid, None)
        else:
            self.worlds.hub.publish(
                "world_asset_job",
                {"job": job.to_dict()},
                sticky=key,
            )
