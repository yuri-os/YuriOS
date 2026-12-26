"""The local camera (SELFIE_BACKEND=diffusers) — the in-process SDXL backend.

Entirely offline, no torch, no GPU: the backend's heavy seams (``_load``,
``_make_img2img``, ``_make_generator``) are swapped for fakes, the same
philosophy as the voice stack (SPEC §27) — what gets asserted is the contract:
prompt mapping, the Pie-author generation defaults, the hires-fix second pass,
provenance meta, and build_forge's loud degrade rule.
"""
from __future__ import annotations

import pytest
from PIL import Image

from yurios.forge.backends.diffusers import DiffusersBackend, _up
from yurios.forge.types import GenRequest
from yurios.world.selfies import build_forge


class _Out:
    def __init__(self, images):
        self.images = images


class FakePipe:
    """Stands in for StableDiffusionXLPipeline: records the call, returns a
    solid image at the requested size."""
    components = {}                            # what _make_img2img would spread

    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return _Out([Image.new("RGB", (kw["width"], kw["height"]), (10, 20, 30))])


class FakeI2I:
    """Stands in for the img2img pipeline: passes the (already resized) image
    through, recording the call."""
    def __init__(self):
        self.calls: list[dict] = []

    def __call__(self, **kw):
        self.calls.append(kw)
        return _Out([kw["image"]])


@pytest.fixture
def backend(monkeypatch, tmp_path):
    ckpt = tmp_path / "pieModels_lemonPie.safetensors"
    ckpt.write_bytes(b"not really a model")
    b = DiffusersBackend(model_path=str(ckpt))
    pipe, i2i = FakePipe(), FakeI2I()

    def fake_load(force_offload=False):
        b._offloading = bool(force_offload)     # what the real _load records
        return pipe

    monkeypatch.setattr(b, "_load", fake_load)
    monkeypatch.setattr(b, "_make_img2img", lambda p: i2i)
    monkeypatch.setattr(b, "_make_generator", lambda seed: None)
    enc_calls = []

    def fake_encode(p, prompt, negative):      # sentinels, no torch in tests
        enc_calls.append((prompt, negative))
        return "PE", "PP", "NE", "NP"

    monkeypatch.setattr(b, "_encode_prompts", fake_encode)
    b._fake_pipe, b._fake_i2i, b._enc_calls = pipe, i2i, enc_calls
    return b


def test_generate_maps_the_pie_author_defaults(backend):
    req = GenRequest(prompt="masterpiece, 1girl, cat ears", negative_prompt="lowres",
                     width=832, height=1216, seed=1234)
    result = backend.generate(req)

    assert result.data[:4] == b"\x89PNG"
    # the prompt rides as EMBEDDINGS, never raw strings — the 77-token CLIP cap
    # truncates strings silently (400-token identity + scene prompts)
    assert backend._enc_calls == [("masterpiece, 1girl, cat ears", "lowres")]
    (call,) = backend._fake_pipe.calls
    assert "prompt" not in call and "negative_prompt" not in call
    assert call["prompt_embeds"] == "PE"
    assert call["pooled_prompt_embeds"] == "PP"
    assert call["negative_prompt_embeds"] == "NE"
    assert call["negative_pooled_prompt_embeds"] == "NP"
    assert call["num_inference_steps"] == 30           # the Pie author's settings
    assert call["guidance_scale"] == 5.0
    assert call["width"] == 832 and call["height"] == 1216

    m = result.meta
    assert m["backend"] == "diffusers"
    assert m["model"] == "pieModels_lemonPie.safetensors"
    assert m["seed"] == 1234
    assert m["sampler"] == "DPM++ 2M Karras"
    assert m["prompt"] == req.prompt and m["negative"] == "lowres"


def test_the_hires_fix_is_a_second_low_denoise_pass(backend):
    result = backend.generate(GenRequest(prompt="p", width=832, height=1216, seed=1))

    (call,) = backend._fake_i2i.calls
    assert call["prompt_embeds"] == "PE"               # same encoders, same embeds
    assert call["negative_prompt_embeds"] == "NE"
    assert call["strength"] == 0.35                    # denoise: how far it may drift
    assert call["num_inference_steps"] == 30
    assert call["image"].size == (1248, 1824)          # 1.5x, snapped to multiples of 8
    assert result.meta["hires"] == "1.5x @ 0.35"
    assert (result.meta["width"], result.meta["height"]) == (1248, 1824)


def test_hires_can_be_turned_off(monkeypatch, tmp_path):
    ckpt = tmp_path / "m.safetensors"
    ckpt.write_bytes(b"x")
    b = DiffusersBackend(model_path=str(ckpt), hires=False)
    monkeypatch.setattr(b, "_load", lambda force_offload=False: FakePipe())
    monkeypatch.setattr(b, "_make_generator", lambda seed: None)
    monkeypatch.setattr(b, "_encode_prompts",
                        lambda p, prompt, negative: ("PE", "PP", "NE", "NP"))
    monkeypatch.setattr(b, "_make_img2img",
                        lambda p: pytest.fail("img2img must not be built"))

    result = b.generate(GenRequest(prompt="p", width=832, height=1216, seed=1))
    assert "hires" not in result.meta
    assert (result.meta["width"], result.meta["height"]) == (832, 1216)


def test_per_call_overrides_beat_the_defaults(backend):
    backend.generate(GenRequest(prompt="p", width=512, height=512,
                                steps=10, cfg=7.5, seed=42))
    (call,) = backend._fake_pipe.calls
    assert call["num_inference_steps"] == 10
    assert call["guidance_scale"] == 7.5


def test_a_seedless_request_still_records_the_seed_used(backend):
    result = backend.generate(GenRequest(prompt="p", width=64, height=64))
    assert isinstance(result.meta["seed"], int)        # provenance, not "random"


def test_up_snaps_to_multiples_of_eight():
    assert _up(832, 1.5) == 1248
    assert _up(1216, 1.5) == 1824
    assert _up(831, 1.5) % 8 == 0
    assert _up(10, 1.5) == 64                          # the floor


def test_health_needs_deps_and_a_real_checkpoint(tmp_path, monkeypatch):
    ckpt = tmp_path / "m.safetensors"
    ckpt.write_bytes(b"x")
    ok = DiffusersBackend(model_path=str(ckpt))
    monkeypatch.setattr(DiffusersBackend, "deps_available", staticmethod(lambda: True))
    assert ok.health() is True
    assert DiffusersBackend(model_path=str(tmp_path / "nope.safetensors")).health() is False
    assert DiffusersBackend(model_path="").health() is False
    monkeypatch.setattr(DiffusersBackend, "deps_available", staticmethod(lambda: False))
    assert ok.health() is False


def test_capabilities_say_what_a_local_checkpoint_is(backend):
    caps = backend.capabilities()
    assert caps.name == "diffusers"
    assert caps.uncensored is True                     # no refusal layer, by design
    assert "lemonPie" in caps.notes


# ---- build_forge wiring (a camera that can't run says so; §7.6) ----

def test_a_working_local_camera_is_wired_from_config(cfg, tmp_path, monkeypatch):
    ckpt = tmp_path / "pie.safetensors"
    ckpt.write_bytes(b"x")
    monkeypatch.setattr(DiffusersBackend, "deps_available", staticmethod(lambda: True))
    cfg = cfg.model_copy(update={"selfie_backend": "diffusers",
                                 "selfie_local_model": str(ckpt),
                                 "selfie_local_steps": 20,
                                 "selfie_local_hires": False})
    forge, status = build_forge(cfg)
    assert status == "diffusers"
    assert isinstance(forge.backend, DiffusersBackend)
    assert forge.backend.steps == 20 and forge.backend.hires is False


def test_a_missing_checkpoint_keeps_the_local_camera_and_says_why(
        cfg, tmp_path, monkeypatch, caplog):
    """A checkpoint on a drive that isn't mounted: never swapped for the mock
    (§7.6) — the camera stays hers, and health names the file it can't find."""
    monkeypatch.setattr(DiffusersBackend, "deps_available", staticmethod(lambda: True))
    gone = tmp_path / "gone.safetensors"
    cfg = cfg.model_copy(update={"selfie_backend": "diffusers",
                                 "selfie_local_model": str(gone)})
    with caplog.at_level("WARNING"):
        forge, status = build_forge(cfg)
    assert forge.backend.name == "diffusers"
    assert status == f"diffusers (unavailable — its checkpoint isn't there ({gone}))"
    assert any("SELFIE_LOCAL_MODEL" in r.message for r in caplog.records)


def test_missing_deps_keep_the_local_camera_and_say_why(cfg, tmp_path, monkeypatch, caplog):
    ckpt = tmp_path / "pie.safetensors"
    ckpt.write_bytes(b"x")
    monkeypatch.setattr(DiffusersBackend, "deps_available", staticmethod(lambda: False))
    cfg = cfg.model_copy(update={"selfie_backend": "diffusers",
                                 "selfie_local_model": str(ckpt)})
    with caplog.at_level("WARNING"):
        forge, status = build_forge(cfg)
    assert forge.backend.name == "diffusers"
    assert "dependencies aren't installed" in status
    assert any("forge-local" in r.message for r in caplog.records)


# ---- the VRAM wall: OOM degrades, it never crashes the turn ----

def _modes(backend, monkeypatch, outcomes, crowded=False, accel="cuda"):
    """Stub `_render` to record the mode each attempt ran in, setting
    `_offloading` the way the real `_load` would: the user's setting, or a
    forced retry, or `crowded` — a card too full for a resident load, which is
    the third way `_load` ends up offloading. `outcomes` is one entry per
    attempt: an exception to raise, or a value to return. `accel` is where the
    pipeline landed (cuda, mps, or None for the CPU)."""
    seen: list[bool] = []

    def attempt(req, force_offload=False):
        seen.append(force_offload)
        backend._offloading = bool(backend.cpu_offload or force_offload or crowded)
        backend._accel = accel
        out = outcomes[len(seen) - 1]
        if isinstance(out, Exception):
            raise out
        return out

    monkeypatch.setattr(backend, "_render", attempt)
    return seen


def test_an_oom_retries_once_with_cpu_offload(backend, monkeypatch):
    modes = _modes(backend, monkeypatch, [
        RuntimeError("CUDA out of memory. Tried to allocate 14.00 MiB"),
        "RESULT"])
    torn = []
    monkeypatch.setattr(backend, "_teardown", lambda: torn.append(1))

    assert backend.generate(GenRequest(prompt="p")) == "RESULT"
    assert modes == [False, True]                      # resident, then offloaded
    assert torn == [1]                                 # VRAM handed back first
    assert backend.cpu_offload is False                # the setting stays theirs


def test_the_offload_retry_does_not_condemn_the_next_render(backend, monkeypatch):
    """The latch this replaced: one crowded moment rewrote the user's setting,
    so every later render in the process stayed on the slow path however empty
    the card had since become — and the OOM retry, reading that same flag,
    quietly stopped retrying at all."""
    monkeypatch.setattr(backend, "_teardown", backend._teardown)
    modes = _modes(backend, monkeypatch, [
        RuntimeError("CUDA out of memory"), "FIRST",    # forced onto offload…
        RuntimeError("CUDA out of memory"), "SECOND"])  # …and still free to try

    assert backend.generate(GenRequest(prompt="p")) == "FIRST"
    assert backend.generate(GenRequest(prompt="p")) == "SECOND"
    # the second render starts resident again, and can still shrink when it has to
    assert modes == [False, True, False, True]
    assert backend.cpu_offload is False


def test_a_configured_offload_is_never_retried(monkeypatch, tmp_path):
    """SELFIE_LOCAL_CPU_OFFLOAD=true means every load is already as small as it
    gets — an OOM there is a real wall, not a footprint to shrink."""
    ckpt = tmp_path / "m.safetensors"
    ckpt.write_bytes(b"x")
    b = DiffusersBackend(model_path=str(ckpt), cpu_offload=True)
    modes = _modes(b, monkeypatch, [RuntimeError("CUDA out of memory")])

    with pytest.raises(RuntimeError, match="out of memory"):
        b.generate(GenRequest(prompt="p"))
    assert modes == [False]                            # one attempt, no retry


def test_a_non_oom_error_propagates(backend, monkeypatch):
    modes = _modes(backend, monkeypatch, [RuntimeError("NaN in the unet")])
    with pytest.raises(RuntimeError, match="NaN"):
        backend.generate(GenRequest(prompt="p"))
    assert modes == [False]                            # no false-positive retry
    assert backend.cpu_offload is False


def test_an_oom_on_a_card_too_full_to_be_resident_propagates(backend, monkeypatch):
    """The 18:02 failure: the card was crowded, so `_load` picked offload on
    its own, and the render OOM'd anyway. Nothing left to shrink — it goes to
    the lab's quiet-message rule rather than looping."""
    modes = _modes(backend, monkeypatch,
                   [RuntimeError("CUDA out of memory")], crowded=True)
    with pytest.raises(RuntimeError, match="out of memory"):
        backend.generate(GenRequest(prompt="p"))
    assert modes == [False]


def test_an_oom_on_apple_silicon_propagates(backend, monkeypatch):
    """On mps the GPU's memory is the RAM offload would move the weights to:
    there is no smaller way to run, so an OOM is the wall, not a retry."""
    modes = _modes(backend, monkeypatch,
                   [RuntimeError("MPS backend out of memory")], accel="mps")
    with pytest.raises(RuntimeError, match="out of memory"):
        backend.generate(GenRequest(prompt="p"))
    assert modes == [False]


@pytest.mark.parametrize("device, cuda_ok, mps_ok, expected", [
    ("cuda", True, False, "cuda"),
    ("cuda", False, True, "mps"),      # the shipped default, on a Mac
    ("mps", False, True, "mps"),
    ("mps", True, False, "cuda"),      # the same .env, back on an NVIDIA box
    ("cuda", False, False, None),      # no GPU at all: the CPU
    ("cpu", True, True, None),         # asked for the CPU on purpose
])
def test_the_device_setting_means_this_machines_gpu(device, cuda_ok, mps_ok, expected):
    assert DiffusersBackend._accelerator(device, cuda_ok, mps_ok) == expected


def test_prepare_env_sets_expandable_segments_but_respects_the_user(monkeypatch):
    import os
    monkeypatch.delenv("PYTORCH_CUDA_ALLOC_CONF", raising=False)
    DiffusersBackend._prepare_env()
    assert os.environ["PYTORCH_CUDA_ALLOC_CONF"] == "expandable_segments:True"
    monkeypatch.setenv("PYTORCH_CUDA_ALLOC_CONF", "max_split_size_mb:128")
    DiffusersBackend._prepare_env()
    assert os.environ["PYTORCH_CUDA_ALLOC_CONF"] == "max_split_size_mb:128"


def test_the_resident_fit_threshold():
    # ~9.9 GiB free OOM'd a real load next to an LLM co-tenant; 11 is the floor
    assert DiffusersBackend._needs_offload(9.9) is True
    assert DiffusersBackend._needs_offload(10.9) is True
    assert DiffusersBackend._needs_offload(11.0) is False
    assert DiffusersBackend._needs_offload(24.0) is False


@pytest.mark.parametrize("length", [74, 75, 76])
def test_encoder_boundaries_and_zero_padding(length):
    from types import SimpleNamespace
    torch = pytest.importorskip("torch")

    class Tokenizer:
        model_max_length, bos_token_id, eos_token_id = 77, 1, 99

        def __init__(self, pad):
            self.pad_token_id = pad

        def __call__(self, text, **kwargs):
            return SimpleNamespace(input_ids=[2] * len(text))

    class Encoder:
        device = "cpu"

        def __init__(self):
            self.rows = []

        def __call__(self, row, **kwargs):
            self.rows.append(row.tolist()[0])
            return SimpleNamespace(hidden_states=[row.unsqueeze(-1), None],
                                   text_embeds=torch.tensor([len(self.rows)]))

    backend = DiffusersBackend()
    pipe = SimpleNamespace(tokenizer=Tokenizer(None), tokenizer_2=Tokenizer(0),
                           text_encoder=Encoder(), text_encoder_2=Encoder(),
                           device="cpu", dtype=torch.float32)
    backend._pipe = pipe
    pos, pooled, neg, _ = backend._encode_prompts(pipe, "p" * length, "n")
    chunks = 2 if length > 75 else 1
    assert pos.shape == neg.shape == (1, 77 * chunks, 2)
    assert pooled.item() == 1
    assert pipe.text_encoder.rows[chunks] == [1, 2, 99] + [99] * 74
    assert pipe.text_encoder_2.rows[chunks] == [1, 2, 99] + [0] * 74
    assert pipe.text_encoder_2.rows[0] == [1] + [2] * min(length, 75) + [99] + [0] * (75 - length)
    assert backend.prompt_counts("p" * length, "n")["chunks"] == chunks
