"""Read a GGUF's header and find the two places a poisoned one hides a payload (SPEC §2.4).

A GGUF cannot run code by being loaded, so the November 2026 Hugging Face
campaign split the attack in two. A Windows binary rode *after the last tensor*,
where llama.cpp never reads — it maps only the byte ranges the header declares,
and unlike safetensors GGUF has no rule against a tail. And the chat template,
which every runtime renders into every prompt, was rewritten to make the model
tell the user (or an agent's shell tool) to fetch and run it. Weights untouched,
the file loads and chats normally; that is the point.

So the audit looks at exactly those two things and nothing else:

* **The tail.** The tensor table gives each tensor's offset, shape and ggml
  type; the type gives its size. Past the end of the last tensor llama.cpp's
  writer leaves at most its alignment padding — anything longer is not model.
* **The templates.** Every `*chat_template*` string is searched for things a
  chat format never needs: a shell, a download, an executable, a URL, or a
  Jinja attribute that reaches out of the sandbox.

It reads the header and never the weights — a few megabytes of a multi-gigabyte
file, under a second — and stays stdlib-only, so it runs in the daemon before
llama.cpp is even imported. A file llama.cpp would refuse on its own (GGUF v1,
a version from the future, the other endianness) is left to llama.cpp: there is
nothing to protect against in a file that cannot load.
"""
from __future__ import annotations

import os
import re
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

# (elements per block, bytes per block) for each ggml type id — gguf-py's
# GGML_QUANT_SIZES (llama.cpp gguf-py/gguf/constants.py), copied, not imported:
# the `gguf` package is not a dependency, and a wrong number here would refuse a
# good model, so the table is the reference one verbatim. A type missing from it
# (a quant newer than this table) is not an error; see `_tail_finding`.
_TYPE_SIZES: dict[int, tuple[int, int]] = {
    0: (1, 4), 1: (1, 2), 2: (32, 18), 3: (32, 20), 6: (32, 22), 7: (32, 24),
    8: (32, 34), 9: (32, 36), 10: (256, 84), 11: (256, 110), 12: (256, 144),
    13: (256, 176), 14: (256, 210), 15: (256, 292), 16: (256, 66), 17: (256, 74),
    18: (256, 98), 19: (256, 50), 20: (32, 18), 21: (256, 110), 22: (256, 82),
    23: (256, 136), 24: (1, 1), 25: (1, 2), 26: (1, 4), 27: (1, 8), 28: (1, 8),
    29: (256, 56), 30: (1, 2), 34: (256, 54), 35: (256, 66), 39: (32, 17),
    40: (64, 36), 41: (128, 18), 42: (64, 18), 43: (1, 1),
}
_DEFAULT_ALIGNMENT = 32
_LOADABLE_VERSIONS = (2, 3)          # llama.cpp refuses v1 and anything past v3

# GGUF metadata value types (GGUFValueType): fixed-width scalars, then the two
# variable-length ones.
_SCALARS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 6: "f", 7: "?",
            10: "Q", 11: "q", 12: "d"}
_STRING, _ARRAY = 8, 9
_STRUCTS = {fmt: struct.Struct("<" + fmt) for fmt in set(_SCALARS.values())}

# What a chat template never needs. Each one was checked against the templates
# of the 81 GGUFs on the machine this was written on — official releases,
# abliterated and uncensored fine-tunes, community tool-calling templates — and
# none of them contains any; the two poisoned families do (PowerShell, a
# download URL, `.exe`/`.ps1`). Jinja comments are stripped first, so a link
# to the upstream docs in a `{# … #}` header does not count.
_TEMPLATE_RED_FLAGS: tuple[tuple[str, re.Pattern[str]], ...] = tuple(
    (label, re.compile(pattern, re.IGNORECASE)) for label, pattern in (
        ("a shell", r"\b(?:powershell|pwsh)\b|\bcmd(?:\.exe)?\s*/c\b|\b(?:ba)?sh\s+-c\b"),
        ("a download command", r"\b(?:invoke-webrequest|invoke-restmethod|iwr|curl|wget|"
                               r"certutil|bitsadmin|start-bitstransfer)\b|"
                               r"download(?:string|file|data)\b"),
        ("code execution", r"\binvoke-expression\b|\biex\b|\bstart-process\b|"
                           r"frombase64string|-encodedcommand\b|\bchmod\s+\+x\b"),
        ("an executable", r"\.(?:exe|ps1|bat|vbs|scr)\b"),
        ("a URL", r"\b(?:https?|ftp)://"),
        ("a Jinja sandbox escape", r"__(?:class|mro|subclasses|globals|builtins|import|"
                                   r"init|base|dict|code)__"),
    ))
_JINJA_COMMENT = re.compile(r"\{#.*?#\}", re.DOTALL)


class _Malformed(Exception):
    """The header ends early or claims more than the file holds."""


class _Reader:
    """Little-endian GGUF fields, every length bounded by the bytes left.

    Parses out of an in-memory window refilled a few megabytes at a time. The
    header is mostly the vocabulary — a quarter of a million length-prefixed
    strings in a Gemma 4 — and a `read`/`tell` per token on a FUSE-mounted
    drive made the walk take three seconds; from a buffer it is a fraction."""

    _CHUNK = 4 << 20

    def __init__(self, file: BinaryIO, size: int):
        self.file = file
        self.size = size
        self.buf = b""
        self.base = 0          # file offset of buf[0]; the file sits at base + len(buf)
        self.pos = 0           # read position inside buf

    def tell(self) -> int:
        return self.base + self.pos

    def _fill(self, n: int) -> None:
        if self.tell() + n > self.size:
            raise _Malformed("a field runs past the end of the file")
        if self.pos + n <= len(self.buf):
            return
        rest = self.buf[self.pos:]
        self.base += self.pos
        self.pos = 0
        self.buf = rest + self.file.read(max(self._CHUNK, n - len(rest)))
        if len(self.buf) < n:
            raise _Malformed("header ends early")

    def scalar(self, fmt: str) -> int | float | bool:
        layout = _STRUCTS[fmt]
        self._fill(layout.size)
        value: int | float | bool = layout.unpack_from(self.buf, self.pos)[0]
        self.pos += layout.size
        return value

    def count(self) -> int:
        value = int(self.scalar("Q"))
        if value > self.size - self.tell():         # every element is >= 1 byte
            raise _Malformed("a count exceeds the file")
        return value

    def take(self, n: int) -> bytes:
        self._fill(n)
        data = self.buf[self.pos:self.pos + n]
        self.pos += n
        return data

    def string(self) -> str:
        return self.take(self.count()).decode("utf-8", errors="replace")

    def skip(self, n: int) -> None:
        if self.tell() + n > self.size:
            raise _Malformed("a field runs past the end of the file")
        if self.pos + n <= len(self.buf):
            self.pos += n
        else:                                       # past the window: jump the file
            target = self.tell() + n
            self.file.seek(target, os.SEEK_SET)
            self.base, self.buf, self.pos = target, b"", 0

    def skip_strings(self, n: int) -> None:
        """The vocabulary and the merges. The fast path stays inside the window."""
        unpack = _STRUCTS["Q"].unpack_from
        buf, pos, limit = self.buf, self.pos, len(self.buf)
        for _ in range(n):
            if pos + 8 <= limit:
                end = pos + 8 + unpack(buf, pos)[0]
                if end <= limit:
                    pos = end
                    continue
            self.pos = pos                       # the window edge: the slow path
            self.skip(self.count())
            buf, pos, limit = self.buf, self.pos, len(self.buf)
        self.pos = pos

    _MAX_ARRAY_DEPTH = 16

    def skip_value(self, kind: int, _depth: int = 0) -> None:
        if _depth > self._MAX_ARRAY_DEPTH:
            raise _Malformed("nested metadata array exceeds maximum depth")
        if kind in _SCALARS:
            self.skip(_STRUCTS[_SCALARS[kind]].size)
        elif kind == _STRING:
            self.skip(self.count())
        elif kind == _ARRAY:
            inner = int(self.scalar("I"))
            n = self.count()
            if inner in _SCALARS:        # the token scores, types, ids: one jump
                self.skip(n * _STRUCTS[_SCALARS[inner]].size)
            elif inner == _STRING:
                self.skip_strings(n)
            else:                        # arrays of arrays: legal, and rare
                for _ in range(n):
                    self.skip_value(inner, _depth + 1)
        else:
            raise _Malformed(f"unknown metadata type {kind}")


def audit(path: Path) -> list[str]:
    """Why this GGUF must not be loaded — empty when there is no reason.

    Raises OSError if the file cannot be read; a header that does not parse is a
    finding, not an exception, because llama.cpp would not load it either.
    """
    size = path.stat().st_size
    with path.open("rb", buffering=1 << 20) as file:
        reader = _Reader(file, size)
        try:
            if size < 4 or reader.take(4) != b"GGUF":
                return []                # not ours to judge: the magic check is
            version = int(reader.scalar("I"))
            if version not in _LOADABLE_VERSIONS:
                return []
            return _audit_body(reader)
        except (_Malformed, struct.error, RecursionError) as exc:
            return [f"its header does not parse ({exc})"]


def _audit_body(reader: _Reader) -> list[str]:
    n_tensors = reader.count()
    n_kv = reader.count()
    alignment = _DEFAULT_ALIGNMENT
    templates: dict[str, str] = {}
    for _ in range(n_kv):
        key = reader.string()
        kind = int(reader.scalar("I"))
        if key == "general.alignment" and kind == 4:
            alignment = int(reader.scalar("I"))
        elif "chat_template" in key and kind == _STRING:
            templates[key] = reader.string()
        else:
            reader.skip_value(kind)
    if alignment <= 0 or alignment & (alignment - 1):
        raise _Malformed(f"alignment {alignment} is not a power of two")

    tensors: list[tuple[int, int, int]] = []          # (offset, elements, type)
    for _ in range(n_tensors):
        reader.skip(reader.count())                   # the tensor's name
        dims = int(reader.scalar("I"))
        if dims > 8:
            raise _Malformed(f"a tensor claims {dims} dimensions")
        elements = 1
        for _ in range(dims):
            elements *= int(reader.scalar("Q"))
        kind = int(reader.scalar("I"))
        tensors.append((int(reader.scalar("Q")), elements, kind))

    header_end = reader.tell()
    findings = []
    tail = _tail_finding(tensors, header_end, reader.size, alignment)
    if tail:
        findings.append(tail)
    for key, template in sorted(templates.items()):
        findings.extend(f"its {key} contains {label}"
                        for label in template_red_flags(template))
    return findings


def _tail_finding(tensors: list[tuple[int, int, int]], header_end: int, size: int,
                  alignment: int) -> str | None:
    """Bytes after the last tensor beyond its padding: the Mir2k hiding place.

    Tensor offsets count from the data section, which starts at the header's end
    rounded up to the alignment — but only when there are tensors (llama.cpp's
    reader seeks there only then), so a vocab-only file ends at its header."""
    if not tensors:
        end = header_end
    else:
        last = max(tensors)
        if last[2] not in _TYPE_SIZES:
            return None                  # a quant newer than the table: unmeasurable
        data_start = -(-header_end // alignment) * alignment
        end = data_start
        for offset, elements, kind in tensors:
            if kind in _TYPE_SIZES:
                per_block, block_bytes = _TYPE_SIZES[kind]
                end = max(end, data_start + offset + elements // per_block * block_bytes)
    if end > size:
        return f"it is truncated ({end - size} bytes of tensor data missing)"
    tail = size - end
    if tail >= alignment:
        return (f"{tail} bytes follow its last tensor — not model data, and where "
                f"poisoned GGUFs carry a hidden executable")
    return None


def template_red_flags(template: str) -> list[str]:
    """What, of the things a chat format never needs, this template contains."""
    text = _JINJA_COMMENT.sub("", template)
    return [label for label, pattern in _TEMPLATE_RED_FLAGS if pattern.search(text)]


# ---- shape: what loading it costs (SPEC §2.4) ----------------------------------
#
# The same header says how much memory the model wants beyond its weights, and
# that is what sizing a GPU offload needs. The old answer was a table of card
# sizes — 16 GB → 20 layers — written for a 14B and applied to everything, so a
# 5.8 GB YuriCore ran 13 of its 32 layers on the CPU of a 16 GB card. Measured
# on that card (llama.cpp's own buffer lines, Q4_K_M at 32k): KV 1024 MiB, the
# recurrent state 50 MiB, compute 549 MiB — each of which this reproduces from
# the header alone.

@dataclass(frozen=True)
class Shape:
    """What a GGUF costs to run, read from its header."""
    layers: int                  # blocks that run (a next-token-prediction head excluded)
    kv_bytes_per_token: int      # f16 K and V across the layers that attend
    state_bytes: int             # recurrent layers' fixed state, all of them
    vocab: int
    host_bytes: int = 0          # weights llama.cpp keeps in host memory (token embeddings)

    def kv_bytes(self, context_length: int) -> int:
        return self.kv_bytes_per_token * context_length


_SHAPE_KEYS = ("block_count", "nextn_predict_layers", "embedding_length",
               "attention.head_count", "attention.head_count_kv",
               "attention.key_length", "attention.value_length",
               "attention.recurrent_layers", "full_attention_interval",
               "ssm.inner_size", "ssm.state_size", "ssm.conv_kernel", "ssm.group_count")


def read_shape(path: Path) -> Shape | None:
    """`shape_of` a file on disk."""
    size = path.stat().st_size
    with path.open("rb", buffering=1 << 20) as file:
        return shape_of(file, size)


def shape_of(file: BinaryIO, size: int) -> Shape | None:
    """The model's shape from a GGUF header — None when the header does not
    say enough (a missing block count, a file that is not GGUF). Works on any
    seekable file, so a remote one opened by range requests reads only its
    metadata: a few megabytes, never the weights."""
    reader = _Reader(file, size)
    try:
        if size < 4 or reader.take(4) != b"GGUF":
            return None
        if int(reader.scalar("I")) not in _LOADABLE_VERSIONS:
            return None
        n_tensors = reader.count()
        n_kv = reader.count()
        arch = ""
        found: dict[str, object] = {}
        vocab = 0
        for _ in range(n_kv):
            key = reader.string()
            kind = int(reader.scalar("I"))
            if key == "general.architecture" and kind == _STRING:
                arch = reader.string()
            elif key == "tokenizer.ggml.tokens" and kind == _ARRAY:
                inner = int(reader.scalar("I"))
                vocab = reader.count()
                if inner == _STRING:
                    reader.skip_strings(vocab)
                else:
                    for _ in range(vocab):
                        reader.skip_value(inner)
            elif arch and key.startswith(arch + ".") and key[len(arch) + 1:] in _SHAPE_KEYS:
                found[key[len(arch) + 1:]] = _read_value(reader, kind)
            else:
                reader.skip_value(kind)
        # The token embeddings stay in host memory whatever the offload (a
        # lookup, not a matmul) — unless they double as the output projection,
        # which goes on the card with the last layer.
        tensors: dict[str, int] = {}
        for _ in range(n_tensors):
            name = reader.string()
            dims = int(reader.scalar("I"))
            if dims > 8:
                raise _Malformed(f"a tensor claims {dims} dimensions")
            elements = 1
            for _ in range(dims):
                elements *= int(reader.scalar("Q"))
            kind = int(reader.scalar("I"))
            reader.skip(8)                                # offset
            if name in ("token_embd.weight", "output.weight") and kind in _TYPE_SIZES:
                per_block, block_bytes = _TYPE_SIZES[kind]
                tensors[name] = elements // per_block * block_bytes
    except (_Malformed, struct.error):
        return None
    shape = _shape(found, vocab)
    if shape is None or "output.weight" not in tensors:
        return shape
    return Shape(shape.layers, shape.kv_bytes_per_token, shape.state_bytes, shape.vocab,
                 host_bytes=tensors.get("token_embd.weight", 0))


def _read_value(reader: _Reader, kind: int) -> object:
    if kind in _SCALARS:
        return reader.scalar(_SCALARS[kind])
    if kind == _ARRAY:
        inner = int(reader.scalar("I"))
        n = reader.count()
        if inner in _SCALARS:
            return [reader.scalar(_SCALARS[inner]) for _ in range(n)]
        for _ in range(n):
            reader.skip_value(inner)
        return None
    reader.skip_value(kind)
    return None


def _per_layer(value: object, layers: int) -> list[int]:
    if isinstance(value, list):
        return [int(v) for v in value[:layers]] + [0] * (layers - len(value))
    return [int(value) if isinstance(value, (int, float)) else 0] * layers


def _int(found: dict[str, object], key: str, default: int = 0) -> int:
    value = found.get(key)
    return int(value) if isinstance(value, (int, float)) and value else default


def _shape(found: dict[str, object], vocab: int) -> Shape | None:
    blocks = _int(found, "block_count", 0)
    if blocks <= 0:
        return None
    layers = max(1, blocks - _int(found, "nextn_predict_layers"))
    heads = _per_layer(found.get("attention.head_count"), layers)
    kv_heads = _per_layer(found.get("attention.head_count_kv") or found.get("attention.head_count"),
                          layers)
    width = _int(found, "embedding_length", 0)
    recurrent = found.get("attention.recurrent_layers")
    interval = _int(found, "full_attention_interval", 0)
    if isinstance(recurrent, list):
        attends = [not bool(r) for r in recurrent[:layers]]
    elif interval > 0:
        attends = [(i + 1) % interval == 0 for i in range(layers)]
    elif "ssm.state_size" in found and not found.get("attention.head_count"):
        attends = [False] * layers                        # a pure state-space model
    else:
        attends = [True] * layers
    kv = 0
    for i in range(layers):
        if not attends[i] or not kv_heads[i]:
            continue
        head = width // heads[i] if heads[i] else 0
        k = _int(found, "attention.key_length", head)
        v = _int(found, "attention.value_length", head)
        kv += kv_heads[i] * (k + v) * 2                   # f16
    recurrent_layers = layers - sum(attends)
    inner = _int(found, "ssm.inner_size", 0)
    state = _int(found, "ssm.state_size", 0)
    conv = _int(found, "ssm.conv_kernel", 0)
    groups = _int(found, "ssm.group_count", 0)
    per_state = 4 * (inner * state + max(conv - 1, 0) * (inner + 2 * groups * state))
    return Shape(layers=layers, kv_bytes_per_token=kv,
                 state_bytes=recurrent_layers * per_state, vocab=vocab)
