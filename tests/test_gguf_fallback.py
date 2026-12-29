"""The direct GGUF route used when the configured LM Studio server is down."""
from __future__ import annotations

import itertools

import sys
from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from yurios.app import main
from yurios.app.config import Config
from yurios.app.providers import gguf
from yurios.app.providers.base import ReadsAhead


class _Llama:
    def create_chat_completion(self, *, stream, **kwargs):
        messages = kwargs.get("messages") or []
        last = messages[-1].get("content", "") if messages else ""
        if last == "extract":
            if stream:
                return iter([
                    {"choices": [{"delta": {"content": "utility"}, "finish_reason": None}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ])
            return {"choices": [{"message": {"content": "utility"},
                                 "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 2, "completion_tokens": 1,
                              "total_tokens": 3}}
        if stream:
            return iter([
                {"choices": [{"delta": {"content": "hello "}}]},
                {"choices": [{"delta": {"content": "Yuri"}}]},
            ])
        return {"choices": [{"message": {"content": "utility"},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1,
                          "total_tokens": 3}}


class _Loaded:
    def __init__(self):
        import threading

        self.lock = threading.Lock()
        self.llama = _Llama()
        self.closed = False


def _gguf_file(path):
    path.write_bytes(b"GGUF" + b"\0" * (1024 * 1024 - 4))
    return path


def test_direct_gguf_disables_the_optional_completion_cache(tmp_path, monkeypatch):
    cache_values = []
    llama = SimpleNamespace(set_cache=cache_values.append)
    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=lambda **_: llama))
    monkeypatch.setitem(sys.modules, "torch", SimpleNamespace())
    options = gguf._Options(context_length=4096, gpu_layers=0, threads=0, flash_attn=False)

    assert gguf._load_llama(tmp_path / "model.gguf", options) is llama
    assert cache_values == [None]


async def test_direct_gguf_chat_and_utility_share_one_loaded_context(monkeypatch):
    loaded = _Loaded()
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 utility_model="gguf/example/model-GGUF")

    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)
    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=32, thinking=True)

    assert chat._loaded is utility._loaded is None
    got = [part async for part in chat.stream([{"role": "user", "content": "hi"}])]
    assert "".join(got) == "hello Yuri"
    assert await utility.complete([{"role": "user", "content": "extract"}]) == "utility"
    assert chat._loaded is utility._loaded is loaded


async def test_direct_gguf_translates_openai_json_schema(monkeypatch):
    received = {}

    class Llama(_Llama):
        def create_chat_completion(self, *, stream, **kwargs):
            received.update(kwargs)
            return super().create_chat_completion(stream=stream, **kwargs)

    loaded = _Loaded()
    loaded.llama = Llama()
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, utility_model="gguf/example/model-GGUF")
    utility = gguf.GGUFUtilityModel(
        cfg.utility_model, cfg, max_tokens=32, thinking=True)
    schema = {"type": "object", "required": ["goal"],
              "properties": {"goal": {"type": "null"}}}

    await utility.complete(
        [{"role": "user", "content": "review"}],
        response_format={"type": "json_schema",
                         "json_schema": {"name": "review", "strict": True,
                                         "schema": schema}})

    assert received["response_format"] == {
        "type": "json_object", "schema": schema}


def test_qwen_template_can_be_rendered_with_thinking_disabled():
    template = (
        "{% if enable_thinking is defined and enable_thinking is false %}"
        "<think>\n\n</think>\n\n{% endif %}")

    assert gguf._template_without_thinking(template) == (
        "{% if true %}<think>\n\n</think>\n\n{% endif %}")
    assert gguf._template_without_thinking("{{ messages }}") is None


class _Reasoner(_Llama):
    """A YuriCore: its template opened `<think>` in the prompt, so what it
    writes is the reasoning, the close, then the answer."""

    def create_chat_completion(self, *, stream, **kwargs):
        messages = kwargs.get("messages") or []
        last = messages[-1].get("content", "") if messages else ""
        if last == "x":
            if stream:
                return iter([
                    {"choices": [{"delta": {"content": "Need JSON.\n</think>\n{\"goal\": null}"},
                                  "finish_reason": None}]},
                    {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                ])
            return {"choices": [{"message": {"content": "Need JSON.\n</think>\n{\"goal\": null}"},
                                 "finish_reason": "stop"}], "usage": {}}
        if stream:
            return iter([{"choices": [{"delta": {"content": c}}]} for c in
                         ["The user wants two ", "sentences.\n</th", "ink>\n\nA lighthouse warns ships."]])
        return {"choices": [{"message": {"content": "Need JSON.\n</think>\n{\"goal\": null}"},
                             "finish_reason": "stop"}], "usage": {}}


async def test_a_reasoning_block_opened_in_the_prompt_never_reaches_her_reply(monkeypatch):
    """1 Dec 2026, CHAT_THINKING=true on YuriCore: the reasoning went out as
    her reply, because the only tag in the stream was `</think>`."""
    from yurios.desktop.voice.emotion import EmotionParser

    loaded = _Loaded()
    loaded.llama, loaded.opens_think = _Reasoner(), True
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, chat_model="gguf/o/m-GGUF", chat_thinking=True)

    parser = EmotionParser(strip_narration=False)
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)
    shown = [parser.push(t) async for t in chat.stream([{"role": "user", "content": "hi"}])]
    assert ("".join(shown) + parser.finish()).strip() == "A lighthouse warns ships."

    utility = gguf.GGUFUtilityModel(cfg.chat_model, cfg, max_tokens=32, thinking=True)
    text, _meta = await utility.complete_detailed([{"role": "user", "content": "x"}])
    assert text == "<think>\nNeed JSON.\n</think>\n{\"goal\": null}"


async def test_a_utility_answer_is_the_answer_without_the_reasoning(monkeypatch):
    """1–3 Dec 2026, UTILITY_THINKING=true on YuriCore: the dream selfie's look
    began with her `<think>` pass, and so did the `take_selfie` line in the
    chat, `summary.md`, `facts.md` and a research page — every caller that
    wrote the answer down rather than parsing JSON out of it."""
    loaded = _Loaded()
    loaded.llama, loaded.opens_think = _Reasoner(), True
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, utility_model="gguf/o/m-GGUF")

    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=32, thinking=True)
    assert await utility.complete([{"role": "user", "content": "x"}]) == '{"goal": null}'
    assert await utility.complete([{"role": "user", "content": "y"}]) == (
        "A lighthouse warns ships.")


async def test_a_pass_cut_off_by_its_ceiling_is_no_answer(monkeypatch):
    """A prompt-opened pass that ran out of tokens never wrote `</think>`, so
    without its tag it read as the answer — a research report made of the
    reasoning, where the job retries with more room only on an empty one."""
    class CutOff(_Llama):
        def create_chat_completion(self, *, stream, **kwargs):
            return iter([
                {"choices": [{"delta": {"content": "The user wants a page. "},
                              "finish_reason": None}]},
                {"choices": [{"delta": {"content": "Let me plan"},
                              "finish_reason": "length"}]},
            ])

    loaded = _Loaded()
    loaded.llama, loaded.opens_think = CutOff(), True
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, utility_model="gguf/o/m-GGUF")

    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=8, thinking=True)
    assert await utility.complete([{"role": "user", "content": "report"}]) == ""
    text, meta = await utility.complete_detailed([{"role": "user", "content": "report"}])
    assert text == "<think>\nThe user wants a page. Let me plan"
    assert meta["finish_reason"] == "length"


def test_only_a_closed_prompt_opened_block_gets_its_tag_back():
    assert gguf._with_open_think("why\n</think>\nanswer") == "<think>\nwhy\n</think>\nanswer"
    assert gguf._with_open_think('{"goal": null}') == '{"goal": null}'    # grammar-forced
    assert gguf._with_open_think("<think>why</think>a") == "<think>why</think>a"
    # …or one a thinking call was cut off inside: that text is all reasoning
    assert gguf._with_open_think("still thinking", cut_off=True) == "<think>\nstill thinking"


def test_a_template_that_opens_think_in_the_prompt_is_recognised():
    pytest.importorskip("llama_cpp.llama_chat_format")
    opens = ("{% for m in messages %}{{ m.content }}{% endfor %}"
             "{% if add_generation_prompt %}<|im_start|>assistant\n<think>\n{% endif %}")
    closed = opens.replace("<think>\n", "<think>\n\n</think>\n\n")
    meta = lambda t: SimpleNamespace(metadata={"tokenizer.chat_template": t})  # noqa: E731
    assert gguf._opens_think(meta(opens))
    assert not gguf._opens_think(meta(closed))
    assert not gguf._opens_think(meta("{{ messages }}"))


def test_default_gguf_cache_dir_stays_out_of_the_home_volume():
    assert Config(_env_file=".env.example").gguf_cache_dir == "./models"


def test_direct_gguf_download_accepts_a_dash_before_the_quantization(tmp_path, monkeypatch):
    downloaded = {}

    class HfApi:
        def list_repo_files(self, **kwargs):
            return ["Gemma-4-E4B-Uncensored-HauhauCS-Aggressive-Q4_K_M.gguf"]

    def download(**kwargs):
        downloaded.update(kwargs)
        return _gguf_file(tmp_path / kwargs["filename"])   # a download is audited

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=download))
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    path = gguf.resolve_model_file(
        "gguf/HauhauCS/Gemma-4-E4B-Uncensored-HauhauCS-Aggressive", cfg)

    assert path == tmp_path / "Gemma-4-E4B-Uncensored-HauhauCS-Aggressive-Q4_K_M.gguf"
    assert downloaded["filename"] == "Gemma-4-E4B-Uncensored-HauhauCS-Aggressive-Q4_K_M.gguf"


def test_direct_gguf_enables_flash_attention_by_default(monkeypatch, tmp_path):
    kwargs = {}

    class Llama:
        metadata = {}

        def __init__(self, **received):
            kwargs.update(received)

        def set_cache(self, cache):
            pass

    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=Llama))

    gguf._LoadedModel(tmp_path / "model.gguf", context_length=32768, gpu_layers=0,
                      threads=0, flash_attn=True)

    assert kwargs["flash_attn"] is True


def test_gguf_preflight_tries_full_gpu_then_cpu_after_a_partial_gpu_failure():
    requested = gguf._Options(context_length=32768, gpu_layers=20, threads=0,
                              flash_attn=True)

    candidates = gguf._candidate_options(requested)

    assert candidates[:3] == [
        requested,
        replace(requested, gpu_layers=-1),
        replace(requested, gpu_layers=0),
    ]
    assert replace(requested, gpu_layers=-1, context_length=8192) in candidates


def test_gguf_preflight_isolates_a_native_abort_and_chooses_full_gpu(tmp_path, monkeypatch):
    path = _gguf_file(tmp_path / "model.gguf")
    requested = gguf._Options(context_length=32768, gpu_layers=20, threads=0,
                              flash_attn=True)
    calls = []

    def probe(_path, options, *, timeout):
        calls.append(options)
        if options.gpu_layers == 20:
            return False, "SIGABRT: GGML_SCHED_MAX_SPLIT_INPUTS failed"
        return True, ""

    monkeypatch.setattr(gguf, "_probe_options", probe)

    selected = gguf._probe_model(path, requested)

    assert selected == replace(requested, gpu_layers=-1)
    assert calls == [requested, selected]


def test_gguf_preflight_failure_is_an_exception_not_a_daemon_abort(tmp_path, monkeypatch):
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "_probe_options",
                        lambda *_args, **_kwargs: (False, "SIGABRT"))

    with pytest.raises(RuntimeError, match="failed every llama.cpp preflight"):
        gguf._probe_model(path, gguf._Options(32768, 20, 0, True))


def test_a_file_this_llama_cpp_cannot_read_says_why_once_and_names_the_fix(tmp_path, monkeypatch):
    """1 Dec 2026: YuriCore failed four preflights with four copies of the
    wrapper's "Failed to load model", cut off before the reason. One reason,
    llama.cpp's own, said once — and an old llama-cpp-python named."""
    path = _gguf_file(tmp_path / "model.gguf")
    why = ("exit 1: llama.cpp: llama_model_load: error loading model: check_tensor_dims: "
           "tensor 'blk.0.ssm_beta.weight' not found")
    monkeypatch.setattr(gguf, "_probe_options", lambda *_a, **_k: (False, why))
    monkeypatch.setattr(gguf, "_llama_version", lambda: "0.3.36")

    with pytest.raises(RuntimeError) as raised:
        gguf._probe_model(path, gguf._Options(32768, 20, 0, True))

    message = str(raised.value)
    assert message.count("ssm_beta.weight") == 1
    assert message.index("not found") < 300            # survives the boot line's cut
    assert "llama-cpp-python (0.3.36) is likely older than this GGUF" in message
    assert "(tried 32768 ctx, 20 GPU layers" in message


def test_different_preflight_failures_are_each_kept(tmp_path, monkeypatch):
    path = _gguf_file(tmp_path / "model.gguf")
    reasons = itertools.cycle(["SIGABRT: out of memory", "exit 1: something else"])
    monkeypatch.setattr(gguf, "_probe_options", lambda *_a, **_k: (False, next(reasons)))

    with pytest.raises(RuntimeError) as raised:
        gguf._probe_model(path, gguf._Options(32768, 20, 0, True))

    assert "out of memory" in str(raised.value) and "something else" in str(raised.value)
    assert "likely older" not in str(raised.value)


def test_the_probe_child_ends_on_llama_cpps_own_reason(monkeypatch, tmp_path, capsys):
    """`verbose=False` sends llama.cpp's ERROR lines to /dev/null; the child
    collects them and prints the first last, where the parent reads."""
    errors: list[str] = []

    def load(path, options):
        errors.extend(["llama_model_load: error loading model: tensor 'x' not found",
                       "llama_model_load_from_file_impl: failed to load model"])
        raise ValueError(f"Failed to load model from file: {path}")

    monkeypatch.setattr(gguf, "_collect_llama_errors", lambda: errors)
    monkeypatch.setattr(gguf, "_load_llama", load)

    assert gguf._probe_main(["--probe", str(tmp_path / "m.gguf"), "512", "0", "4", "1"]) == 1
    last = capsys.readouterr().err.strip().splitlines()[-1]
    assert last == "llama.cpp: llama_model_load: error loading model: tensor 'x' not found"


def test_gguf_cache_entries_are_checked_before_llama_cpp_loads_them(tmp_path):
    bad = tmp_path / "not-a-model.gguf"
    bad.write_text("not gguf", encoding="utf-8")

    with pytest.raises(RuntimeError, match="not a GGUF file"):
        gguf._validate_gguf_file(bad)


def test_gguf_probe_runs_out_of_process_without_a_native_backtrace(monkeypatch, tmp_path):
    received = {}

    def run(*args, **kwargs):
        received.update(kwargs)
        return SimpleNamespace(returncode=-6, stdout="GGML_ASSERT failed\n")

    monkeypatch.setattr(gguf.subprocess, "run", run)
    options = gguf._Options(32768, 20, 4, True)

    ok, detail = gguf._probe_options(tmp_path / "model.gguf", options)

    assert not ok
    assert received["env"]["GGML_NO_BACKTRACE"] == "1"
    assert received["timeout"] == gguf._PROBE_TIMEOUT_SECONDS
    assert received["check"] is False
    assert "SIGABRT" in detail


def test_get_model_loads_the_preflighted_options(monkeypatch, tmp_path):
    path = _gguf_file(tmp_path / "model.gguf")
    kwargs = {}

    class Llama:
        metadata = {}

        def __init__(self, **received):
            kwargs.update(received)

        def set_cache(self, cache):
            pass

    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(Llama=Llama))
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    monkeypatch.setattr(gguf, "_probe_model",
                        lambda _path, requested: replace(requested, gpu_layers=-1))
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 gguf_context_length=32768, gguf_n_gpu_layers=20)

    loaded = gguf.get_model(cfg.chat_model, cfg)

    assert loaded.context_length == 32768
    assert kwargs["n_gpu_layers"] == -1


async def test_direct_gguf_meter_learns_the_preflighted_context_limit(monkeypatch):
    class Meter:
        def __init__(self):
            self.prompts = 0
            self.limit = None

        def note_prompt(self, messages):
            self.prompts += 1

        def set_limit(self, tokens, source):
            self.limit = (tokens, source)

    loaded = _Loaded()
    loaded.context_length = 4096
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 context_length=32768)
    meter = Meter()
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8, meter=meter)

    assert chat.context_limit == 32768
    assert [part async for part in chat.stream([{"role": "user", "content": "hi"}])]
    assert chat.context_limit == 4096
    assert meter.limit == (4096, "direct gguf")


def test_direct_gguf_reports_its_effective_context_limit():
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 context_length=32768, gguf_context_length=8192)

    assert gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8).context_limit == 8192


def test_dead_lmstudio_selects_the_gguf_models(monkeypatch):
    class Chat:
        def __init__(self, *args, **kwargs):
            self.args = args

    class Utility:
        def __init__(self, *args, **kwargs):
            self.args = args

    monkeypatch.setattr(main, "_lmstudio_available", lambda cfg: False)
    monkeypatch.setattr(main.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(gguf, "GGUFChatModel", Chat)
    monkeypatch.setattr(gguf, "GGUFUtilityModel", Utility)
    cfg = Config(_env_file=None, chat_model="lm_studio/example/chat-GGUF",
                 utility_model="lm_studio/example/utility-GGUF")

    assert isinstance(main.build_chat_model(cfg), Chat)
    assert isinstance(main.build_utility_model(cfg), Utility)


@pytest.mark.parametrize("model", [
    "lm_studio/qwen3.5-9b-yurillm-v4-tools@q8_0",   # LM Studio's own id (28 Nov)
    "lm_studio/qwen3.5-9b-yurillm-v6-tools",        # no owner, so no repository
    "lm_studio/owner/-bad-",
])
def test_no_repository_means_no_fallback(monkeypatch, model):
    """Built on llama.cpp, a model whose id names no repository fails every
    call on the repo name — and stays built that way after LM Studio is back.
    Kept on its LM Studio route, it fails as a down server does and answers
    again when the server does (SPEC §2.4). The probe is not even paid."""
    monkeypatch.setattr(main, "_lmstudio_available",
                        lambda cfg: (_ for _ in ()).throw(AssertionError("probed LM Studio")))
    monkeypatch.setattr(main.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(gguf, "GGUFUtilityModel",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("GGUF built")))
    cfg = Config(_env_file=None, chat_model=model, utility_model=model)

    assert main.build_chat_model(cfg).model == model
    assert main.build_utility_model(cfg).model == model


def test_gguf_repo_gives_a_local_id_its_fallback(monkeypatch):
    """`GGUF_REPO` is the way to give an LM Studio-only id a fallback."""
    class Utility:
        def __init__(self, *args, **kwargs):
            self.args = args

    monkeypatch.setattr(main, "_lmstudio_available", lambda cfg: False)
    monkeypatch.setattr(main.importlib.util, "find_spec", lambda name: object())
    monkeypatch.setattr(gguf, "GGUFUtilityModel", Utility)
    cfg = Config(_env_file=None, gguf_repo="owner/Model-GGUF",
                 utility_model="lm_studio/qwen3.5-9b-yurillm-v4-tools@q8_0")

    assert isinstance(main.build_utility_model(cfg), Utility)
    assert gguf.fallback_repo(cfg.utility_model, cfg) == "owner/Model-GGUF"


def test_explicit_gguf_never_probes_lmstudio(monkeypatch):
    class Chat:
        def __init__(self, *args, **kwargs):
            self.args = args

    monkeypatch.setattr(main, "_lmstudio_available",
                        lambda cfg: (_ for _ in ()).throw(AssertionError("probed LM Studio")))
    monkeypatch.setattr(gguf, "GGUFChatModel", Chat)
    cfg = Config(_env_file=None, chat_model="gguf/example/chat-GGUF")

    assert isinstance(main.build_chat_model(cfg), Chat)


def test_running_lmstudio_keeps_the_configured_remote_route(monkeypatch):
    monkeypatch.setattr(main, "_lmstudio_available", lambda cfg: True)
    cfg = Config(_env_file=None, chat_model="lm_studio/example/chat-GGUF")

    model = main.build_chat_model(cfg)

    assert model.model == "lm_studio/example/chat-GGUF"


def test_unreachable_lmstudio_is_not_a_boot_failure(monkeypatch):
    class RefusingClient:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return None

        def get(self, url):
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(main.httpx, "Client", lambda **kwargs: RefusingClient())

    assert main._lmstudio_available(Config(_env_file=None)) is False


# ---- parking the in-process brain for a render (world/vram.py's mirror) ------

@pytest.fixture
def gguf_state(monkeypatch, tmp_path):
    """Isolated module state + a load path that never touches llama.cpp."""
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "_registry", {})
    monkeypatch.setattr(gguf, "_probed", {})
    gguf._load_gate.set()
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    probes = []
    monkeypatch.setattr(gguf, "_probe_model",
                        lambda _path, requested: probes.append(requested) or requested)
    llamas = []

    def load_llama(_path, _options):
        llama = _Llama()
        llama.closed_calls = 0

        def close():
            llama.closed_calls += 1

        llama.close = close
        llamas.append(llama)
        return llama

    monkeypatch.setattr(gguf, "_load_llama", load_llama)
    yield SimpleNamespace(probes=probes, llamas=llamas)
    gguf._load_gate.set()


def test_park_closes_resident_contexts_and_unpark_reloads_them(gguf_state):
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF")
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)
    loaded = chat._load()
    assert gguf.resident_count() == 1

    handles = gguf.park()

    assert gguf.resident_count() == 0
    assert loaded.closed is True                 # stale holders reload, not crash
    assert gguf_state.llamas[0].closed_calls == 1
    assert chat._loaded is None                  # the provider lets the weights go
    assert handles == [(cfg.chat_model, cfg)]

    gguf.unpark(handles)

    assert gguf.resident_count() == 1
    assert len(gguf_state.llamas) == 2           # reloaded fresh, not resurrected
    assert len(gguf_state.probes) == 1           # preflight cached — no re-probe
    assert chat._load() is not loaded


def test_a_load_waits_out_the_park_window(gguf_state):
    import threading

    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF")
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)
    chat._load()
    handles = gguf.park()
    assert not gguf._load_gate.is_set()

    got = []
    loader = threading.Thread(target=lambda: got.append(chat._load()))
    loader.start()
    loader.join(0.2)
    assert loader.is_alive() and not got         # queued at the gate, not loading
    assert gguf.resident_count() == 0            # …and no context crept back in

    gguf.unpark(handles)
    loader.join(5)
    assert not loader.is_alive()
    assert len(got) == 1 and not got[0].closed


def test_a_completion_parked_mid_acquire_reloads_and_answers(gguf_state, monkeypatch):
    closed, fresh = _Loaded(), _Loaded()
    closed.closed = True                         # park() closed it under us
    loads = iter([closed, fresh])
    monkeypatch.setattr(gguf, "get_model", lambda *args: next(loads))
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF")
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)

    async def scenario():
        return [part async for part in chat.stream([{"role": "user", "content": "hi"}])]

    import asyncio
    assert "".join(asyncio.run(scenario())) == "hello Yuri"
    assert chat._loaded is fresh


def test_park_with_nothing_resident_still_gates_loads(gguf_state):
    # The whole render window must be load-free, not just the contexts that
    # happened to be resident: a first load mid-render is the OOM either way.
    assert gguf.resident_count() == 0
    assert gguf.park() == []
    assert not gguf._load_gate.is_set()
    gguf.unpark([])
    assert gguf._load_gate.is_set()


# ---- the sidecar: resolved offline, preflighted once ever ---------------------

def test_resolve_records_the_file_and_later_loads_work_offline(tmp_path, monkeypatch):
    class HfApi:
        def list_repo_files(self, **kwargs):
            return ["model-Q4_K_M.gguf"]

    def download(**kwargs):
        return _gguf_file(tmp_path / "hub" / kwargs["filename"])

    (tmp_path / "hub").mkdir()
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=download))
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    first = gguf.resolve_model_file("gguf/example/model", cfg)

    # No hub client at all: any network attempt now fails the test.
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    assert gguf.resolve_model_file("gguf/example/model", cfg) == first


def test_preflight_runs_once_and_its_fallback_options_survive_a_restart(tmp_path, monkeypatch):
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    probes = []
    monkeypatch.setattr(gguf, "_probe_model",
                        lambda _p, requested: probes.append(requested)
                        or replace(requested, gpu_layers=-1))   # a settled fallback
    loaded_with = []
    monkeypatch.setattr(gguf, "_load_llama",
                        lambda _p, options: loaded_with.append(options) or _Llama())
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 gguf_cache_dir=str(tmp_path), gguf_n_gpu_layers=20)

    def fresh_run():
        # A "restart": in-process state is gone, the sidecar next to the
        # weights is what survives.
        monkeypatch.setattr(gguf, "_models", {})
        monkeypatch.setattr(gguf, "_probed", {})
        return gguf.get_model(cfg.chat_model, cfg)

    fresh_run()
    assert len(probes) == 1
    assert loaded_with[0].gpu_layers == -1

    fresh_run()
    assert len(probes) == 1                 # no second preflight, ever
    assert loaded_with[1].gpu_layers == -1  # the fallback the probe settled on


def test_a_recorded_answer_that_no_longer_loads_is_forgotten_and_reprobed(tmp_path, monkeypatch):
    """`auto` is sized against the card's free memory at the preflight, and the
    answer is recorded. If the card has less free at a later start, that answer
    fails to load; kept, it would fail identically at every start after."""
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    probes = []
    monkeypatch.setattr(gguf, "_probe_model",
                        lambda _p, requested: probes.append(requested) or requested)
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 gguf_cache_dir=str(tmp_path), gguf_n_gpu_layers=-1)

    def start(load):
        monkeypatch.setattr(gguf, "_models", {})
        monkeypatch.setattr(gguf, "_probed", {})
        monkeypatch.setattr(gguf, "_load_llama", load)
        return gguf.get_model(cfg.chat_model, cfg)

    start(lambda _p, _o: _Llama())                       # proven and recorded
    assert len(probes) == 1

    def out_of_memory(_p, _o):
        raise ValueError("Failed to load model from file")

    with pytest.raises(ValueError):
        start(out_of_memory)                             # the record, loaded directly
    assert len(probes) == 1                              # ...without a probe

    start(lambda _p, _o: _Llama())                       # the next start probes again
    assert len(probes) == 2


def test_a_recorded_preflight_never_loads_on_a_llama_cpp_that_cannot_run(tmp_path, monkeypatch):
    """The record was another llama.cpp's: an update brought one this processor
    can't run. Loaded directly, its first call failed inside the load and the
    next one never returned (SPEC §2.4)."""
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    monkeypatch.setattr(gguf, "_probe_model", lambda _p, requested: requested)
    monkeypatch.setattr(gguf, "_llama_failed", "")
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 gguf_cache_dir=str(tmp_path), gguf_n_gpu_layers=0)
    loads = []

    def start():
        monkeypatch.setattr(gguf, "_models", {})
        monkeypatch.setattr(gguf, "_probed", {})
        monkeypatch.setattr(gguf, "_load_llama", lambda _p, _o: loads.append(1) or _Llama())
        return gguf.get_model(cfg.chat_model, cfg)

    start()                                              # proven and recorded
    assert loads == [1]

    def first_call():
        gguf._llama_failed = gguf._CANT_RUN
        return False

    monkeypatch.setattr(gguf, "_gpu_offload", first_call)
    for _ in range(2):
        with pytest.raises(RuntimeError, match="AVX2"):
            start()
    assert loads == [1]                                  # never the load itself

    monkeypatch.setattr(gguf, "_gpu_offload", lambda: False)
    monkeypatch.setattr(gguf, "_llama_failed", "")
    start()                                              # a llama.cpp that runs: still proven
    assert loads == [1, 1]


def test_a_freshly_probed_answer_that_fails_to_load_is_not_a_record_to_forget(
        tmp_path, monkeypatch):
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "_probed", {})
    monkeypatch.setattr(gguf, "_probe_model", lambda _p, requested: requested)
    forgotten = []
    monkeypatch.setattr(gguf, "_preflight_forget", lambda store, key: forgotten.append(key))

    def broken(_p, _o):
        raise ValueError("Failed to load model from file")

    monkeypatch.setattr(gguf, "_load_llama", broken)
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 gguf_cache_dir=str(tmp_path), gguf_n_gpu_layers=-1)
    with pytest.raises(ValueError):
        gguf.get_model(cfg.chat_model, cfg)
    assert forgotten == []


def test_a_failed_unpark_reload_forgets_the_record_and_reprobes(tmp_path, monkeypatch):
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "_registry", {})
    monkeypatch.setattr(gguf, "_probed", {})
    gguf._load_gate.set()
    path = _gguf_file(tmp_path / "model.gguf")
    monkeypatch.setattr(gguf, "resolve_model_file", lambda *_args: path)
    probes = []
    monkeypatch.setattr(gguf, "_probe_model",
                        lambda _p, requested: probes.append(requested) or requested)
    monkeypatch.setattr(gguf, "_load_llama", lambda _p, _o: _Llama())
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 gguf_cache_dir=str(tmp_path))

    gguf.get_model(cfg.chat_model, cfg)
    assert len(probes) == 1

    handles = gguf.park()
    monkeypatch.setattr(gguf, "_load_llama",
                        lambda *_a: (_ for _ in ()).throw(RuntimeError("out of VRAM")))
    gguf.unpark(handles)                  # reload fails — the stale proof is forgotten

    monkeypatch.setattr(gguf, "_load_llama", lambda _p, _o: _Llama())
    gguf.get_model(cfg.chat_model, cfg)
    assert len(probes) == 2               # re-probes once, and is marked again
    gguf._load_gate.set()


def test_preflight_pending_until_the_first_probe_passes(tmp_path, monkeypatch):
    class HfApi:
        def list_repo_files(self, **kwargs):
            return ["model-Q4_K_M.gguf"]

    def download(**kwargs):
        return _gguf_file(tmp_path / "hub" / kwargs["filename"])

    (tmp_path / "hub").mkdir()
    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=download))
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "_probed", {})
    monkeypatch.setattr(gguf, "_probe_model", lambda _p, requested: requested)
    monkeypatch.setattr(gguf, "_load_llama", lambda _p, _o: _Llama())
    cfg = Config(_env_file=None, chat_model="gguf/example/model",
                 gguf_cache_dir=str(tmp_path))

    assert gguf.preflight_pending(cfg.chat_model, cfg) is True
    gguf.get_model(cfg.chat_model, cfg)   # real resolve, then the first probe
    assert gguf.preflight_pending(cfg.chat_model, cfg) is False


# ---- the id names its quant: gguf/<owner/name>[:<quant>] (SPEC §2.4) ----------

@pytest.mark.parametrize("model, parts", [
    ("gguf/owner/Model-GGUF", ("owner/Model-GGUF", "")),
    ("gguf/owner/Model-GGUF:Q8_0", ("owner/Model-GGUF", "Q8_0")),
    ("gguf/owner/Model-GGUF:model.gguf", ("owner/Model-GGUF", "model.gguf")),
    # what the browser shows is what gets pasted
    ("gguf/https://huggingface.co/owner/Model-GGUF", ("owner/Model-GGUF", "")),
    ("https://huggingface.co/owner/Model-GGUF/tree/main", ("owner/Model-GGUF", "")),
    ("hf.co/owner/Model-GGUF:IQ4_XS", ("owner/Model-GGUF", "IQ4_XS")),
])
def test_a_gguf_id_splits_into_repository_and_quant(model, parts):
    assert gguf.split_model(model) == parts


def test_every_quant_offered_resolves_back_to_its_one_file():
    """A label is offered only where it names one file; otherwise the file is."""
    files = ["README.md", "Model-Q4_K_M.gguf", "Model-UD-Q4_K_XL.gguf",
             "Model.IQ4_XS.gguf", "Model-BF16.gguf", "mmproj-Model-F16.gguf",
             "Big-Q8_0-00001-of-00002.gguf", "Big-Q8_0-00002-of-00002.gguf",
             "model.gguf", "a/Model-Q5_K_M.gguf", "b/Model-Q5_K_M.gguf"]

    choices = gguf.quant_choices(files)

    assert choices == ["Q4_K_M", "UD-Q4_K_XL", "IQ4_XS", "BF16", "model.gguf",
                       "Model-Q5_K_M.gguf"]
    for choice in choices[:-1]:
        assert len(gguf._matching(gguf._weights(files), choice)) == 1


def _hub(monkeypatch, tmp_path, files):
    downloaded = {}

    class HfApi:
        def list_repo_files(self, **kwargs):
            downloaded["repo"] = kwargs["repo_id"]
            return files

    def download(**kwargs):
        downloaded.update(kwargs)
        return _gguf_file(tmp_path / kwargs["filename"].rsplit("/", 1)[-1])

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=download))
    return downloaded


def test_the_quant_in_the_id_beats_gguf_quant(tmp_path, monkeypatch):
    downloaded = _hub(monkeypatch, tmp_path, ["M-Q4_K_M.gguf", "M-Q8_0.gguf", "plain.gguf"])
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path), gguf_quant="Q4_K_M")

    gguf.resolve_model_file("gguf/owner/M-GGUF:Q8_0", cfg)
    assert downloaded["filename"] == "M-Q8_0.gguf"
    gguf.resolve_model_file("gguf/owner/M-GGUF:plain.gguf", cfg)
    assert downloaded["filename"] == "plain.gguf"
    gguf.resolve_model_file("gguf/owner/M-GGUF", cfg)
    assert downloaded["filename"] == "M-Q4_K_M.gguf"


def test_the_repository_in_a_gguf_id_beats_gguf_repo(tmp_path, monkeypatch):
    """GGUF_REPO overriding the id made every repo picked in the picker not happen."""
    downloaded = _hub(monkeypatch, tmp_path, ["M-Q4_K_M.gguf"])
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path),
                 gguf_repo="https://huggingface.co/someone/Else-GGUF")

    gguf.resolve_model_file("gguf/owner/M-GGUF", cfg)
    assert downloaded["repo_id"] == "owner/M-GGUF"
    # …and an id that names no repository still takes it, address and all
    assert gguf.fallback_repo("lm_studio/qwen3.5-9b@q8_0", cfg) == "someone/Else-GGUF"


def test_an_unknown_quant_names_the_ones_there_are(tmp_path, monkeypatch):
    _hub(monkeypatch, tmp_path, ["M-Q4_K_M.gguf", "M-Q8_0.gguf"])
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    with pytest.raises(RuntimeError, match="pick one of: Q4_K_M, Q8_0"):
        gguf.resolve_model_file("gguf/owner/M-GGUF:Q6_K", cfg)


def test_list_quants_refuses_what_is_not_a_repository():
    with pytest.raises(ValueError, match="not a Hugging Face repository"):
        gguf.list_quants("just-a-name")


def test_yuricore_gguf_offers_both_its_quants_and_downloads_the_one_picked(tmp_path, monkeypatch):
    """Yuri-OS/YuriCore-9B-GGUF's real file list, as the hub served it on 1 Dec 2026."""
    files = [".gitattributes", "README.md",
             "YuriCore-9B-Q4_K_M.gguf", "YuriCore-9B-Q8_0.gguf"]
    assert gguf.quant_choices(files) == ["Q4_K_M", "Q8_0"]

    downloaded = _hub(monkeypatch, tmp_path, files)
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    gguf.resolve_model_file("gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0", cfg)
    assert (downloaded["repo_id"], downloaded["filename"]) == (
        "Yuri-OS/YuriCore-9B-GGUF", "YuriCore-9B-Q8_0.gguf")


def test_auto_preflight_cache_does_not_freeze_low_vram_partial_offload(tmp_path, monkeypatch):
    """A low-VRAM boot under GGUF_N_GPU_LAYERS=auto must not pin a degraded
    partial offload across later boots when the full GPU is free again."""
    from yurios.app.providers import gguf_fit
    from yurios.app.providers.gguf_fit import GPU

    path = _gguf_file(tmp_path / "model.gguf")
    probes: list[int] = []

    def probe(_p, requested):
        probes.append(requested.gpu_layers)
        return requested

    monkeypatch.setattr(gguf, "resolve_model_file", lambda *a, **k: path)
    monkeypatch.setattr(gguf, "_probe_model", probe)
    monkeypatch.setattr(gguf, "_load_llama", lambda _p, _o: _Llama())
    monkeypatch.setattr(gguf, "_gpu_offload", lambda: True)
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "_probed", {})
    monkeypatch.setattr(gguf.gguf_audit, "read_shape",
                        lambda _p: gguf.gguf_audit.Shape(32, 32_768, 52_690_944, 248_320, 0))
    cfg = Config(_env_file=None, chat_model="gguf/o/m", gguf_cache_dir=str(tmp_path),
                 gguf_context_length=32768, gguf_n_gpu_layers="auto")

    # First boot: low VRAM -> partial offload (0 layers)
    monkeypatch.setattr(gguf_fit, "gpu", lambda: GPU("card", 16 << 30, 512 << 20))
    first = gguf.get_model(cfg.chat_model, cfg)
    assert first.options.gpu_layers == 0
    assert probes == [0]

    # Second boot (after restart/clear): full VRAM -> must probe -1, not reuse 0
    gguf._models.clear()
    gguf._probed.clear()
    monkeypatch.setattr(gguf_fit, "gpu", lambda: GPU("card", 16 << 30, 14 << 30))
    second = gguf.get_model(cfg.chat_model, cfg)
    assert second.options.gpu_layers == -1
    assert probes == [0, -1]

    # Third boot at full VRAM: hits the recorded -1 preflight directly
    gguf._models.clear()
    gguf._probed.clear()
    third = gguf.get_model(cfg.chat_model, cfg)
    assert third.options.gpu_layers == -1
    assert probes == [0, -1]


async def test_gguf_utility_honors_thinking_false_via_no_think_handler(monkeypatch):
    seen: dict = {}

    def handler(*, llama, **kwargs):
        seen.update(kwargs)
        return iter([
            {"choices": [{"delta": {"content": "ok"}, "finish_reason": None}]},
            {"choices": [{"delta": {}, "finish_reason": "stop"}]},
        ])

    loaded = _Loaded()
    loaded.no_think_handler = handler
    loaded.opens_think = True
    monkeypatch.setattr(gguf, "get_model", lambda *a: loaded)
    cfg = Config(_env_file=None, utility_model="gguf/o/m")
    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=64, thinking=True)

    answer = await utility.complete(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        thinking=False)
    assert answer == "ok"
    assert seen["messages"][0]["content"] == "sys"   # no /no_think pollution
    assert seen["repeat_penalty"] == 1.0


async def test_gguf_utility_omits_json_grammar_when_prompt_opens_think(monkeypatch):
    seen: dict = {}

    class Llama(_Llama):
        def create_chat_completion(self, *, stream, **kwargs):
            seen.update(kwargs)
            return iter([
                {"choices": [{"delta": {"content": "thinking\n</think>\n{\"goal\": null}"},
                              "finish_reason": None}]},
                {"choices": [{"delta": {}, "finish_reason": "stop"}]},
            ])

    loaded = _Loaded()
    loaded.llama = Llama()
    loaded.opens_think = True
    monkeypatch.setattr(gguf, "get_model", lambda *a: loaded)
    cfg = Config(_env_file=None, utility_model="gguf/o/m")
    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=64, thinking=True)
    schema = {"type": "object", "properties": {"goal": {"type": "null"}}}

    answer = await utility.complete(
        [{"role": "user", "content": "review"}],
        response_format={"type": "json_schema",
                         "json_schema": {"name": "review", "schema": schema}})
    assert seen["response_format"] is None
    assert answer == "{\"goal\": null}"


async def test_gguf_utility_cancellation_aborts_stream_and_keeps_lock_until_worker_exits(
        monkeypatch):
    """Cancelling an in-flight GGUF utility call must NOT release loaded.lock
    while the worker thread is still inside llama_decode, and must abort on the
    next token instead of generating to max_tokens."""
    import asyncio
    import threading

    in_decode = threading.Event()
    allow_token = threading.Event()
    worker_exited = threading.Event()
    tokens_emitted = 0

    class SlowLlama:
        def create_chat_completion(self, *, stream, **kwargs):
            def gen():
                nonlocal tokens_emitted
                try:
                    in_decode.set()
                    allow_token.wait(5)
                    for i in range(100):
                        tokens_emitted += 1
                        yield {"choices": [{"delta": {"content": f"t{i}"},
                                            "finish_reason": None}]}
                finally:
                    worker_exited.set()
            return gen()

    loaded = _Loaded()
    loaded.llama = SlowLlama()
    monkeypatch.setattr(gguf, "get_model", lambda *a: loaded)
    cfg = Config(_env_file=None, utility_model="gguf/o/m")
    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=200, thinking=True)

    task = asyncio.create_task(utility.complete([{"role": "user", "content": "work"}]))
    assert await asyncio.to_thread(in_decode.wait, 5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    # Worker is still inside C++ decode -> lock MUST still be held!
    assert loaded.lock.locked()
    allow_token.set()
    assert await asyncio.to_thread(worker_exited.wait, 5)
    # Lock releases once the worker actually exits, and generation stopped early.
    assert loaded.lock.acquire(timeout=2)
    loaded.lock.release()
    assert tokens_emitted <= 2


async def test_gguf_chat_early_close_keeps_lock_until_worker_exits_and_passes_repeat_penalty(
        monkeypatch):
    import asyncio
    import threading

    seen: dict = {}
    block_second = threading.Event()
    worker_exited = threading.Event()

    class StreamLlama:
        def create_chat_completion(self, *, stream, **kwargs):
            seen.update(kwargs)

            def gen():
                try:
                    yield {"choices": [{"delta": {"content": "first"}}]}
                    block_second.wait(5)
                    for i in range(50):
                        yield {"choices": [{"delta": {"content": f"more{i}"}}]}
                finally:
                    worker_exited.set()
            return gen()

    loaded = _Loaded()
    loaded.llama = StreamLlama()
    monkeypatch.setattr(gguf, "get_model", lambda *a: loaded)
    cfg = Config(_env_file=None, chat_model="gguf/o/m", chat_thinking=True)
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)

    stream = chat.stream([{"role": "user", "content": "hi"}])
    assert await anext(stream) == "first"
    await stream.aclose()

    assert loaded.lock.locked()
    block_second.set()
    assert await asyncio.to_thread(worker_exited.wait, 5)
    assert loaded.lock.acquire(timeout=2)
    loaded.lock.release()
    assert seen["repeat_penalty"] == 1.0


async def test_a_chat_call_plans_its_kept_prompt_and_a_utility_call_never_does(monkeypatch):
    """The system message and the caller's points reach the context's
    snapshots for the call's prompt (SPEC §2.4) — and are forgotten once the
    call is made, so her memory extraction never keeps or restores a thing."""
    plans = []

    class Snapshots:
        def plan(self, system, cuts=()):
            plans.append((system, tuple(cuts)))

    loaded = _Loaded()
    loaded.llama.snapshots = Snapshots()
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF",
                 utility_model="gguf/example/model-GGUF")
    chat = gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)
    utility = gguf.GGUFUtilityModel(cfg.utility_model, cfg, max_tokens=32, thinking=True)

    messages = [{"role": "system", "content": "## VOICE LAW\n\nplain"},
                {"role": "user", "content": "hi"}]
    "".join([part async for part in chat.stream(messages, cache_points=(5, 20))])
    assert plans[0] == ("## VOICE LAW\n\nplain", (5, 20))
    assert plans[-1] == (None, ())                 # forgotten after the call
    plans.clear()
    await utility.complete([{"role": "user", "content": "extract"}])
    assert not plans


def test_a_context_keeps_prompts_only_where_the_hook_is_and_the_budget_allows(monkeypatch):
    class Hooked:
        prepares_prompts = True
        _is_hybrid = True

    monkeypatch.setattr(gguf.gguf_snapshots, "LlamaState", lambda llama: object())
    monkeypatch.setattr(gguf.gguf_snapshots, "token_pieces", lambda llama: bytes)
    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(llama_state_seq_set_data=object()))
    hooked = Hooked()
    gguf._keep_prompts(hooked, 64 << 20)
    assert hooked.snapshots.budget == 64 << 20

    plain = SimpleNamespace()
    gguf._keep_prompts(plain, 64 << 20)             # the library's own loop: no hook
    assert not hasattr(plain, "snapshots")
    off = Hooked()
    gguf._keep_prompts(off, 0)                      # GGUF_PROMPT_SNAPSHOT_MB=0
    assert not hasattr(off, "snapshots")
    cfg = Config(_env_file=None, gguf_prompt_snapshot_mb=512)
    assert gguf._snapshot_bytes(cfg) == 512 * 1024 * 1024


class _AheadSnapshots:
    """Records the plan; 'reads' when the call reaches the prompt."""

    def __init__(self):
        self.kept, self.read, self.plans = [], 0, []

    def plan(self, system, cuts=(), *, ahead=None):
        self.plans.append((system, tuple(cuts), ahead is not None))


def _ahead_model(monkeypatch, completion):
    loaded = _Loaded()
    loaded.llama = SimpleNamespace(snapshots=_AheadSnapshots(),
                                   create_chat_completion=completion)
    monkeypatch.setattr(gguf, "get_model", lambda *args: loaded)
    cfg = Config(_env_file=None, chat_model="gguf/example/model-GGUF", chat_thinking=True)
    return loaded, gguf.GGUFChatModel(cfg.chat_model, cfg, temperature=0.8)


async def test_reading_ahead_plans_the_prompt_generates_nothing_and_frees_the_model(monkeypatch):
    def completion(**kw):
        loaded.llama.snapshots.read += 500
        assert kw["max_tokens"] == 1
        return iter(())

    loaded, chat = _ahead_model(monkeypatch, completion)
    assert isinstance(chat, ReadsAhead)
    messages = [{"role": "system", "content": "her card"}, {"role": "user", "content": ""}]
    assert await chat.read_ahead(messages, cache_points=(3, 8)) is True
    assert loaded.llama.snapshots.plans == [("her card", (3, 8), True), (None, (), False)]
    assert not loaded.lock.locked()
    # with nobody here, a context that keeps somebody's prompt is left alone
    loaded.llama.snapshots.kept = ["another character's"]
    assert await chat.read_ahead(messages, cache_points=(3, 8), spare=True) is False
    assert len(loaded.llama.snapshots.plans) == 2


async def test_a_person_takes_the_model_back_from_a_read_ahead(monkeypatch):
    import asyncio
    import threading

    from yurios.app.providers.admission import GaveWay, person_waiting

    reading, go_on = threading.Event(), threading.Event()

    def completion(**kw):
        reading.set()
        go_on.wait(5)                       # the batch llama.cpp is in finishes
        return iter(())

    loaded, chat = _ahead_model(monkeypatch, completion)
    task = asyncio.create_task(chat.read_ahead(
        [{"role": "system", "content": "her card"}], cache_points=(3,)))
    assert await asyncio.to_thread(reading.wait, 5)
    async with person_waiting():
        with pytest.raises(GaveWay):
            await task
        assert loaded.lock.locked()         # still the worker's, until it stops
        go_on.set()
        assert await asyncio.to_thread(loaded.lock.acquire, True, 5)
        loaded.lock.release()


def test_a_recorded_bad_file_still_reports_the_refusal_offline(tmp_path, monkeypatch):
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    model = "gguf/example/model:Q4_K_M"
    path = tmp_path / "model.gguf"
    path.write_bytes(b"broken")
    gguf._write_store(gguf._store_path_for(cfg), {"resolved": {"example/model :: Q4_K_M": str(path)}})
    monkeypatch.setitem(sys.modules, "huggingface_hub", None)
    with pytest.raises(gguf.BadGGUF, match="not a GGUF"):
        gguf.resolve_model_file(model, cfg)


def test_interrupted_cache_update_preserves_prior_record(tmp_path, monkeypatch):
    store = tmp_path / "yurios-gguf.json"
    previous = {"resolved": {"first": "ready"}}
    gguf._write_store(store, previous)

    def fail(*args):
        raise OSError("disk full")

    monkeypatch.setattr(gguf.os, "replace", fail)
    gguf._write_store(store, {"resolved": {"second": "ready"}})
    assert gguf._read_store(store) == previous
