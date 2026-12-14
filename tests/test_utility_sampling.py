"""A background call on YuriCore samples as its card says (SPEC §2.4).

On 14 Dec 2026 a partner-model extraction on YuriCore reasoned to its whole
10,048-token budget at temperature 0.2 and answered nothing: near-greedy
decoding is the repetition-loop failure the base model's card warns of. These
pin what each route sends — YuriCore's set where the route can carry it, and
every other model left exactly where it was.
"""
from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest

from yurios.app.providers import gguf, sampling
from yurios.app.providers.openrouter import LiteLLMUtilityModel

YURICORE = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"


@pytest.fixture
def llama(monkeypatch):
    """An in-process model that records what each completion was asked for."""
    calls: list[dict] = []

    def create_chat_completion(**kwargs):
        calls.append(kwargs)
        yield {"choices": [{"delta": {"content": "<think>ok</think>{\"ops\": []}"},
                            "finish_reason": "stop"}]}

    loaded = SimpleNamespace(lock=threading.Lock(), closed=False,
                             llama=SimpleNamespace(create_chat_completion=create_chat_completion))

    async def acquire_current(provider):
        loaded.lock.acquire()
        return loaded

    monkeypatch.setattr(gguf, "_acquire_current", acquire_current)
    return calls


def _gguf(model: str) -> gguf.GGUFUtilityModel:
    return gguf.GGUFUtilityModel(model, SimpleNamespace(), max_tokens=10_048, thinking=True)


async def test_yuricore_in_process_samples_as_its_card_says(llama):
    await _gguf(YURICORE).complete([{"role": "user", "content": "hi"}])
    sent = llama[0]
    assert (sent["temperature"], sent["top_p"], sent["top_k"], sent["min_p"]) == \
        (0.6, 0.95, 20, 0.0)


async def test_a_call_that_names_its_sampling_keeps_it(llama):
    await _gguf(YURICORE).complete([{"role": "user", "content": "hi"}],
                                   temperature=0.3, top_k=5)
    assert (llama[0]["temperature"], llama[0]["top_k"], llama[0]["top_p"]) == (0.3, 5, 0.95)


async def test_any_other_gguf_model_is_sampled_as_it_always_was(llama):
    await _gguf("gguf/example/other-model:Q4_K_M").complete([{"role": "user", "content": "hi"}])
    sent = llama[0]
    assert sent["temperature"] == 0.2
    assert not {"top_p", "top_k", "min_p"} & set(sent), "llama.cpp's own defaults stay"


def test_yuricore_is_known_by_any_route_to_it():
    assert sampling.is_yuricore(YURICORE)
    assert sampling.is_yuricore("lm_studio/yuricore-9b")
    assert sampling.is_yuricore("gguf/./models/YuriCore-9B-Q4_K_M.gguf")
    assert not sampling.is_yuricore("lm_studio/qwen3.5-9b")
    assert not sampling.is_yuricore("")


class Route:
    """litellm.acompletion: records the call, answers with an empty op list."""

    def __init__(self):
        self.calls: list[dict] = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)
        message = SimpleNamespace(content='{"ops": []}')
        details = SimpleNamespace(reasoning_tokens=20)
        usage = SimpleNamespace(prompt_tokens=40, completion_tokens=30, total_tokens=70,
                                completion_tokens_details=details)
        return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason="stop")],
                               usage=usage)


@pytest.fixture
def route(monkeypatch):
    fake = Route()
    monkeypatch.setattr("litellm.acompletion", fake)
    return fake


async def _hosted(model: str, route: Route) -> dict:
    utility = LiteLLMUtilityModel(model, api_key="k", api_base="http://127.0.0.1:1234/v1")
    await utility.complete_detailed([{"role": "user", "content": "hi"}])
    return route.calls[0]


async def test_yuricore_in_lm_studio_gets_the_sampling_lm_studio_takes(route):
    sent = await _hosted("lm_studio/yuricore-9b", route)
    assert (sent["temperature"], sent["top_p"]) == (0.6, 0.95)
    assert sent["extra_body"]["top_k"] == 20
    # LM Studio does not list min_p among its parameters: it is not sent.
    assert "min_p" not in sent and "min_p" not in sent.get("extra_body", {})


async def test_yuricore_behind_another_server_gets_only_openai_parameters(route):
    sent = await _hosted("openai_compatible/yuricore-9b", route)
    assert (sent["temperature"], sent["top_p"]) == (0.6, 0.95)
    assert "top_k" not in sent and "top_k" not in sent.get("extra_body", {})


async def test_any_other_routed_model_is_sampled_as_it_always_was(route):
    sent = await _hosted("lm_studio/qwen3.5-9b", route)
    assert sent["temperature"] == 0.2
    assert "top_p" not in sent and "top_k" not in sent.get("extra_body", {})


@pytest.mark.parametrize("route_name, repo, expected", [
    ("lm_studio/local-alias", "Yuri-OS/YuriCore-9B-GGUF", 0.6),
    ("lm_studio/yuricore-9b", "other/model", 0.2),
    (YURICORE, "other/model", 0.6),
])
async def test_sampling_follows_the_actual_gguf_repository(llama, route_name, repo, expected):
    model = gguf.GGUFUtilityModel(route_name, SimpleNamespace(gguf_repo=repo),
                                  max_tokens=500, thinking=True)
    await model.complete([])
    assert llama[0]["temperature"] == expected


async def test_explicit_sampling_on_a_non_yuricore_model(llama, route):
    overrides = {"top_p": 0.8, "top_k": 7, "min_p": 0.01}
    await _gguf("gguf/example/other").complete([], **overrides)
    assert all(llama[0][key] == value for key, value in overrides.items())
    await LiteLLMUtilityModel("lm_studio/other").complete([], **overrides)
    sent = route.calls[0]
    assert sent["top_p"] == 0.8 and sent["extra_body"]["top_k"] == 7
    assert "min_p" not in sent["extra_body"]
