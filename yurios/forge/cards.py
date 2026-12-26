"""What a checkpoint source lists, as the page's cards, and the cache they share
(SPEC §11.5).

Civitai (`civitai.py`) and Hugging Face (`huggingface.py`) describe a model in
nothing like the same way. Each turns what it lists into the same *card* — the
family it is filed under, what this build will do with it, and its files with the
best match first — and everything from there on is here: ranking a version's
files, the one JSON file the cards are cached in, what a search or a pasted link
adds to it, and spotting the same file on both sites by its SHA-256.

`base_model` on a card is more than a label. `catalog_families` maps every listed
file name to it, and the camera words a picture from that (forge/prompts.py), so
a source sets it only from what the model's page declares.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Optional

from .downloads import safe_name

#: How old a source's list may be before the page fetches a fresh one.
CATALOG_TTL_S = 24 * 3600
#: The cached catalog's shape. 2 lists every file of a card's version; 3 keeps
#: a card's safe previews wherever they fall in its gallery; 4 says which cards
#: Civitai charges for; 5 has a card's `origin` and its files' SHA-256, and says
#: when each source was listed. A cache of any other shape counts as stale, so
#: the page fetches a fresh one.
CATALOG_SCHEMA = 5
CIVITAI = "civitai"
HUGGINGFACE = "huggingface"


@dataclass(frozen=True)
class Family:
    base_model: str          # Civitai's baseModel name
    label: str               # what the page calls the group
    backend: str             # the backend SELFIE_BACKEND=diffusers routes it to
    top: int = 16            # all-time most downloaded
    week: int = 12           # most downloaded this week


#: The base models her camera can load, in the order the page shows them. Krea 2
#: fetches deeper because most of its files are formats the backend can't read.
FAMILIES: tuple[Family, ...] = (
    Family("Illustrious", "SDXL · Illustrious", "diffusers"),
    Family("NoobAI", "SDXL · NoobAI", "diffusers"),
    Family("Anima", "Anima", "anima"),
    Family("Krea 2 Turbo", "Krea 2 Turbo", "krea2", top=60),
    Family("Krea 2", "Krea 2", "krea2", top=60),
    Family("Pony", "SDXL · Pony", "diffusers"),
    Family("SDXL 1.0", "SDXL · SDXL 1.0", "diffusers"),
)
BY_BASE = {f.base_model: f for f in FAMILIES}
#: Where a model goes that is built on a base model the camera can't load.
OTHER_FAMILY = "Other base models"
#: An SDXL model whose page names no family of SDXL. Not one of `FAMILIES`, so
#: the camera keeps its own wording for it.
UNNAMED_SDXL = "SDXL"
UNNAMED_FAMILY = "SDXL · Family not named"
FAMILY_LABELS = (*(f.label for f in FAMILIES), UNNAMED_FAMILY, OTHER_FAMILY)
#: Previews a card keeps of each kind: safe and not, on Civitai, which rates them.
PREVIEWS_PER_KIND = 3
QUERY_MIN = 2
QUERY_MAX = 100

# Notes are what the card says under the name: the backend's own fact, plainly.
NOTES = {
    "Illustrious": ("best", "Illustrious-lineage, the family her camera's defaults and "
                            "prompt wording are tuned for. Loads as-is."),
    "NoobAI": ("best", "Illustrious-derived. Loads as-is."),
    "Pony": ("works", "Loads with Pony score tags for catalogued files."),
    "SDXL 1.0": ("works", "Plain SDXL. Loads with general quality wording."),
}
#: What each backend computes in on a GPU, best match first: a file already in
#: it makes the same pictures as a wider one for half the download (the SDXL
#: backend loads in fp16, anima in bf16; krea2's INT4 layers have no choice).
_PRECISION = {"diffusers": ("fp16", "bf16", "fp32"), "anima": ("bf16", "fp16", "fp32")}
_RUNS_ON = {"diffusers": "SDXL", "anima": "Anima"}
_STATUS_RANK = {"best": 0, "works": 0, "caution": 1, "likely": 2, "no": 3}


class CatalogError(RuntimeError):
    """A source could not be listed at all."""


# --- a version's files -----------------------------------------------------------

def rank(family: Family, f: dict, status: str) -> tuple:
    """How good a match one file is (SPEC §11.5.7), smallest first: what the backend does with
    it, then whether it is already in the precision the backend computes in,
    then the creator's own pick, then the smaller download."""
    runs = _PRECISION.get(family.backend, ())
    fp = (f.get("metadata") or {}).get("fp") or ""
    return (_STATUS_RANK.get(status, 9), runs.index(fp) if fp in runs else len(runs),
            not f.get("primary"), f.get("sizeKB") or 0)


def file_variant(f: dict, status: str, note: str, *, recommended: bool, backend: str,
             pick: dict) -> dict:
    """One file of a version as the page offers it, with the one-line reason it
    is (or isn't) the best match."""
    meta = f.get("metadata") or {}
    fp = meta.get("fp") or ""
    runs = _PRECISION.get(backend, ())
    machine = _RUNS_ON.get(backend, "")
    if status == "no":
        why = note
    elif recommended:
        why = f"Best match: her camera runs {machine} in {runs[0]}." \
            if runs and fp == runs[0] else "Best match."
    elif fp == "fp32" and runs and (pick.get("metadata") or {}).get("fp") in runs[:2]:
        why = (f"Her camera runs {machine} in {runs[0]}, so fp32 makes the same pictures "
               f"for twice the download.")
    else:
        why = ""
    return {"file": f["name"], "size_bytes": int((f.get("sizeKB") or 0) * 1024),
            "precision": fp, "size": meta.get("size") or "", "type": f.get("type") or "Model",
            "download_url": f.get("downloadUrl") or "", "recommended": recommended,
            "sha256": str((f.get("hashes") or {}).get("SHA256") or "").lower(),
            "loads": status != "no", "note": why}


def variants_of(card: dict) -> list[dict]:
    """A card's files, the recommended one first. A card cached before files
    were listed (CATALOG_SCHEMA 1) has only its own."""
    if card.get("variants"):
        return list(card["variants"])
    return [{"file": card.get("file") or "", "size_bytes": card.get("size_bytes") or 0,
             "precision": card.get("precision") or "", "size": "", "type": "Model",
             "download_url": card.get("download_url") or "", "recommended": True,
             "loads": card.get("status") != "no", "note": ""}]


# --- the cache --------------------------------------------------------------------

def normalize_query(text: Any) -> str:
    """A search as the cache remembers it: one space between words, lower
    case, at most QUERY_MAX characters. checkpoint-list.js's normalizeQuery is
    the same rule."""
    return " ".join(str(text or "").split()).lower()[:QUERY_MAX]


def origin_of(card: dict) -> str:
    """Which source a card came from; one cached before there were two is Civitai's."""
    return card.get("origin") or CIVITAI


def refreshed(old: Optional[dict], origin: str, models: list[dict], errors: list[str],
              *, now: Optional[float] = None) -> dict:
    """The catalog with one source's cards replaced by a fresh list of them.
    The other's stay, and so does what searches and links found."""
    old = old or {}
    kept = [m for m in old.get("models") or [] if origin_of(m) != origin]
    sources = {**(old.get("sources") or {}),
               origin: {"fetched_at": time.time() if now is None else now, "errors": errors}}
    # A cache of an older shape has no say in which sources are up to date.
    if old.get("schema") != CATALOG_SCHEMA:
        sources = {origin: sources[origin]}
    new = {"schema": CATALOG_SCHEMA, "sources": sources, "models": [*kept, *models]}
    if old.get("headers"):
        new["headers"] = old["headers"]
    return link_copies(carry_searches(old, new))


def stale_sources(catalog: dict, origins: Iterable[str], now: float) -> list[str]:
    if catalog.get("schema") != CATALOG_SCHEMA:
        return list(origins)
    listed = catalog.get("sources") or {}
    return [o for o in origins
            if now - float((listed.get(o) or {}).get("fetched_at") or 0) > CATALOG_TTL_S]


def merge_search(catalog: Optional[dict], found: list[dict], query: str) -> tuple[dict, int]:
    """Fold what a search found into the cached catalog, and say how many
    cards were new. A model already listed keeps its card and remembers the
    query, so the page can show it for that search even when its name doesn't
    contain the words; a new one joins as `source: "search"`."""
    catalog = dict(catalog or {"fetched_at": 0, "schema": CATALOG_SCHEMA, "models": [],
                               "errors": []})
    models = [dict(m) for m in catalog.get("models") or []]
    by_model = {m.get("id"): m for m in models}
    # On Hugging Face the same file is often listed under someone else's name.
    by_file = {_file_key(m): m for m in models if _file_key(m)}
    added = 0
    for card in found:
        have = by_model.get(card["id"]) or by_file.get(_file_key(card))
        if have is None:
            have = {**card, "source": "search", "queries": []}
            models.append(have)
            by_model[card["id"]] = have
            added += 1
        queries = list(have.get("queries") or [])
        if query not in queries:
            have["queries"] = [*queries, query]
    catalog["models"] = models
    return catalog, added


def _file_key(card: dict) -> str:
    """The SHA-256 of a Hugging Face card's best file, or "" for any other card."""
    if origin_of(card) != HUGGINGFACE:
        return ""
    return str(variants_of(card)[0].get("sha256") or "")


def carry_searches(old: Optional[dict], new: dict) -> dict:
    """A refreshed catalog keeps what earlier searches found: their queries
    move onto the new card for the same model, and a searched model that the
    fresh lists don't carry stays, as a search result. So does one you added
    from a link."""
    if not old:
        return new
    models = list(new.get("models") or [])
    by_model = {m.get("id"): m for m in models}
    for card in old.get("models") or []:
        queries = card.get("queries")
        linked = card.get("source") == "link"
        if not queries and not linked:
            continue
        fresh = by_model.get(card.get("id"))
        if fresh is not None:
            if queries:
                fresh["queries"] = list(queries)
        else:
            models.append({**card, "source": "link" if linked else "search"})
            by_model[card.get("id")] = models[-1]
    return {**new, "models": models, "file_families": catalog_families(old)}


def add_link(catalog: Optional[dict], card: dict) -> dict:
    """The catalog with the card a pasted link named, in place of any the same
    model had: the link may name a file the list didn't pick."""
    old = dict(catalog or {"schema": CATALOG_SCHEMA, "models": []})
    models = list(old.get("models") or [])
    had = next((m for m in models if m.get("id") == card["id"]), None)
    card = {**card, "source": "link"}
    if had is not None:
        if had.get("queries"):
            card["queries"] = had["queries"]
        old["file_families"] = catalog_families(old)
    return link_copies({**old, "models": [*(m for m in models if m is not had), card]})


def link_copies(catalog: dict) -> dict:
    """Where both sources list the very same file, say so on both sides.

    A Civitai file gets the address of its copy on Hugging Face (`mirror`), which
    needs no key — but not when Civitai charges for it, or when the copy is gated.
    A Hugging Face model whose page doesn't name its family takes it from
    Civitai's card: the same bytes are the same model."""
    models = [dict(m) for m in catalog.get("models") or []]
    ours: dict[str, dict] = {}
    theirs: dict[str, tuple[dict, dict]] = {}
    for card in models:
        for variant in card.get("variants") or []:
            sha = variant.get("sha256")
            if not sha:
                continue
            if origin_of(card) == CIVITAI:
                ours.setdefault(sha, card)
            elif not card.get("gated"):
                theirs.setdefault(sha, (card, variant))
    for card in models:
        if origin_of(card) == CIVITAI:
            card["variants"] = [_mirrored(card, v, theirs) for v in variants_of(card)]
        elif card.get("base_model") == UNNAMED_SDXL:
            same = next((ours[v["sha256"]] for v in card.get("variants") or []
                         if v.get("sha256") in ours), None)
            if same is not None and same.get("base_model") in BY_BASE:
                card.update(family=same["family"], base_model=same["base_model"],
                            status=same["status"], note=same["note"])
    return {**catalog, "models": models}


def _mirrored(card: dict, variant: dict, theirs: dict[str, tuple[dict, dict]]) -> dict:
    variant = {k: v for k, v in variant.items() if k != "mirror"}
    found = theirs.get(variant.get("sha256") or "")
    if found and not card.get("paid"):
        variant["mirror"] = {"origin": HUGGINGFACE, "name": found[0]["id"],
                             "url": found[0]["url"], "download_url": found[1]["download_url"],
                             "size_bytes": found[1]["size_bytes"]}
    return variant


CATALOG_FILE = "civitai/catalog.json"


def catalog_families(catalog: dict) -> dict[str, str]:
    """Keep the family for older variants after a refreshed list drops a version."""
    families = dict(catalog.get("file_families") or {})
    for card in catalog.get("models", []):
        family = card.get("base_model")
        if family in BY_BASE:
            for variant in variants_of(card):
                if name := safe_name(variant.get("file", "")):
                    families[name] = family
    return families


class CatalogStore:
    """The last catalog, as one JSON file."""

    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> Optional[dict]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return data if isinstance(data, dict) and isinstance(data.get("models"), list) else None

    def save(self, catalog: dict) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(catalog), encoding="utf-8")
        tmp.replace(self.path)


