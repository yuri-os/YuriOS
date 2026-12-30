"""Her prompt, kept where it comes back (SPEC §2.4).

A llama.cpp context keeps the tokens it has evaluated, and a prompt that starts
with them evaluates only what follows. YuriCore is a hybrid model: most of its
layers carry a running state that cannot be wound back, so its context can only
be *extended* — a prompt that leaves what the context holds by a single token is
evaluated whole. And between two of her turns the same context runs her memory
extraction, a tick, a goal step, each leaving it holding something else. On an
M4's GPU, at 232 prompt tokens a second, that was 24 s of every turn spent
reading her card again.

So the provider keeps llama.cpp's own state for the context's sequence at the
points of a prompt that come back — `AssembledPrompt.cache_points` (SPEC §2.1):
the end of her card, the end of her hands, and the end of what changes only now
and then — and before a call restores the longest one the prompt starts with.
The same work can be done before anybody asks (`plan(..., ahead=...)`): the
points are read and kept, nothing is generated, and it stops between batches
when the model is wanted.
It keeps them in memory, under a budget, and nowhere else: llama.cpp writes the
bytes and reads them back, and nothing is pickled or put on a disk.

Whether a snapshot is worth it is measured, not assumed: an NVIDIA card reads a
prompt about twenty times faster than an M4 does, and saving a state costs
something either way. Until the first save, a snapshot has to cover at least
`MIN_TOKENS`. Its cost estimates a restore until one has been measured.
"""
from __future__ import annotations

import bisect
import contextlib
import ctypes
import logging
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from yurios.app.providers.gguf_stream import GivenUp

log = logging.getLogger(__name__)

#: Before the rates are measured, a restore has to skip at least this many
#: tokens, and a snapshot has to hold this many, to be worth it.
MIN_TOKENS = 256
#: Restore when reading the tokens again would take this many times as long.
RESTORE_MARGIN = 1.5
#: Keep a snapshot when one later use of it pays this many times over for
#: saving it now and for restoring it in place of the one kept below it.
SAVE_MARGIN = 1.5
#: Shorter evaluations are too noisy to measure a rate from.
MEASURE_MIN_TOKENS = 64
#: How much is read between two looks at whether to stop, reading ahead: one of
#: llama.cpp's own micro-batches, so stopping costs no speed. 2.5 s on an M4,
#: and what was read by then is the start of the turn that asked.
AHEAD_BATCH = 512
#: The most that is held on to while her model is closed for a render
#: (`set_aside`): her card, hands and notes at YuriCore's size. The render is
#: short of the same memory on a Mac, so not the whole budget.
ASIDE_BYTES = 512 * 1024 * 1024


class _Stopped(Exception):
    """Reading ahead was asked to stop. The context holds what it had read."""


class LlamaState:
    """llama.cpp's per-sequence state calls, for sequence 0 of one context.

    The per-sequence form, not `Llama.save_state`: that also copies the
    library's logits array — 2,048 rows of YuriCore's 248k-word vocabulary,
    about 2 GB — on every save, which was most of the 2 s a save took on the
    M4. A sequence's state is the memory alone (151 MB for 3,000 tokens)."""

    def __init__(self, llama):
        import llama_cpp
        self._api = llama_cpp
        self._llama = llama

    def size(self) -> int:
        return int(self._api.llama_state_seq_get_size(self._llama.ctx, 0))

    def synchronize(self) -> None:
        """Wait for queued GPU work before stopping a prefill timer."""
        self._api.llama_synchronize(self._llama.ctx)

    def save(self, size: int):
        data = (ctypes.c_uint8 * size)()
        wrote = int(self._api.llama_state_seq_get_data(self._llama.ctx, data, size, 0))
        if wrote != size:
            raise RuntimeError(f"llama.cpp wrote {wrote} of {size} state bytes")
        return data

    def load(self, data, size: int) -> bool:
        return int(self._api.llama_state_seq_set_data(self._llama.ctx, data, size, 0)) == size


def token_pieces(llama) -> Callable[[int], bytes]:
    """Each token's bytes as the prompt renders them, special tokens included.

    Through `llama_token_to_piece` itself: the library's `token_to_piece`
    hands back its whole 32-byte buffer, padding and all."""
    import llama_cpp
    vocab = llama._model.vocab
    buffer = ctypes.create_string_buffer(64)

    def piece(token: int) -> bytes:
        nonlocal buffer
        n = int(llama_cpp.llama_token_to_piece(vocab, token, buffer, len(buffer), 0, True))
        if n < 0:                               # too small: -n is what it needs
            buffer = ctypes.create_string_buffer(-n)
            n = int(llama_cpp.llama_token_to_piece(vocab, token, buffer, len(buffer), 0, True))
        return buffer.raw[:max(0, n)]

    return piece


@dataclass
class PromptStats:
    """One tokenized chat pass. Only the first sample confirms a full prefill."""
    input_tokens: int = 0
    evaluated_tokens: int = 0
    restored_tokens: int = 0
    saved: int = 0
    save_seconds: float = 0.0
    restore_seconds: float = 0.0
    kept_bytes: int = 0

    def counts(self) -> dict[str, int]:
        # A context can continue a live prefix without loading any snapshot.
        # A failed save can also force a reread. Count net work avoided, and
        # keep actual loads and evaluations independent of it.
        return {
            "input_tokens": self.input_tokens,
            "reused_tokens": max(0, self.input_tokens - self.evaluated_tokens),
            "evaluated_tokens": self.evaluated_tokens,
            "restored_tokens": self.restored_tokens,
            "saved": self.saved,
        }


def prompt_cache(passes: Sequence[PromptStats]) -> dict | None:
    """A whole reply or no measurement. Never fill a missing pass with an
    estimate, or give an unsupported provider a spurious zero hit rate."""
    if not passes or any(not p.input_tokens for p in passes):
        return None
    rows = [p.counts() for p in passes]
    return {
        **{key: sum(row[key] for row in rows) for key in rows[0]},
        "passes": len(rows),
        **({"by_pass": rows} if len(rows) > 1 else {}),
        "save_ms": round(1000 * sum(p.save_seconds for p in passes), 2),
        "restore_ms": round(1000 * sum(p.restore_seconds for p in passes), 2),
    }


@dataclass
class _Kept:
    tokens: list[int]
    data: object
    size: int
    used: int


@dataclass
class Aside:
    """What outlives a context: its kept states, and the rates it measured.
    Nothing here points back at the context, whose buffers are the gigabytes
    closing it is meant to free."""
    kept: list[_Kept]
    token_seconds: float | None
    save_per_byte: float | None
    restore_per_byte: float | None
    uses: int


class PromptSnapshots:
    """The kept states of one context, and the one call that uses them.

    `plan()` says what the next call's system message is and where its points
    are; `prepare()` runs on that call's prompt tokens before generation, with
    the context's lock held, and leaves the context holding a prefix of them —
    which `Llama.generate` then continues rather than evaluating again."""

    def __init__(self, llama, *, budget_bytes: int, state=None,
                 pieces: Callable[[int], bytes] | None = None,
                 clock: Callable[[], float] = time.perf_counter):
        self.llama = llama
        self.budget = max(0, int(budget_bytes))
        self.state = state if state is not None else LlamaState(llama)
        self._piece = pieces if pieces is not None else token_pieces(llama)
        self._clock = clock
        self.kept: list[_Kept] = []
        #: Can this context be cut back to a shorter prefix? Recurrent, hybrid,
        #: and Sliding-Window Attention (SWA) models cannot safely rewind past
        #: evicted state, which is the whole reason for this module.
        self.rewinds = _can_rewind(llama)
        self.token_seconds: float | None = None    # reading a prompt, per token
        self.save_per_byte: float | None = None
        self.restore_per_byte: float | None = None
        self.restored = 0
        self.saved = 0
        self.read = 0                   # tokens evaluated here, all told
        self._plan: tuple[str, tuple[int, ...]] | None = None
        #: Set for a read ahead: asked between batches whether to stop.
        self._stop: Callable[[], bool] | None = None
        self._pieces: dict[int, bytes] = {}
        self._uses = 0

    # ---- the call's side -----------------------------------------------------

    def plan(self, system: str | None, cuts: Sequence[int] = (), *,
             ahead: Callable[[], bool] | None = None) -> None:
        """What the next `prepare` keeps: offsets into `system` (SPEC §2.1).
        `plan(None)` forgets a plan the call never reached. `ahead` makes it a
        read with no reply behind it, and answers whether to stop."""
        self._plan = ((system, tuple(cuts))
                      if system and cuts and self.budget > 0 else None)
        self._stop = ahead

    def prepare(self, tokens: Sequence[int]) -> bool:
        """Before generation: restore, evaluate and keep, as the plan says.
        True when that was all the call was for, and nothing is to be generated.

        Never fails the call. Anything that goes wrong costs the kept states
        and the context's contents, and the prompt is evaluated whole."""
        plan, self._plan = self._plan, None
        ahead = self._stop is not None
        if plan is None or not tokens:
            self._stop = None
            return ahead
        try:
            self._prepare(list(tokens), *plan)
        except _Stopped:
            log.debug("GGUF prompt: stopped reading ahead at %d tokens",
                      self.llama.n_tokens)
        except GivenUp:
            raise                            # cancelled, not broken: keep it all
        except Exception:
            log.warning("GGUF prompt snapshots: failed, so this prompt is read "
                        "whole and what was kept is dropped", exc_info=True)
            self.kept.clear()
            with contextlib.suppress(Exception):
                self.llama.reset()
        finally:
            self._stop = None
        return ahead

    def clear(self) -> None:
        self.kept.clear()
        self._plan = None

    # ---- a context closed for a render, and built again (SPEC §7.6a) ----------

    def set_aside(self, budget: int = ASIDE_BYTES) -> Aside:
        """Give up the kept states, the last used first, up to `budget` bytes."""
        chosen: list[_Kept] = []
        room = min(budget, self.budget)
        for kept in sorted(self.kept, key=lambda k: k.used, reverse=True):
            if kept.size <= room:
                chosen.append(kept)
                room -= kept.size
        self.clear()
        return Aside(chosen, self.token_seconds, self.save_per_byte,
                     self.restore_per_byte, self._uses)

    def take_back(self, aside: Aside) -> None:
        """Start from what the context before this one kept. Only for the same
        weights under the same options: a state fits nothing else."""
        self.kept = list(aside.kept)
        self.token_seconds = aside.token_seconds
        self.save_per_byte = aside.save_per_byte
        self.restore_per_byte = aside.restore_per_byte
        self._uses = aside.uses

    # ---- the work ------------------------------------------------------------

    def _prepare(self, tokens: list[int], system: str, cuts: tuple[int, ...]) -> None:
        points = [p for p in self.positions(tokens, system, cuts) if 0 < p < len(tokens)]
        if not points:
            return
        llama = self.llama
        if self._stop is not None and self._has(tokens, points[-1]):
            return                  # kept already: leave the context as it is
        held = self._held(tokens)
        best = self._best(tokens)
        restored = 0
        if (best is not None and len(best.tokens) > held
                and self._restore_pays(best, len(best.tokens) - held)):
            self._restore(best)
            held = restored = len(best.tokens)
        del best  # an eviction below must release the state before the next allocation
        wanted = [p for p in points if p > held and not self._has(tokens, p)]
        if not wanted:
            if restored:
                log.debug("GGUF prompt: %d of %d tokens restored", restored, len(tokens))
            return
        if not restored and not self._cut(held):
            # Partial truncation was refused and the context was reset: try the
            # best kept snapshot from 0 rather than evaluating from scratch.
            held = 0
            best = self._best(tokens)
            if best is not None and self._restore_pays(best, len(best.tokens)):
                self._restore(best)
                held = restored = len(best.tokens)
            del best
            wanted = [p for p in points if p > held and not self._has(tokens, p)]
        read = 0
        for point in wanted:
            start = llama.n_tokens
            self._eval(tokens[start:point])
            read += point - start
            # what this one spares over the longest already kept below it
            self._save(tokens[:point], point - start)
        log.debug("GGUF prompt: %d tokens, %d restored, %d read to keep %d point(s)",
                  len(tokens), restored, read, len(wanted))

    def positions(self, tokens: Sequence[int], system: str,
                  cuts: Sequence[int]) -> list[int]:
        """Each cut — a character offset into the system message — as the
        number of the prompt's tokens that end at or before it. A cut the
        rendered prompt does not carry word for word (a template that rewrote
        the message) has no position."""
        ends: list[int] = []
        rendered = bytearray()
        for token in tokens:
            piece = self._pieces.get(token)
            if piece is None:
                piece = self._pieces[token] = bytes(self._piece(token))
            rendered += piece
            ends.append(len(rendered))
        encoded = system.encode("utf-8")
        start = rendered.find(encoded[:256])
        if start < 0:
            return []
        out = set()
        for cut in cuts:
            if not 0 < cut <= len(system):
                continue
            head = system[:cut].encode("utf-8")
            if rendered[start:start + len(head)] != head:
                continue
            out.add(bisect.bisect_right(ends, start + len(head)))
        return sorted(out)

    def _held(self, tokens: list[int]) -> int:
        """How much of the prompt the context already holds, usably: the
        common prefix, or — where it cannot be cut back — all of it or none."""
        llama = self.llama
        n = int(llama.n_tokens)
        if n <= 0:
            return 0
        held = list(llama.input_ids[:n])
        same = 0
        for a, b in zip(held, tokens):
            if a != b:
                break
            same += 1
        if self.rewinds:
            return same
        return n if same == n else 0

    def _best(self, tokens: list[int]) -> _Kept | None:
        best = None
        for kept in self.kept:
            n = len(kept.tokens)
            if n < len(tokens) and (best is None or n > len(best.tokens)) \
                    and tokens[:n] == kept.tokens:
                best = kept
        return best

    def _has(self, tokens: list[int], point: int) -> bool:
        return any(len(k.tokens) == point and k.tokens == tokens[:point]
                   for k in self.kept)

    def _restore_pays(self, kept: _Kept, gain: int) -> bool:
        rate = self.restore_per_byte if self.restore_per_byte is not None else self.save_per_byte
        if self.token_seconds is None or rate is None:
            return gain >= MIN_TOKENS
        return gain * self.token_seconds > RESTORE_MARGIN * kept.size * rate

    def _save_pays(self, gain: int, size: int, below: int) -> bool:
        """Whether a snapshot that spares `gain` tokens of reading is worth
        saving. Saving costs its `size` once; a later use restores it in place
        of the one `below` it, so costs only the difference."""
        if not 0 < size <= self.budget:
            return False
        if self.token_seconds is None or self.save_per_byte is None:
            return gain >= MIN_TOKENS
        rate = self.restore_per_byte if self.restore_per_byte is not None else self.save_per_byte
        cost = size * self.save_per_byte + max(0, size - below) * rate
        return gain * self.token_seconds > SAVE_MARGIN * cost

    def _cut(self, held: int) -> bool:
        """Leave the context holding the prompt's first `held` tokens.

        Returns True when `held` tokens remain in the context, or False if
        partial truncation was refused and the context had to be reset."""
        llama = self.llama
        if held >= llama.n_tokens:
            return True
        if self.rewinds and held > 0:
            if llama._ctx.kv_cache_seq_rm(-1, held, -1):
                llama.n_tokens = held
                return True
        llama.reset()
        return llama.n_tokens == held

    def _eval(self, part: list[int]) -> None:
        if self._stop is None:
            self._read(part)
            return
        for start in range(0, len(part), AHEAD_BATCH):
            if self._stop():
                raise _Stopped
            self._read(part[start:start + AHEAD_BATCH])

    def _read(self, part: list[int]) -> None:
        if not part:
            return
        self.read += len(part)
        if len(part) < MEASURE_MIN_TOKENS:
            self.llama.eval(part)
            return
        # Metal may return as soon as the last batch has been submitted.
        # Otherwise the next save pays for that batch in the cost model.
        self.state.synchronize()
        started = self._clock()
        self.llama.eval(part)
        self.state.synchronize()
        self.token_seconds = _blend(self.token_seconds,
                                    (self._clock() - started) / len(part))

    def _save(self, prefix: list[int], evaluated: int) -> None:
        below = self._best(prefix)
        gain = len(prefix) - (len(below.tokens) if below else 0)
        size = self.state.size()
        if not self._save_pays(gain, size, below.size if below else 0):
            return
        del below
        # Make room before ctypes allocates the new buffer. No caller may
        # hold an evicted _Kept while the replacement is being filled.
        while sum(k.size for k in self.kept) + size > self.budget:
            self.kept.remove(min(self.kept, key=lambda k: k.used))
        # A short, untimed evaluation can still be in flight.
        if evaluated < MEASURE_MIN_TOKENS:
            self.state.synchronize()
        started = self._clock()
        data = self.state.save(size)
        took = self._clock() - started
        self.save_per_byte = _blend(self.save_per_byte, took / size)
        self.kept.append(_Kept(prefix, data, size, self._tick()))
        self.saved += 1
        stats = getattr(self.llama, "prompt_stats", None)
        if stats is not None:
            stats.saved += 1
            stats.save_seconds += took
        if self.saved == 1:
            log.info("GGUF prompt snapshots: keeping her prompt at %d tokens "
                     "(%.0f MB, %.2fs) — a call that starts the same way "
                     "starts from there", len(prefix), size / 1e6, took)

    def _restore(self, kept: _Kept) -> None:
        llama = self.llama
        self.state.synchronize()
        started = self._clock()
        if not self.state.load(kept.data, kept.size):
            raise RuntimeError("llama.cpp would not take a kept state back")
        self.state.synchronize()
        took = self._clock() - started
        self.restore_per_byte = _blend(self.restore_per_byte, took / kept.size)
        n = len(kept.tokens)
        llama.n_tokens = n
        llama.input_ids[:n] = kept.tokens
        llama._requires_eval = True          # its logits are not the context's
        kept.used = self._tick()
        self.restored += 1
        stats = getattr(llama, "prompt_stats", None)
        if stats is not None:
            stats.restored_tokens += n
            stats.restore_seconds += took
        if self.restored == 1:
            log.info("GGUF prompt snapshots: a prompt started from %d kept "
                     "tokens (%.2fs to restore)", n, took)

    def _tick(self) -> int:
        self._uses += 1
        return self._uses


def _can_rewind(llama) -> bool:
    """Whether the context's KV cache can be cut back to any shorter prefix."""
    if (getattr(llama, "_is_recurrent", False)
            or getattr(llama, "_is_hybrid", False)
            or getattr(llama, "_is_swa", False)):
        return False
    model = getattr(getattr(llama, "_model", None), "model", None)
    if model is not None:
        with contextlib.suppress(Exception):
            import llama_cpp
            n_swa = getattr(llama_cpp, "llama_model_n_swa", None)
            if n_swa is not None and int(n_swa(model)) > 0:
                return False
    return True


def _blend(old: float | None, new: float) -> float:
    """A running rate that follows the machine without jumping on one call."""
    return new if old is None else 0.7 * old + 0.3 * new
