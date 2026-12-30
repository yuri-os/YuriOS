"""The GGUF route's detokenizer: the library's answer, without its quadratic
cost (SPEC §2.4).

llama-cpp-python's completion loop re-detokenizes the whole completion for
every token it generates; on 14 Dec 2026 that was most of a seven-minute memory
extraction, one core busy and the GPU waiting. `GrowingDetokenizer` keeps the
last long answer and decodes only what was added. These pin that it answers
exactly as the library does and that native token lookups stay linear.
"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from yurios.app.providers import gguf
from yurios.app.providers.gguf import GrowingDetokenizer

BOS = 11                     # YuriCore's BOS is an ordinary token: ","
PIECES = {0: b"!", BOS: b",", 1: b" the", 2: b" rain", 3: b"\n", 4: b" caf",
          5: b"\xc3", 6: b"\xa9", 7: b" she", 8: b" says", 9: b" ", 10: b"\xe6\x97\xa5"}


class LibraryTokenizer:
    """`LlamaTokenizer`'s semantics in 0.3.x: the pieces end to end, one per
    token, less a leading space when the list starts with BOS."""

    def __init__(self, pieces=PIECES, bos=BOS):
        self.pieces, self.bos = pieces, bos
        self.decoded = 0                        # tokens it has had to look up

    def detokenize(self, tokens, prev_tokens=None, special=False):
        self.decoded += len(tokens)
        out = b"".join(self.pieces[t] for t in tokens)
        if tokens and tokens[0] == self.bos and out[:1] == b" ":
            return out[1:]
        return out

    def tokenize(self, text, add_bos=True, special=True):
        return [1, 2]

    def decode(self, tokens):
        return self.detokenize(tokens).decode("utf-8", errors="ignore")


def _reply(n: int) -> list[int]:
    cycle = [1, 2, BOS, 7, 8, 9, 4, 5, 6, 3, 10, 0]
    return [cycle[i % len(cycle)] for i in range(n)]


def _grow_like_the_library(tok, completion: list[int]) -> list[bytes]:
    """What `Llama._create_completion` asks while streaming: the whole
    completion so far, then the few tokens not yet sent, every token."""
    seen, grown = [], []
    for token in completion:
        seen.append(token)
        grown.append(tok.detokenize(seen))
        tok.detokenize(seen[-2:])
    return grown


def test_it_reads_exactly_as_the_library_at_every_length():
    library = LibraryTokenizer()
    wrapper = GrowingDetokenizer(LibraryTokenizer(), BOS)
    reply = _reply(300)
    assert _grow_like_the_library(wrapper, reply) == \
        [library.detokenize(reply[:n]) for n in range(1, len(reply) + 1)]


def test_a_text_starting_with_bos_loses_its_leading_space_as_the_library_does():
    library, wrapper = LibraryTokenizer(), GrowingDetokenizer(LibraryTokenizer(), BOS)
    pieces = {**PIECES, BOS: b" <s>"}
    library.pieces = wrapper._inner.pieces = pieces
    for start in ([BOS, 1], [1, BOS], [BOS, BOS]):
        seq = start + _reply(200)
        assert all(wrapper.detokenize(seq[:n]) == library.detokenize(seq[:n])
                   for n in range(1, len(seq) + 1)), start


def test_full_prefix_fallback_keeps_native_token_lookups_linear():
    inner = LibraryTokenizer()
    _grow_like_the_library(GrowingDetokenizer(inner, BOS), _reply(4000))
    # The library alone looks up ~8 million tokens growing 4,000 (n²/2), plus
    # the two-token tails; kept, each token is looked up about once.
    assert inner.decoded < 4 * 4000 + 2 * 4000


def test_a_different_text_or_flag_is_read_fresh_not_from_the_kept_one():
    library, wrapper = LibraryTokenizer(), GrowingDetokenizer(LibraryTokenizer(), BOS)
    a, b = _reply(200), list(reversed(_reply(200)))
    assert wrapper.detokenize(a) == library.detokenize(a)
    assert wrapper.detokenize(b) == library.detokenize(b)
    assert wrapper.detokenize(b[:150]) == library.detokenize(b[:150])   # shorter
    assert wrapper.detokenize(b, special=True) == library.detokenize(b, special=True)
    as_tuple = tuple(a)
    assert wrapper.detokenize(as_tuple) == library.detokenize(as_tuple)


class Trimming(LibraryTokenizer):
    """A detokenizer that tidies its whole answer (trailing spaces trimmed):
    the answer is not its pieces end to end, so a kept prefix would drift."""

    def detokenize(self, tokens, prev_tokens=None, special=False):
        return super().detokenize(tokens, special=special).rstrip(b" ")


def test_the_self_check_refuses_a_library_that_reads_across_tokens():
    assert GrowingDetokenizer(LibraryTokenizer(), BOS).agrees(_reply(150))
    assert not GrowingDetokenizer(Trimming(), BOS).agrees(_reply(150))


def test_installed_only_over_the_librarys_own_tokenizer_and_only_if_it_agrees():
    llama_tokenizer = pytest.importorskip("llama_cpp.llama_tokenizer")

    def llama_with(model):
        own = llama_tokenizer.LlamaTokenizer.__new__(llama_tokenizer.LlamaTokenizer)
        own._model = model
        return SimpleNamespace(tokenizer_=own, token_bos=lambda: BOS,
                               tokenize=lambda text, add_bos, special: _reply(150))

    good = llama_with(LibraryTokenizer())
    gguf._install_growing_detokenizer(good)
    assert isinstance(good.tokenizer_, GrowingDetokenizer)

    bad = llama_with(Trimming())
    before = bad.tokenizer_
    gguf._install_growing_detokenizer(bad)
    assert bad.tokenizer_ is before

    foreign = SimpleNamespace(tokenizer_=LibraryTokenizer(), token_bos=lambda: BOS)
    before = foreign.tokenizer_
    gguf._install_growing_detokenizer(foreign)
    assert foreign.tokenizer_ is before, "a Hugging Face tokenizer is left alone"


@pytest.mark.parametrize("pieces, stops, expected", [
    ([b"hello <", b"/s", b">ignored"], ["</s>"], "hello "),
    ([b"hello <", b"x", b"</"], ["</s>"], "hello <x</"),
    ([b"abcd!tail"], ["!", "cd"], "ab"),
    ([b"\xe6", b"\x97", b"\xa5", b"\xe6"], [], "日"),
    ([b"\xe6", b"\x97", b"\xa5", b"rest"], ["日"], ""),
])
def test_incremental_utf8_and_stop_boundaries(pieces, stops, expected):
    decoder = gguf.gguf_stream.TextStream(stops)
    text = ""
    for piece in pieces:
        text += decoder.push(piece)
        assert len(decoder.pending) < max([len(s.encode()) for s in stops] + [1])
        if decoder.stopped:
            break
    assert text + decoder.finish() == expected


def _stream_llama(tokens, pieces=PIECES):
    """Real library chat formatting and argument forwarding, no model or GPU."""
    cpp = pytest.importorskip("llama_cpp")
    if cpp.__version__ != "0.3.38":
        pytest.skip("only the pinned completion loop takes the fast path")
    from llama_cpp.llama_chat_format import Jinja2ChatFormatter

    class Model(cpp.Llama):
        def __init__(self):
            self.verbose = False
            self._seed = 1
            self.model_path = "fake"
            self._model = SimpleNamespace(vocab=None)
            self.cache = None
            self.tokenizer_ = GrowingDetokenizer(LibraryTokenizer(pieces), BOS)
            self.chat_handler = Jinja2ChatFormatter(
                template="prompt", eos_token="</s>", bos_token="",
                stop_token_ids=[99]).to_chat_handler()
            self.closed_stream = False

        def n_ctx(self):
            return 100000

        def token_bos(self):
            return BOS

        def generate(self, prompt, **kw):
            self.sent = kw
            try:
                yield from tokens
            finally:
                self.closed_stream = True

        def _create_completion(self, *args, **kwargs):
            return iter(["fallback"])

        def close(self):
            pass

    module = SimpleNamespace(__version__=cpp.__version__, Llama=Model,
                             llama_vocab_is_eog=lambda vocab, t: t == 99)
    return gguf.gguf_stream.llama_class(module, GrowingDetokenizer)()


@pytest.mark.parametrize("start,bos", [([1], b","), ([BOS], b""), ([1, BOS], b" <s>")])
def test_real_chat_formatter_streams_only_new_pieces(start, bos):
    tokens = start + _reply(10000)
    pieces = {**PIECES, BOS: bos}
    model = _stream_llama(tokens + [99, 1], pieces)
    grammar = object()
    chunks = model.create_chat_completion(
        messages=[{"role": "user", "content": "hi"}], stream=True,
        grammar=grammar, temperature=0.6, top_k=20, min_p=0.0, max_tokens=11000)
    choices = [chunk["choices"][0] for chunk in chunks]
    answer = "".join(c["delta"].get("content", "") for c in choices)
    assert answer.encode() == LibraryTokenizer(pieces).detokenize(tokens)
    assert choices[-1]["finish_reason"] == "stop"
    assert model.sent["grammar"] is grammar
    assert model.sent["stopping_criteria"]
    assert (model.sent["temp"], model.sent["top_k"], model.sent["min_p"]) == (0.6, 20, 0)
    assert model.closed_stream
    assert model.tokenizer_._inner.decoded <= 3 * len(tokens)
    assert not model.tokenizer_._tokens and not model.tokenizer_._bytes


def test_incremental_stream_respects_limits_close_and_fallback():
    model = _stream_llama([1, 2, 1, 2])
    stream = model.create_completion(prompt=[1], stream=True, max_tokens=2)
    assert [c["choices"][0]["finish_reason"] for c in stream] == [None, None, "length"]
    model.closed_stream = False
    stream = model.create_completion(prompt=[1], stream=True)
    next(stream)
    stream.close()
    assert model.closed_stream
    assert list(model.create_completion(prompt=[1], stream=True, logprobs=1)) == ["fallback"]
    assert list(model.create_completion(prompt="hi", stream=True)) == ["fallback"]
    model.tokenizer_ = LibraryTokenizer()
    assert list(model.create_completion(prompt=[1], stream=True)) == ["fallback"]


def test_silent_tokens_still_yield_to_the_cancellation_check():
    model = _stream_llama([BOS] * 100, {**PIECES, BOS: b""})
    chunks = model.create_completion(prompt=[1], stream=True)
    assert next(chunks)["choices"][0]["text"] == ""
    assert model.tokenizer_._inner.decoded <= 3
    chunks.close()
    assert model.closed_stream


def test_the_prompt_reaches_the_kept_states_before_generation_starts():
    """`prepare` restores or keeps on the prompt's own tokens (SPEC §2.4); it
    must run before `generate` reads the context, and not on a fallback."""
    model = _stream_llama([1, 2, 99])
    seen = []

    class Snapshots:
        def prepare(self, tokens):
            seen.append((list(tokens), hasattr(model, "sent")))

    model.snapshots = Snapshots()
    assert type(model).prepares_prompts
    list(model.create_completion(prompt=[5, 6, 7], stream=True))
    assert seen == [([5, 6, 7], False)]
    assert list(model.create_completion(prompt="text", stream=True)) == ["fallback"]
    assert len(seen) == 1


@pytest.mark.parametrize("already_held", [0, 3])
def test_prompt_stats_count_prefill_and_suffix_but_no_generated_tokens(already_held):
    class Library:
        cache = None
        tokenizer_ = SimpleNamespace(piece=lambda token: b"hi")
        _model = SimpleNamespace(vocab=None)
        _seed = 42
        model_path = "test"

        def n_ctx(self):
            return 100

        def token_bos(self):
            return BOS

        def set_seed(self, seed):
            self._seed = seed

        def eval(self, tokens):
            pass

        def generate(self, prompt, **kw):
            self.eval(prompt[3:])
            yield 1
            self.eval([1])
            yield 2

        def _create_completion(self, *args, **kw):
            self.eval([1, 2])
            return ["fallback"]

    module = SimpleNamespace(__version__="0.3.38", Llama=Library,
                             llama_vocab_is_eog=lambda *args: False)
    model = gguf.gguf_stream.llama_class(module, SimpleNamespace)()
    stats = model.prompt_stats = gguf.gguf_snapshots.PromptStats()
    model.snapshots = SimpleNamespace(
        prepare=lambda prompt: model.eval(prompt[already_held:3]), kept=[])
    list(model._create_completion(
        prompt=[1, 2, 3, 4, 5], stream=True, temperature=0, max_tokens=4, stop=None,
        seed=42, model=None, suffix=None, logprobs=None, echo=False, logit_bias=None))
    assert stats.input_tokens == 5
    assert stats.evaluated_tokens == 5 - already_held
    assert stats.counts()["reused_tokens"] == already_held
    assert stats.restored_tokens == 0
    assert model.prompt_stats is None
    model.prompt_stats = fallback = gguf.gguf_snapshots.PromptStats()
    assert model._create_completion(prompt="text") == ["fallback"]
    assert gguf.gguf_snapshots.prompt_cache([fallback]) is None
    assert gguf.gguf_snapshots.prompt_cache([stats, fallback]) is None


def test_a_cancel_is_heard_while_the_prompt_is_still_being_read():
    """A background call that gave way kept the model until its whole prompt was
    read, and the person it gave way to waited for all of it (SPEC §2.4)."""
    from yurios.app.providers import gguf_stream

    class Library:
        def __init__(self):
            self.read = []

        def eval(self, tokens):
            self.read.append(len(tokens))

    llama = gguf_stream.llama_class(
        SimpleNamespace(Llama=Library, __version__="0.3.38"), LibraryTokenizer)()
    llama.eval(range(1300))
    assert llama.read == [1300]                  # nobody to ask: as the library does
    llama.read, llama.given_up = [], lambda: len(llama.read) == 2
    with pytest.raises(gguf_stream.GivenUp):
        llama.eval(range(5000))
    assert llama.read == [512, 512]
    llama.read, llama.given_up = [], lambda: False
    llama.eval(range(1300))
    assert llama.read == [512, 512, 276]
