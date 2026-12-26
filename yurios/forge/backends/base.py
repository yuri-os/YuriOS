"""The backend seam — the one interface every image generator is reduced to.

A backend is *any* way of turning a request into pixels: a local ComfyUI graph,
a hosted API, a stub. The service knows nothing about which one it holds. Swapping
the generator is swapping the object behind this interface — the image-side of the
model-agnostic runtime (→ ch. 07; → ch. 26, the consistency machinery is generic).
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Callable, Optional

from ..types import Capabilities, EditRequest, GenRequest, ImageResult


class ImageBackend(ABC):
    name: str = "base"

    # Free VRAM (GiB) below which this backend's resident weights won't fit
    # next to an LLM co-tenant — the VRAM parker's (world/vram.py) signal for
    # "this backend needs the GPU to itself sometimes." None (the default)
    # means the backend isn't a resident local GPU model (mock, openrouter,
    # off) — the parker never engages for it.
    RESIDENT_FREE_GIB: Optional[float] = None

    # Called on the render's own thread between two steps, by a backend that
    # `can_pause`. It may `set_down()` the weights, wait, and `pick_up()` them
    # again, or raise to end the render there (SPEC §7.6a).
    on_step: Optional[Callable[[], None]] = None
    can_pause: bool = False

    # Told where a render has got to, on that same thread (SPEC §7.6b): the
    # phase (`loading`, `drawing`, `sharpening`, `finishing`), the step and how
    # many it has, and how much of the whole render's work is done. A backend
    # that can't tell says nothing, and the room counts the seconds instead.
    progress: Optional[Callable[..., None]] = None

    def _say(self, phase: str, step: int = 0, steps: int = 0,
             done: float = 0.0, total: float = 0.0) -> None:
        if self.progress is not None:
            self.progress(phase, step, steps, done, total)

    def set_down(self) -> None:
        """Free the weights of a render that is standing still between steps."""

    def pick_up(self) -> None:
        """Load them again, so that render goes on from the same step."""

    @abstractmethod
    def generate(self, req: GenRequest) -> ImageResult:
        """Text-to-image. Must return PNG (or other) bytes in an ImageResult."""

    def edit(self, req: EditRequest) -> ImageResult:
        """Reference-driven edit. Override in backends that support it."""
        raise NotImplementedError(f"{self.name} backend does not support editing")

    @abstractmethod
    def capabilities(self) -> Capabilities:
        ...

    def prompt_counts(self, positive: str, negative: str) -> dict | None:
        """Optional measurement using resident tokenizers only."""
        return None

    def health(self) -> bool:
        """Cheap reachability check. Override for networked backends."""
        return True

def sequence_counts(pipe: Any, positive: str, negative: str, budget: int) -> dict | None:
    """Measure transformer prompts before the pipeline would truncate them.

    Anima has two tokenizers. Krea wraps the text in a template and discards
    the leading tokens before attending to it. Use the pipeline's own offsets.
    """
    tokenizer = getattr(pipe, "tokenizer", None)
    if tokenizer is None:
        return None
    other = getattr(pipe, "t5_tokenizer", None)
    prefix = getattr(pipe, "prompt_template_encode_prefix", "")
    offset = (getattr(pipe, "prompt_template_encode_num_suffix_tokens", 0)
              - getattr(pipe, "prompt_template_encode_start_idx", 0))

    def length(text: str) -> int:
        n = len(tokenizer(prefix + text, truncation=False).input_ids) + offset
        return max(n, len(other(text, truncation=False).input_ids)) if other else n

    pos, neg = length(positive), length(negative)
    # Preserve the usual memory footprint for short requests. Bound growth on
    # arbitrary input at Anima's maximum, also our upper allocation for Krea.
    limit = max(budget, min(max(pos, neg), 4096))
    return {"estimated": False, "positive": pos, "negative": neg,
            "budget": limit, "overflow": max(pos, neg) > limit}
