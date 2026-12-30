"""Offline admission tests for the owner choices (SPEC §44.6)."""
import datetime as dt
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from yurios import activity
from yurios.app.main import build_chat_model, build_utility_model
from yurios.app.providers import gguf, openrouter
from yurios.app.providers.usage import spending
from yurios.characters import CharacterRegistry
from yurios.kernel.clock import VirtualClock
from yurios.models import ModelCheck
from yurios.world.config import Config
from yurios.world.host import create_host_app
from yurios.world.host.hosting import CharacterHost
from yurios.world.routes import onboarding
from tests.test_host import record
from tests.test_model_setup import _first_run_client

ROUTE = "/api/house/activity"


def managed(tmp_path, model="openrouter/test", **kw):
    cfg = Config(data_dir=tmp_path, chat_model=model, utility_model=model,
                 openrouter_api_key="planted-credential", **kw)
    cfg._activity = activity.Binding(activity.Policy(tmp_path), "test")
    return cfg


def choose(cfg, mode="chat", allow=()):
    binding = cfg._activity
    policy = binding.policy
    policy.change(policy.data["revision"], character=binding.character,
                  row=activity.choice(mode, list(allow), cfg))


def action(cfg, verb):
    policy = cfg._activity.policy
    policy.change(policy.data["revision"], action=verb)


def test_fresh_house_never_loads_memory_or_voice_without_a_choice(tmp_path, cfg, seeded_vault, monkeypatch):
    from yurios.world.main import create_app
    from tests.conftest import CannedChat, FakeUtility

    cfg = cfg.model_copy(update=dict(chat_model="NONE", utility_model="NONE",
                                     voice_preload=True, tools_backend="off"))
    cfg._activity = activity.Binding(activity.Policy(tmp_path), "first")
    monkeypatch.setattr("yurios.app.main._default_embedder",
                        lambda *a, **k: pytest.fail("attempted a download"))
    monkeypatch.setattr("yurios.world.voicestack.VoiceStack.load",
                        lambda *a: pytest.fail("unexpected voice preload"))
    rt = create_app(cfg, chat_model=CannedChat("hello"), utility_model=FakeUtility()).state.rt
    assert rt.brain.state.store.embedder.disabled
    assert not activity.allowed(cfg, "voice")
    assert not activity.allowed(cfg, "autonomy")
    assert not activity.allowed(cfg, "summaries")


@pytest.mark.asyncio
async def test_hosted_chat_only_and_revocation_at_retry(tmp_path, monkeypatch):
    cfg = managed(tmp_path)
    choose(cfg, allow=["replies"])
    calls = []

    async def completion(**kw):
        calls.append(kw["model"])
        assert kw["num_retries"] == 0
        if kw.get("stream"):
            async def stream():
                if False:
                    yield
            return stream()
        choose(cfg, allow=["replies"])
        return SimpleNamespace(choices=[])

    monkeypatch.setattr(openrouter.litellm, "acompletion", completion)
    chat = build_chat_model(cfg)
    util = build_utility_model(cfg)
    assert [t async for t in chat.stream([], activity_purpose="reply")] == []
    with pytest.raises(activity.Denied):
        await anext(chat.stream([]))
    with pytest.raises(activity.Denied):
        await util.complete([])
    assert calls == [cfg.chat_model]
    choose(cfg, "remember", ["replies", "summaries"])
    await util._complete({"model": cfg.utility_model, "messages": []})
    with pytest.raises(activity.Denied):
        await util._complete({"model": cfg.utility_model, "messages": []})
    assert calls == [cfg.chat_model, cfg.utility_model]
    cfg.openrouter_api_key = "replacement"
    assert not activity.allowed(cfg, "reply")
    choose(cfg, allow=["replies"])
    with pytest.raises(activity.Denied):
        await anext(chat.stream([], activity_purpose="reply"))
    assert len(calls) == 2


def failure(kind, **kw):
    return getattr(openrouter.litellm, kind)(message=kind, model="m", llm_provider="openai", **kw)


def answering(monkeypatch, *failures):
    """A server that fails in these ways, one a request, and then answers."""
    calls, left = [], list(failures)

    async def completion(**kw):
        calls.append(kw)
        if left:
            exc = left.pop(0)
            raise exc() if callable(exc) else exc
        if kw.get("stream"):
            async def stream():
                yield SimpleNamespace(choices=[SimpleNamespace(
                    delta=SimpleNamespace(content="hi"), finish_reason="stop")])
            return stream()
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content="hi"), finish_reason="stop")])

    monkeypatch.setattr(openrouter.litellm, "acompletion", completion)
    monkeypatch.setattr(openrouter, "RETRY_WAITS", (0, 0))
    return calls


async def ask(cfg, how):
    """(what she got back, the requests somebody was charged for)"""
    messages = [{"role": "user", "content": "hello there"}]
    with spending(lambda n: None) as spend:
        if how == "reply":
            said = "".join([t async for t in build_chat_model(cfg).stream(
                messages, activity_purpose="reply")])
        else:
            said = await build_utility_model(cfg).complete(messages)
    return said, spend.calls


@pytest.mark.parametrize("how, purpose", [("reply", "reply"), ("utility", "summaries")])
@pytest.mark.parametrize("model", ["openai/m", "lm_studio/m"])
async def test_a_brief_server_error_is_asked_again(tmp_path, monkeypatch, model, how, purpose):
    cfg = managed(tmp_path, model)
    choose(cfg, "remember", ["replies", "summaries"])
    calls = answering(monkeypatch, failure("ServiceUnavailableError"), failure("RateLimitError"))
    # a 503 may have cost something and a 429 was turned away (§17.3)
    assert await ask(cfg, how) == ("hi", 2)
    assert len(calls) == 3 and all(kw["num_retries"] == 0 for kw in calls)
    assert cfg._activity.policy.counts["test", purpose] == 3      # each one was admitted

    calls = answering(monkeypatch, *[failure("ServiceUnavailableError")] * 4)
    with pytest.raises(openrouter.litellm.ServiceUnavailableError):
        await ask(cfg, how)
    assert len(calls) == 3


@pytest.mark.parametrize("how", ["reply", "utility"])
async def test_a_permission_taken_back_between_attempts_stops_the_next(tmp_path, monkeypatch, how):
    cfg = managed(tmp_path, "openai/m")
    choose(cfg, "remember", ["replies", "summaries"])

    def taken_back():
        choose(cfg, "chat", ())
        return failure("ServiceUnavailableError")

    calls = answering(monkeypatch, taken_back)
    with pytest.raises(activity.Denied):
        await ask(cfg, how)
    assert len(calls) == 1


@pytest.mark.parametrize("model, kind", [
    ("openai/m", "BadRequestError"), ("openai/m", "AuthenticationError"),
    ("openai/m", "Timeout"),                 # it has already waited as long as it may
    ("openrouter/m", "ServiceUnavailableError")])
async def test_other_failures_are_not_asked_again(tmp_path, monkeypatch, model, kind):
    cfg = managed(tmp_path, model)
    choose(cfg, allow=["replies"])
    calls = answering(monkeypatch, failure(kind))
    with pytest.raises(getattr(openrouter.litellm, kind)):
        await ask(cfg, "reply")
    assert len(calls) == 1


async def test_a_server_that_names_a_wait_is_given_it_within_reason(tmp_path, monkeypatch):
    cfg = managed(tmp_path, "openai/m")
    choose(cfg, allow=["replies"])
    waits = []

    async def sleep(seconds):
        waits.append(seconds)

    def busy(seconds):
        return failure("RateLimitError", response=httpx.Response(
            429, headers={"retry-after": seconds}, request=httpx.Request("POST", "http://x")))

    calls = answering(monkeypatch, busy("7"))
    monkeypatch.setattr(openrouter.asyncio, "sleep", sleep)
    assert (await ask(cfg, "reply"))[0] == "hi"
    assert waits == [7] and len(calls) == 2
    calls = answering(monkeypatch, busy("3600"))
    with pytest.raises(openrouter.litellm.RateLimitError):
        await ask(cfg, "reply")
    assert waits == [7] and len(calls) == 1


def test_memory_and_background_permissions_are_independent(tmp_path):
    cfg = managed(tmp_path, embed_backend="lm_studio", lmstudio_base_url="https://models.example/v1")
    choose(cfg, "independent", ["replies", "memory", "summaries", "tools"])
    assert not activity.allowed(cfg, "memory")
    assert not activity.allowed(cfg, "autonomy")
    assert not activity.tool_allowed(cfg, "web_search", background=True)
    choose(cfg, "independent", ["replies", "memory", "embeddings", "autonomy", "tools"])
    assert activity.allowed(cfg, "memory")
    assert not activity.allowed(cfg, "summaries")
    assert activity.allowed(cfg, "autonomy")
    assert not activity.tool_allowed(cfg, "take_selfie", background=True)
    assert not activity.tool_allowed(cfg, "research")
    assert activity.tool_allowed(cfg, "read_note", background=True)
    action(cfg, "pause")
    assert not activity.allowed(cfg, "autonomy")
    assert not activity.allowed(cfg, "memory")
    assert activity.allowed(cfg, "reply")
    cfg._activity = activity.Binding(activity.Policy(tmp_path), "test")
    assert cfg._activity.policy.paused
    action(cfg, "resume")
    assert activity.allowed(cfg, "autonomy")
    assert not activity.allowed(cfg, "summaries")


def test_quiet_expires_at_next_host_morning_without_pausing(tmp_path):
    cfg = managed(tmp_path, "gguf/test")
    clock = VirtualClock(dt.datetime(2026, 1, 10, 22, 30).timestamp())
    cfg._activity.policy.clock = clock
    choose(cfg, "independent", ["notify", "memory"])
    action(cfg, "quiet")
    assert activity.quiet(cfg) and not activity.allowed(cfg, "notify")
    assert activity.allowed(cfg, "autonomy") and activity.allowed(cfg, "memory")
    clock.advance(9.5 * 3600)
    assert not activity.quiet(cfg) and activity.allowed(cfg, "notify")


def test_missing_weights_and_unreadable_policy_fail_closed(tmp_path, monkeypatch):
    cfg = managed(tmp_path, "gguf/test/one:Q4_K_M")
    monkeypatch.setattr(gguf, "_recorded", lambda *a: None)
    with pytest.raises(activity.Denied):
        gguf.resolve_model_file(cfg.chat_model, cfg)
    cfg._activity.policy.path.write_text("invalid")
    cfg._activity = activity.Binding(activity.Policy(tmp_path), "test")
    assert cfg._activity.policy.problem and cfg._activity.policy.paused
    assert not activity.allowed(cfg, "memory")
    with pytest.raises(ValueError):
        choose(cfg, "independent", ["tools"])


def test_house_api_stale_tabs_account_change_and_character_isolation(tmp_path):
    registry = CharacterRegistry(tmp_path)
    for name in ("yuri", "mia"):
        registry.add(record(tmp_path, name, enabled=False))
    cfg = Config(data_dir=tmp_path, chat_model="openai_compatible/chat",
                 utility_model="openai_compatible/util",
                 openai_compatible_base_url="https://models.example/private",
                 openai_compatible_api_key="planted-key")
    app = create_host_app(cfg, registry)
    host = app.state.host
    with TestClient(app) as client:
        before = client.get(ROUTE).json()
        assert all(r["review"] for r in before["characters"])
        row = next(r for r in before["characters"] if r["id"] == "yuri")
        body = dict(boot_id=before["boot_id"], revision=before["revision"], id="yuri",
                    token=row["token"], mode="independent", allow=["replies", "autonomy"])
        assert client.post(ROUTE, json=dict(body, token="old")).status_code == 409
        assert client.post(ROUTE, json=dict(body, boot_id="old")).status_code == 409
        result = client.post(ROUTE, json=body)
        assert result.status_code == 200
        assert client.post(ROUTE, json=body).status_code == 409
        assert activity.allowed(host.effective_config(registry.require("yuri")), "autonomy")
        assert not activity.allowed(host.effective_config(registry.require("mia")), "autonomy")
        for private in ("planted-key", "secret", "/private"):
            assert private not in result.text and private not in host.activity.path.read_text()
        assert client.post(ROUTE, json={"action": "pause", "revision": result.json()["revision"],
                                        "boot_id": before["boot_id"]}).json()["paused"]
        assert client.get("/api/house/background").json()["held"]
    assert activity.Policy(tmp_path).paused


def test_one_companion_that_cannot_resume_does_not_strand_the_others(tmp_path):
    """The choice is saved before anyone is told, so an error here said "not done"
    about something that was, and left whoever came after her paused."""
    registry = CharacterRegistry(tmp_path)
    for name in ("yuri", "mia"):
        registry.add(record(tmp_path, name, enabled=False))
    app = create_host_app(Config(data_dir=tmp_path, chat_model="gguf/a", utility_model="gguf/a"),
                          registry)
    told = []

    def runtime(character_id):
        async def permissions_changed(*, mind):
            told.append(character_id)
            if len(told) == 1:
                raise RuntimeError("her goals file is unreadable")
        return SimpleNamespace(permissions_changed=permissions_changed, mind=None,
                               memory_needs_restart=False)
    app.state.host.runtime = runtime
    with TestClient(app) as client:
        before = client.get(ROUTE).json()
        result = client.post(ROUTE, json={"action": "pause", "revision": before["revision"],
                                          "boot_id": before["boot_id"]})
        assert result.status_code == 200 and result.json()["paused"]
    assert sorted(told) == ["mia", "yuri"]


def test_new_character_does_not_acquire_legacy_permissions_on_reboot(tmp_path):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    cfg = Config(data_dir=tmp_path, chat_model="gguf/test")
    host = CharacterHost(cfg, registry)
    assert activity.allowed(host.effective_config(registry.require("yuri")), "autonomy")
    registry.add(record(tmp_path, "mia"))
    reboot = CharacterHost(cfg, registry)
    assert not activity.allowed(reboot.effective_config(registry.require("mia")), "autonomy")


def test_setup_requires_current_choice_before_contact(cfg, tmp_path, monkeypatch):
    cfg = cfg.model_copy(update=dict(data_dir=tmp_path, chat_model="NONE", utility_model="NONE"))
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    host = CharacterHost(cfg, registry)
    client, env = _first_run_client(host.effective_config(registry.require("yuri")), tmp_path, monkeypatch)
    client.app.state.activity_host = host
    client.app.state.house_boot_id = host.boot_id
    client.app.state.house_config = cfg
    client.headers["X-YuriOS-Boot-ID"] = host.boot_id
    calls = []
    monkeypatch.setattr(onboarding, "validate_model",
                        lambda cfg, model: calls.append(model) or ModelCheck(True, "OK"))
    with client:
        body = dict(provider="openrouter", model="test/one", api_key="private")
        plan = dict(revision=host.activity.data["revision"], mode="chat", allow=[])
        assert client.post("/api/onboarding", json=dict(body, activity=plan)).status_code == 400
        assert calls == []
        plan["allow"] = ["replies"]
        body["activity"] = plan
        assert client.post("/api/onboarding", json=body).status_code == 200
        assert client.post("/api/onboarding", json=body).status_code == 409
        assert calls == ["openrouter/test/one"]
        assert "openrouter/test/one" in env.read_text()
        assert "private" not in host.activity.path.read_text()



def test_memory_consent_covers_one_cold_download_and_never_a_replacement(tmp_path, monkeypatch):
    from yurios.app.providers import sentence_tf
    from tests.test_embedder_fallback import _fake_sentence_transformers

    cfg = managed(tmp_path, "gguf/local")
    choose(cfg, "remember", ["memory"])
    try:
        calls = _fake_sentence_transformers(monkeypatch, [], [OSError("uncached")])
        activity.Memory(cfg, sentence_tf.SentenceTFEmbedder(wait=False)).ensure_ready()
        assert len(calls) == 2 and calls[0]["local_files_only"]
        calls = _fake_sentence_transformers(monkeypatch, [], [OSError("deleted")])
        with pytest.raises(activity.Denied):
            activity.Memory(cfg, sentence_tf.SentenceTFEmbedder(wait=False)).ensure_ready()
        assert len(calls) == 1 and calls[0]["local_files_only"]
    finally:
        sentence_tf.reset_shared()


@pytest.mark.asyncio
async def test_replacing_the_same_character_drops_grants(tmp_path):
    registry = CharacterRegistry(tmp_path)
    original = record(tmp_path)
    registry.add(original)
    host = CharacterHost(Config(data_dir=tmp_path, chat_model="openrouter/test"), registry)
    cfg = host.effective_config(original)
    choose(cfg, "independent", ["replies", "autonomy", "tools"])
    before = host.activity.data["revision"]
    await host.reset_activity(original)
    assert before != host.activity.data["revision"]
    for purpose in ("reply", "autonomy", "tools"):
        assert not activity.allowed(cfg, purpose)


def test_unpaired_remote_cannot_grant_or_inspect_activity(tmp_path):
    cfg = Config(data_dir=tmp_path, host="0.0.0.0",
                 owner_token="owner-token-with-at-least-thirty-two-characters")
    app = create_host_app(cfg, CharacterRegistry(tmp_path))
    with TestClient(app, client=("192.0.2.1", 1111)) as client:
        assert client.get(ROUTE).status_code in (401, 403)
        assert client.post(ROUTE, json={"action": "resume"}).status_code in (401, 403)


def test_recheck_autonomous_tools_and_embeddings_at_each_dispatch(tmp_path):
    cfg = managed(tmp_path, "gguf/test", embed_backend="ollama")
    choose(cfg, "independent", ["memory", "tools", "research"])
    seen = []

    def embed(texts):
        seen.extend(texts)
        action(cfg, "pause")
        return [[0.0]]

    guarded = activity.Memory(cfg, SimpleNamespace(embed=embed))
    with pytest.raises(activity.Denied):
        guarded.embed(["first", "second"])
    assert seen == ["first"]
    assert not activity.tool_allowed(cfg, "web_search", background=True)
    assert not activity.tool_allowed(cfg, "write_note")


def test_chat_only_serves_and_saves_text_without_greeting_or_utility(
        cfg, seeded_vault, tmp_path, monkeypatch):
    from tests.conftest import CannedChat
    from yurios.world.main import create_app

    chat = CannedChat("[happy] That sounds good.")
    cfg.chat_model = cfg.utility_model = "openrouter/test"
    cfg.summary_every_n = 1
    cfg.chat_image_input = "auto"
    cfg._activity = activity.Binding(activity.Policy(tmp_path), "test")
    choose(cfg, allow=["replies"])

    class Never:
        async def complete(self, *a, **kw):
            pytest.fail("unexpected utility call")

    asked = []

    async def probe(cfg):
        asked.append(cfg.chat_model)
        return False, "text only"

    monkeypatch.setattr("yurios.app.providers.vision.probe", probe)
    app = create_app(cfg, chat_model=chat, utility_model=Never())
    with TestClient(app) as client:
        assert app.state.rt.mind is None
        assert asked == ["openrouter/test"]      # replies are allowed, so this is too
        assert client.post("/api/greeting", json={"channel": "web"}).json()["message"] is None
        assert not chat.calls
        for text in ("How was your morning?", "What should we have for lunch?"):
            result = client.post("/api/chat", json={"text": text, "channel": "web"})
            assert result.status_code == 200, result.text
            assert "sounds good" in result.json()["message"]["text"]
            action(cfg, "pause")
        assert [params["activity_purpose"] for params in chat.params] == ["reply", "reply"]
    assert "sounds good" in (seeded_vault / "state" / "conversation.jsonl").read_text()


@pytest.mark.asyncio
async def test_dream_research_needs_tools_and_web_and_rechecks_between_pages(tmp_path):
    from yurios.mind.dreamjobs.context import DreamContext
    from unittest.mock import AsyncMock

    cfg = managed(tmp_path, "gguf/test", search_backend="fake")
    search = AsyncMock(return_value=[])
    fetch = AsyncMock(return_value={"text": "page"})
    desk = SimpleNamespace(search=SimpleNamespace(search=search),
                           fetcher=SimpleNamespace(fetch=fetch))
    ctx = DreamContext(vault=None, store=None, clock=VirtualClock(), research=desk, cfg=cfg)
    choose(cfg, "independent", ["tools"])
    assert await ctx.search("query") == []
    assert await ctx.read_page("https://example.org/") == {}
    search.assert_not_awaited()
    fetch.assert_not_awaited()
    choose(cfg, "independent", ["tools", "research"])
    await ctx.search("query")
    search.assert_awaited_once()
    action(cfg, "pause")
    assert await ctx.read_page("https://example.org/") == {}
    fetch.assert_not_awaited()
