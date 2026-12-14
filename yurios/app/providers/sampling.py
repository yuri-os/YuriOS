"""What a background model call samples with, when its caller does not say (SPEC §2.4).

Every utility call — partner-model extraction, the summary, the mind's own
calls, DREAM — used to ask for temperature 0.2 and leave the rest to the
server: on an in-process GGUF that is llama.cpp's top_k 40 and min_p 0.05.
YuriCore's own cards name no sampling; its base model's
(petruhonk/Qwen3.8-9B-Distill-uncensored-heretic) gives one set, Qwen3.5's own
for a precise thinking task, and warns that "Greedy decoding on long
generations is a known repetition-loop failure mode for reasoning models in
this class". So YuriCore samples as that card says. Any other model keeps 0.2
and its server's defaults: what suits it is its card's to say, and nothing
here has read that card.

What this does not do is stop a loop. On 14 Dec 2026 an extraction on YuriCore
reasoned to its whole 10,048-token budget and answered nothing; replayed on
the same model, it was the reasoning going round one undecided question until
it repeated itself word for word. With the speaker labels fixed, that was 2
runs in 5 at the old sampling and 2 in 5 at this one, and a loop at this one
ran on to the ceiling just the same. What stopped it was a tie-break in the
extraction prompt (`memory/partner.py`): 0 runs in 10.
"""
from __future__ import annotations

import re

#: YuriCore's sampling for every pass, thinking or not: its base card gives one
#: set and says the model always reasons.
YURICORE = {"temperature": 0.6, "top_p": 0.95, "top_k": 20, "min_p": 0.0}

#: Every other model's background call: what it always was.
DEFAULT = {"temperature": 0.2}


def is_yuricore(model: str) -> bool:
    """True for a route to YuriCore: `gguf/Yuri-OS/YuriCore-9B-GGUF:Q8_0`, a
    path to its file, or the name LM Studio gives it."""
    name = (model or "").rsplit("/", 1)[-1]
    return bool(re.search(r"(?i)(?:^|[-_.])yuricore(?:$|[-_.:@])", name))


def utility_sampling(model: str) -> dict[str, float]:
    """The sampling a background call on `model` asks for unless it says."""
    return dict(YURICORE if is_yuricore(model) else DEFAULT)


def sampling_params(defaults: dict[str, float], params: dict) -> dict[str, float]:
    """Explicit parameters also apply to models with only a temperature default."""
    return {**defaults, **{key: params[key] for key in YURICORE if key in params}}
