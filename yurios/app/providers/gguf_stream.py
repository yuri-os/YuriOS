"""Incremental text output for llama-cpp-python's tokenized chat requests (SPEC §2.4).

The stock completion loop asks for a fresh immutable copy of the entire reply
on every token. Even with cached token pieces, copying and searching all those
prefixes is quadratic. Keep the library's chat formatter, grammar construction,
sampler and generator. Only the conversion of generated tokens to streamed
text chunks changes, and only for the library version and call shape we know.
"""
from __future__ import annotations

import codecs
import random
import time
import uuid
from collections.abc import Iterator


#: How much of a prompt is read between two looks at whether anybody still wants
#: the answer: llama.cpp's own physical batch, so looking costs no speed.
STOP_BATCH = 512


class GivenUp(Exception):
    """The call was cancelled while its prompt was still being read."""


def llama_class(module, tokenizer_type):
    """Keep other versions and custom tokenizers on their own completion loop."""
    if getattr(module, "__version__", None) != "0.3.38":
        return module.Llama

    class StreamingLlama(module.Llama):
        #: `_create_completion` hands the prompt to `self.snapshots`, when set.
        prepares_prompts = True
        prompt_stats = None
        #: Asked between batches whether the caller has gone, when set.
        given_up = None

        def eval(self, tokens):
            # A cancel used to be seen only at the first token written, so a
            # background call that had given way kept the model until its whole
            # prompt was read: most of a minute, with a person waiting. What was
            # read stays in the context, so stopping here leaves it sound.
            step = len(tokens) if self.given_up is None else STOP_BATCH
            for start in range(0, len(tokens), step or 1):
                if self.given_up is not None and self.given_up():
                    raise GivenUp
                part = tokens[start:start + step]
                super().eval(part)
                # Count the actual batches, including the suffix generate()
                # reads and any retry from scratch after a failed restore.
                if self.prompt_stats is not None:
                    self.prompt_stats.evaluated_tokens += len(part)

        def _create_completion(self, *args, **kw):
            prompt = kw.get("prompt")
            if (args or not isinstance(prompt, list) or not prompt
                    or not kw.get("stream") or kw.get("suffix") is not None
                    or kw.get("logprobs") is not None or kw.get("echo")
                    or kw.get("logit_bias") or self.cache is not None
                    or not isinstance(self.tokenizer_, tokenizer_type)
                    or len(prompt) >= self.n_ctx()):
                self.prompt_stats = None  # the native loop also evaluates completion tokens
                return super()._create_completion(*args, **kw)
            # Her kept prompt states (gguf_snapshots.py, SPEC §2.4): restored
            # or kept here, on the prompt's own tokens, before generation.
            snapshots = getattr(self, "snapshots", None)
            if snapshots is not None:
                done = snapshots.prepare(prompt)
                if self.prompt_stats is not None:
                    self.prompt_stats.kept_bytes = sum(k.size for k in snapshots.kept)
                if done:                    # read ahead: there is no reply to write
                    self.prompt_stats = None
                    return iter(())
            return stream(self, module.llama_vocab_is_eog, **kw)

    return StreamingLlama


class TextStream:
    """Keep only incomplete UTF-8 and a possible prefix of a stop string."""

    def __init__(self, stops: list[str]):
        self.stops = [s.encode("utf-8") for s in stops if s]
        self.pending = b""
        self.stopped = False
        self.decode = codecs.getincrementaldecoder("utf-8")(errors="ignore").decode

    def push(self, piece: bytes) -> str:
        data = self.pending + piece
        self.pending = b""
        cut = len(data)
        for stop in self.stops:
            at = data.find(stop)
            if at >= 0:
                self.stopped = True
                cut = min(cut, at)
        if self.stopped:
            return self.decode(data[:cut], final=True)
        keep = 0
        for stop in self.stops:
            for n in range(min(len(stop) - 1, len(data)), keep, -1):
                if data.endswith(stop[:n]):
                    keep = n
                    break
        if keep:
            self.pending = data[-keep:]
            data = data[:-keep]
        return self.decode(data)

    def finish(self) -> str:
        return "" if self.stopped else self.decode(self.pending, final=True)


def stream(llama, is_eog, *, prompt, max_tokens, stop, seed, model, temperature,
           stream, suffix, logprobs, echo, logit_bias, **sampling) -> Iterator[dict]:
    """The 0.3.38 _create_completion arguments remaining after formatting
    map directly to generate(), including grammar and stopping criteria."""
    stops = [stop] if isinstance(stop, str) else (stop or [])
    output = TextStream(stops)
    room = llama.n_ctx() - len(prompt)
    limit = min(room, max_tokens) if max_tokens and max_tokens > 0 else room
    llama.set_seed(seed if seed is not None else random.Random(llama._seed).randint(0, 2**32))
    header = {"id": f"cmpl-{uuid.uuid4()}", "created": int(time.time()),
              "model": model or llama.model_path, "object": "text_completion"}

    def chunk(text: str, reason: str | None = None) -> dict:
        return {**header, "choices": [{"index": 0, "text": text,
                                      "logprobs": None, "finish_reason": reason}]}

    reason = "stop"
    tokens = llama.generate(prompt, temp=temperature, **sampling)
    trim_space = False
    try:
        for count, token in enumerate(tokens, 1):
            if count == 1:
                if llama.prompt_stats is not None:
                    llama.prompt_stats.input_tokens = len(prompt)
                llama.prompt_stats = None  # subsequent evals are generated tokens
            if is_eog(llama._model.vocab, token):
                break
            piece = llama.tokenizer_.piece(token)
            if count == 1:
                trim_space = token == llama.token_bos()
            if trim_space and piece:
                # A silent BOS can put the leading space on a later token.
                piece = piece.removeprefix(b" ")
                trim_space = False
            text = output.push(piece)
            # The worker checks cancellation on each chunk. Give it control
            # even for a silent token or a withheld stop/UTF-8 prefix.
            if text or not output.stopped:
                yield chunk(text)
            if output.stopped:
                break
            if count >= limit:
                reason = "length"
                break
    finally:
        tokens.close()
    tail = output.finish()
    if tail:
        yield chunk(tail)
    yield chunk("", reason)
