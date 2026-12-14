"""Her memory work gives way to a person waiting for a reply (SPEC §2.6).

Live, 14 Dec 2026: one character's post-turn memory extraction ran seven
minutes on the shared local model, and a selfie request to the other character
sat behind it for 3 minutes 21 seconds; the reply itself took five. The same
write holds a character's turn lock, so the next line to *her* waited too.
These pin the fix: a person arriving stands the write down, the turn finishes
without it, and the work is owed and done once nobody is waiting.
"""
from __future__ import annotations

import asyncio
import json
import logging
from types import SimpleNamespace

import pytest

from yurios.app.memory.store import Record
from yurios.app.providers.admission import inference_admission
from yurios.app.routes import chat as pipeline

from .test_partner import _store

pytest.importorskip("fastapi")
from yurios.desktop.voice.backends.fakes import FakeBrain    # noqa: E402
from yurios.world.main import create_app                     # noqa: E402

FACT = json.dumps({"ops": [{"section": "Stable", "text": "Takes tea strong.",
                            "op": "add", "confidence": 0.95}]})


class FirstCallHangs:
    """A utility model whose first call reasons forever — the runaway pass —
    and whose later calls answer at once."""

    def __init__(self, reply: str = FACT):
        self.reply = reply
        self.started = asyncio.Event()
        self.exchanges: list[str] = []

    async def complete(self, messages, **params):
        self.exchanges.append(messages[-1]["content"].rsplit("Last exchange:", 1)[-1])
        if len(self.exchanges) == 1:
            self.started.set()
            await asyncio.Event().wait()
        return self.reply


def _state(tmp_path, utility, *, utility_model="gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0"):
    return SimpleNamespace(
        cfg=SimpleNamespace(vault_dir=tmp_path, utility_model=utility_model,
                            summary_every_n=1000),
        utility=utility, store=_store(tmp_path, utility),
        vault_lock=asyncio.Lock(), writes=pipeline.MemoryWrites())


@pytest.fixture(autouse=True)
def _no_git(monkeypatch):
    monkeypatch.setattr(pipeline.vaultgit, "commit", lambda *a, **kw: None)


async def test_a_person_arriving_leaves_the_write_owed_and_it_is_paid_after(tmp_path):
    utility = FirstCallHangs()
    state = _state(tmp_path, utility)
    turn = asyncio.create_task(pipeline.post_turn(
        state, Record("s" * 32, 0, "I take my tea strong", "Noted."), "s" * 32, 1))
    await asyncio.wait_for(utility.started.wait(), 2)

    gate = inference_admission()
    mark = gate.person_arrived()            # a line, on any character here
    await asyncio.wait_for(turn, 2)         # the turn is done without it
    assert len(state.writes.queue) == 1
    assert "Takes tea strong" not in state.store.read_user_md()

    mark.release()                          # they have their reply
    await asyncio.wait_for(state.writes.worker, 2)
    assert "Takes tea strong" in state.store.read_user_md()
    assert len(utility.exchanges) == 2
    assert all("I take my tea strong" in e for e in utility.exchanges)


async def test_owed_work_gives_way_again_and_waits_its_turn(tmp_path):
    """Paid in a quiet moment, and stood down again by the next person."""
    hang = asyncio.Event()
    calls: list[str] = []

    class Utility:
        async def complete(self, messages, **params):
            calls.append("call")
            if len(calls) <= 2:
                hang.set()
                await asyncio.Event().wait()
            return FACT

    state = _state(tmp_path, Utility())
    turn = asyncio.create_task(pipeline.post_turn(
        state, Record("s" * 32, 0, "I take my tea strong", "Noted."), "s" * 32, 1))
    await asyncio.wait_for(hang.wait(), 2)
    gate = inference_admission()
    first = gate.person_arrived()
    await asyncio.wait_for(turn, 2)
    hang.clear()
    first.release()                         # quiet: the owed attempt starts…
    await asyncio.wait_for(hang.wait(), 2)
    second = gate.person_arrived()          # …and gives way to the next person
    await asyncio.sleep(0.05)
    assert "Takes tea strong" not in state.store.read_user_md()
    assert len(state.writes.queue) == 1
    second.release()
    await asyncio.wait_for(state.writes.worker, 2)
    assert "Takes tea strong" in state.store.read_user_md()
    assert len(calls) == 3


async def test_a_hosted_utility_model_does_not_give_way(tmp_path):
    """Somebody else's machine: cancelling would throw away a paid call and
    free nothing this node is short of."""
    release = asyncio.Event()
    started = asyncio.Event()

    class Hosted:
        async def complete(self, messages, **params):
            started.set()
            await release.wait()
            return FACT

    state = _state(tmp_path, Hosted(), utility_model="openrouter/some/model")
    turn = asyncio.create_task(pipeline.post_turn(
        state, Record("s" * 32, 0, "I take my tea strong", "Noted."), "s" * 32, 1))
    await asyncio.wait_for(started.wait(), 2)
    mark = inference_admission().person_arrived()
    await asyncio.sleep(0.05)
    assert not turn.done()
    release.set()
    await asyncio.wait_for(turn, 2)
    assert not state.writes.queue
    assert "Takes tea strong" in state.store.read_user_md()
    mark.release()


async def test_stop_drops_owed_work_still_waiting_and_names_it(tmp_path, caplog):
    utility = FirstCallHangs()
    state = _state(tmp_path, utility)
    turn = asyncio.create_task(pipeline.post_turn(
        state, Record("s" * 32, 7, "I take my tea strong", "Noted."), "s" * 32, 1))
    await asyncio.wait_for(utility.started.wait(), 2)
    mark = inference_admission().person_arrived()
    await asyncio.wait_for(turn, 2)
    assert len(state.writes.queue) == 1

    with caplog.at_level(logging.WARNING, logger="mvw.chat"):
        await asyncio.wait_for(pipeline.drop_owed(state), 2)
    assert not state.writes.queue
    assert "turn ssssssss:7 partner-model update dropped at stop" in caplog.text
    mark.release()


class PipelineBrain(FakeBrain):
    """FakeBrain whose persist is the real post-turn pipeline."""

    def __init__(self, state):
        super().__init__(reply="Hey.")
        self.state = state
        self.turns = 0
        self.waiting_while_replying: list[int] = []

    async def stream_reply(self, session_id, text, image=None, speaker=None):
        self.waiting_while_replying.append(inference_admission().persons_waiting)
        async for token in super().stream_reply(session_id, text, image, speaker):
            yield token

    async def persist(self, session_id, user_text, reply, speaker=None):
        await super().persist(session_id, user_text, reply, speaker)
        self.turns += 1
        await pipeline.post_turn(self.state, Record(session_id, self.turns, user_text,
                                                    reply), session_id, self.turns)
        return []


async def test_your_next_line_does_not_wait_on_her_last_memory_write(cfg, tmp_path):
    """The write runs inside the turn and holds her turn lock, so the line you
    send next queued behind it whatever its priority. Now it arrives as a
    person waiting, the write stands down, and both turns are answered."""
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    utility = FirstCallHangs(reply='{"ops": []}')
    state = _state(tmp_path / "memory", utility)
    brain = PipelineBrain(state)
    rt = create_app(cfg, brain=brain).state.rt

    first = asyncio.create_task(rt.turns.run("first line", channel="web"))
    await asyncio.wait_for(utility.started.wait(), 2)
    second = asyncio.create_task(rt.turns.run("second line", channel="web"))
    await asyncio.wait_for(asyncio.gather(first, second), 3)

    assert brain.waiting_while_replying == [1, 1], \
        "each reply had its person marked waiting — and only its own"
    await asyncio.wait_for(state.writes.worker, 2)
    assert sum("first line" in e for e in utility.exchanges) == 2   # stood down, paid
    assert sum("second line" in e for e in utility.exchanges) == 1
    assert inference_admission().persons_waiting == 0


async def test_another_residents_line_is_not_a_person_waiting(cfg, tmp_path):
    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    brain = PipelineBrain(_state(tmp_path / "memory", None))
    rt = create_app(cfg, brain=brain).state.rt
    await rt.turns.run("hello", channel="web",
                       speaker={"id": "noor", "name": "Noor", "is_user": False})
    await rt.turns.run("hello", channel="web")
    assert brain.waiting_while_replying == [0, 1]
    assert inference_admission().persons_waiting == 0


async def test_a_correction_cannot_be_overtaken_by_older_memory(tmp_path):
    class Names(FirstCallHangs):
        async def complete(self, messages, **params):
            await super().complete(messages, **params)
            name = self.exchanges[-1].strip().splitlines()[0].split()[-1]
            return json.dumps({"ops": [{"section": "Who they seem to be",
                                        "text": f"Their name is {name}.",
                                        "op": "update", "confidence": 0.99}]})

    utility = Names()
    state = _state(tmp_path, utility)
    first = asyncio.create_task(pipeline.post_turn(
        state, Record("s", 0, "I'm Sam", "Hi."), "s", 1))
    await asyncio.wait_for(utility.started.wait(), 2)
    async with pipeline.person_waiting():
        await asyncio.wait_for(first, 2)
        await pipeline.post_turn(state, Record("s", 1, "Actually Max", "OK."), "s", 2)
    await asyncio.wait_for(state.writes.worker, 2)
    assert ["Sam" in e for e in utility.exchanges] == [True, True, False]
    md = state.store.read_user_md()
    assert "Max" in md and "Sam" not in md
    assert state.store.index.count() == 2


def _summaries(state):
    state.cfg.summary_every_n = 1
    state.cfg.summary_budget_tokens = 100
    state.cfg.user_name = "you"
    state.soul_name = "yuri"
    state.sessions = SimpleNamespace(window=lambda sid, n: [{"role": "user", "content": sid}])
    state.utility_log = SimpleNamespace(log=lambda **kw: None)
    state.embedder = state.store.embedder


async def test_summary_retries_in_order_without_repeating_partner(tmp_path):
    started = asyncio.Event()
    calls = []

    class Utility:
        async def complete(self, messages, **params):
            content = messages[-1]["content"]
            if "Last exchange:" in content:
                calls.append("extract")
                return FACT
            latest = content.split("New exchanges:")[-1].strip()
            calls.append(latest)
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return content.split("Previous summary:")[-1].split("---")[0].strip() + " " + latest

    state = _state(tmp_path, Utility())
    _summaries(state)
    first = asyncio.create_task(pipeline.post_turn(
        state, Record("one", 0, "first", "Hi."), "one", 1))
    await asyncio.wait_for(started.wait(), 2)
    async with pipeline.person_waiting():
        await first
        await pipeline.post_turn(state, Record("two", 0, "second", "OK."), "two", 1)
    await asyncio.wait_for(state.writes.worker, 2)
    assert calls == ["extract", "you: one", "you: one", "extract", "you: two"]
    assert state.store.read_summary().strip().endswith("you: one you: two")


async def test_forget_before_retry_suppresses_input_and_proposed_fact(tmp_path):
    class Utility:
        async def complete(self, messages, **params):
            calls.append(messages[-1]["content"])
            return FACT

    calls = []
    state = _state(tmp_path, Utility())
    _summaries(state)
    mark = inference_admission().person_arrived()
    await pipeline.post_turn(state, Record("tea", 0, "tea", "OK."), "tea", 1)
    await asyncio.to_thread(state.store.forget, "TEA")
    mark.release()
    await asyncio.wait_for(state.writes.worker, 2)
    assert calls == []
    # A paraphrase in a later prompt can also produce the forgotten fact.
    await state.store.remember(Record("s", 1, "hot drinks", "OK."))
    assert len(calls) == 1
    assert "Takes tea strong" not in state.store.read_user_md()


async def test_forget_while_extracting_checks_again_at_write(tmp_path):
    release, started = asyncio.Event(), asyncio.Event()

    class Utility:
        async def complete(self, messages, **params):
            started.set()
            await release.wait()
            return FACT

    state = _state(tmp_path, Utility())
    task = asyncio.create_task(state.store.remember(Record("s", 0, "hot drinks", "OK.")))
    await asyncio.wait_for(started.wait(), 2)
    await asyncio.to_thread(state.store.forget, "tea")
    release.set()
    assert (await task).user_md_ops == 0
    assert "Takes tea strong" not in state.store.read_user_md()


async def test_stop_drains_a_cancelled_producer_before_dropping_queue(tmp_path, caplog):
    state = _state(tmp_path, FirstCallHangs())
    entered, release = asyncio.Event(), asyncio.Event()
    remember = state.store.remember

    async def slow(*args, **kw):
        entered.set()
        await release.wait()
        return await remember(*args, **kw)

    state.store.remember = slow
    mark = inference_admission().person_arrived()
    turn = asyncio.create_task(pipeline.post_turn(
        state, Record("session", 7, "tea", "OK."), "session", 8))
    await entered.wait()
    turn.cancel()
    with pytest.raises(asyncio.CancelledError):
        await turn
    stop = asyncio.create_task(pipeline.drop_owed(state))
    await asyncio.sleep(0)
    assert not stop.done()
    release.set()
    await asyncio.wait_for(stop, 2)
    mark.release()
    assert not state.writes.queue and state.writes.worker is None
    assert "turn session:7 partner-model update dropped at stop" in caplog.text


async def test_retries_respect_the_gpu_loan_and_stop_waits_for_an_attempt(tmp_path):
    from yurios.world.vram import ParkGate

    release, started = asyncio.Event(), asyncio.Event()

    class Utility:
        async def complete(self, messages, **params):
            started.set()
            await release.wait()
            return FACT

    state = _state(tmp_path, Utility())
    state.park_gate = park = ParkGate()
    park.close()
    mark = inference_admission().person_arrived()
    await pipeline.post_turn(state, Record("s", 0, "tea", "OK."), "s", 1)
    mark.release()
    await asyncio.sleep(0)
    assert not state.vault_lock.locked() and not started.is_set()
    park.open()
    await asyncio.wait_for(started.wait(), 2)
    idle = asyncio.create_task(park.wait_idle())
    stop = asyncio.create_task(pipeline.drop_owed(state))
    await asyncio.sleep(0)
    assert not idle.done() and not stop.done()
    release.set()
    await asyncio.wait_for(asyncio.gather(idle, stop), 2)
    assert "Takes tea strong" in state.store.read_user_md()
    assert not state.writes.queue


async def test_standalone_chat_marks_the_whole_stream_and_releases_on_failure(cfg, seeded_vault):
    from httpx import ASGITransport, AsyncClient

    from yurios.app.main import create_app as standalone
    from .conftest import FakeEmbedder

    gate = inference_admission()
    counts = []

    class Chat:
        async def stream(self, messages, **kw):
            counts.append(gate.persons_waiting)
            yield "Hi"
            counts.append(gate.persons_waiting)
            raise ValueError("lost connection")

    app = standalone(cfg.model_copy(update={"vault_dir": seeded_vault,
                                            "embed_dim": FakeEmbedder.dim}),
                     chat_model=Chat(), utility_model=FirstCallHangs(), embedder=FakeEmbedder())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        sid = (await c.post("/api/session")).json()["session_id"]
        response = await c.post("/api/chat", json={"session_id": sid, "message": "hello"})
        assert "lost connection" in response.text
    assert counts == [1, 1] and gate.persons_waiting == 0


async def test_a_retry_does_not_block_the_next_turn_journal_and_index(tmp_path):
    entered, release = asyncio.Event(), asyncio.Event()

    class Utility:
        async def complete(self, messages, **kw):
            entered.set()
            await release.wait()
            return FACT

    state = _state(tmp_path, Utility())
    async with pipeline.person_waiting():
        # The older turn files in its own context while the new one waits.
        async with pipeline.person_waiting():
            await pipeline.post_turn(state, Record("s", 0, "tea", "OK."), "s", 1)
        try:
            await asyncio.wait_for(
                pipeline.post_turn(state, Record("s", 1, "coffee", "OK."), "s", 2), 2)
            await asyncio.wait_for(entered.wait(), 2)
            assert state.store.index.count() == 2
            assert [item.record.turn_index for item in state.writes.queue] == [0, 1]
        finally:
            release.set()
            await asyncio.wait_for(state.writes.worker, 2)


async def test_http_followup_preempts_memory_before_turn_admission(cfg, tmp_path):
    from httpx import ASGITransport, AsyncClient

    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    utility = FirstCallHangs(reply='{"ops": []}')
    state = _state(tmp_path / "memory", utility)
    brain = PipelineBrain(state)
    app = create_app(cfg, brain=brain)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        first = asyncio.create_task(c.post("/api/chat", json={"text": "first line"}))
        await asyncio.wait_for(utility.started.wait(), 2)
        second = c.post("/api/chat", json={"text": "second line", "client_id": "next"})
        replies = await asyncio.wait_for(asyncio.gather(first, second), 3)
        assert [r.status_code for r in replies] == [200, 200]
    await asyncio.wait_for(state.writes.worker, 2)
    assert brain.waiting_while_replying == [1, 1]
    assert inference_admission().persons_waiting == 0
    assert ["first line" in e for e in utility.exchanges] == [True, True, False]


@pytest.mark.parametrize("path", ["chat", "chat/resend", "regenerate"])
async def test_http_wait_is_cancellable_while_queued(cfg, path):
    from httpx import ASGITransport, AsyncClient

    cfg = cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False})
    app = create_app(cfg, brain=FakeBrain())
    rt = app.state.rt
    args = {"client_id": "queued"}
    if path == "chat":
        args["text"] = "new message"
    else:
        line = rt.post_message("user", "please try again", channel="web")
        rt.mark_unanswered(line["id"])
        args["id"] = line["id"]
    gate = app.state.turn_admission
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        async with gate:
            task = asyncio.create_task(c.post("/api/" + path, json=args))
            async with asyncio.timeout(2):
                while not gate.waiting and not task.done():
                    await asyncio.sleep(0.001)
            assert gate.waiting == inference_admission().persons_waiting == 1
            stop = await c.post("/api/chat/cancel", json={"client_id": "queued"})
            assert stop.json()["cancelled"]
            assert (await asyncio.wait_for(task, 2)).status_code == 409
            assert gate.waiting == inference_admission().persons_waiting == 0


async def test_forgotten_speech_stays_on_screen_but_out_of_prompts(cfg, seeded_vault):
    from .conftest import ScriptedChat, make_mind
    from yurios.mind import goalwork, muse

    chat = ScriptedChat([["Try Juniper."], ["Fine."], ["Still fine."], ["Hello."]])
    rig = make_mind(cfg, seeded_vault, chat=chat)
    brain = rig.mind.brain
    rig.mind.workspace.write("notes/travel.md", "private note body")
    rt = create_app(cfg, brain=brain).state.rt
    result = await rt.turns.run("We dock at Marigold.", channel="web")
    sid = result["session_id"]
    for word in ("JUNIPER", "marigold"):
        await asyncio.to_thread(brain.state.store.forget, word)
    follow = await rt.turns.run("How are you?", session_id=sid, channel="web")
    await rt.turns.regenerate(follow["message"]["id"])
    assert [t async for t in brain.stream_greeting(sid)]
    assert len(chat.calls) == 4
    for messages in chat.calls[1:]:
        assert "juniper" not in str(messages).lower()
        assert "marigold" not in str(messages).lower()
    assert "How are you?" in str(chat.calls[-1])
    assert "Marigold" in str(rt.history()) and "Juniper" in str(rt.history())
    for text in (muse._said(rig.mind), goalwork.said_since(rig.mind, SimpleNamespace(created=""))):
        assert "Marigold" not in text and "Juniper" not in text and "How are you?" in text
    system = chat.calls[1][0]["content"]
    assert "notes/travel.md" in system and "private note body" not in system
    assert "check the returned lines" in system


async def test_standalone_history_filter_preserves_current_input(cfg, seeded_vault):
    from httpx import ASGITransport, AsyncClient

    from yurios.app.main import create_app as standalone
    from .conftest import FakeEmbedder, FakeUtility, ScriptedChat

    chat = ScriptedChat([["I see."], ["Good."], ["Hello."], ["Yes."]])
    app = standalone(cfg.model_copy(update={"vault_dir": seeded_vault,
                                            "embed_dim": FakeEmbedder.dim}),
                     chat_model=chat, utility_model=FakeUtility(), embedder=FakeEmbedder())
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://127.0.0.1") as c:
        sid = (await c.post("/api/session")).json()["session_id"]
        async def send(text):
            response = await c.post("/api/chat", json={"session_id": sid, "message": text})
            response.raise_for_status()

        await send("My boat is named Amaranth.")
        await asyncio.to_thread(app.state.mvw.store.forget, "AMARANTH")
        await send("I like boats.")
        (await c.get("/api/greeting", params={"session_id": sid})).raise_for_status()
        await send("What does Amaranth mean?")
    assert len(chat.calls) == 4
    assert "Amaranth" not in str(chat.calls[1:3])
    assert "Amaranth" not in str(chat.calls[-1][:-1])
    assert "What does Amaranth mean?" in chat.calls[-1][-1]["content"]
