"""ImageForge — the service YuriOS calls to get images.

It owns three things the backend never sees: *who she is* (the Character /
locked register), *what to render* (the selfie template library), and *what
leaves the building* (provenance). It turns a high-level ask — ``selfie()``,
``portrait()``, ``scenery()``, ``edit()`` — into a backend request, applies
provenance, and saves the result.

The backend is held behind one attribute and swappable at any time with
``set_backend(...)``. That is the whole point: the companion's image capability
is provider-agnostic, so you can move from a hosted API to your own GPU without
the rest of the runtime noticing.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

import yaml

from . import provenance as _prov
from .backends import ImageBackend, make_backend
from .character import Character, REGISTER_PATH
from .ratings import Vocabulary, for_camera
from .prompts import FIELD_KEYS, Profile, PromptSources, camera_of, resolve
from .planning import LOOK_GUIDES, Draft, Shot, draft_selfie, plan_selfie
from .templates import SelfieBook
from .types import EditRequest, GenRequest, ImageResult


class ImageForge:
    def __init__(
        self,
        character: Character,
        book: SelfieBook,
        backend: ImageBackend,
        *,
        out_dir: str | Path = "out",
        provenance_mode: str = "strip",
        wording: Optional[PromptSources] = None,
    ) -> None:
        self.character = character
        self.book = book
        self.backend = backend
        self.out_dir = Path(out_dir)
        self.provenance_mode = provenance_mode
        # Where the prefix/postfix/negatives come from, per model. None keeps
        # whatever `character` was loaded with (a bare forge, the tests).
        self.wording = wording

    # ---- construction ----

    @classmethod
    def from_config(cls, path: str | Path = "config.yaml") -> "ImageForge":
        path = Path(path)
        cfg = yaml.safe_load(path.read_text()) or {}
        root = path.parent

        def rel(p: str) -> Path:
            p = Path(p)
            return p if p.is_absolute() else (root / p)

        character = Character.load(rel(cfg["character"]))
        book = SelfieBook.load(rel(cfg["templates"]))
        b = cfg.get("backend", {"name": "mock"})
        backend = make_backend(b["name"], **{k: v for k, v in b.items() if k != "name"})
        return cls(
            character, book, backend,
            out_dir=rel(cfg.get("out_dir", "out")),
            provenance_mode=cfg.get("provenance", "strip"),
        )

    def snapshot(self) -> Character:
        """Read identity and its rendering controls together between shots."""
        path = self.wording.appearance if self.wording else None
        if path is None:
            return self.character
        if not path.is_file():
            return Character.neutral(self.character.name)
        try:
            return Character.load(path, defaults=Character.register())
        except (OSError, ValueError, TypeError, AttributeError, KeyError, yaml.YAMLError):
            logging.getLogger(__name__).warning("Invalid appearance in %s, keeping startup identity", path)
            return self.character

    def look_format(self) -> str:
        resolved = self.wording.resolve(self.backend) if self.wording else {}
        return resolved.get("look_format", {}).get("value") or self.capabilities().prompt_format

    def look_guide(self) -> str:
        """Fixed chat instructions only. Profile text never enters the system prompt."""
        return LOOK_GUIDES.get(self.look_format(), LOOK_GUIDES["prose"])

    def dressed(self) -> Character:
        """Her character, worded for the camera holding the card right now —
        resolved per render, so a studio edit reaches the next shot."""
        if self.wording is None:
            return self.character
        resolved = self.wording.resolve(self.backend)
        return replace(self.snapshot(),
                       **{key: entry["value"] for key, entry in resolved.items() if key != "look_format"})

    # ---- live backend swap ----

    def set_backend(self, backend: str | ImageBackend, **opts: Any) -> ImageBackend:
        """Swap the generator at runtime. Pass a name (+opts) or a ready instance."""
        self.backend = backend if isinstance(backend, ImageBackend) else make_backend(backend, **opts)
        return self.backend

    def capabilities(self):
        return self.backend.capabilities()

    # ---- the high-level asks ----

    def generate(
        self,
        scene_prompt: str,
        *,
        include_character: bool = True,
        negative_extra: str = "",
        label: str = "image",
        seed: Optional[int] = None,
        save: bool = True,
        **over: Any,
    ) -> ImageResult:
        """Assemble register + identity + scene, render, stamp, save."""
        character = self.dressed()
        positive, negative = character.assemble(
            scene_prompt, include_character=include_character, negative_extra=negative_extra)
        return self._generate(character, positive, negative, include_character,
                              label, seed, save, over)

    def _generate(self, character: Character, positive: str, negative: str,
                  include_character: bool, label: str, seed: int | None,
                  save: bool, over: dict, shot: Shot | None = None) -> ImageResult:
        req = GenRequest(
            prompt=positive, negative_prompt=negative,
            width=over.pop("width", character.width),
            height=over.pop("height", character.height),
            steps=over.pop("steps", None), cfg=over.pop("cfg", None), seed=seed,
            reference_images=list(character.reference_images) if include_character else [],
            lora=character.lora if include_character else None, extra=over)
        result = self.backend.generate(req)
        if shot:
            self._measure(shot)
            result.meta.update(template=shot.template, plan=shot.plan)
        result.meta["character"] = character.name
        return self._finish(result, label, save)

    def _measure(self, shot: Shot) -> None:
        try:
            counts = self.backend.prompt_counts(shot.prompt, shot.negative)
        except Exception:
            # Accounting must never cost a finished image.
            logging.getLogger(__name__).warning("Could not measure text inputs", exc_info=True)
            return
        if counts:
            shot.plan["tokens"] = counts

    def preview(self, **fields: Any) -> Shot:
        shot = self._plan(self.snapshot(), **fields)
        self._measure(shot)
        return shot

    def rating_vocabulary(self) -> Vocabulary:
        house = self.wording.house if self.wording else None
        arch, model = camera_of(self.backend)
        return for_camera(house.parent if house else None, model or arch)

    def draft(self, **fields: Any) -> Draft:
        return draft_selfie(self.book, vocabulary=self.rating_vocabulary(), **fields)

    def _plan(self, character: Character, *, draft: Draft | None = None, **fields: Any) -> Shot:
        camera = camera_of(self.backend)
        if self.wording:
            resolved = self.wording.resolve(self.backend)
        else:
            # Direct forge callers may carry the register copied into their
            # character. Distinguish those defaults from a deliberate edit.
            shipped = PromptSources(register=REGISTER_PATH).layers()[0]
            overrides = {key: getattr(character, key) for key in FIELD_KEYS
                         if key != "look_format" and getattr(character, key) != shipped[1].default.get(key, "")}
            resolved = resolve([shipped, ("character", Profile(default=overrides))], *camera)
            for key, value in overrides.items():
                if not value:
                    resolved[key] = {"value": "", "source": ""}
        return plan_selfie(character, self.book, camera, self.capabilities(), resolved,
                           draft or self.draft(**fields))

    def selfie(
        self, *, look: str = "", scene: Optional[str] = None,
        framing: Optional[str] = None, lighting: Optional[str] = None,
        mood: Optional[str] = None, wardrobe: Optional[str] = None,
        omitted: dict[str, str] | None = None,
        rating: str | None = None, rating_origin: str = "owner", draft: Draft | None = None,
        avoid: str = "", situation: str = "", style: str = "", mode: str = "auto",
        seed: Optional[int] = None, save: bool = True, **over: Any,
    ) -> ImageResult:
        character = self.snapshot()
        shot = self._plan(character, look=look, scene=scene, framing=framing,
                          lighting=lighting, mood=mood, wardrobe=wardrobe,
                          avoid=avoid, situation=situation, seed=seed, style=style, mode=mode,
                          rating=rating, rating_origin=rating_origin, draft=draft, omitted=omitted)
        label = "selfie-" + "-".join(shot.template.get(k, "") for k in ("scene", "wardrobe")).strip("-")
        return self._generate(character, shot.prompt, shot.negative, True, label,
                              seed, save, over, shot)

    def portrait(self, *, seed: Optional[int] = None, save: bool = True, **over: Any) -> ImageResult:
        """The canonical hero portrait — the source of truth other media match
        (→ ch. 26, one source of truth)."""
        return self.selfie(scene="portrait", framing="portrait", lighting="lamplit",
                           mood="waiting", wardrobe="signature", seed=seed, save=save, **over)

    def scenery(self, scene_prompt: str, *, label: str = "scenery", save: bool = True, **over: Any) -> ImageResult:
        """Worldbuilding atlas render — no figure in frame (→ ch. 26)."""
        return self.generate(scene_prompt, include_character=False, label=label, save=save, **over)

    def picture(self, subject: str, *, avoid: str = "", seed: Optional[int] = None,
                save: bool = True, **over: Any) -> ImageResult:
        """A picture of something that *isn't* her — what she's looking at, the
        street below, a thing she's describing, a drawing she made.

        It is `scenery()` with a companion's manners: her words are the whole
        prompt (there is no library and no rotation here — a menu of five
        framings could never anticipate what she might want to show you), her
        `avoid` steers the same way it does on a selfie, and the chosen record
        comes back shaped like a selfie's so the lab can announce either kind
        without knowing which it got. Her likeness stays out of frame, which is
        the entire difference: a photo of the rain should not have her in it
        just because she is the one who took it.
        """
        result = self.scenery(
            subject.strip(), label="picture", seed=seed, save=save,
            negative_extra=avoid.strip(), **over)
        chosen = {"look": subject.strip()}
        if avoid.strip():
            chosen["avoid"] = avoid.strip()
        result.meta["template"] = chosen
        return result

    def edit(self, image: str | Path, instruction: str, *, label: str = "edit",
             seed: Optional[int] = None, strength: float = 0.7,
             use_identity: bool = True, save: bool = True, **over: Any) -> ImageResult:
        """Reference-driven re-render: hold her identity, change the scene/outfit.

        Passes the character's reference images so an identity-aware backend
        (e.g. diffusers + IP-Adapter) keeps *her* across the edit (→ ch. 26).
        """
        req = EditRequest(
            image=Path(image), instruction=instruction, seed=seed, strength=strength,
            reference_images=list(self.character.reference_images) if use_identity else [],
            extra=over)
        result = self.backend.edit(req)
        return self._finish(result, label, save)

    # ---- shared tail ----

    @staticmethod
    def _safe_slug(value: Any, *, fallback: str = "image", limit: int = 64) -> str:
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(value or "")).strip("-")[:limit]
        return slug or fallback

    def _finish(self, result: ImageResult, label: str, save: bool) -> ImageResult:
        result.data = _prov.apply(result.data, result.meta, self.provenance_mode)
        result.meta["provenance"] = self.provenance_mode
        result.meta.setdefault("character", self.character.name)
        if save:
            stamp = time.strftime("%Y%m%d-%H%M%S")
            seed = self._safe_slug(result.meta.get("seed", "x"), fallback="x", limit=32)
            safe_label = self._safe_slug(label, fallback="image", limit=64)
            out_root = self.out_dir.resolve()
            target = (out_root / f"{stamp}-{safe_label}-{seed}.png").resolve()
            if not target.is_relative_to(out_root) or target.parent != out_root:
                raise ValueError(f"unsafe forge output path for label {label!r}")
            path = result.save(target)
            self._write_provenance(path, result.meta)
        return result

    def _write_provenance(self, image_path: Path, meta: dict) -> None:
        """Record exactly how an image was made so any render is reproducible:
        backend + model (local LoRA or remote API), full prompt + negative, seed,
        and all sampler settings. Written two ways — a per-image ``.json`` sidecar
        next to the PNG (travels with the file), and one appended line in
        ``out/generations.jsonl`` (a scannable ledger of every render)."""
        record = {"image": image_path.name, **meta}
        blob = json.dumps(record, indent=2, ensure_ascii=False, default=str)
        image_path.with_suffix(".json").write_text(blob + "\n", encoding="utf-8")
        with (self.out_dir / "generations.jsonl").open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
