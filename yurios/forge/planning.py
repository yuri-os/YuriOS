"""Selfie planning shared by the renderer and Studio (SPEC §7.6)."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from .character import Character
from .prompts import ARCHITECTURES
from .ratings import Decision, Vocabulary, select
from .templates import SECTIONS, SelfieBook
from .types import Capabilities


@dataclass(frozen=True)
class Shot:
    prompt: str
    negative: str
    template: dict[str, str]
    plan: dict[str, Any]


def estimate_tokens(text: str) -> int:
    """Rough preview only. CJK characters and punctuation need their own space."""
    return len(re.findall(r"[a-zA-Z]+|[^a-zA-Z\s]", text))


LOOK_GUIDES = {
    "compact": ("For take_selfie, use short, concrete phrases in `look`. Put the requested "
                "detail and framing first. List exclusions as short nouns in `avoid`."),
    "prose": ("For take_selfie, write a concise visual description in natural sentences "
              "in `look`. Give the requested detail and framing first."),
}


@dataclass
class ChatSelfie:
    """Reconcile one user turn with the camera contract before it enters history.

    The model interprets translations and references to earlier shots. Only the
    current user's words can support an override. The lab gets omission reasons
    and the effective contract, never the quote or the user's message.
    """
    args: dict
    user_text: str
    omitted: dict[str, str] = field(default_factory=dict, init=False)

    def reconcile(self, contract: dict) -> dict:
        effective = dict(contract)
        for key in SECTIONS:
            if str(self.args.get(key) or "").strip() and not effective.get(key):
                self.omitted[key] = "preset beside look"
        if effective.get("style") and not self._quoted_request(effective["style"]):
            effective["style"] = None
            self.omitted["style"] = "missing or unmatched style request"
        return effective

    def _quoted_request(self, style: str) -> bool:
        message = " ".join(self.user_text.casefold().split())
        quote = " ".join(str(self.args.get("style_request") or "").casefold().split())
        if quote:
            return quote in message
        # A verbatim medium is already its own evidence. Match the whole
        # phrase so e.g. "ink" cannot be inferred from "pink".
        literal = " ".join(style.casefold().split())
        return bool(literal) and re.search(r"(?<!\w)" + re.escape(literal) + r"(?!\w)", message) is not None

    def history_args(self) -> dict:
        return {k: v for k, v in self.args.items()
                if k not in self.omitted and k != "style_request"}


@dataclass(frozen=True)
class Draft:
    visible: str
    situation: str
    chosen: dict[str, str]
    exclusions: str
    freestyle: bool
    empty: bool
    mode: str
    decision: Decision
    omitted: dict[str, str]


def draft_selfie(book: SelfieBook, *,
                look: str = "", scene: str | None = None, mood: str | None = None,
                wardrobe: str | None = None, framing: str | None = None,
                lighting: str | None = None, style: str = "", avoid: str = "",
                rating: str | None = None, mode: str = "auto",
                vocabulary: Vocabulary = Vocabulary(), rating_origin: str = "owner",
                situation: str = "", seed: int | None = None,
                omitted: dict[str, str] | None = None) -> Draft:
    if mode not in ("auto", "minimal"):
        raise ValueError("mode must be auto or minimal")
    look, style, avoid = look.strip(), style.strip(), avoid.strip()
    slots = {"scene": scene, "mood": mood, "wardrobe": wardrobe,
             "framing": framing, "lighting": lighting}
    slots = {key: (v or "").strip() or None for key, v in slots.items()}
    if look or slots["scene"] or mode == "minimal":
        situation = ""
    # Dropping an unsupported override must never turn a shot into a wardrobe roll.
    empty = mode == "auto" and not (look or style or avoid or omitted
                                    or any(slots.values()) or situation.strip())
    if empty and "everyday" in book.wardrobe and "wardrobe/everyday" not in book.pinned:
        slots["wardrobe"] = "everyday"
    description, chosen, exclusions = book.compose(
        look=look, **slots, situation="", seed=seed, rotate=empty)
    if situation.strip():
        chosen["situation"] = situation.strip()
    if style:
        chosen["style"] = style
    if avoid:
        chosen["avoid"] = avoid
    freestyle = bool(look) or any(
        v and v not in getattr(book, SECTIONS[k]) for k, v in slots.items())
    return Draft(description, situation.strip(), chosen, exclusions, freestyle, empty, mode,
                 select(vocabulary, rating, origin=rating_origin), dict(omitted or {}))


def plan_selfie(character: Character, book: SelfieBook, camera: tuple[str, str],
                caps: Capabilities, resolved: dict[str, dict[str, str]], draft: Draft) -> Shot:
    arch, model = camera
    chosen, mode, empty = draft.chosen, draft.mode, draft.empty
    description = " ".join(filter(None, (draft.visible, draft.situation)))
    exclusions, freestyle = draft.exclusions, draft.freestyle
    style, avoid = chosen.get("style", ""), chosen.get("avoid", "")
    omitted = draft.omitted.copy()
    sources: dict[str, str] = {}

    def wording(key: str, *, art: bool = False) -> str:
        field = resolved.get(key, {})
        value = field.get("value", getattr(character, key))
        source = field.get("source", "character")
        if not value:
            return ""
        if mode == "minimal":
            omitted[key] = "minimal mode"
        elif art and style:
            omitted[key] = "explicit style"
        elif source.startswith("shipped ·") and arch not in dict(ARCHITECTURES):
            omitted[key] = "unknown camera"
        elif source.startswith("shipped ·") and art and freestyle:
            omitted[key] = "freestyle"
        else:
            sources[key] = source
            return value
        return ""

    quality = wording("quality_positive")
    prefix = wording("quality_preamble", art=True)
    postfix = wording("quality_postfix", art=True)
    joiner = ", " if caps.prompt_format == "compact" or arch == "anima" else " "

    def join(*parts: str) -> str:
        return joiner.join(part.strip() for part in parts if part.strip())

    decision = draft.decision.metadata()
    tag = decision["rating"] or ""
    sources["rating"] = decision["rating_source"]
    if not tag:
        omitted["rating"] = decision["rating_source"]
    if tag and arch in ("openrouter", "krea2"):
        tag = f"Content rating: {tag}."
    identity = join(character.trigger, character.identity)
    # Put a long hand-authored identity after the request, never truncate it.
    late = caps.prompt_format == "compact" and estimate_tokens(join(quality, tag, identity)) > 25
    before = character.trigger if late else identity
    after = character.identity if late else ""
    if caps.prompt_format == "compact":
        positive = join(quality, tag, before, description, after, style, prefix, postfix)
    else:
        positive = join(quality, tag, prefix, before, description, after, style, postfix)
    negative = join(avoid, exclusions, character.character_negative_extra,
                    wording("base_negative"), wording("character_negative"))
    for key, value in chosen.items():
        if key in SECTIONS and value in getattr(book, SECTIONS[key]):
            sources[key] = "default" if empty else "template"
        else:
            sources[key] = "live context" if key == "situation" else "request"
    plan = {"version": 5, **decision, "architecture": arch, "model": model, "mode": mode,
            "negative_input": caps.negative_input, "sources": sources,
            "omitted": omitted, "identity_after_request": late,
            "tokens": {"estimated": True, "positive": estimate_tokens(positive),
                       "negative": estimate_tokens(negative), "budget": caps.text_budget}}
    return Shot(positive, negative, chosen, plan)
