"""What each permission reaches, and what must carry on without it (SPEC §44.6).

`test_activity.py` pins who may do what. These pin the rest of the promise: that
an upgrade, a pause, a new speech model or a closed memory server costs her only
what the owner took away, and that nothing said meanwhile is lost.
"""
from __future__ import annotations

import asyncio
import datetime
import sys
import threading
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient

from yurios import activity
from yurios.app.memory.reindex import _embedder_id, catch_up, reindex
from yurios.app.memory.store import FileMemoryStore, Record
from yurios.app.providers import gguf, reach, sentence_tf
from yurios.characters import CharacterRegistry
from yurios.kernel.clock import Clock, VirtualClock
from yurios.mind.knowledge import KnowledgeStore
from yurios.mind.vaultio import MindVault
from yurios.models import ModelCheck
from yurios.world.config import Config
from yurios.world.host.hosting import CharacterHost
from yurios.world.main import create_app
from yurios.world.routes import onboarding
from yurios.world.tools.client import MultiToolRunner
from yurios.world.tools.fakes import FakeToolRunner

from .conftest import SIM_START, CannedChat, FakeEmbedder, FakeUtility, make_mind
from .test_activity import action, choose, managed
from .test_delivery_chain import _house
from .test_embedder_fallback import _fake_sentence_transformers
from .test_host import record
from .test_model_setup import _first_run_client

LOCAL = "gguf/x/y:Q4_K_M"
EVERYTHING = ["replies", "reply_tools", "summaries", "autonomy", "memory", "research",
              "images", "tools", "notify", "voice"]


def _bind(cfg, tmp_path, mode="remember", allow=("memory",), *, clock=None, model=LOCAL):
    root = tmp_path / "house"
    root.mkdir(exist_ok=True)
    cfg.chat_model = cfg.utility_model = model
    cfg.embed_dim = FakeEmbedder.dim
    cfg._activity = activity.Binding(activity.Policy(root, clock=clock), "test")
    choose(cfg, mode, allow)
    return cfg


def _until(found, timeout: float = 5.0):
    """What `found` answers once it is true: the work behind a reply is another task's."""
    end = time.monotonic() + timeout
    while not (answer := found()) and time.monotonic() < end:
        time.sleep(0.02)
    assert answer, "it never happened"
    return answer


def _say(client, text: str):
    result = client.post("/api/chat", json={"text": text, "channel": "web"})
    assert result.status_code == 200, result.text
    return result


def _journal(vault) -> str:
    return "\n".join(p.read_text() for p in sorted((vault / "memory/episodic").glob("*.md")))


# ---- an approval covers what it was given for, and nothing else -------------------

@pytest.mark.parametrize("field, value, lost", [
    ("tts_backend", "qwen3_tts", {"voice"}),
    ("stt_backend", "fake", {"voice"}),
    ("search_backend", "fake", {"research"}),
    ("selfie_backend", "openrouter", {"images"}),
    ("embed_model", "somebody/else", {"memory"}),
    ("lmstudio_base_url", "http://192.168.1.9:1234/v1", set()),      # she doesn't use it
])
def test_a_changed_part_voids_only_what_rests_on_it(tmp_path, field, value, lost):
    cfg = managed(tmp_path, "openrouter/v/m", search_backend="searxng", selfie_backend="mock")
    choose(cfg, "independent", EVERYTHING)
    before = cfg._activity.grants(cfg)
    setattr(cfg, field, value)
    assert before - cfg._activity.grants(cfg) == lost
    assert cfg._activity.lapsed(cfg) is bool(lost)
    assert cfg._activity.mode(cfg) == "independent" and activity.allowed(cfg, "reply")


@pytest.mark.parametrize("field, value", [
    ("chat_model", "openrouter/v/other"), ("openrouter_api_key", "another-account")])
def test_another_chat_model_or_account_inherits_nothing(tmp_path, field, value):
    cfg = managed(tmp_path, "openrouter/v/m", selfie_backend="mock")
    choose(cfg, "independent", EVERYTHING)
    setattr(cfg, field, value)
    assert cfg._activity.mode(cfg) == "chat"
    for purpose in ("reply", "autonomy", "summaries", "images", "tools", "notify"):
        assert not activity.allowed(cfg, purpose), purpose


def test_re_approving_reaches_a_camera_that_is_already_built(tmp_path):
    from yurios.world.selfies import build_forge

    cfg = managed(tmp_path, "openrouter/a", selfie_backend="openrouter")
    choose(cfg, "chat", ["replies", "images"])
    forge, _ = build_forge(cfg)
    camera = next(v for v in vars(forge).values() if hasattr(v, "activity_route"))
    cfg.chat_model = "openrouter/b"
    with pytest.raises(activity.Denied):
        activity.check(cfg, "images", camera.activity_route)
    choose(cfg, "chat", ["replies", "images"])
    activity.check(cfg, "images", camera.activity_route)
    cfg.openrouter_api_key = "another-account"         # the camera still holds the old key
    choose(cfg, "chat", ["replies", "images"])
    with pytest.raises(activity.Denied):
        activity.check(cfg, "images", camera.activity_route)


# ---- upgrading ----------------------------------------------------------------------

def _upgraded(tmp_path, **kw):
    registry = CharacterRegistry(tmp_path)
    registry.add(record(tmp_path))
    host = CharacterHost(Config(_env_file=None, data_dir=tmp_path, openrouter_api_key="k", **kw),
                         registry)
    return host, host.effective_config(registry.require("yuri"))


def test_an_upgrade_keeps_an_online_companion_answering(tmp_path):
    host, cfg = _upgraded(tmp_path, chat_model="openrouter/v/m", utility_model="openrouter/v/m",
                          search_backend="searxng", selfie_backend="openrouter")
    for purpose in ("reply", "voice", "memory", "reply_tools", "research"):
        assert activity.allowed(cfg, purpose), purpose
    for purpose in ("autonomy", "summaries", "images"):       # would spend money unasked
        assert not activity.allowed(cfg, purpose), purpose
    assert next(iter(host.activity.data["characters"].values()))["review"]


def test_an_upgrade_leaves_a_local_companion_exactly_as_she_was(tmp_path):
    host, cfg = _upgraded(tmp_path, chat_model=LOCAL, utility_model=LOCAL,
                          search_backend="searxng", selfie_backend="mock")
    for purpose in ("reply", "voice", "memory", "reply_tools", "research", "autonomy",
                    "summaries", "images", "tools", "notify"):
        assert activity.allowed(cfg, purpose), purpose
    assert not next(iter(host.activity.data["characters"].values()))["review"]


# ---- pause: what you ask for goes on, and nothing is lost -----------------------------

def test_a_pause_stops_her_own_work_and_not_what_is_asked_for(tmp_path):
    cfg = managed(tmp_path, LOCAL, search_backend="searxng", selfie_backend="mock")
    choose(cfg, "independent", EVERYTHING)
    action(cfg, "pause")
    for tool in ("web_search", "take_selfie", "set_timer"):
        assert activity.tool_allowed(cfg, tool), tool
        assert not activity.tool_allowed(cfg, tool, background=True), tool
    assert activity.allowed(cfg, "recall")
    for purpose in ("memory", "summaries", "autonomy", "notify"):
        assert not activity.allowed(cfg, purpose), purpose
        assert activity.held(cfg, purpose), purpose
    ticket = activity.autonomous.set(True)
    try:
        with pytest.raises(activity.Denied):
            activity.check(cfg, "research")
    finally:
        activity.autonomous.reset(ticket)


class Reader(FakeUtility):
    def __init__(self):
        super().__init__()
        self.calls = 0

    async def complete(self, *args, **kw):
        self.calls += 1
        return "They have been talking about tea."


def test_a_pause_holds_memory_work_until_resumed(cfg, seeded_vault, tmp_path):
    cfg.summary_every_n = 1
    reader = Reader()
    app = create_app(_bind(cfg, tmp_path), chat_model=CannedChat("[happy] Lovely."),
                     utility_model=reader, embedder=FakeEmbedder())
    with TestClient(app) as client:
        rt = app.state.rt
        store = rt.brain.state.store
        _say(client, "I like jasmine tea")
        _until(lambda: reader.calls and store.index.count() and not rt.brain.state.writes.queue)
        rows, read = store.index.count(), reader.calls
        action(cfg, "pause")
        _say(client, "My cat is called Biscuit")
        _until(lambda: rt.brain.state.writes.queue)
        assert reader.calls == read and store.index.count() == rows
        assert "Biscuit" in _journal(seeded_vault)
        # a paused companion still remembers, for the replies you ask for
        assert client.portal.call(store.arecall, "I like jasmine tea", 3)

        action(cfg, "resume")
        client.portal.call(lambda: rt.permissions_changed(mind=False))
        _until(lambda: reader.calls > read and not rt.brain.state.writes.queue)
        _until(lambda: not store.index.behind())
        texts = [chunk.text for chunk in store.index.all() if chunk.kind == "turn"]
        # both are there, and the one indexed before the pause was not done twice
        assert [sum(word in text for text in texts) for word in ("jasmine", "Biscuit")] == [1, 1]


# ---- memory search off, or its server away ---------------------------------------------

def test_what_was_said_while_memory_was_off_is_found_once_it_is_on(cfg, seeded_vault, tmp_path):
    _bind(cfg, tmp_path, "chat", ())
    for mode, allow in (("chat", ()), ("remember", ("memory",))):
        choose(cfg, mode, allow)
        app = create_app(cfg, chat_model=CannedChat("[happy] Lovely."),
                         utility_model=FakeUtility(), embedder=FakeEmbedder())
        with TestClient(app) as client:
            store = app.state.rt.brain.state.store
            if mode == "chat":
                _say(client, "My cat is called Biscuit")
                _until(store.index.behind)
                assert not store.recall("My cat is called Biscuit", 3)
            else:
                _until(lambda: not store.index.behind())
                found = store.recall("My cat is called Biscuit", 3)
                assert sum("Biscuit" in m.text for m in found) == 1


def test_summaries_do_not_need_memory_search(cfg, seeded_vault, tmp_path, caplog):
    cfg.summary_every_n = 1
    app = create_app(_bind(cfg, tmp_path, allow=()), chat_model=CannedChat("[happy] Lovely."),
                     utility_model=Reader(), embedder=FakeEmbedder())
    with TestClient(app) as client:
        _say(client, "I like jasmine tea")
        _until(lambda: "talking about tea" in app.state.rt.brain.state.store.read_summary())
    assert not [r for r in caplog.records if r.levelname == "ERROR"]


class Away(FakeEmbedder):
    def embed(self, texts):
        raise httpx.ConnectError("Connection refused")


def test_a_memory_server_that_goes_away_costs_a_search_and_never_a_reply(
        cfg, seeded_vault, tmp_path):
    cfg.embed_backend = "lm_studio"
    app = create_app(_bind(cfg, tmp_path), chat_model=CannedChat("[happy] Hi."),
                     utility_model=FakeUtility(), embedder=FakeEmbedder())
    with TestClient(app) as client:
        store = app.state.rt.brain.state.store
        _say(client, "I like jasmine tea")
        _until(store.index.count)
        store.embedder.backend = Away()
        _say(client, "My cat is called Biscuit")
        _until(store.index.behind)
        store.embedder.backend = FakeEmbedder()
        _say(client, "What did I say?")                # the first answer it gives catches her up
        _until(lambda: not store.index.behind())
        assert any("Biscuit" in m.text for m in store.recall("My cat is called Biscuit", 3))


@pytest.mark.parametrize("in_a_house", [False, True])
def test_a_closed_memory_server_costs_neither_her_start_nor_the_index(
        cfg, seeded_vault, tmp_path, in_a_house):
    """The index was built by another embedder, and the one that has to rebuild it
    is not answering. It used to be wiped first, and then she would not start."""
    from yurios.app.memory.index import ChunkIndex

    days = seeded_vault / "memory" / "episodic"
    days.mkdir(parents=True, exist_ok=True)
    (days / "2026-07-01.md").write_text("# 2026-07-01\n\n### 10:01 Sam: I like jasmine tea\n")
    reindex(seeded_vault, FakeEmbedder(), FakeEmbedder.dim, embedder_id="somebody:else")
    cfg.embed_backend, cfg.embed_dim = "lm_studio", FakeEmbedder.dim
    if in_a_house:
        _bind(cfg, tmp_path)
    app = create_app(cfg, chat_model=CannedChat("[happy] Hi."), utility_model=FakeUtility(),
                     embedder=Away())
    with TestClient(app) as client:
        rt = app.state.rt
        index = rt.brain.state.store.index
        rows = index.count()
        assert rows and index.stale
        _say(client, "Which tea do I like?")
        if in_a_house:
            rt.brain.state.store.embedder.backend = FakeEmbedder()
        else:
            rt.brain.state.store.embedder = FakeEmbedder()
        client.portal.call(rt._server_recovered, [])          # it is back
        _until(lambda: not index.stale)
        assert index.count() >= rows
    again = ChunkIndex(seeded_vault / "memory/index/chunks.db", dim=FakeEmbedder.dim)
    assert again.stored_embedder_id == _embedder_id(cfg)
    again.close()


def test_a_replaced_reply_leaves_the_journal_too_when_nothing_was_indexed(
        cfg, seeded_vault, tmp_path):
    """SPEC §39.3 with memory search off: there is no row to say where the line is."""
    from yurios.app.memory.store import FileMemoryStore, Record

    store = FileMemoryStore(seeded_vault, activity.Memory(_bind(cfg, tmp_path, "chat", ())),
                            embed_dim=FakeEmbedder.dim)

    def said(reply):
        return Record(session_id="s", turn_index=1, ts=datetime.datetime.now(datetime.UTC),
                      user_msg="What shall we eat?", reply=reply)

    async def talk():
        await store.remember(said("Soup, I think."))
        await store.refile(said("Pancakes, obviously."))
    asyncio.run(talk())
    journal = _journal(seeded_vault)
    assert "Pancakes" in journal and "Soup" not in journal
    assert journal.count("What shall we eat?") == 1
    store.index.close()


async def test_a_night_without_memory_search_keeps_its_facts_and_is_read_once(
        cfg, seeded_vault, tmp_path):
    clock = VirtualClock(start=SIM_START.timestamp())
    days = seeded_vault / "memory" / "episodic"
    days.mkdir(parents=True, exist_ok=True)
    day = (SIM_START - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    (days / f"{day}.md").write_text(f"# {day}\n\n### 10:00 Sam: my cat is called Biscuit\n")
    _, rt = _house(_bind(cfg, tmp_path, "independent", (), clock=clock), seeded_vault, clock)
    dream, reads = rt.mind.dreams._consolidator, []

    async def summarise(messages, **kw):
        reads.append(messages)
        return "- Sam has a cat called Biscuit."
    dream.utility = summarise
    report = await dream.consolidate()
    assert report.days_processed == [day] and len(reads) == 1
    facts = seeded_vault / "memory" / "semantic" / "facts.md"
    assert "Biscuit" in facts.read_text()
    index = rt.brain.state.store.index
    assert index.behind() and not index.count()
    await dream.consolidate()
    assert len(reads) == 1, "the same day was paid for twice"


async def test_a_document_waits_unread_until_it_can_be_indexed(cfg, seeded_vault, tmp_path):
    clock = VirtualClock(start=SIM_START.timestamp())
    _, rt = _house(_bind(cfg, tmp_path, "independent", EVERYTHING, clock=clock),
                   seeded_vault, clock)
    knowledge, reads = rt.mind.knowledge, []
    embedder = rt.brain.state.store.embedder
    knowledge.embedder = embedder

    async def context(messages, **kw):
        reads.append(messages)
        return "About tide pools."
    knowledge.utility = context
    choose(cfg, "independent", [p for p in EVERYTHING if p != "memory"])
    knowledge.shelve("tides.md", "# Tide pools\n\nAnemones close when the tide goes out.\n")
    assert (await knowledge.ingest("page.md", "# A page\n\nSomething found.\n")).chunks == 0
    for _ in range(5):
        record = await rt.mind.tick()
        assert (record.get("acted") or {}).get("what") != "knowledge.ingest"
        clock.advance(max(rt.mind.cadence(), 1.0))
    assert not reads and len(knowledge.pending_docs()) == 2

    choose(cfg, "independent", EVERYTHING)
    assert len(await knowledge.scan()) == 2
    assert reads and not knowledge.pending_docs()


@pytest.mark.parametrize("how", ["memory off", "paused"])
async def test_a_document_the_owner_cut_short_is_read_once_it_is_allowed(cfg, tmp_path, how):
    """A refusal partway through is not a broken file, which is marked read."""
    _bind(cfg, tmp_path, "independent", EVERYTHING)

    class CutShort(FakeEmbedder):
        calls = 0

        def embed(self, texts):
            self.calls += 1
            if self.calls == 2:
                if how == "paused":
                    action(cfg, "pause")
                else:
                    choose(cfg, "independent", [p for p in EVERYTHING if p != "memory"])
            return super().embed(texts)

    backend = CutShort()
    knowledge = KnowledgeStore(MindVault(tmp_path / "vault"), activity.Memory(cfg, backend),
                               VirtualClock(start=SIM_START.timestamp()), chunk_chars=200)
    for name in ("moss.md", "tides.md"):
        knowledge.shelve(name, "\n\n".join(f"{name} part {i} " + "x" * 150 for i in range(4)))
    assert await knowledge.scan() == []
    assert knowledge.pending_docs() == ["moss.md", "tides.md"] and not knowledge._rows()
    asked = backend.calls
    assert await knowledge.scan() == [] and backend.calls == asked     # and no retry loop

    if how == "paused":
        action(cfg, "resume")
    else:
        choose(cfg, "independent", EVERYTHING)
    assert [(r.doc, r.chunks) for r in await knowledge.scan()] == [("moss.md", 4), ("tides.md", 4)]
    assert not knowledge.pending_docs() and len(knowledge._rows()) == 8


async def test_catching_up_leaves_what_another_resident_said_alone(seeded_vault):
    """The journal tags a resident's line `[peer] `; the row made as it was said
    has no tag, and is the same line."""
    class Server(FakeEmbedder):
        away = False

        def embed(self, texts):
            if self.away:
                raise ConnectionError("closed")
            return super().embed(texts)

    server = Server()
    store = FileMemoryStore(seeded_vault, server, None, char_name="Yuri", user_name="Sam",
                            embed_dim=server.dim)
    hana = {"id": "hana", "name": "Hana", "is_user": False}
    said = [("I love roasted matcha", hana), ("My cat is called Biscuit", None),
            ("The garden is lovely", hana)]
    for i, (text, speaker) in enumerate(said):
        server.away = i == 2
        await store.remember(Record("s1", i, text, "Mm.", ts=SIM_START, speaker=speaker))
    server.away = False
    assert store.index.behind() and store.index.count() == 2
    while catch_up(seeded_vault, server, store.index):
        pass
    texts = [chunk.text for chunk in store.index.all() if chunk.kind == "turn"]
    assert [sum(text in row for row in texts) for text, _ in said] == [1, 1, 1]


async def test_a_pause_partway_through_a_night_does_not_lose_the_day(cfg, seeded_vault, tmp_path):
    clock = VirtualClock(start=SIM_START.timestamp())
    days = seeded_vault / "memory" / "episodic"
    days.mkdir(parents=True, exist_ok=True)
    day = (SIM_START - datetime.timedelta(days=1)).strftime("%Y-%m-%d")
    (days / f"{day}.md").write_text(f"# {day}\n\n### 10:00 Sam: my cat is called Biscuit\n")
    _, rt = _house(_bind(cfg, tmp_path, "independent", EVERYTHING, clock=clock),
                   seeded_vault, clock)
    dream = rt.mind.dreams._consolidator

    async def refused(messages, **kw):
        action(cfg, "pause")
        activity.check(cfg, "autonomy")
    dream.utility = refused
    with pytest.raises(activity.Denied):
        await dream.consolidate()
    assert dream.backlog() == [day]


def test_a_refused_download_is_asked_about_again(tmp_path, monkeypatch):
    """The weights are shared by the house. One companion being refused them used
    to be the answer for every other until a restart."""
    first = managed(tmp_path, LOCAL)
    choose(first, "remember", ["memory"])
    first._activity.policy.memory_ticket("test").unlink()          # her approval is used up
    second = first.model_copy()
    second._activity = activity.Binding(first._activity.policy, "second")
    choose(second, "remember", ["memory"])
    try:
        _fake_sentence_transformers(monkeypatch, [], [OSError("uncached")] * 2)
        with pytest.raises(activity.Denied):
            activity.Memory(first, sentence_tf.SentenceTFEmbedder(wait=False)).ensure_ready()
        memory = activity.Memory(second, sentence_tf.SentenceTFEmbedder(wait=False))
        memory.ensure_ready()
        assert memory.ready
    finally:
        sentence_tf.reset_shared()


# ---- servers on another computer ---------------------------------------------------------

def test_an_approved_server_elsewhere_is_watched_and_pinned_like_one_here(tmp_path):
    from yurios.app.main import _lmstudio_ids

    cfg = managed(tmp_path, "lm_studio/m", lmstudio_base_url="http://192.168.1.20:1234/v1")
    assert not reach.links_for(cfg, embed=False) and not _lmstudio_ids(cfg, chat=True, embed=False)
    assert not activity.contactable(cfg, cfg.chat_model)
    choose(cfg, "independent", ["replies", "summaries"])
    assert [link.provider for link in reach.links_for(cfg, embed=False)] == ["lmstudio"]
    assert _lmstudio_ids(cfg, chat=True, embed=False) == ["m", "m"]
    assert activity.contactable(cfg, cfg.chat_model)


def test_an_online_model_is_asked_about_pictures_once_replies_are_allowed(
        cfg, seeded_vault, tmp_path, monkeypatch):
    async def probe(cfg):
        return True, "takes images"

    monkeypatch.setattr("yurios.app.providers.vision.probe", probe)
    cfg.chat_image_input = "auto"
    _bind(cfg, tmp_path, "chat", (), model="openrouter/v/sees")
    app = create_app(cfg, embedder=FakeEmbedder())
    with TestClient(app) as client:
        rt = app.state.rt
        assert not rt.image_input and "waiting" in rt.image_input_status
        monkeypatch.setattr(rt.connection, "ask_again", lambda: None)
        choose(cfg, "chat", ["replies"])
        client.portal.call(lambda: rt.permissions_changed(mind=False))
        _until(lambda: rt.image_input)


# ---- quiet, and promises without a mind ----------------------------------------------------

async def _tick_until(rt, clock, end):
    ticks = 0
    while clock.now() < end:
        await rt.mind.tick()
        ticks += 1
        assert ticks < 2000, "a held promise must not keep her ticking"
        clock.advance(max(rt.mind.cadence(), 1.0))
        rt.timers.poll()


async def test_quiet_holds_a_reminder_without_stopping_her_work(cfg, seeded_vault, tmp_path):
    clock = VirtualClock(start=SIM_START.replace(hour=22).timestamp())
    _, rt = _house(_bind(cfg, tmp_path, "independent", EVERYTHING, clock=clock),
                   seeded_vault, clock)
    rt.goals = rt.mind.goals
    action(cfg, "quiet")
    morning = cfg._activity.policy.data["quiet_until"]
    rt.timers.add(id="t1", label="take the bread out", seconds=600)
    rt.mind.goals.add("write a page about tide pools", kind="curiosity", priority=.9,
                      provenance="judgement:own")
    acted = []
    real = rt.mind.tick

    async def tick():
        record = await real()
        acted.append((record.get("acted") or {}).get("what"))
        return record
    rt.mind.tick = tick

    def told():
        return [e for e in rt.transcript if str(e.get("delivery_id", "")).startswith("timer:t1")]
    await _tick_until(rt, clock, morning - 60)
    assert not told()
    assert any(what not in (None, "speak", "idle", "noted") for what in acted), acted
    await _tick_until(rt, clock, morning + 900)
    assert len(told()) == 1


@pytest.mark.parametrize("mode", ["chat", "paused"])
def test_a_reminder_is_kept_without_a_mind(cfg, seeded_vault, tmp_path, mode):
    _bind(cfg, tmp_path, "chat" if mode == "chat" else "independent", EVERYTHING)
    if mode == "paused":
        action(cfg, "pause")
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=FakeEmbedder())
    with TestClient(app) as client:
        rt = app.state.rt
        assert rt.mind is None
        client.portal.call(lambda: rt.timers.add(id="t1", label="tea", seconds=0.05))
        line = _until(lambda: [e for e in rt.transcript if "tea" in e["text"]])
        assert line[0]["proactive"] and line[0]["text"] == "Your timer is up: tea."
        _until(lambda: not rt.timers._timers)          # delivered, so off the board
    assert len(line) == 1


def test_a_reminder_she_had_noticed_is_kept_when_she_is_paused(cfg, seeded_vault, tmp_path):
    _bind(cfg, tmp_path, "independent", EVERYTHING)
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=FakeEmbedder())
    with TestClient(app) as client:
        rt = app.state.rt
        due = rt.clock.now() - 1
        rt.mind._pending_announce = [{"id": "t1", "label": "tea", "due": due}]
        action(cfg, "pause")
        client.portal.call(lambda: rt.permissions_changed(mind=True))
        _until(lambda: [e for e in rt.transcript if e["text"] == "Your timer is up: tea."])
        assert rt.mind_status == "paused" and not rt.mind._pending_announce


async def test_a_paused_mind_with_something_waiting_does_not_freeze_the_house(
        cfg, seeded_vault, tmp_path):
    _bind(cfg, tmp_path, "chat", ())
    mind = make_mind(cfg, seeded_vault, clock=Clock()).mind
    ticks, real = 0, mind.tick

    async def tick():
        nonlocal ticks
        ticks += 1
        assert ticks < 1000, "spinning"
        return await real()
    mind.tick = tick
    mind.bus.wake.set()
    task = asyncio.create_task(mind.run())
    beats = 0
    for _ in range(50):
        await asyncio.sleep(0.001)
        beats += 1
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    assert beats == 50 and ticks <= 2


async def test_going_back_to_the_approved_model_starts_her_mind_again(tmp_path):
    host, cfg = _upgraded(tmp_path, chat_model=LOCAL, utility_model=LOCAL)
    companion = host.registry.require("yuri")
    seen = []

    async def retune(wanted):
        for key, value in wanted.items():
            setattr(cfg, key, value)
        return {"applied": []}

    async def permissions_changed(*, mind):
        seen.append(mind and activity.allowed(cfg, "autonomy"))
    host.runtime = lambda _: SimpleNamespace(cfg=cfg, retune=retune,
                                             permissions_changed=permissions_changed)
    for model in ("gguf/b/b:Q4_K_M", ""):
        companion.models.chat = model
        await host.retune(companion)
    assert seen == [False, True]


# ---- first run, and downloads ------------------------------------------------------------------

def _setup_page(tmp_path, monkeypatch, companion=None):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    data = tmp_path / "data"
    base = Config(_env_file=None, data_dir=data, chat_model="NONE", utility_model="NONE")
    registry = CharacterRegistry(data)
    registry.add(companion(data) if companion else record(data))
    host = CharacterHost(base, registry)
    client, env = _first_run_client(host.effective_config(registry.require("yuri")), tmp_path,
                                    monkeypatch, "CHAT_MODEL=NONE\n")
    client.app.state.activity_host = host
    client.app.state.house_boot_id = host.boot_id
    client.app.state.house_config = base
    client.headers["X-YuriOS-Boot-ID"] = host.boot_id
    monkeypatch.setattr(onboarding, "validate_model", lambda cfg, model: ModelCheck(True, "OK"))
    return client, host, env, data


def test_a_choice_at_setup_holds_for_a_companion_with_her_own_voice(cfg, tmp_path, monkeypatch):
    def with_a_voice(root):
        companion = record(root)
        companion.voice.tts_backend = "qwen3_tts"
        return companion

    client, host, env, data = _setup_page(tmp_path, monkeypatch, with_a_voice)
    with client:
        plan = dict(revision=host.activity.data["revision"], mode="remember",
                    allow=["replies", "summaries", "memory", "voice"])
        assert client.post("/api/onboarding", json=dict(
            provider="openrouter", model="v/m", api_key="k", activity=plan)).status_code == 200
    after = CharacterHost(Config(_env_file=env, data_dir=data), CharacterRegistry(data))
    her = after.effective_config(after.registry.require("yuri"))
    for purpose in ("reply", "summaries", "memory", "voice"):
        assert activity.allowed(her, purpose), purpose
    assert not her._activity.lapsed(her)


def test_a_second_choice_from_the_same_page_is_not_refused(cfg, tmp_path, monkeypatch):
    client, host, _env, _data = _setup_page(tmp_path, monkeypatch)

    async def room(*_):
        return None

    def broken(cfg, model):
        raise OSError("network down")
    monkeypatch.setattr(onboarding, "check_yuricore_space", room)
    monkeypatch.setattr(onboarding, "download_gguf", broken)
    with client:
        plan = dict(client.get("/api/onboarding").json()["activity"], mode="chat", allow=[])
        plan = {key: plan[key] for key in ("revision", "mode", "allow")}
        first = client.post("/api/onboarding", json=dict(model="gguf/a/b:Q8_0", activity=plan))
        assert first.status_code == 200
        _until(lambda: client.get("/api/onboarding").json()["download"]["state"] == "failed")
        plan["revision"] = first.json()["activity"]["revision"]
        assert plan["revision"] == client.get("/api/onboarding").json()["activity"]["revision"]
        assert client.post("/api/onboarding", json=dict(
            model="gguf/a/b:Q4_K_M", activity=plan)).status_code == 200


def test_a_download_started_by_saving_settings_can_be_resumed(tmp_path, monkeypatch):
    from yurios.desktop.routes import settings

    asked = []
    monkeypatch.setattr(gguf, "choose_download", lambda model, cfg: asked.append(cfg))
    house = Config(_env_file=None, data_dir=tmp_path, chat_model=LOCAL, utility_model=LOCAL)
    settings._start_gguf_downloads(house, {"CHAT_MODEL": LOCAL}, ["CHAT_MODEL"])
    assert asked[0]._explicit_transfer and not house._explicit_transfer
    marker = lambda: list(tmp_path.glob("transfer-*.pending"))      # noqa: E731
    with activity.transfer(asked[0], "file"):
        assert marker()
        hers = house.model_copy()                      # after a restart partway
        hers._activity = activity.Binding(activity.Policy(tmp_path), "yuri")
        with activity.transfer(hers, "file"):
            pass
    with pytest.raises(activity.Denied, match="House settings"), activity.transfer(hers, "file"):
        pass


# ---- other people's tool servers -------------------------------------------------------------------

async def test_extra_tool_servers_start_when_tools_are_allowed_and_not_before(
        cfg, seeded_vault, tmp_path, monkeypatch):
    from yurios.world.tools import client as tools

    started = []

    class Server(FakeToolRunner):
        def __init__(self, command=None, env=None):
            super().__init__()
            self.command = command

        async def start(self):
            started.append(self.command or "hers")
            if self.command is None:
                return await super().start()
            return [tools.ToolSpec("fetch_page", "read a page", {}),
                    tools.ToolSpec("set_timer", "not hers", {})]

    monkeypatch.setattr(tools, "McpToolRunner", Server)
    servers = tmp_path / "mcp-servers.json"
    servers.write_text('{"mcpServers": {"extra": {"command": "extra-server", "trusted": false}}}')
    cfg.tools_backend, cfg.mcp_servers = "mcp", str(servers)
    _bind(cfg, tmp_path, "chat", ())
    rt = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                    embedder=FakeEmbedder()).state.rt
    await rt.start_async()
    try:
        await asyncio.wait_for(rt.tools_settled.wait(), 5)
        assert started == ["hers"] and "fetch_page" not in rt.guard._rates

        choose(cfg, "chat", ["reply_tools"])
        await rt.permissions_changed(mind=False)
        async with asyncio.timeout(5):
            while "fetch_page" not in rt.guard._rates:
                await asyncio.sleep(0.01)
        runner = rt._tool_runner
        assert isinstance(runner, MultiToolRunner) and len(started) == 2
        assert runner.server_of("fetch_page") == "extra"
        assert runner.server_of("set_timer") == "yurios"       # hers cannot be shadowed
        assert runner.untrusted_tools == {"fetch_page"}
        await rt.permissions_changed(mind=False)
        await asyncio.sleep(0.05)
        assert len(started) == 2
    finally:
        await rt.stop_async()


def test_missing_policy_after_adoption_never_runs_upgrade_again(tmp_path):
    host, cfg = _upgraded(tmp_path, chat_model=LOCAL, utility_model=LOCAL)
    assert activity.allowed(cfg, "autonomy")
    choose(cfg, "chat")
    action(cfg, "pause")
    host.activity.path.unlink()
    after = CharacterHost(host.base, host.registry)
    cfg = after.effective_config(after.registry.require("yuri"))
    assert after.activity.paused and not after.activity.problem
    assert cfg._activity.mode(cfg) == "chat"
    action(cfg, "resume")
    assert not cfg._activity.grants(cfg)
    assert not activity.allowed(cfg, "autonomy")
    assert not activity.allowed(cfg, "voice")


@pytest.mark.parametrize("change", [
    {"openai_compatible_base_url": "https://new.example/v1"},
    {"openai_compatible_api_key": "other-account"},
])
def test_live_compatible_profile_replaces_both_providers_and_lapses_consent(tmp_path, change):
    from yurios.world import rewire

    cfg = managed(tmp_path, "openai_compatible/test",
                  openai_compatible_base_url="https://old.example/v1",
                  openai_compatible_api_key="old-account")
    choose(cfg, "independent", ["replies", "autonomy", "summaries"])
    assert activity.allowed(cfg, "reply")
    state = SimpleNamespace(chat=None, utility=object())
    wanted = cfg.model_copy(update=change)
    applied = rewire.apply(state, cfg, rewire.differences(cfg, rewire.snapshot(wanted)))
    assert applied == list(change)
    for provider in (state.chat, state.utility):
        assert provider.api_base == wanted.openai_compatible_base_url
        assert provider.api_key == wanted.openai_compatible_api_key
    assert cfg._activity.lapsed(cfg)
    for purpose in ("reply", "summaries", "autonomy"):
        assert not activity.allowed(cfg, purpose)


def test_setup_requires_review_of_the_actual_profile_before_either_probe(tmp_path, monkeypatch):
    from yurios.characters import ConnectionProfile

    client, host, env, data = _setup_page(tmp_path, monkeypatch)
    profile = host.registry.require("yuri").connection.profile
    calls = []

    def validate(cfg, model):
        calls.append((cfg.openai_compatible_base_url, cfg.openai_compatible_api_key))
        return ModelCheck(True, "OK")

    monkeypatch.setattr(onboarding, "validate_model", validate)
    plan = dict(revision=host.activity.data["revision"], mode="independent",
                allow=["replies", "autonomy"])
    body = dict(provider="openai_compatible", model="test", api_key="typed-key",
                base_url="https://selected.example/v1", activity=plan)
    with client:
        for server in ("profile.example", "changed.example"):
            host.connections.upsert(ConnectionProfile(name=profile, endpoint=f"https://{server}/v1"))
            response = client.post("/api/onboarding", json=body)
            assert response.status_code == 409, response.text
            assert not calls and "typed-key" not in response.text
            review = response.json()["detail"]["review"]
            assert server in review["chat"] and "selected.example" in review["house"]
            plan["token"] = review["token"]
        saved = client.post("/api/onboarding", json=body)
        assert saved.status_code == 200, saved.text
        assert calls == [("https://selected.example/v1", "typed-key"),
                         ("https://changed.example/v1", "")]
    after = CharacterHost(Config(_env_file=env, data_dir=data), CharacterRegistry(data))
    cfg = after.effective_config(after.registry.require("yuri"))
    assert cfg.openai_compatible_base_url == "https://changed.example/v1"
    assert activity.allowed(cfg, "reply") and activity.allowed(cfg, "autonomy")


def test_hands_only_offer_approved_tools_even_in_the_held_list(tmp_path):
    from yurios.mind.hands import Hands

    cfg = managed(tmp_path, LOCAL, search_backend="fake", selfie_backend="mock",
                  mind_tool_allowlist="web_search,read_note,take_selfie")
    hands = Hands(cfg=cfg, clock=VirtualClock(), guard=object(), runner=object())

    def offer(present=False):
        return hands.offer(state="awake", pressure=0, user_present=present)

    assert not hands.enabled and not offer()
    choose(cfg, "independent", ["tools"])
    assert hands.enabled and offer().tools == ("read_note",)
    assert not offer(True).held
    choose(cfg, "independent", ["tools", "research"])
    assert offer().tools == ("web_search", "read_note")
    assert offer(True).held == ("web_search",)
    action(cfg, "pause")
    assert not hands.enabled and not offer()


async def test_dream_rechecks_hands_switches_and_allowlist_before_each_call(tmp_path):
    from unittest.mock import AsyncMock

    from yurios.mind.dreamjobs.context import DreamContext
    from yurios.mind.hands import Hands
    from yurios.mind.handwork import LoopHands

    cfg = managed(tmp_path, LOCAL, search_backend="fake")
    choose(cfg, "independent", ["tools", "research"])
    search = AsyncMock(return_value=[])
    fetch = AsyncMock(return_value={"text": "page"})
    desk = SimpleNamespace(search=SimpleNamespace(search=search), fetcher=SimpleNamespace(fetch=fetch))
    hands = Hands(cfg=cfg, clock=VirtualClock())
    ctx = DreamContext(vault=None, store=None, clock=hands.clock, research=desk, cfg=cfg,
                       hands=LoopHands(SimpleNamespace(hands=hands)))
    for house, granted, names in ((False, True, "*"), (True, False, "*"), (True, True, "")):
        cfg.mind_tools_enabled, hands.granted, cfg.mind_tool_allowlist = house, granted, names
        assert await ctx.search("query") == []
        assert await ctx.read_page("https://example.org/") == {}
    search.assert_not_awaited()
    cfg.mind_tool_allowlist = "web_search"
    await ctx.search("query")
    search.assert_awaited_once()
    assert await ctx.read_page("https://example.org/") == {}
    fetch.assert_not_awaited()


def test_revoke_voice_closes_idle_socket_without_another_frame(cfg, tmp_path, seeded_vault):
    _bind(cfg, tmp_path, "chat", ("voice",))
    cfg.voice_preload = False
    cfg.stt_backend = cfg.tts_backend = cfg.vad_backend = "fake"
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=FakeEmbedder())
    rt = app.state.rt
    with TestClient(app) as client:
        with client.websocket_connect("/ws/voice") as ws:
            ws.send_json({"type": "hello", "session_id": None})
            while ws.receive_json()["type"] != "ready":
                pass
            _until(lambda: rt._ambient)
            choose(cfg, "chat")
            client.portal.call(lambda: rt.permissions_changed(mind=False))
            _until(lambda: not rt._ambient and rt.voice.listeners == 0)
            while (frame := ws.receive())["type"] != "websocket.close":
                pass
            assert frame["code"] == 1008


async def test_revoked_voice_never_reaches_a_still_attached_ambient_injector(tmp_path):
    from unittest.mock import AsyncMock

    from yurios.world.main import Runtime

    cfg = managed(tmp_path, LOCAL)
    choose(cfg, "independent", ["voice"])
    inject = AsyncMock(return_value=True)
    rt = SimpleNamespace(cfg=cfg, _ambient={"old": inject})
    assert await Runtime.speak_ambient(rt, "hello")
    choose(cfg, "independent")
    assert not await Runtime.speak_ambient(rt, "again")
    inject.assert_awaited_once()


def test_camera_never_probes_an_unapproved_remote_lmstudio(tmp_path, monkeypatch):
    from unittest.mock import Mock

    from yurios.world.vram import LLMParker

    cfg = managed(tmp_path, LOCAL, lmstudio_base_url="https://elsewhere.example/v1",
                  selfie_backend="diffusers", selfie_llm_park=True)
    cfg.utility_model = "lm_studio/utility"
    choose(cfg, "chat", ["images"])
    probe = Mock(return_value={})
    monkeypatch.setattr("yurios.world.vram._lmstudio_neighbours", probe)
    monkeypatch.setattr(gguf, "resident_count", lambda: 0)
    parker = LLMParker(cfg)
    assert not parker.applicable()
    probe.assert_not_called()
    choose(cfg, "remember", ["summaries", "images"])
    parker._neighbours()
    probe.assert_called_once()


async def test_quiet_during_a_turn_holds_the_timer_until_quiet_ends(tmp_path):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from yurios.world.main import Runtime

    cfg = managed(tmp_path, LOCAL)
    choose(cfg)
    post, ack = Mock(), Mock()
    waits = []

    async def wait_no_turn():
        if not waits:
            action(cfg, "quiet")
        waits.append(True)

    async def sleep(seconds, *, wake):
        assert wake is rt._quiet_changed
        post.assert_not_called()
        ack.assert_not_called()
        action(cfg, "unquiet")

    rt = SimpleNamespace(cfg=cfg, clock=SimpleNamespace(sleep=sleep, now=lambda: 5),
                         _landed=[dict(due=4, label="tea", id="t1")], mind=None,
                         _quiet_changed=asyncio.Event(),
                         wait_no_turn=wait_no_turn, post_message=post, hub=SimpleNamespace(viewers=1),
                         timers=SimpleNamespace(off_loop=nullcontext, ack=ack))
    await Runtime._tell_plainly(rt)
    assert len(waits) == 2
    post.assert_called_once()
    ack.assert_called_once_with("t1", 4)


def test_old_vectors_are_set_aside_without_loading_a_cold_embedder_at_start(
        cfg, seeded_vault, tmp_path, monkeypatch):
    import threading

    warm = threading.Event()
    calls = []
    days = seeded_vault / "memory" / "episodic"
    days.mkdir(parents=True, exist_ok=True)
    (days / "2026-07-01.md").write_text("# 2026-07-01\n\n### 10:01 Sam: I like jasmine tea\n")
    reindex(seeded_vault, FakeEmbedder(), FakeEmbedder.dim, embedder_id="somebody:else")
    cfg.embed_backend = "sentence_tf"
    _bind(cfg, tmp_path)

    class Cold(FakeEmbedder):
        ready = False

        def ensure_ready(self):
            calls.append(threading.current_thread())
            assert warm.wait(5)
            self.ready = True

    backend = Cold()
    monkeypatch.setattr("yurios.app.main._default_embedder", lambda cfg, wait: backend)
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility())
    index = app.state.rt.brain.state.store.index
    with TestClient(app):
        assert not backend.ready and index.stale and index.count()
        assert index.stored_embedder_id == "somebody:else"
        warm.set()
        _until(lambda: not index.stale)
        assert len(calls) == 1 and calls[0] is not threading.current_thread()
        assert backend.ready and index.stored_embedder_id == _embedder_id(cfg)


@pytest.mark.parametrize("changed_during", ["typed-key", "profile-key"])
def test_setup_rechecks_a_profile_key_replaced_during_validation(tmp_path, monkeypatch, changed_during):
    from yurios.characters import ConnectionProfile

    client, host, env, _ = _setup_page(tmp_path, monkeypatch)
    profile = host.registry.require("yuri").connection.profile
    var = "YURIOS_MODEL_API_KEY_TEST"
    monkeypatch.setenv(var, "profile-key")
    host.connections.upsert(ConnectionProfile(name=profile, api_key_env=var))
    calls = []

    def validate(cfg, model):
        calls.append(cfg.openrouter_api_key)
        if cfg.openrouter_api_key == changed_during:
            monkeypatch.setenv(var, "changed-key")
        return ModelCheck(True, "OK")

    monkeypatch.setattr(onboarding, "validate_model", validate)
    revision = host.activity.data["revision"]
    plan = dict(revision=revision, mode="chat", allow=["replies"])
    body = dict(provider="openrouter", model="vendor/model", api_key="typed-key", activity=plan)
    with client:
        review = client.post("/api/onboarding", json=body)
        assert review.status_code == 409 and not calls
        assert "typed-key" not in review.text and "profile-key" not in review.text
        plan["token"] = review.json()["detail"]["review"]["token"]
        refused = client.post("/api/onboarding", json=body)
        assert refused.status_code == 409
        assert calls == (["typed-key"] if changed_during == "typed-key" else ["typed-key", "profile-key"])
        assert host.activity.data["revision"] == revision
        assert env.read_text() == "CHAT_MODEL=NONE\n"


async def test_revoking_voice_during_spatial_warm_releases_the_listener(tmp_path):
    from unittest.mock import AsyncMock, Mock

    from yurios.world.host.world_audio import WorldAudioHub

    cfg = managed(tmp_path, LOCAL)
    choose(cfg, "chat", ["voice"])
    hub = WorldAudioHub(None, SimpleNamespace(user_in_earshot=lambda *_: True))
    send = AsyncMock()
    hub.register("room", send)

    async def revoked():
        choose(cfg, "chat")
        raise activity.Denied()

    voice = SimpleNamespace(acquire=revoked, release=Mock())
    rt = SimpleNamespace(cfg=cfg, voice=voice)
    assert not await hub.speak_resident("room", "yuri", "Yuri", "hello", rt=rt)
    voice.release.assert_called_once()
    send.assert_not_awaited()


def test_ending_quiet_wakes_a_held_timer_without_a_poll(cfg, tmp_path, seeded_vault):
    _bind(cfg, tmp_path, "chat", ())
    action(cfg, "quiet")
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=FakeEmbedder())
    rt = app.state.rt
    with TestClient(app) as client:
        client.portal.call(lambda: rt.timers.add(id="t1", label="tea", seconds=0.05))
        _until(lambda: rt._landed)
        assert not any("tea" in row["text"] for row in rt.transcript)
        action(cfg, "unquiet")
        client.portal.call(lambda: rt.permissions_changed(mind=False))
        _until(lambda: not rt._landed)
        assert sum("tea" in row["text"] for row in rt.transcript) == 1


# ---- a resume, a rebuild, and what the owner sees while either goes on -------------------------

def test_a_mind_that_will_not_start_on_resume_costs_only_itself(
        cfg, seeded_vault, tmp_path, monkeypatch):
    """Start-up has always survived this. A resume stopped there, with her memory
    left behind, and answered the button with an error."""
    _bind(cfg, tmp_path, "independent", EVERYTHING)
    action(cfg, "pause")
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=FakeEmbedder())
    with TestClient(app) as client:
        rt = app.state.rt
        index = rt.brain.state.store.index
        _say(client, "My cat is called Biscuit")
        _until(index.behind)

        def broken():
            raise RuntimeError("her goals file is unreadable")
        monkeypatch.setattr(rt, "_build_mind", broken)
        action(cfg, "resume")
        client.portal.call(lambda: rt.permissions_changed(mind=True))
        assert rt.mind_status == "failed: her goals file is unreadable"
        line = next(s for s in rt.boot.snapshot()["services"] if s["key"] == "mind")
        assert line["state"] == "failed"
        _until(lambda: not index.behind())             # everything after her mind still ran

        monkeypatch.undo()
        client.portal.call(lambda: rt.permissions_changed(mind=True))
        assert rt.mind_status == "running"


class Gated(FakeEmbedder):
    """An embedder that stops at one old line until it is let through."""

    def __init__(self, word="jasmine"):
        self.word, self.log = word, []
        self.reached, self.gate = threading.Event(), threading.Event()

    def embed(self, texts):
        if any(self.word in text for text in texts):
            self.reached.set()
            assert self.gate.wait(20)
            self.log.append("embedded")
        return super().embed(texts)


def _built_by_another(vault):
    days = vault / "memory" / "episodic"
    days.mkdir(parents=True, exist_ok=True)
    (days / "2026-07-01.md").write_text(
        "# 2026-07-01\n\n### 10:01 Sam: I like jasmine tea\n### 10:02 Sam: I play the cello\n")
    reindex(vault, FakeEmbedder(), FakeEmbedder.dim, embedder_id="somebody:else")


def test_a_memory_rebuild_does_not_hold_up_the_chat(cfg, seeded_vault, tmp_path):
    from concurrent.futures import ThreadPoolExecutor

    _built_by_another(seeded_vault)
    cfg.embed_backend = "lm_studio"
    _bind(cfg, tmp_path)
    embedder = Gated()
    app = create_app(cfg, chat_model=CannedChat("[happy] Hi."), utility_model=FakeUtility(),
                     embedder=embedder)
    with TestClient(app) as client, ThreadPoolExecutor(1) as pool:
        index = app.state.rt.brain.state.store.index
        try:
            assert embedder.reached.wait(5)
            for text in ("My cat is called Biscuit", "And my dog is called Waffle"):
                pool.submit(_say, client, text).result(timeout=5)
            _until(lambda: "Waffle" in _journal(seeded_vault))
            assert index.stale, "the rebuild was meant to be still going"
        finally:
            embedder.gate.set()
        _until(lambda: not index.stale and not index.behind())
        said = [chunk.text for chunk in index.all()]
        for word in ("jasmine", "cello", "Biscuit", "Waffle"):
            assert sum(word in text for text in said) == 1, word
        assert index.get_embedder_id() == _embedder_id(cfg)


def test_what_is_forgotten_during_a_rebuild_stays_forgotten(cfg, seeded_vault, tmp_path):
    from yurios.app.main import refresh_memory

    _built_by_another(seeded_vault)
    embedder = Gated("cello")                      # the jasmine line has its vector by then
    store = FileMemoryStore(seeded_vault, embedder, embed_dim=FakeEmbedder.dim)
    store.index.stale = True
    rebuild = threading.Thread(target=refresh_memory, args=(store, cfg))
    rebuild.start()
    try:
        assert embedder.reached.wait(5)
        assert store.forget("jasmine")
    finally:
        embedder.gate.set()
        rebuild.join(5)
    said = [chunk.text for chunk in store.index.all()]
    assert not store.index.stale and any("cello" in text for text in said)
    assert not any("jasmine" in text for text in said)
    store.index.close()


def test_stopping_her_during_a_rebuild_waits_for_it_and_keeps_the_old_index(
        cfg, seeded_vault, tmp_path):
    from yurios.app.memory.index import ChunkIndex

    _built_by_another(seeded_vault)
    cfg.embed_backend = "lm_studio"
    _bind(cfg, tmp_path)
    embedder = Gated()
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=embedder)
    index = app.state.rt.brain.state.store.index
    close = index.close
    index.close = lambda: (embedder.log.append("closed"), close())
    release = threading.Timer(0.5, embedder.gate.set)
    with TestClient(app):
        assert embedder.reached.wait(5)
        release.start()
    assert embedder.log == ["embedded", "closed"]
    again = ChunkIndex(seeded_vault / "memory/index/chunks.db", dim=FakeEmbedder.dim)
    assert again.stored_embedder_id == "somebody:else" and again.count() == 2
    again.close()


def test_one_companions_refused_download_is_not_anothers_answer(tmp_path, monkeypatch):
    """Both ask at once and share one load. It runs on the permission of whoever
    asked first, so her refusal says nothing about the one who was waiting."""
    first = managed(tmp_path, LOCAL)
    choose(first, "remember", ["memory"])
    first._activity.policy.memory_ticket("test").unlink()
    second = first.model_copy()
    second._activity = activity.Binding(first._activity.policy, "second")
    choose(second, "remember", ["memory"])
    loading, gate, said = threading.Event(), threading.Event(), {}

    class Weights:
        def __init__(self, name, local_files_only=False, **kw):
            if local_files_only:
                loading.set()
                assert gate.wait(5)
                raise OSError("uncached")

        def get_embedding_dimension(self):
            return sentence_tf.DEFAULT_DIM

    def ask(name, memory):
        try:
            memory.ensure_ready()
            said[name] = "ready"
        except activity.Denied:
            said[name] = "refused"

    _fake_sentence_transformers(monkeypatch, [])
    monkeypatch.setattr(sys.modules["sentence_transformers"], "SentenceTransformer", Weights)
    try:
        minds = {name: activity.Memory(cfg, sentence_tf.SentenceTFEmbedder(wait=False))
                 for name, cfg in (("first", first), ("second", second))}
        threads = [threading.Thread(target=ask, args=item) for item in minds.items()]
        threads[0].start()
        assert loading.wait(5)
        threads[1].start()
        time.sleep(0.1)                            # …and is waiting on the first one's load
        gate.set()
        for thread in threads:
            thread.join(5)
        assert said == {"first": "refused", "second": "ready"}
        assert not minds["second"].disabled
    finally:
        gate.set()
        sentence_tf.reset_shared()


@pytest.mark.parametrize("allow, quiet, rings", [
    (EVERYTHING, False, ["Your timer is up: tea."]),
    ([flag for flag in EVERYTHING if flag != "notify"], False, []),    # never approved
    (EVERYTHING, True, []),                                            # Quiet until morning
])
def test_a_timer_you_set_rings_through_a_pause(cfg, seeded_vault, tmp_path, allow, quiet, rings):
    from yurios.world.channels.notify import NotifyChannel

    _bind(cfg, tmp_path, "independent", allow)
    action(cfg, "pause")
    if quiet:
        action(cfg, "quiet")
    app = create_app(cfg, chat_model=CannedChat("hi"), utility_model=FakeUtility(),
                     embedder=FakeEmbedder())
    rang = []

    async def notifier(title, body, event):
        rang.append(body)

    with TestClient(app) as client:
        rt = app.state.rt
        channel = NotifyChannel(notifier=notifier)
        client.portal.call(channel.start, rt)
        # her own words wait for the resume, timer or no timer
        client.portal.call(lambda: rt.post_message("assistant", "I miss you", proactive=True,
                                                   unheard=True, delivery_id="goal:g1"))
        client.portal.call(lambda: rt.timers.add(id="t1", label="tea", seconds=0.05))
        _until(lambda: rt._landed if quiet else
               [e for e in rt.transcript if "tea" in e["text"]])
        time.sleep(0.1)
        client.portal.call(channel.stop)
    assert rang == rings


@pytest.mark.parametrize("told", [True, False])
def test_revoking_voice_mid_sentence_takes_the_half_line_down(cfg, tmp_path, seeded_vault, told):
    """Her other rooms draw the reply as it grows. `told` is the switch in House
    settings, which cancels the room; without it the turn finds out by itself."""
    _bind(cfg, tmp_path, "chat", ("voice",))
    cfg.voice_preload = False
    cfg.stt_backend = cfg.tts_backend = cfg.vad_backend = "fake"
    release = threading.Event()

    class Held(CannedChat):
        async def stream(self, messages, **params):
            for token in ("[happy] ", "One ", "moment. "):
                yield token
            while not release.is_set():
                await asyncio.sleep(0.01)
            for token in ("Here ", "it ", "is."):
                yield token

    app = create_app(cfg, chat_model=Held(), utility_model=FakeUtility(), embedder=FakeEmbedder())
    rt = app.state.rt
    rt.turns.greet_is_moot = lambda session_id: True
    drawn, publish = [], rt.hub.publish
    rt.hub.publish = lambda kind, payload, **kw: (drawn.append(kind), publish(kind, payload, **kw))
    try:
        with TestClient(app) as client, client.websocket_connect("/ws/voice") as ws:
            ws.send_json({"type": "hello", "session_id": None})
            while ws.receive_json()["type"] != "ready":
                pass
            ws.send_json({"type": "text", "text": "Where is it?"})
            _until(lambda: "draft" in drawn)
            choose(cfg, "chat")
            if told:
                client.portal.call(lambda: rt.permissions_changed(mind=False))
            else:
                release.set()
            _until(lambda: "draft_cancel" in drawn)
            assert drawn.count("draft_cancel") == 1
            assert not [e for e in rt.transcript if e["role"] == "assistant"]
    finally:
        release.set()
