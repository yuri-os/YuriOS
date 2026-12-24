"""Her prompt, kept where it comes back (SPEC §2.4, gguf_snapshots.py).

The fake context is a hybrid model's: it can only be extended. Evaluating at a
position it does not hold, or after a restore that left its bookkeeping wrong,
fails the test — which is the failure a real YuriCore context turns into a whole
prompt read again, or a reply from a corrupt state."""
from __future__ import annotations

import logging
import sys
import weakref
from types import SimpleNamespace

import numpy as np
import pytest

from yurios.app.providers import gguf_snapshots
from yurios.app.providers.gguf_snapshots import MIN_TOKENS, PromptSnapshots

#: The M4's rates, measured (208–232 prompt tokens/s, a state copied at 7.9
#: s/GB); the RTX 5070 Ti's, measured too (~9,000 tokens/s, 0.77 s/GB).
M4 = (1 / 232, 7.9e-9)
RTX = (0.108e-3, 0.77e-9)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class HybridContext:
    """llama-cpp-python's `Llama`, as far as the snapshots touch it."""

    _is_hybrid = True

    def __init__(self, clock: Clock, token_seconds: float, n_ctx: int = 20000):
        self.clock = clock
        self.token_seconds = token_seconds
        self.n_tokens = 0
        self.input_ids = np.zeros(n_ctx, dtype=np.intc)
        self.memory: list[int] = []          # what the context really holds
        self.read = 0                        # tokens evaluated, all told
        self.resets = 0

    def eval(self, tokens):
        assert self.memory == list(self.input_ids[:self.n_tokens]), \
            "the bookkeeping does not say what the context holds"
        self.memory += list(tokens)
        self.input_ids[self.n_tokens:self.n_tokens + len(tokens)] = tokens
        self.n_tokens += len(tokens)
        self.read += len(tokens)
        self.clock.now += len(tokens) * self.token_seconds

    def reset(self):
        self.n_tokens = 0
        self.memory = []
        self.resets += 1


class State:
    """llama.cpp's per-sequence state: the memory, at a size per token."""

    def __init__(self, ctx: HybridContext, byte_seconds: float, *, fails: bool = False):
        self.ctx = ctx
        self.byte_seconds = byte_seconds
        self.fails = fails
        self.saves = self.loads = 0

    def size(self) -> int:
        return 50_000_000 + 33_000 * len(self.ctx.memory)

    def synchronize(self):
        pass

    def save(self, size):
        self.saves += 1
        self.ctx.clock.now += size * self.byte_seconds
        return list(self.ctx.memory)

    def load(self, data, size) -> bool:
        if self.fails:
            return False
        self.loads += 1
        self.ctx.clock.now += size * self.byte_seconds
        self.ctx.memory = list(data)
        return True


# ---- a prompt, as a chat template renders it -----------------------------------
#
# One token per character, and the template's own markers as special tokens with
# multi-character pieces — so a cut has to be found by bytes, not by counting.

OPEN, CLOSE = 1_000_001, 1_000_002
SPECIAL = {OPEN: b"<|im_start|>", CLOSE: b"<|im_end|>"}


def piece(token: int) -> bytes:
    return SPECIAL.get(token) or chr(token).encode("utf-8")


def render(system: str, rest: str) -> list[int]:
    return ([OPEN, *map(ord, "system\n"), *map(ord, system), CLOSE,
             OPEN, *map(ord, "user\n"), *map(ord, rest), CLOSE])


STABLE = "## VOICE LAW\n\n" + "She speaks plainly, café and all. " * 40
STANDING = "## WHO YOU ARE TO HER\n\nSam plays bass. " + "They talked about the plant. " * 20
HONESTY = "## THE HONESTY CONSTRAINT\n\nYou remember only what your memory holds."


def system(standing: str = STANDING) -> tuple[str, tuple[int, int]]:
    text = f"{STABLE}\n\n{standing}\n\n{HONESTY}"
    return text, (len(STABLE), len(text))


def rig(rates=M4, *, budget=1 << 30, fails=False):
    clock = Clock()
    ctx = HybridContext(clock, rates[0])
    state = State(ctx, rates[1], fails=fails)
    snaps = PromptSnapshots(ctx, budget_bytes=budget, state=state, pieces=piece, clock=clock)
    return ctx, state, snaps


def turn(ctx, snaps, text: str, cuts, line: str) -> list[int]:
    """One chat call: the plan, the prompt's tokens prepared, then the rest of
    the prompt evaluated — which is what `Llama.generate` does with a context
    that holds a prefix of it, and all a hybrid one can do."""
    tokens = render(text, line)
    snaps.plan(text, cuts)
    snaps.prepare(tokens)
    held = ctx.n_tokens
    assert tokens[:held] == list(ctx.input_ids[:held]), "the context holds another prompt"
    ctx.eval(tokens[held:])
    return tokens


def utility(ctx) -> None:
    """Her memory extraction, on the same context, between two turns."""
    ctx.reset()
    ctx.eval([ord("x")] * 900)


def where(tokens: list[int], text: str, cut: int) -> int:
    """How many of the prompt's tokens end at or before `cut`."""
    return len(render(text[:cut], "")) - len(render("", "")) + 8   # OPEN + "system\n"


# ---- what a turn keeps, and starts from ----------------------------------------

def test_a_turn_keeps_its_prompt_at_both_points_and_the_next_starts_from_the_second():
    ctx, state, snaps = rig()
    text, cuts = system()
    first = turn(ctx, snaps, text, cuts, "hey, good morning")
    assert [len(k.tokens) for k in snaps.kept] == [where(first, text, c) for c in cuts]
    assert ctx.read == len(first)                 # nothing read twice to keep them

    utility(ctx)
    ctx.read = 0
    second = turn(ctx, snaps, text, cuts, "what are you working on?")
    assert state.loads == 1
    assert ctx.read == len(second) - where(second, text, cuts[1])
    assert ctx.memory == second


def test_when_what_she_knows_changes_the_turn_starts_from_her_card_and_keeps_the_new():
    ctx, state, snaps = rig()
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    utility(ctx)
    ctx.read = 0
    changed, changed_cuts = system(STANDING.replace("bass", "the cello"))
    tokens = turn(ctx, snaps, changed, changed_cuts, "what's new?")
    stable = where(tokens, changed, changed_cuts[0])
    assert ctx.read == len(tokens) - stable       # her card was restored, not read
    assert where(tokens, changed, changed_cuts[1]) in [len(k.tokens) for k in snaps.kept]


def test_a_context_that_already_holds_the_prompt_is_continued_not_restored():
    """A tool's second pass: the same system message, the first pass's prompt
    still in the context. Restoring would throw that away."""
    ctx, state, snaps = rig()
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "take a selfie")
    loads = state.loads
    ctx.read = 0
    tokens = render(text, "take a selfie")
    longer = tokens + [ord(c) for c in "\nthe camera answered"]
    snaps.plan(text, cuts)
    snaps.prepare(longer)
    assert state.loads == loads and ctx.n_tokens == len(tokens)


def test_a_call_without_a_plan_is_left_alone():
    ctx, state, snaps = rig()
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    utility(ctx)
    before = (ctx.n_tokens, state.loads, len(snaps.kept))
    snaps.prepare(render(text, "an extraction prompt, not a turn"))
    assert (ctx.n_tokens, state.loads, len(snaps.kept)) == before


def test_a_template_that_rewrote_the_system_message_has_no_points():
    ctx, state, snaps = rig()
    text, cuts = system()
    snaps.plan(text, cuts)
    snaps.prepare(render(text.upper(), "hi"))
    assert not snaps.kept and ctx.read == 0


def test_a_point_on_the_prompts_last_token_is_left_to_generation():
    """Generation must have a token to read, or it samples from logits the
    restore did not bring back."""
    ctx, state, snaps = rig()
    text = STABLE
    tokens = [OPEN, *map(ord, "system\n"), *map(ord, text)]
    snaps.plan(text, (len(text),))
    snaps.prepare(tokens)
    assert not snaps.kept


# ---- what it costs, and when it is not worth it ---------------------------------

def test_queued_gpu_prefill_is_timed_before_saving_and_the_hit_pays():
    ctx, state, snaps = rig()
    evaluate = ctx.eval
    pending = 0.0

    def submit(tokens):
        nonlocal pending
        evaluate(tokens)
        elapsed = len(tokens) * ctx.token_seconds
        ctx.clock.now -= elapsed
        pending += elapsed

    def synchronize():
        nonlocal pending
        ctx.clock.now += pending
        pending = 0.0

    ctx.eval = submit
    state.synchronize = synchronize
    text = STABLE[:466]
    ctx.prompt_stats = gguf_snapshots.PromptStats()
    turn(ctx, snaps, text, (len(text),), "hi")
    assert snaps.token_seconds == pytest.approx(M4[0])
    assert snaps.save_per_byte == pytest.approx(M4[1])
    assert ctx.prompt_stats.saved == 1
    assert ctx.prompt_stats.save_seconds == pytest.approx(snaps.kept[0].size * M4[1])
    utility(ctx)
    synchronize()
    state.byte_seconds /= 2
    turn(ctx, snaps, text, (len(text),), "hello")
    assert state.loads == 1
    assert snaps.restore_per_byte == pytest.approx(M4[1] / 2)
    assert snaps.save_per_byte == pytest.approx(M4[1])
    assert ctx.prompt_stats.restored_tokens == len(snaps.kept[0].tokens)
    assert ctx.prompt_stats.restore_seconds == pytest.approx(snaps.kept[0].size * M4[1] / 2)


def test_evicted_buffers_are_released_before_the_next_allocation():
    class Buffer(list):
        pass

    ctx, state, snaps = rig(budget=125_000_000)
    live = []
    allocated = []
    save = state.save

    def track(size):
        data = Buffer(save(size))
        live.append((weakref.ref(data), size))
        allocated.append(sum(n for ref, n in live if ref() is not None))
        return data

    state.save = track
    text, cuts = system()
    # First restore the stable part, then replace it while still preparing
    # the same turn. Both 'best' and 'below' used to pin the old buffer.
    turn(ctx, snaps, text, cuts[:1], "hi")
    utility(ctx)
    turn(ctx, snaps, text, cuts, "again")
    assert snaps.restored == 1 and len(allocated) == 2
    assert max(allocated) <= snaps.budget
    assert live[0][0]() is None
    assert allocated[-1] == snaps.kept[0].size


def test_on_a_fast_card_a_point_that_adds_little_is_not_kept():
    """The RTX reads the ~700 tokens between the two points faster than it
    saves a state; the M4 takes seconds over them, and keeps the second."""
    for rates, kept in ((RTX, 1), (M4, 2)):
        ctx, state, snaps = rig(rates)
        text, cuts = system()
        turn(ctx, snaps, text, cuts, "hi")
        assert len(snaps.kept) == kept, rates


def test_a_restore_that_would_take_longer_than_reading_is_skipped():
    ctx, state, snaps = rig((1e-6, 1e-6))         # reading is nearly free here
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    utility(ctx)
    snaps.token_seconds, snaps.restore_per_byte = 1e-6, 1e-6
    loads = state.loads
    turn(ctx, snaps, text, cuts, "again")
    assert state.loads == loads


def test_before_anything_is_measured_a_snapshot_has_to_hold_enough():
    ctx, state, snaps = rig()
    short = "## VOICE LAW\n\nBe brief."
    assert len(short) < MIN_TOKENS
    turn(ctx, snaps, short, (len(short),), "hi")
    assert not snaps.kept


def test_the_budget_holds_the_newest_and_a_state_too_big_for_it_is_never_kept():
    ctx, state, snaps = rig()
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    sizes = [k.size for k in snaps.kept]
    assert len(sizes) == 2

    ctx, state, snaps = rig(budget=sizes[1])      # room for one, the larger
    turn(ctx, snaps, text, cuts, "hi")
    assert [k.size for k in snaps.kept] == [sizes[1]]

    ctx, state, snaps = rig(budget=sizes[0] - 1)
    turn(ctx, snaps, text, cuts, "hi")
    assert not snaps.kept and state.saves == 0


def test_no_budget_means_nothing_is_kept_or_read_ahead():
    ctx, state, snaps = rig(budget=0)
    text, cuts = system()
    tokens = turn(ctx, snaps, text, cuts, "hi")
    assert not snaps.kept and ctx.read == len(tokens) and state.saves == 0


# ---- failure ---------------------------------------------------------------------

def test_a_state_llama_cpp_will_not_take_back_costs_the_kept_states_not_the_turn(caplog):
    ctx, state, snaps = rig()
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    utility(ctx)
    state.fails = True
    resets = ctx.resets
    with caplog.at_level(logging.WARNING, logger=gguf_snapshots.__name__):
        tokens = turn(ctx, snaps, text, cuts, "still there?")
    assert ctx.memory == tokens                    # read whole, from a clean context
    assert ctx.resets == resets + 1 and not snaps.kept
    assert "read whole" in caplog.text


# ---- a model whose context can be cut back ----------------------------------------

class RewindingContext(HybridContext):
    """A plain transformer's: positions past a point can be dropped."""

    _is_hybrid = False

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._ctx = self

    def kv_cache_seq_rm(self, seq, p0, p1):
        self.memory = self.memory[:p0]
        return True


def test_a_context_that_can_be_cut_back_keeps_the_prefix_it_shares():
    clock = Clock()
    ctx = RewindingContext(clock, M4[0])
    snaps = PromptSnapshots(ctx, budget_bytes=1 << 30, state=State(ctx, M4[1]),
                            pieces=piece, clock=clock)
    assert snaps.rewinds
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    changed, changed_cuts = system(STANDING.replace("bass", "drums"))
    ctx.read = 0
    tokens = turn(ctx, snaps, changed, changed_cuts, "hi")
    # held already: everything up to where the standing part changed
    common = next(i for i, (a, b) in enumerate(zip(render(text, "hi"), tokens)) if a != b)
    assert ctx.read == len(tokens) - common


@pytest.mark.parametrize("text", ["plain", "café ☕ — 日本語"])
def test_a_cut_is_found_by_its_bytes_through_multibyte_text(text):
    ctx, state, snaps = rig()
    body = text * 200
    tokens = render(body, "hi")
    cut = len(body) // 2
    [position] = snaps.positions(tokens, body, (cut,))
    rendered = b"".join(piece(t) for t in tokens[:position])
    assert rendered.endswith(body[:cut].encode("utf-8"))


class RefusingRewindContext(RewindingContext):
    """A context that claims to rewind, then refuses partial truncation."""

    def kv_cache_seq_rm(self, seq, p0, p1):
        return False


def test_swa_model_is_not_treated_as_rewindable_and_restores_snapshots(monkeypatch):
    clock = Clock()
    ctx = RefusingRewindContext(clock, M4[0])
    ctx._model = SimpleNamespace(model=object())
    monkeypatch.setitem(sys.modules, "llama_cpp", SimpleNamespace(llama_model_n_swa=lambda _m: 1024))
    state = State(ctx, M4[1])
    snaps = PromptSnapshots(ctx, budget_bytes=1 << 30, state=state,
                            pieces=piece, clock=clock)
    assert not snaps.rewinds
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    ctx.read = 0
    # Unchanged standing on next turn: restores STANDING snapshot instead of assuming rewind
    second = turn(ctx, snaps, text, cuts, "next question")
    assert state.loads == 1
    assert ctx.read == len(second) - where(second, text, cuts[1])
    assert ctx.memory == second
    # Changed standing: restores STABLE snapshot without wiping kept states
    ctx.read = 0
    changed, changed_cuts = system(STANDING.replace("bass", "drums"))
    third = turn(ctx, snaps, changed, changed_cuts, "again")
    assert state.loads == 2
    assert ctx.read == len(third) - where(third, changed, changed_cuts[0])
    assert ctx.memory == third and len(snaps.kept) >= 2


def test_refused_kv_cache_seq_rm_resets_and_restores_snapshot_without_corruption():
    clock = Clock()
    ctx = RefusingRewindContext(clock, M4[0])
    state = State(ctx, M4[1])
    snaps = PromptSnapshots(ctx, budget_bytes=1 << 30, state=state,
                            pieces=piece, clock=clock)
    assert snaps.rewinds
    text, cuts = system()
    turn(ctx, snaps, text, cuts, "hi")
    ctx.read = 0
    changed, changed_cuts = system(STANDING.replace("bass", "drums"))
    tokens = turn(ctx, snaps, changed, changed_cuts, "hi")
    assert ctx.memory == tokens
    assert state.loads == 1
    assert ctx.read == len(tokens) - where(tokens, changed, changed_cuts[0])
    assert len(snaps.kept) >= 2


# ---- read before anybody asks ----------------------------------------------------

def ahead(snaps, text: str, cuts, stop=lambda: False) -> bool:
    snaps.plan(text, cuts, ahead=stop)
    return snaps.prepare(render(text, ""))


def test_a_prompt_read_ahead_leaves_the_turn_only_what_was_said():
    ctx, state, snaps = rig()
    text, cuts = system()
    assert ahead(snaps, text, cuts) is True       # nothing is to be generated
    utility(ctx)
    ctx.read = 0
    tokens = turn(ctx, snaps, text, cuts, "good morning")
    assert ctx.read == len(tokens) - where(tokens, text, cuts[1])


def test_a_prompt_already_kept_is_not_read_ahead_again():
    ctx, state, snaps = rig()
    text, cuts = system()
    ahead(snaps, text, cuts)
    utility(ctx)
    before = (ctx.read, state.loads, list(ctx.memory))
    assert ahead(snaps, text, cuts) is True
    assert (ctx.read, state.loads, ctx.memory) == before


def test_a_turn_that_stops_a_read_ahead_goes_on_from_where_it_had_got_to():
    """Stopped between batches, the context still holds a prefix of the very
    prompt that stopped it: nothing read is read again, and nothing kept is lost."""
    ctx, state, snaps = rig()
    text, cuts = system()
    looks = iter([False, False, True])
    assert ahead(snaps, text, cuts, lambda: next(looks)) is True
    assert ctx.n_tokens == ctx.read == 2 * gguf_snapshots.AHEAD_BATCH
    tokens = turn(ctx, snaps, text, cuts, "are you there?")
    assert ctx.read == len(tokens) and ctx.resets == 0


def test_a_read_ahead_that_fails_still_generates_nothing_and_the_next_call_is_a_turn():
    ctx, state, snaps = rig(fails=True)
    text, cuts = system()
    ahead(snaps, text, cuts)
    utility(ctx)
    changed, changed_cuts = system(STANDING.replace("bass", "the cello"))
    assert ahead(snaps, changed, changed_cuts) is True     # the restore was refused
    assert not snaps.kept
    snaps.plan(text, cuts)
    assert snaps.prepare(render(text, "hi")) is False


# ---- closed for a render, and built again (SPEC §7.6a) ------------------------

def test_the_context_after_a_render_starts_from_what_the_one_before_it_kept():
    text, cuts = system()
    ctx, _, snaps = rig()
    turn(ctx, snaps, text, cuts, "hello")
    aside = snaps.set_aside()
    assert snaps.kept == []

    after, state, again = rig()
    again.take_back(aside)
    tokens = turn(after, again, text, cuts, "are you back?")
    assert state.loads == 1
    assert after.read == len(tokens) - where(tokens, text, cuts[-1])
    assert after.memory == tokens                   # as a fresh read would leave it
    assert again.token_seconds is not None          # its measurements came along


def test_only_the_last_used_is_set_aside_when_not_all_of_it_fits():
    text, cuts = system()
    ctx, _, snaps = rig()
    turn(ctx, snaps, text, cuts, "hello")
    assert len(snaps.kept) == 2
    newest = max(snaps.kept, key=lambda k: k.used)
    aside = snaps.set_aside(newest.size + 1)
    assert [k.tokens for k in aside.kept] == [newest.tokens]


def test_what_is_set_aside_does_not_hold_the_closed_context():
    import gc
    import weakref
    text, cuts = system()
    ctx, state, snaps = rig()
    turn(ctx, snaps, text, cuts, "hello")
    aside, gone = snaps.set_aside(), weakref.ref(ctx)
    del ctx, state, snaps
    gc.collect()
    assert aside.kept and gone() is None
