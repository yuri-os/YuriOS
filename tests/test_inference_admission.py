from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

from yurios.app.providers import gguf
from yurios.app.providers.admission import (
    CHAT_PRIORITY, UTILITY_PRIORITY, GaveWay, InferenceAdmission, InferenceBusy,
    inference_admission, person_waiting, reply_given,
)
from yurios.app.providers.openrouter import LiteLLMChatModel, LiteLLMUtilityModel


async def test_gate_bounds_its_queue_and_recovers_from_waiter_cancellation():
    gate = InferenceAdmission(active=1, queue=1)
    release = asyncio.Event()

    async def hold():
        async with gate:
            await release.wait()

    active = asyncio.create_task(hold())
    await asyncio.sleep(0)
    waiting = asyncio.create_task(hold())
    await asyncio.sleep(0)

    with pytest.raises(InferenceBusy):
        async with gate:
            pass

    waiting.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiting
    assert gate.waiting == 0

    replacement = asyncio.create_task(hold())
    await asyncio.sleep(0)
    release.set()
    await asyncio.gather(active, replacement)


async def test_gate_releases_after_an_exception():
    gate = InferenceAdmission()

    with pytest.raises(RuntimeError, match="failed"):
        async with gate:
            raise RuntimeError("failed")
    assert gate.active == 0

    async with gate:
        assert gate.active == 1             # what a watcher reads: the model is in use
    assert gate.active == 0


async def test_gate_releases_after_active_task_cancellation():
    gate = InferenceAdmission()
    started = asyncio.Event()

    async def hold():
        async with gate:
            started.set()
            await asyncio.Event().wait()

    active = asyncio.create_task(hold())
    await started.wait()
    active.cancel()
    with pytest.raises(asyncio.CancelledError):
        await active

    async with asyncio.timeout(1):
        async with gate:
            pass


async def test_per_character_turn_policy_allows_only_two_waiters():
    gate = InferenceAdmission(active=1, queue=2)
    release = asyncio.Event()

    async def hold():
        async with gate:
            await release.wait()

    tasks = [asyncio.create_task(hold()) for _ in range(3)]
    await asyncio.sleep(0)
    assert gate.waiting == 2
    with pytest.raises(InferenceBusy):
        async with gate:
            pass
    release.set()
    await asyncio.gather(*tasks)


async def test_litellm_instances_share_the_default_one_active_eight_waiting(monkeypatch):
    release = asyncio.Event()
    entered = 0

    async def completion(**kwargs):
        nonlocal entered
        entered += 1
        await release.wait()
        message = SimpleNamespace(content="ok")
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])

    monkeypatch.setattr("litellm.acompletion", completion)
    models = [LiteLLMUtilityModel("some/model") for _ in range(10)]
    tasks = [asyncio.create_task(model.complete([])) for model in models[:9]]
    await asyncio.sleep(0)

    assert entered == 1
    with pytest.raises(InferenceBusy):
        await models[9].complete([])

    release.set()
    assert await asyncio.gather(*tasks) == ["ok"] * 9


async def test_litellm_stream_holds_shared_capacity_until_closed_for_gguf(
        monkeypatch):
    finish_stream = asyncio.Event()
    gguf_entered = asyncio.Event()

    async def chunks():
        yield SimpleNamespace(choices=[SimpleNamespace(
            delta=SimpleNamespace(content="first"))])
        await finish_stream.wait()

    async def completion(**kwargs):
        assert kwargs["stream"] is True
        return chunks()

    monkeypatch.setattr("litellm.acompletion", completion)
    loaded = SimpleNamespace(
        lock=threading.Lock(),
        llama=SimpleNamespace(create_chat_completion=lambda **kwargs: {
            "choices": [{"message": {"content": "utility"}}]}),
        closed=False,
    )

    async def acquire_current(provider):
        gguf_entered.set()
        loaded.lock.acquire()
        return loaded

    monkeypatch.setattr(gguf, "_acquire_current", acquire_current)
    cfg = SimpleNamespace()
    chat = LiteLLMChatModel("some/model")
    utility = gguf.GGUFUtilityModel("gguf/example/model", cfg,
                                    max_tokens=32, thinking=True)

    stream = chat.stream([])
    assert await anext(stream) == "first"
    utility_task = asyncio.create_task(utility.complete([]))
    await asyncio.sleep(0)
    assert not gguf_entered.is_set()

    await stream.aclose()
    assert await utility_task == "utility"
    assert gguf_entered.is_set()


async def test_chat_priority_jumps_ahead_of_queued_utility_calls():
    gate = InferenceAdmission(active=1, queue=4)
    release = asyncio.Event()
    order: list[str] = []

    async def hold_first():
        async with gate.slot(UTILITY_PRIORITY):
            order.append("first")
            await release.wait()

    async def wait_as(label: str, prio: int):
        async with gate.slot(prio):
            order.append(label)

    t0 = asyncio.create_task(hold_first())
    await asyncio.sleep(0)
    t_u1 = asyncio.create_task(wait_as("util1", UTILITY_PRIORITY))
    t_u2 = asyncio.create_task(wait_as("util2", UTILITY_PRIORITY))
    await asyncio.sleep(0)
    t_chat = asyncio.create_task(wait_as("chat", CHAT_PRIORITY))
    await asyncio.sleep(0)

    release.set()
    await asyncio.gather(t0, t_u1, t_u2, t_chat)
    assert order == ["first", "chat", "util1", "util2"]


async def test_cancelled_waiters_do_not_deadlock_next_acquire():
    gate = InferenceAdmission(active=1, queue=2)
    release = asyncio.Event()

    async def hold():
        async with gate:
            await release.wait()

    active = asyncio.create_task(hold())
    await asyncio.sleep(0)
    waiter = asyncio.create_task(hold())
    await asyncio.sleep(0)
    waiter.cancel()
    with pytest.raises(asyncio.CancelledError):
        await waiter
    release.set()
    await active

    async with asyncio.timeout(1):
        async with gate:
            pass


# --- a person waiting: background work gives way (SPEC §2.6) ------------------

async def test_a_person_arriving_stands_down_a_call_that_gives_way():
    """Priority only orders the queue; a call already holding the model kept it,
    for 7 minutes on 14 Dec 2026, in front of a selfie request. A call that
    gives way is cancelled the moment a person arrives — not when it finishes."""
    gate = InferenceAdmission()
    started, forever = asyncio.Event(), asyncio.Event()

    async def extraction():
        started.set()
        await forever.wait()

    task = asyncio.create_task(gate.gives_way(extraction))
    await started.wait()
    mark = gate.person_arrived()
    with pytest.raises(GaveWay):
        await asyncio.wait_for(task, 1)
    assert gate.persons_waiting == 1

    mark.release()
    mark.release()                          # idempotent: a person leaves once
    assert gate.persons_waiting == 0
    await asyncio.wait_for(gate.quiet(), 1)


async def test_nothing_that_gives_way_starts_while_a_person_waits():
    gate = InferenceAdmission()
    calls: list[str] = []

    async def extraction():
        calls.append("ran")

    mark = gate.person_arrived()
    with pytest.raises(GaveWay):
        await gate.gives_way(extraction)
    assert calls == []

    quiet = asyncio.create_task(gate.quiet())
    await asyncio.sleep(0)
    assert not quiet.done(), "quiet while someone is still waiting"
    mark.release()
    await asyncio.wait_for(quiet, 1)
    await gate.gives_way(extraction)
    assert calls == ["ran"]


async def test_a_shutdown_cancel_of_a_giving_way_call_stays_a_cancel():
    gate = InferenceAdmission()
    started, forever = asyncio.Event(), asyncio.Event()

    async def extraction():
        started.set()
        await forever.wait()

    task = asyncio.create_task(gate.gives_way(extraction))
    await started.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_the_mark_lifts_with_the_reply_not_at_the_end_of_the_turn():
    """The post-turn memory write runs inside its own turn; it must not give
    way to the person it is writing down (`reply_given`)."""
    gate = inference_admission()
    async with person_waiting():
        assert gate.persons_waiting == 1
        async with person_waiting():        # someone else, somewhere on the node
            assert gate.persons_waiting == 2
            reply_given()
            assert gate.persons_waiting == 1
        assert gate.persons_waiting == 1    # no second release on the way out
        reply_given()
        assert gate.persons_waiting == 0
    assert gate.persons_waiting == 0
    async with person_waiting(False):       # her own greeting marks nobody
        assert gate.persons_waiting == 0
    reply_given()                           # no mark in this context: nothing
    assert gate.persons_waiting == 0


async def test_a_person_stops_a_gguf_utility_call_within_a_token(monkeypatch):
    """Cancelling is what stops an in-process model: the worker checks between
    tokens, lets go of the model, and the reply can have it."""
    emitted = 0
    generating = threading.Event()

    def endless(**kwargs):
        nonlocal emitted
        assert kwargs["stream"] is True
        while True:
            emitted += 1
            generating.set()
            time.sleep(0.005)
            yield {"choices": [{"delta": {"content": "thinking "}}]}

    loaded = SimpleNamespace(lock=threading.Lock(), closed=False,
                             llama=SimpleNamespace(create_chat_completion=endless))

    async def acquire_current(provider):
        loaded.lock.acquire()
        return loaded

    monkeypatch.setattr(gguf, "_acquire_current", acquire_current)
    utility = gguf.GGUFUtilityModel("gguf/example/model", SimpleNamespace(),
                                    max_tokens=10_048, thinking=True)
    gate = inference_admission()
    task = asyncio.create_task(gate.gives_way(lambda: utility.complete([])))
    await asyncio.to_thread(generating.wait, 2)

    mark = gate.person_arrived()
    with pytest.raises(GaveWay):
        await asyncio.wait_for(task, 1)
    assert await asyncio.to_thread(loaded.lock.acquire, True, 2), \
        "the model is still held after giving way"
    stopped_at = emitted
    await asyncio.sleep(0.05)
    assert emitted == stopped_at, "the worker kept generating after it gave way"
    loaded.lock.release()
    mark.release()


class HandOverLock:
    """The model lock, saying when someone starts waiting on it."""

    def __init__(self):
        self._lock = threading.Lock()
        self.waiting = threading.Event()
        self.go = threading.Event()
        self.go.set()

    def acquire(self, blocking=True, timeout=-1):
        self.waiting.set()
        self.go.wait(2)
        return self._lock.acquire(blocking, timeout)

    def release(self):
        self._lock.release()


@pytest.mark.parametrize("cancelled", ["while_waiting", "once_taken"])
@pytest.mark.parametrize("model_kind", ["utility", "chat"])
async def test_a_call_cancelled_while_waiting_for_the_model_does_not_keep_it(
        model_kind, cancelled):
    """A cancelled call stops waiting for the model; its thread does not.

    The lock is taken on a worker thread, and cancelling the coroutine awaiting
    it leaves that thread blocked in `acquire()` — it takes the lock the moment
    the holder lets go, with nobody left to hand it back, and every later call
    on the model waits forever. The usual holder is the previous call's worker
    finishing its last token after giving way, and the usual canceller a person
    arriving (SPEC §2.6) or Stop. `once_taken` is the narrow case: the thread
    has the lock, and the cancel lands before the caller is resumed to use it."""
    def answer(**kwargs):
        yield {"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]}

    lock = HandOverLock()
    loaded = SimpleNamespace(lock=lock, closed=False,
                             llama=SimpleNamespace(create_chat_completion=answer))
    cfg = SimpleNamespace(chat_thinking=False)
    if model_kind == "utility":
        model = gguf.GGUFUtilityModel("gguf/example/model", cfg, max_tokens=64, thinking=True)
        call = lambda: model.complete([])  # noqa: E731
    else:
        model = gguf.GGUFChatModel("gguf/example/model", cfg, temperature=0.7)

        async def call():
            return [piece async for piece in model.stream([])]
    model._loaded = loaded

    if cancelled == "while_waiting":
        lock._lock.acquire()                 # the last call's worker, still finishing
    else:
        lock.go.clear()                      # the lock is free; hold the thread at the door
    task = asyncio.create_task(call())
    assert await asyncio.to_thread(lock.waiting.wait, 2)
    if cancelled == "once_taken":
        lock.go.set()
        time.sleep(0.2)                      # the loop is held: the thread takes the lock,
        assert lock._lock.locked()           # and the caller is not resumed before…
    task.cancel()                            # …this
    with pytest.raises(asyncio.CancelledError):
        await task
    if cancelled == "while_waiting":
        lock.release()                       # …and now the last call's worker lets go

    assert await asyncio.to_thread(lock._lock.acquire, True, 2), \
        "the cancelled call's thread took the model and never gave it back"
    lock.release()
    assert await asyncio.wait_for(call(), 2) in ("ok", ["ok"]), "the next call never ran"


async def test_cancel_after_acquisition_before_the_worker_starts(monkeypatch):
    """A queued executor job owns the model lock even before its first line."""
    loop = asyncio.get_running_loop()
    submitted = asyncio.Event()
    queued = loop.create_future()
    job = []
    lock = threading.Lock()

    async def acquired(_provider):
        lock.acquire()
        return SimpleNamespace(lock=lock, closed=False)

    def submit(executor, fn, *args):
        job.append((fn, args))
        submitted.set()
        return queued

    monkeypatch.setattr(gguf, "_acquire_current", acquired)
    monkeypatch.setattr(loop, "run_in_executor", submit)
    model = gguf.GGUFUtilityModel("gguf/example/model", SimpleNamespace(),
                                 max_tokens=64, thinking=True)
    task = asyncio.create_task(model.complete([]))
    await asyncio.wait_for(submitted.wait(), 2)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert not queued.cancelled()
    fn, args = job.pop()
    queued.set_result(fn(*args))
    assert not lock.locked()


async def test_idle_work_stands_down_for_any_chat_call_and_other_work_does_not():
    """Reading her prompt ahead holds the model for half a minute on an M4, and
    her greeting is a chat call nobody is marked as waiting on (SPEC §2.4)."""
    gate = InferenceAdmission()
    never = asyncio.Event()

    async def call():
        async with gate.slot(UTILITY_PRIORITY):
            await never.wait()

    idle = asyncio.create_task(gate.gives_way(call, idle=True))
    await asyncio.sleep(0.01)
    assert gate.active == 1
    async with gate.slot(CHAT_PRIORITY):
        with pytest.raises(GaveWay):
            await idle

    memory = asyncio.create_task(gate.gives_way(call))
    await asyncio.sleep(0.01)
    greeting = asyncio.create_task(gate.acquire(priority=CHAT_PRIORITY))
    await asyncio.sleep(0.01)
    assert not memory.done() and not greeting.done()
    greeting.cancel()
    memory.cancel()
    await asyncio.gather(greeting, memory, return_exceptions=True)
