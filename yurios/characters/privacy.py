"""The export scrub — what may leave a character root, and the proof it didn't.

Getting this wrong once makes YuriOS the project that leaked somebody's
relationship, so the boundary is defended four times over and no layer is
trusted alone (spec §7):

  1. the exporter never takes a path — it derives one soul folder from a record,
     and `corpus/`, `traces/`, `memory/`, `state/`, `.git/` are not "excluded",
     they are never named (`exporter.py`);
  2. the reader is jailed to that folder and refuses the runtime-only files by
     name, however the manifest asks (`soulfiles.SoulReader`);
  3. the card is *built* key by key from an allowlist, never copied from
     `card.json` — an export is authored, not forwarded (`exporter.to_card_data`);
  4. and then this module reads the private surfaces of *this* vault, harvests
     canaries from them, and refuses to let the bytes out if any of them turn up
     in the card. Layer 4 is a runtime check and not only a test, because its job
     is to catch the leak that code written next year introduces.

**This module is the only one in the export path allowed to read a secret.** It
reads `os.environ` to harvest credential canaries, and exposes no function that
returns an environment value — the only thing it can do with a key is refuse to
ship it. `exporter.py` correspondingly imports neither `os` nor any config, which
`test_export_privacy.py` asserts against the AST. The module that can see a
secret cannot emit one; the module that emits cannot see.

### On false positives, which is where the design gets interesting

A genuinely grown persona can legitimately contain a sentence that also appears
in `USER.md` — the mind proposed a `PERSONA.md` edit, you approved it at the
gate (§23), and now "she knows he takes his coffee black" is part of who she is.
Refusing to export that would make the feature useless for exactly the
characters it exists for. So the assay's authority is scoped:

  * content from surfaces that are **never** exportable (memory, corpus, traces,
    goals, world, state, USER.md, MEMORY.md) is a **hard block**;
  * prose that came out of `vault/soul/` and merely overlaps one of those is a
    **warning with the overlap quoted**, for the human review pane to resolve;
  * a distinctive user name is a hard block at any length, everywhere;
  * a credential is a hard block at any length, everywhere, and the only one
    with **no override**.

A hard block still fails closed, but it is not the last word: a name is also
an English word often enough ("never yours to grant alone", for a Grant) that
refusing outright made the export unusable for whoever had one. So every match
carries *where* it landed — card field, line, the words around it — and a
human who has seen that may override it (`Overlap.overridable`). A credential
never: no reading of the context makes shipping a secret the right call.

Machine-enforce the file boundary; human-review the prose.
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

from .setting import place_of

# ---------------------------------------------------------------- the boundary

#: Soul files that never leave the Vault, whatever `soul.yaml` says. A floor:
#: the manifest's own `runtime_only:` list is unioned in, never subtracted.
PRIVATE_SOUL_FILES = frozenset({"USER.md", "MEMORY.md"})

#: Everything under a character root that the export path must never read as
#: card content, relative to the root. Rendered to the user as "what stays".
PRIVATE_SURFACES: tuple[tuple[str, str], ...] = (
    ("vault/soul/USER.md", "the partner model — what she knows about you"),
    ("vault/soul/MEMORY.md", "relationship memory"),
    ("vault/memory", "episodic journal, consolidated facts, the rolling summary"),
    ("vault/world", "her world model and current situation"),
    ("vault/knowledge", "documents you dropped in for her to read"),
    ("vault/goals.md", "her intentions"),
    ("vault/state", "sessions, budget, pending edits, quarantine, and where she "
                    "is in each block — a new owner starts at its first stage"),
    ("vault/workspace/blocks", "her notes on the blocks she runs"),
    ("corpus", "raw conversation — the trainable log"),
    ("traces", "tick traces and context history"),
    ("tool-logs", "what she did with her hands, and on whose behalf"),
    ("source-card.png", "the card someone else handed you"),
)

#: Names in `extensions` that are rebuilt rather than forwarded.
EXTENSION_DENY = frozenset({"yurios"})

#: A user name this generic cannot be a canary: `USER_NAME` defaults to "you",
#: and a hard block on "you" would refuse every card ever authored.
GENERIC_NAMES = frozenset({
    "you", "user", "me", "i", "him", "her", "them", "they", "he", "she", "it",
    "friend", "dear", "love", "master", "mistress", "sir", "madam", "anon",
    "anonymous", "name", "someone", "person", "human", "operator", "player",
})

_CREDENTIAL_KEY = re.compile(
    r"(API_?KEY|_TOKEN|TOKEN_|^TOKEN$|SECRET|PASSWORD|PASSWD|WEBHOOK|_PAT$|CREDENTIAL)",
    re.IGNORECASE,
)
_MIN_CREDENTIAL_LEN = 8

# A canary must be distinctive enough that a collision means a leak and not
# ordinary English. Tuned so "she is warm and quiet in the evenings" (7 words)
# counts and "I like it" does not.
MIN_CANARY_CHARS = 24
MIN_CANARY_WORDS = 5
_WINDOW_WORDS = 8
_WINDOW_STEP = 4
_MAX_CANARIES = 4000
_MAX_LINES_PER_FILE = 400
_MAX_JSONL_ROWS = 200
_MAX_EPISODIC_FILES = 3

_PLACEHOLDER = re.compile(r"^[_*(\s]*\(?(no|not|unknown|to be|empty|none)\b.*$", re.IGNORECASE)
_HEADING = re.compile(r"^(#{1,6}\s|---\s*$|```)")


class CardExportError(ValueError):
    """The export was refused. Carries what to blame, and whether it is fixable.

    `code` separates the two refusals the studio must render differently:
    `"leak"` is the machine saying no (a credential in the card — remove it),
    while `"review_required"` is the machine saying *not yet* — your name or a
    private surface's text in the card, or soul prose that overlaps one, which
    ships once a human has read where each one is and re-submitted with
    `acknowledged=True`. Failing closed on the second one is deliberate: an
    unacknowledged match that merely warned would ship silently from the
    one-click route, which is the exact shape of the accident this whole module
    exists to prevent. `overlaps` carries every match with its `where`, for
    both codes, so the refusal can always point.
    """

    def __init__(self, message: str, *, surface: str = "", field_name: str = "",
                 code: str = "invalid", overlaps: "list[Overlap] | None" = None):
        self.surface = surface
        self.field_name = field_name
        self.code = code
        self.overlaps = overlaps or []
        super().__init__(message)

    def to_dict(self) -> dict[str, Any]:
        return {"detail": str(self), "code": self.code, "surface": self.surface,
                "field": self.field_name,
                "overlaps": [asdict(overlap) for overlap in self.overlaps]}


# ------------------------------------------------------------- normalisation

def normalise(text: str) -> str:
    """Case-folded, whitespace-collapsed — the space both sides are compared in.

    Reformatting is the commonest way a leak hides: a fact lifted out of
    `USER.md` into a persona line arrives with different wrapping and different
    capitalisation, and a naive `in` check misses it.
    """
    # `\s` is Unicode-aware in Python 3, so NBSP and friends collapse here too.
    return re.sub(r"\s+", " ", text).strip().casefold()


def _spans(line: str) -> Iterator[str]:
    """A normalised line, plus sliding word windows so a partial lift still hits."""
    flat = normalise(line)
    words = flat.split(" ")
    if len(flat) >= MIN_CANARY_CHARS and len(words) >= MIN_CANARY_WORDS:
        yield flat
    if len(words) > _WINDOW_WORDS:
        for start in range(0, len(words) - _WINDOW_WORDS + 1, _WINDOW_STEP):
            window = " ".join(words[start:start + _WINDOW_WORDS])
            if len(window) >= MIN_CANARY_CHARS:
                yield window


# ------------------------------------------------------------------ harvest

@dataclass(frozen=True, slots=True)
class Canary:
    text: str          # already normalised, except `exact` ones
    surface: str       # the file or surface it came from
    hard: bool = True  # hard block, vs. a soul-overlap warning
    exact: bool = False  # match verbatim and at any length (credentials)
    word_bounded: bool = False  # match only on word boundaries (names)


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _text_lines(path: Path, limit: int = _MAX_LINES_PER_FILE) -> list[str]:
    raw = _read_text(path)
    if not raw:
        return []
    out: list[str] = []
    for line in raw.splitlines():
        stripped = line.strip().lstrip("-*+ ").strip()
        if not stripped or _HEADING.match(line.strip()) or _PLACEHOLDER.match(stripped):
            continue
        out.append(stripped)
        if len(out) >= limit:
            break
    return out


def _json_strings(value: Any, out: list[str], depth: int = 0) -> None:
    if depth > 8 or len(out) >= _MAX_LINES_PER_FILE:
        return
    if isinstance(value, str):
        if value.strip():
            out.append(value.strip())
    elif isinstance(value, dict):
        for item in value.values():
            _json_strings(item, out, depth + 1)
    elif isinstance(value, list):
        for item in value:
            _json_strings(item, out, depth + 1)


#: The field a log row keeps the assembled model input in — `corpus/turns.jsonl`
#: and `traces/prompts.jsonl` both call it this.
_PROMPT_FIELD = "messages"


def _jsonl_strings(path: Path) -> tuple[list[str], list[str]]:
    """`(private strings, assembled-prompt strings)` from a JSONL log.

    The split exists because the prompt is not a surface in its own right. It is
    her card and her private files *re-rendered* into one string, so a canary cut
    from it is as likely to be her own persona as it is to be a leak — and the
    soul-overlap downgrade cannot tell, because the assembler joins her preamble
    to her PERSONA and one example to the next, and a sliding window lands across
    a join ("…everything below.)* Warm first, always —") that exists in no soul
    file. Harvested hard, that refuses every grown character's export with no
    override. Harvested soft, it is still caught and still shown — a human reads
    it and clears it (see `_require_review`).

    Nothing stops being detected. Everything private that reaches the prompt
    arrives from a file that is harvested above under its own name, so a real
    lift out of USER.md is still a hard block via USER.md's own canary; only the
    prompt log's second, blurrier copy is reviewable. The human's own turns are
    not prompt scaffolding and stay hard.
    """
    try:
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return [], []
    private: list[str] = []
    prompt: list[str] = []
    for line in lines[-_MAX_JSONL_ROWS:]:
        try:
            row = json.loads(line)
        except (ValueError, TypeError):
            continue
        assembled = row.pop(_PROMPT_FIELD, None) if isinstance(row, dict) else None
        _json_strings(row, private)
        for message in assembled if isinstance(assembled, list) else []:
            if not isinstance(message, Mapping):
                continue
            _json_strings(message,
                          private if message.get("role") == "user" else prompt)
    return private, prompt


def _json_file_strings(path: Path) -> list[str]:
    out: list[str] = []
    try:
        _json_strings(json.loads(path.read_text(encoding="utf-8", errors="replace")), out)
    except (OSError, ValueError, TypeError):
        return []
    return out


def _block_quotes(path: Path, text_vars: set[str] | None = None) -> list[str]:
    """The private strings of one block state file: evidence, notes, and any
    free-form `text` state variables (e.g. mood-weather's `why`)."""
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError):
        return []
    out: list[str] = []
    text_vars = text_vars or set()

    def walk(node: Any, key: str = "") -> None:
        if isinstance(node, dict):
            if text_vars and node.get("var") in text_vars:
                for edge in ("from", "to"):
                    val = node.get(edge)
                    if isinstance(val, str) and val.strip():
                        out.append(val)
            for k, v in node.items():
                walk(v, k)
        elif isinstance(node, list):
            for v in node:
                walk(v, key)
        elif isinstance(node, str) and (key in ("evidence", "note") or key in text_vars):
            out.append(node)
    walk(data)
    return out


#: Pattern-based credential detectors applied in `assay()` regardless of whether
#: the secret is present in `.env` or `os.environ` (HIGH-12). Non-overridable.
_SECRET_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("an OpenRouter API key", re.compile(r"\bsk-or-v1-[A-Za-z0-9_-]{20,}\b")),
    ("an API key", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("a GitHub token", re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b")),
    ("a Hugging Face token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("a Google API key", re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b")),
    ("a Slack token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{16,}\b")),
    ("a Telegram bot token", re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{25,}\b")),
    ("a Bearer token", re.compile(r"\bAuthorization\s*:\s*Bearer\s+[A-Za-z0-9._~+/=-]{16,}", re.IGNORECASE)),
    ("a private key block", re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")),
)


def _profile_key_names(root: Path | None) -> set[str]:
    """Every `api_key_env` named in `connections.json` beside this character's data dir."""
    if root is None:
        return set()
    candidates = [root.parent.parent / "connections.json", Path.cwd() / "data" / "connections.json"]
    names: set[str] = set()
    for path in candidates:
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            profiles = data.get("profiles") if isinstance(data.get("profiles"), (dict, list)) else data
            items = profiles.values() if isinstance(profiles, dict) else profiles
            if isinstance(items, Iterable):
                for entry in items:
                    if isinstance(entry, dict):
                        key_env = str(entry.get("api_key_env") or "").strip()
                        if key_env:
                            names.add(key_env)
    return names


def _env_file_items(root: Path | None) -> list[tuple[str, str]]:
    """Read `.env` files reachable from `root` or cwd without exporting them to `os.environ`."""
    from dotenv import dotenv_values

    candidates: list[Path] = []
    if root is not None:
        resolved = root.resolve()
        for parent in (resolved, *resolved.parents[:4]):
            candidates.append(parent / ".env")
    candidates.append(Path.cwd() / ".env")
    seen_paths: set[Path] = set()
    items: list[tuple[str, str]] = []
    for path in candidates:
        try:
            key_path = path.resolve()
        except OSError:
            continue
        if key_path in seen_paths or not key_path.is_file():
            continue
        seen_paths.add(key_path)
        try:
            parsed = dotenv_values(key_path)
        except OSError:
            continue
        for k, v in parsed.items():
            if k and v:
                items.append((k, str(v)))
    return items


def _credential_canaries(root: Path | None = None) -> list[Canary]:
    """Every secret this installation can see — `os.environ` AND `.env` (HIGH-12)."""
    found: list[Canary] = []
    seen_values: set[str] = set()
    named_keys = _profile_key_names(root)

    def add_secret(key: str, raw: str | None) -> None:
        value = (raw or "").strip()
        if len(value) < _MIN_CREDENTIAL_LEN or value in seen_values:
            return
        if not (_CREDENTIAL_KEY.search(key) or key in named_keys):
            return
        seen_values.add(value)
        found.append(Canary(text=value, surface=f"the {key} credential",
                            hard=True, exact=True))

    for key, value in os.environ.items():
        add_secret(key, value)
    for key, value in _env_file_items(root):
        add_secret(key, value)
    return found


def harvest(root: Path, *, user_name: str = "") -> list[Canary]:
    """Every string this character root must not ship, from this vault's own data.

    `root` is the character root (`data/characters/<id>`). Bounded work: newest
    rows only, a line cap per file, a global cap.
    """
    root = Path(root)
    vault = root / "vault"
    canaries: list[Canary] = []
    seen: set[str] = set()

    def add(lines: Iterable[str], surface: str, *, hard: bool = True,
            within: str = "") -> None:
        for line in lines:
            for span in _spans(line):
                if span in seen or (within and span in within):
                    continue
                seen.add(span)
                canaries.append(Canary(text=span, surface=surface, hard=hard))
                if len(canaries) >= _MAX_CANARIES:
                    return

    # The two runtime-only soul files: the worst possible leak, and the likeliest.
    for name in sorted(PRIVATE_SOUL_FILES):
        add(_text_lines(vault / "soul" / name), f"vault/soul/{name}")

    memory = vault / "memory"
    add(_text_lines(memory / "summary.md"), "vault/memory/summary.md")
    for name in ("facts.md", "forgotten.md"):
        add(_text_lines(memory / "semantic" / name), f"vault/memory/semantic/{name}")
    episodic = memory / "episodic"
    if episodic.is_dir():
        for path in sorted(episodic.glob("*.md"), reverse=True)[:_MAX_EPISODIC_FILES]:
            add(_text_lines(path), f"vault/memory/episodic/{path.name}")

    add(_text_lines(vault / "goals.md"), "vault/goals.md")
    # Her standing setting is *card* prose, not private prose: it is derived
    # from the scenario the card already ships (characters/setting.py) and is
    # rendered into `situation.md` on every prompt. Harvesting it would hand
    # every freshly imported character her own card back as an overlap with her
    # own world model, and refuse the export until a human acknowledged it.
    # Substring containment rather than span equality, because the place lands
    # mid-line inside the embodiment paragraph, where no sliding window lines up.
    setting = normalise(place_of(_read_text(vault / "world" / "setting.md")))
    add(_text_lines(vault / "world" / "situation.md"), "vault/world/situation.md",
        within=setting)
    add(_jsonl_strings(vault / "world" / "beliefs.jsonl")[0],
        "vault/world/beliefs.jsonl")

    knowledge = vault / "knowledge"
    if knowledge.is_dir():
        for path in sorted(knowledge.rglob("*.md"))[:_MAX_EPISODIC_FILES]:
            add(_text_lines(path), f"vault/knowledge/{path.name}")

    state = vault / "state"
    if state.is_dir():
        for path in sorted(state.glob("*.json")):
            add(_json_file_strings(path), f"vault/state/{path.name}")
    # A block's state (§41.8) holds the quotes its runs moved on — your words —
    # any free-form `text` variables (e.g. mood-weather's `why`), and its desk
    # notes are hers about you. Only those: the rest of the file is verdict
    # text and stage names that also live on the card.
    if (state / "blocks").is_dir():
        from yurios import blocks as blockstore
        text_vars_by_block = {
            b.name: {v.name for v in b.spec.state.values() if v.type == "text"}
            for b in blockstore.load(vault) if b.spec is not None
        }
        for path in sorted((state / "blocks").glob("*.json")):
            add(_block_quotes(path, text_vars_by_block.get(path.stem)),
                f"vault/state/blocks/{path.name}")
    desk_blocks = vault / "workspace" / "blocks"
    if desk_blocks.is_dir():
        for path in sorted(desk_blocks.glob("*/notes.md")):
            add(_text_lines(path), f"vault/workspace/blocks/{path.parent.name}/notes.md")

    # Shared activities (§43.4): threads, notes and manuscripts, and chat
    # copied in by choice. Under `state/` but a folder of their own, so the
    # glob above never reached them. Newest first, bounded like the episodes.
    together = state / "together"
    if together.is_dir() and not together.is_symlink():
        newest = sorted((p for p in together.glob("*.json") if not p.is_symlink()),
                        key=lambda p: p.stat().st_mtime, reverse=True)
        for path in newest[:_MAX_EPISODIC_FILES]:
            lines = [line for text in _json_file_strings(path)
                     for line in text.splitlines() if line.strip()]
            add(lines[-_MAX_LINES_PER_FILE:], f"vault/state/together/{path.name}")

    def add_log(path: Path, surface: str) -> None:
        private, prompt = _jsonl_strings(path)
        add(private, surface)
        add(prompt, surface, hard=False)

    add_log(root / "corpus" / "turns.jsonl", "corpus/turns.jsonl")
    traces = root / "traces"
    if traces.is_dir():
        for path in sorted(traces.glob("*.jsonl")):
            add_log(path, f"traces/{path.name}")

    canaries.extend(_credential_canaries(root))

    # The user's own name, when it is distinctive enough to mean anything. This
    # guard is load-bearing: USER_NAME defaults to "you".
    name = (user_name or "").strip()
    if len(name) >= 3 and name.casefold() not in GENERIC_NAMES:
        canaries.append(Canary(text=name, surface="the user's name", hard=True,
                               word_bounded=True))
    return canaries


# --------------------------------------------------------------------- assay

#: What a credential's text is shown as, anywhere a refusal is rendered. The
#: surface already names the key; repeating the secret would be the leak.
REDACTED = "[redacted]"

#: Characters of the card's own text kept either side of a match.
_CONTEXT_CHARS = 60
#: Places reported per match — enough to find them all in a normal card,
#: bounded for a name that turns up in every greeting.
_MAX_LOCATIONS = 8


@dataclass(frozen=True, slots=True)
class Location:
    """Where in the card a match landed — what the review dialog points at.

    `field` names the card field the way a person goes looking for it
    (`description`, `soul/PERSONA.md`, `blocks/slow-burn/BLOCK.md`), `line`
    counts within that field's text, and `before` / `match` / `after` are the
    card's own words around it, so a hit that is only a name by coincidence —
    "never yours to grant alone" for a user called Grant — is obvious at a
    glance. Three strings rather than markup, so no client renders card text
    as HTML.
    """
    field: str
    line: int
    before: str
    match: str
    after: str


@dataclass(frozen=True, slots=True)
class Overlap:
    surface: str
    excerpt: str
    hard: bool
    # False only for a credential: overriding one could only ever ship it.
    overridable: bool = True
    where: tuple[Location, ...] = ()

    def summary(self) -> str:
        return f"{self.surface}: …{self.excerpt[:120]}…"


@dataclass(slots=True)
class PrivacyReport:
    ships: list[dict[str, Any]] = field(default_factory=list)
    stays: list[dict[str, Any]] = field(default_factory=list)
    canaries: int = 0
    ran_on: list[str] = field(default_factory=list)
    hits: list[Overlap] = field(default_factory=list)
    soul_overlaps: list[Overlap] = field(default_factory=list)
    image: dict[str, Any] = field(default_factory=dict)
    head: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ships": self.ships,
            "stays": self.stays,
            "assay": {
                "canaries": self.canaries,
                "ran_on": self.ran_on,
                "hits": [asdict(hit) for hit in self.hits],
                "soul_overlaps": [asdict(hit) for hit in self.soul_overlaps],
            },
            "image": self.image,
            "head": self.head,
        }


def _matches(canary: Canary, haystack: str, raw_haystack: str) -> bool:
    if canary.exact:
        return canary.text in raw_haystack
    if canary.word_bounded:
        return re.search(rf"\b{re.escape(normalise(canary.text))}\b", haystack) is not None
    return canary.text in haystack


def labelled_leaves(value: Any, path: tuple[str | int, ...] = (),
                    depth: int = 0) -> list[tuple[tuple[str | int, ...], str]]:
    """Every string a card carries, as the reader will see it, with its path.

    Assaying `json.dumps(card)` instead looks equivalent and is not: `dumps`
    escapes a real newline to the two characters `\\` and `n`, which `\\s+`
    cannot collapse, so a leaked passage that was merely re-wrapped on its way
    into a soul file normalises differently on the two sides and slips through.
    Compare decoded values, always. The path is what lets a refusal say *where*
    (`field_label`).
    """
    out: list[tuple[tuple[str | int, ...], str]] = []
    if depth > 12:
        return out
    if isinstance(value, str):
        if value.strip():
            out.append((path, value))
    elif isinstance(value, Mapping):
        for key, item in value.items():
            out.extend(labelled_leaves(item, (*path, str(key)), depth + 1))
    elif isinstance(value, (list, tuple)):
        for index, item in enumerate(value):
            out.extend(labelled_leaves(item, (*path, index), depth + 1))
    return out


def field_label(path: tuple[str | int, ...]) -> str:
    """A card path as the field a person goes looking for.

    `data.extensions.yurios.blocks.slow-burn.files.BLOCK.md` is the file
    `blocks/slow-burn/BLOCK.md`; `data.alternate_greetings.1` is
    `alternate_greetings[1]`. The `data` wrapper and the `yurios` envelope say
    nothing a reader needs.
    """
    parts = list(path)
    if parts[:1] == ["data"]:
        parts = parts[1:]
    if parts[:2] == ["extensions", "yurios"]:
        parts = parts[2:]
        if len(parts) == 3 and parts[:2] == ["soul", "files"]:
            return f"soul/{parts[2]}"
        if len(parts) == 4 and parts[0] == "blocks" and parts[2] == "files":
            return f"blocks/{parts[1]}/{parts[3]}"
        parts = ["yurios", *parts]
    label = ""
    for part in parts:
        if isinstance(part, int):
            label += f"[{part}]"
        else:
            label += f"/{part}" if label else part
    return label or "card"


def _pattern(canary: Canary) -> re.Pattern[str]:
    """`_matches` again, as a regex over the card's own (un-normalised) text."""
    if canary.exact:
        return re.compile(re.escape(canary.text))
    body = r"\s+".join(re.escape(word) for word in normalise(canary.text).split(" "))
    if canary.word_bounded:
        body = rf"\b{body}\b"
    return re.compile(body, re.IGNORECASE)


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text)


def _location(label: str, text: str, start: int, end: int, *, secret: bool) -> Location:
    before = _flat(text[max(0, start - _CONTEXT_CHARS):start]).lstrip()
    after = _flat(text[end:end + _CONTEXT_CHARS]).rstrip()
    # Cut at a word rather than mid-word, and mark that the text goes on.
    if start > _CONTEXT_CHARS and " " in before:
        before = "…" + before.split(" ", 1)[1]
    if end + _CONTEXT_CHARS < len(text) and " " in after:
        after = after.rsplit(" ", 1)[0] + "…"
    return Location(field=label, line=text.count("\n", 0, start) + 1, before=before,
                    match=REDACTED if secret else _flat(text[start:end]), after=after)


def locate(canary: Canary, fields: Iterable[tuple[str, str]]) -> tuple[Location, ...]:
    """Every place in *fields* (`(label, text)` pairs) where *canary* matches.

    Empty when the match only exists across two fields (the haystack joins
    them) or only in the raw bytes — the refusal still names the surface and
    the excerpt; it just cannot point.
    """
    pattern = _pattern(canary)
    found: list[Location] = []
    for label, text in fields:
        for hit in pattern.finditer(text):
            found.append(_location(label, text, hit.start(), hit.end(), secret=canary.exact))
            if len(found) >= _MAX_LOCATIONS:
                return tuple(found)
    return tuple(found)


def assay(payload: Any, canaries: Iterable[Canary], *, soul_text: str = "",
          raw: str | bytes = "", extra: Mapping[str, str] | None = None,
          ) -> tuple[list[Overlap], list[Overlap]]:
    """Check *payload* against the canaries. Returns (hard hits, soul overlaps).

    `payload` may be a card dict, a string, or bytes; a dict is flattened to its
    decoded string leaves (see `labelled_leaves`). `extra` is more text to check
    under a label of its own — the PNG's other text chunks. `raw` is the literal
    artefact — the PNG, or the serialized JSON — scanned verbatim for the
    canaries that match at any length, so a credential hidden in binary
    metadata is still found even though it never appears as a card value.

    `soul_text` is everything the exportable soul files contain. A canary that
    also appears there is prose the user authored or approved into the persona,
    not a leak of the private surface it happens to echo — it is downgraded to a
    reviewable overlap for a human to clear. A canary harvested `hard=False` is
    downgraded the same way for the same reason: it came off a copy of the
    prompt, where her own card and her private files are already mixed together
    (`_jsonl_strings`). Credentials and names are never downgraded.

    Every match carries where it landed (`Location`), and every match but a
    credential is `overridable`: the exporter refuses either way, but a hard
    hit that is a coincidence — a user name that is also an English word —
    is a human's call to make once they can see it, and a credential never is.
    """
    if isinstance(payload, (dict, list, tuple)):
        fields = [(field_label(path), text) for path, text in labelled_leaves(payload)]
    elif isinstance(payload, bytes):
        fields = [("card", payload.decode("utf-8", errors="replace"))]
    else:
        fields = [("card", str(payload))]
    fields += [(label, text) for label, text in (extra or {}).items() if text.strip()]
    text = "\n".join(value for _, value in fields)
    raw_text = raw.decode("latin-1", errors="replace") if isinstance(raw, bytes) else str(raw)
    haystack = normalise(text)
    soul = normalise(soul_text)
    hard: list[Overlap] = []
    soft: list[Overlap] = []
    for canary in canaries:
        if not _matches(canary, haystack, raw_text or text):
            continue
        downgradable = not canary.exact and not canary.word_bounded
        in_soul = downgradable and canary.text in soul
        if in_soul and not canary.hard:
            # Her card, matching her card. The prompt log is a mirror of the
            # soul files, not a source beside them, so a span that is in both
            # carries no information for a human to weigh — and 450 of them
            # would bury the handful that do.
            continue
        # `hard` is the verdict, not the canary's origin: a USER.md line that is
        # also in her persona is a soul overlap, and a dialog that shows both
        # kinds side by side has to be able to tell them apart.
        is_hard = canary.hard and not in_soul
        overlap = Overlap(surface=canary.surface,
                          excerpt=REDACTED if canary.exact else canary.text,
                          hard=is_hard, overridable=not canary.exact,
                          where=locate(canary, fields))
        (hard if is_hard else soft).append(overlap)

    # Pattern-based secret detection: non-overridable even when the secret is
    # not in `os.environ` or `.env` (HIGH-12).
    scan_raw = raw_text or text
    for surface, pat in _SECRET_PATTERNS:
        if not pat.search(scan_raw) and not pat.search(text):
            continue
        locs: list[Location] = []
        for label, field_text in fields:
            for hit in pat.finditer(field_text):
                locs.append(_location(label, field_text, hit.start(), hit.end(), secret=True))
                if len(locs) >= _MAX_LOCATIONS:
                    break
            if len(locs) >= _MAX_LOCATIONS:
                break
        hard.append(Overlap(surface=surface, excerpt=REDACTED, hard=True,
                            overridable=False, where=tuple(locs)))
    return hard, soft


def stays_report(root: Path) -> list[dict[str, Any]]:
    """What is staying on this machine, counted — the honest reassurance.

    Rendered above the export button. Real numbers, because "214 memories and
    3,901 conversation turns stay here" is both the truth and the best possible
    argument for the runtime that kept them.
    """
    root = Path(root)
    out: list[dict[str, Any]] = []
    for rel, reason in PRIVATE_SURFACES:
        path = root / rel
        if not path.exists():
            continue
        entry: dict[str, Any] = {"surface": rel, "reason": reason}
        if path.is_dir():
            files = [p for p in path.rglob("*") if p.is_file()]
            entry["files"] = len(files)
            entry["bytes"] = sum(p.stat().st_size for p in files)
            if rel == "vault/memory":
                episodic = path / "episodic"
                entry["entries"] = sum(
                    len([ln for ln in p.read_text(encoding="utf-8", errors="replace")
                         .splitlines() if ln.startswith("### ")])
                    for p in episodic.glob("*.md")) if episodic.is_dir() else 0
            if rel == "corpus":
                turns = path / "turns.jsonl"
                entry["turns"] = (
                    len(turns.read_text(encoding="utf-8", errors="replace").splitlines())
                    if turns.is_file() else 0)
        else:
            entry["bytes"] = path.stat().st_size
        out.append(entry)
    out.append({"surface": "credentials", "reason": "API keys and bot tokens never leave the node"})
    return out
