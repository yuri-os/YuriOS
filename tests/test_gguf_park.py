"""The in-process half of the VRAM loan (app/providers/gguf.py) — no llama.cpp.

The mechanism under test is a race, so the model build is replaced by a stub
that records who is on the card and, crucially, is *slow* enough to interleave.
What these prove is one sentence: between `park()` and `unpark()`, nothing this
process does may put a llama context back onto the card.
"""
from __future__ import annotations

import contextlib
import threading
import time

import pytest

from yurios.app.providers import gguf


class _Card:
    """The GPU, as far as these tests care: what is resident, and the high-water
    mark of how many contexts were on it at once."""

    def __init__(self) -> None:
        self.resident = 0
        self.peak_during_park = 0
        self.lock = threading.Lock()


@pytest.fixture
def card(monkeypatch, tmp_path):
    """A stubbed llama.cpp: `get_model` builds these instead of real contexts."""
    state = _Card()
    path = tmp_path / "brain.gguf"
    path.write_bytes(b"GGUF" + b"\0" * 4096)

    class _Stub:
        def __init__(self, *_a, **kw):
            self.options = gguf._Options(context_length=8192, gpu_layers=-1,
                                         threads=0, flash_attn=True)
            self.context_length = 8192
            self.llama = self
            self.no_think_handler = None
            self.lock = threading.Lock()
            self.closed = False
            time.sleep(0.05)             # a real load is slow; so is this one
            with state.lock:
                state.resident += 1
                if getattr(gguf, "_parked", False):
                    state.peak_during_park = max(state.peak_during_park,
                                                 state.resident)

        def close(self):
            with state.lock:
                state.resident -= 1

    # The HF round trip the real resolver makes is exactly the window the old
    # race lived in — keep it slow, and keep it off the lock.
    def _resolve(model, cfg):
        time.sleep(0.05)
        return path

    monkeypatch.setattr(gguf, "_LoadedModel", _Stub)
    monkeypatch.setattr(gguf, "resolve_model_file", _resolve)
    monkeypatch.setattr(gguf, "_probe_model",
                        lambda p, requested: requested)
    monkeypatch.setattr(gguf, "_models", {})
    monkeypatch.setattr(gguf, "_registry", {})
    monkeypatch.setattr(gguf, "_probed", {})
    monkeypatch.setattr(gguf, "_aside", {})
    monkeypatch.setattr(gguf, "_parked", False, raising=False)
    monkeypatch.setattr(gguf, "_ending", False)
    monkeypatch.setattr(gguf, "_alive", set())
    gguf._load_gate.set()
    yield state
    gguf._load_gate.set()
    monkeypatch.setattr(gguf, "_parked", False, raising=False)


def _get(cfg):
    return gguf.get_model("gguf/test/Brain", cfg)


def test_park_closes_the_resident_context(cfg, card):
    _get(cfg)
    assert card.resident == 1
    handles = gguf.park()
    assert card.resident == 0
    assert handles == [("gguf/test/Brain", cfg)]
    gguf.unpark(handles)
    assert card.resident == 1


def test_a_load_that_passed_the_gate_cannot_reload_during_the_park(cfg, card):
    """The OOM from the failure log, as a test.

    A mind tick calls `get_model` and is inside the slow HF resolution when the
    render parks. It used to sail on and build a fresh 5.7 GiB context into the
    render's window — "park: lending the GPU (8.9 GiB free)" and, eleven seconds
    later, the render still seeing 8.9 GiB free. It must wait instead.
    """
    _get(cfg)                                   # her brain is on the card
    started = threading.Event()
    done = threading.Event()

    def tick():
        started.set()
        _get(cfg)                               # the load that used to win
        done.set()

    caller = threading.Thread(target=tick, daemon=True)
    caller.start()
    started.wait(2)
    handles = gguf.park()                       # the render takes the card

    # The render's window: nothing may come back onto the card during it.
    assert card.resident == 0
    time.sleep(0.4)                             # longer than a resolve + build
    assert card.resident == 0, "her brain came back mid-render"
    assert not done.is_set(), "the queued load did not wait for the render"

    gguf.unpark(handles)                        # the render gives it back
    assert done.wait(5), "the queued load never woke up"
    caller.join(5)
    assert card.resident == 1                   # one brain, not two
    assert card.peak_during_park == 0


def test_the_gate_never_wedges_a_caller_forever(cfg, card, monkeypatch):
    """A park that never ends must not leave her permanently mute: the load goes
    through late and says so, the same trade world/vram.py's ParkGate makes."""
    monkeypatch.setattr(gguf, "_PARK_WAIT_SECONDS", 0.2, raising=False)
    gguf.park()                                 # ...and never unpark
    assert _get(cfg) is not None
    assert card.resident == 1


# ---- the prompt she had read, kept through the render (SPEC §7.6a) -----------

class _Prompts:
    """`PromptSnapshots`, as far as a park touches it."""

    def __init__(self, kept=()):
        self.kept = list(kept)
        self.given = None

    def set_aside(self):
        kept, self.kept = self.kept, []
        return gguf.gguf_snapshots.Aside(kept, 0.004, 1e-9, 1e-9, 7)

    def take_back(self, aside):
        self.given = aside


def _kept(n):
    return gguf.gguf_snapshots._Kept(list(range(n)), b"state", 5, 1)


def _with_prompts(monkeypatch, options=None):
    """Every context built from here on keeps prompts; the second and later
    ones can be given other options."""
    built = []
    stub = gguf._LoadedModel

    class Prompted(stub):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            self.snapshots = _Prompts([_kept(700)] if not built else [])
            if built and options is not None:
                self.options = options
            built.append(self)

    monkeypatch.setattr(gguf, "_LoadedModel", Prompted)
    return built


def test_the_prompt_she_had_read_outlives_the_park(cfg, card, monkeypatch):
    built = _with_prompts(monkeypatch)
    _get(cfg)
    handles = gguf.park()
    assert built[0].llama is None                   # the context itself is gone
    gguf.unpark(handles)
    assert [len(k.tokens) for k in built[1].snapshots.given.kept] == [700]
    assert gguf._aside == {}


def test_a_model_that_comes_back_with_other_options_reads_it_again(cfg, card, monkeypatch):
    """`auto` sizes the offload and context afresh; a state fits only its own."""
    other = gguf._Options(context_length=4096, gpu_layers=-1, threads=0, flash_attn=True)
    built = _with_prompts(monkeypatch, other)
    _get(cfg)
    gguf.unpark(gguf.park())
    assert built[1].snapshots.given is None
    assert gguf._aside == {}


def test_a_file_written_over_meanwhile_reads_it_again(cfg, card, monkeypatch):
    built = _with_prompts(monkeypatch)
    _get(cfg)
    path = next(iter(gguf._models))[0]
    handles = gguf.park()
    path.write_bytes(b"GGUF, another one")
    gguf.unpark(handles)
    assert built[1].snapshots.given is None


def test_a_model_that_does_not_come_back_leaves_nothing_held(cfg, card, monkeypatch):
    _with_prompts(monkeypatch)
    _get(cfg)
    handles = gguf.park()
    assert gguf._aside

    def refuse(*_a, **_kw):
        raise RuntimeError("no room")

    monkeypatch.setattr(gguf, "_LoadedModel", refuse)
    gguf.unpark(handles)
    assert gguf._aside == {}


# ---- the process ending (SPEC §2.4, §11.3) ------------------------------------

def test_ending_unloads_the_model_and_lets_no_other_in(cfg, card):
    _get(cfg)
    assert gguf.release() is True
    assert card.resident == 0
    with pytest.raises(RuntimeError, match="stopping"):
        _get(cfg)
    assert gguf.release() is True                # the exit hook calls it again


def test_ending_mid_generation_says_so_rather_than_waiting(cfg, card):
    loaded = _get(cfg)
    with loaded.lock:                            # a reply is being generated
        began = time.monotonic()
        assert gguf.release(timeout=0.1) is False
        assert time.monotonic() - began < 2
        assert card.resident == 1                # never freed under a running decode


def test_ending_mid_load_says_so(cfg, card):
    with gguf._models_lock:
        assert gguf.release(timeout=0.05) is False


def test_a_context_a_park_is_still_closing_counts(cfg, card):
    """`park` empties the list before it has closed what was on it."""
    loaded = _get(cfg)
    gguf._alive.add(loaded)
    gguf._models.clear()
    assert gguf.release() is True and card.resident == 0


@pytest.mark.parametrize("unloaded, code, ends", [
    (True, 75, "exit"), (True, 0, "return"), (False, 75, "hard"), (False, 0, "hard")])
def test_the_server_keeps_its_exit_code_either_way(monkeypatch, unloaded, code, ends):
    from yurios.world import __main__ as server
    left: list[int] = []
    monkeypatch.setattr(gguf, "release", lambda: unloaded)
    monkeypatch.setattr(server.os, "_exit", left.append)
    monkeypatch.setattr(server.logging, "shutdown", lambda: None)
    if ends == "return":
        server._leave(code)
        assert left == []
        return
    with pytest.raises(SystemExit) if code else contextlib.nullcontext() as gone:
        server._leave(code)
    if ends == "exit":
        assert gone.value.code == code and left == []
    else:
        assert left == [code]                    # `_exit` is faked, so it goes on
