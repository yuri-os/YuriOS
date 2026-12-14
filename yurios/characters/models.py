"""Typed, JSON-serializable character registry models."""

from __future__ import annotations

import logging
import re
import unicodedata
from collections.abc import Collection
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping


log = logging.getLogger("characters.models")

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")


def new_character_id(name: str, unavailable: Collection[str] = ()) -> str:
    """Return a name-based ID, adding ``_vN`` when the name is unavailable."""
    ascii_name = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    base = re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")[:64]
    base = base or "character"
    used = set(unavailable)
    if base not in used:
        return base
    version = 2
    while True:
        suffix = f"_v{version}"
        candidate = f"{base[:64 - len(suffix)].rstrip('_')}{suffix}"
        if candidate not in used:
            return candidate
        version += 1


def _validate_id(value: str) -> None:
    if not isinstance(value, str) or not _ID_RE.fullmatch(value):
        raise ValueError(
            "character id must be 1-64 lowercase ASCII letters, digits, '.', '_' or '-'"
        )


def _options(value: object) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, Mapping):
        raise ValueError("binding options must be a JSON object")
    return dict(value)


MAX_CHARACTER_TAGS = 50
MAX_TAG_LENGTH = 48


def normalize_tags(raw: object) -> list[str]:
    """Clean a list (or comma-separated string) of user-defined character tags.

    Preserves order and first-seen casing, deduplicates case-insensitively,
    strips surrounding whitespace, and enforces bounded size.
    """
    if raw is None:
        return []
    if isinstance(raw, str):
        items: list[object] = raw.split(",")
    elif isinstance(raw, (list, tuple)):
        items = list(raw)
    else:
        raise ValueError("character tags must be a list of strings")
    out: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not isinstance(item, str):
            raise ValueError("character tags must be strings")
        tag = " ".join(item.strip().split())
        if not tag:
            continue
        if len(tag) > MAX_TAG_LENGTH:
            raise ValueError(f"tag {tag[:24]!r} exceeds {MAX_TAG_LENGTH} characters")
        key = tag.casefold()
        if key in seen:
            continue
        seen.add(key)
        out.append(tag)
        if len(out) > MAX_CHARACTER_TAGS:
            raise ValueError(f"a character may have at most {MAX_CHARACTER_TAGS} tags")
    return out


@dataclass(slots=True)
class DisplayMetadata:
    name: str
    creator: str = ""
    description: str = ""
    tags: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("character display name must not be empty")
        if not all(isinstance(tag, str) for tag in self.tags):
            raise ValueError("character tags must be strings")


@dataclass(slots=True)
class LifecycleFlags:
    enabled: bool = False
    autostart: bool = False
    review_required: bool = True


@dataclass(slots=True)
class LoopSwitches:
    mind: bool = True
    utility: bool = True
    dream: bool = True
    #: Whether *this* character's mind may reach for a tool on its own (SPEC
    #: §26, as amended). In series with the house switch `MIND_TOOLS_ENABLED`,
    #: the §18.4.6 notify pattern: the house says whether anything on this
    #: machine may act unasked, this says who. Defaults to on for the same
    #: reason the doorbell does — the house switch is off, and two stacked
    #: opt-ins would leave a character inert after you turned the capability on
    #: and never told you why. Turning it off mid-run denies the next call
    #: rather than cancelling one already dispatched, and says so in the audit.
    hands: bool = True


@dataclass(slots=True)
class NotifyBinding:
    """Whether *this* character's reach-outs are allowed to ring the doorbell
    (SPEC §18.4.6).

    Not a loop switch, which is why it is not in `LoopSwitches`: turning this off
    does not stop her reaching out. She still decides to, Gate 2 still spends the
    interrupt, the line is still filed in her inbox and still badges her tile.
    All this withholds is the push to your desktop — the difference between a
    housemate who knocks and one who leaves a note.

    Defaults to on, like the house switch (`NOTIFY_ENABLED`): a fresh character
    rings unless you mute her or the node. The house decides *whether* anyone
    may ring; this decides *who*. The switchboard never locks this toggle when
    the house is off — her answer is kept and applies once the house rings again.
    """
    enabled: bool = True
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ConnectionBinding:
    profile: str = "default"
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ModelBinding:
    # Two models, not three. The dream pass summarises with the utility model
    # (mind/dream.py) — it has never had one of its own, and a `dream` field here
    # only ever looked like a knob that did something.
    chat: str = ""
    utility: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class VoiceBinding:
    tts_backend: str = ""
    voice_id: str = ""
    stt_backend: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class BodyBinding:
    backend: str = ""
    #: Her Live2D rig: a key from the body library (SPEC §6.8) — an installed
    #: vendor rig (`desktop/avatar_models.py`) or one uploaded to the house.
    model: str = ""
    #: Her VRM body: a library id, or "" for the bundled body (SPEC §6.8).
    vrm: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ResidenceBinding:
    """Where this companion lives in a simulated World (SPEC §40.5).

    House state — stored in `characters.json`, never in the Vault, and never
    exported onto character cards. At most one world per character: one body,
    one place.
    """
    world: str = ""
    unit: str = ""
    options: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class CharacterPaths:
    root: Path
    source_card: Path
    card_json: Path
    portrait: Path
    vault: Path
    corpus: Path
    traces: Path
    tool_logs: Path
    selfies: Path
    #: The other direction (§3.1): pictures *you* sent her. Deliberately not the
    #: selfie shelf — that one is her gallery, listed by the studio and exported
    #: onto cards, and a photo of your bike does not belong in it.
    uploads: Path
    # Her visual identity for the forge — who the camera renders (§7.6). Derived
    # from her card at import (characters/appearance.py) and hand-editable after.
    appearance: Path
    # Her own selfie template library, when she has one: the file REPLACES the
    # shipped book rather than merging over it (characters/selfiebook.py). Absent
    # for every character who has never opened the studio's Selfies section.
    selfie_templates: Path
    # How her camera words a picture, per model — prefix, postfix, negatives
    # (forge/prompts.py). Hers beats the house's; absent until the studio's
    # Selfies section writes her a setting of her own.
    selfie_prompts: Path
    # Where she is — the standing place her situation block puts her in (§2.5).
    # Derived from her card at import (characters/setting.py) and hand-editable
    # after. Inside the Vault, because it is world state and travels with her.
    setting: Path
    # Where a VRM of her own used to live, before bodies moved to the house's
    # library (SPEC §6.8, characters/bodylib.py). Read once, by the migration
    # that files it into the library; nothing writes here any more.
    body_vrm: Path

    @classmethod
    def under(cls, root: Path) -> "CharacterPaths":
        root = Path(root)
        return cls(
            root=root,
            source_card=root / "source-card.png",
            card_json=root / "card.json",
            portrait=root / "portrait.png",
            vault=root / "vault",
            corpus=root / "corpus",
            traces=root / "traces",
            tool_logs=root / "tool-logs",
            selfies=root / "selfies",
            uploads=root / "uploads",
            appearance=root / "appearance.yaml",
            selfie_templates=root / "selfie.yaml",
            selfie_prompts=root / "selfie-prompts.yaml",
            setting=root / "vault" / "world" / "setting.md",
            body_vrm=root / "body" / "body.vrm",
        )


@dataclass(slots=True)
class CharacterRecord:
    id: str
    display: DisplayMetadata
    paths: CharacterPaths
    lifecycle: LifecycleFlags = field(default_factory=LifecycleFlags)
    loops: LoopSwitches = field(default_factory=LoopSwitches)
    notify: NotifyBinding = field(default_factory=NotifyBinding)
    connection: ConnectionBinding = field(default_factory=ConnectionBinding)
    models: ModelBinding = field(default_factory=ModelBinding)
    voice: VoiceBinding = field(default_factory=VoiceBinding)
    body: BodyBinding = field(default_factory=BodyBinding)
    residence: ResidenceBinding = field(default_factory=ResidenceBinding)
    created_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def __post_init__(self) -> None:
        _validate_id(self.id)

    @property
    def character_id(self) -> str:
        return self.id

    def to_dict(self, *, data_root: Path | None = None) -> dict[str, Any]:
        result = asdict(self)
        root = Path(data_root).resolve() if data_root is not None else None
        path_data: dict[str, str] = {}
        for key, value in asdict(self.paths).items():
            path = Path(value)
            if root is not None:
                try:
                    path = path.resolve().relative_to(root)
                except ValueError as exc:
                    raise ValueError(f"character path is outside data root: {value}") from exc
            path_data[key] = path.as_posix()
        result["paths"] = path_data
        return result

    @classmethod
    def from_dict(
        cls, value: Mapping[str, Any], *, data_root: Path | None = None,
        dropped: list[str] | None = None
    ) -> "CharacterRecord":
        """`dropped`, when given, collects the retired keys this record carried
        (`"<binding>.<key>"`). The registry uses it to write the file back once —
        see `_binding_data` for why a warning alone was not enough."""
        try:
            raw_paths = value["paths"]
            if not isinstance(raw_paths, Mapping):
                raise ValueError("character paths must be an object")
            base = Path(data_root).resolve() if data_root is not None else None
            paths: dict[str, Path] = {}
            # A registry written before a path existed simply doesn't carry it;
            # rebuild the missing one under her root rather than refusing to
            # load her. Every path here is derived from `root` by `under()`, so
            # the reconstruction is the same answer a fresh import would give.
            defaults = CharacterPaths.under(Path(str(raw_paths["root"])))
            for key in CharacterPaths.__dataclass_fields__:
                if key not in raw_paths:
                    paths[key] = getattr(defaults, key) if base is None else (
                        base / getattr(defaults, key)).resolve()
                    continue
                path = Path(str(raw_paths[key]))
                if base is not None:
                    if path.is_absolute():
                        raise ValueError("persisted character paths must be relative")
                    path = (base / path).resolve()
                    try:
                        path.relative_to(base)
                    except ValueError as exc:
                        raise ValueError("character path escapes data root") from exc
                paths[key] = path

            return cls(
                id=str(value["id"]),
                display=DisplayMetadata(**dict(value["display"])),
                paths=CharacterPaths(**paths),
                lifecycle=LifecycleFlags(**dict(value.get("lifecycle", {}))),
                loops=LoopSwitches(**dict(value.get("loops", {}))),
                notify=NotifyBinding(
                    **_binding_data(NotifyBinding, value.get("notify", {}), dropped)),
                connection=ConnectionBinding(
                    **_binding_data(ConnectionBinding, value.get("connection", {}),
                                    dropped)
                ),
                models=ModelBinding(
                    **_binding_data(ModelBinding, value.get("models", {}), dropped)),
                voice=VoiceBinding(
                    **_binding_data(VoiceBinding, value.get("voice", {}), dropped)),
                body=BodyBinding(
                    **_binding_data(BodyBinding, value.get("body", {}), dropped)),
                residence=ResidenceBinding(
                    **_binding_data(ResidenceBinding, value.get("residence", {}), dropped)),
                created_at=str(value.get("created_at", "")),
            )
        except (KeyError, TypeError) as exc:
            raise ValueError(f"invalid character record: {exc}") from exc


def _binding_data(binding: type, value: object,
                  dropped: list[str] | None = None) -> dict[str, Any]:
    """A persisted binding as constructor keywords for *binding*.

    A registry written by an older build carries the keys that build had, and a
    field this one has since retired — `models.dream`, which never reached the
    dream pass; `connection.backend`/`endpoint`/`api_key_env`, from before the
    connection became a named profile — must not be the reason her record
    refuses to load. Unknown keys are dropped with a warning (a hand-edited typo
    deserves to be *said*, not swallowed).

    `dropped` collects what was dropped, and it is what makes that warning a
    *report* rather than a permanent fixture. This function used to promise that
    "the next save writes the file without them", which was true only of records
    somebody went on to edit: a character nobody touches is loaded and dropped
    again on every single start, so an install with four of them printed twelve
    identical lines at every boot, forever, and the noise grew with the house.
    `CharacterRegistry.reload` saves once when this list comes back non-empty.
    """
    if not isinstance(value, Mapping):
        raise ValueError("character binding must be an object")
    known = binding.__dataclass_fields__
    result: dict[str, Any] = {}
    for key, item in value.items():
        if key in known:
            result[key] = item
        else:
            log.warning("ignoring unknown %s field: %s", binding.__name__, key)
            if dropped is not None:
                dropped.append(f"{binding.__name__}.{key}")
    result["options"] = _options(result.get("options"))
    return result
