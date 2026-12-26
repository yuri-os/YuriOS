"""Checkpoints from Civitai for her local camera (SPEC §11.5).

Her local camera reads three checkpoint families — SDXL, Krea 2 and Anima — and
inside each family only some files: the krea2 backend runs one INT4 layout, the
anima backend builds one size of transformer. Civitai lists thousands of
checkpoints and says neither. This module knows both sides:

- **The list** (`fetch_catalog`). For every base model the camera can load, the
  most-downloaded checkpoints of all time and of this week, each sorted into what
  this build will do with it (`classify`): load it as-is, load it with a caveat,
  possibly load it (a Krea 2 INT4 file whose layout the listing doesn't name),
  or not at all. NSFW models are fetched too; whether they are *shown* is the
  page's switch.
- **Search** (`search`). What the lists don't carry is one search away.
- **Refusals** (`_refusal`). Why a download was turned down, in Civitai's words.

The cards it makes, their files' ranking and the cache are `cards.py`; the
download itself is `downloads.py`; Hugging Face is `huggingface.py`. The API key
is read by the caller and passed in; nothing here reads `.env` or logs a header
that carries it.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Iterable, Optional

import httpx

from .cards import (BY_BASE, CIVITAI, FAMILIES, NOTES, OTHER_FAMILY, PREVIEWS_PER_KIND,
                    CatalogError, Family, file_variant, rank)
from .downloads import Origin, Refused, validate_https_url, why

API = "https://civitai.com/api/v1"
SITE = "https://civitai.com"
#: Parallel listing calls — enough to finish in seconds, few enough to be polite.
FETCH_CONCURRENCY = 4
#: Civitai's image ratings: 1 PG, 2 PG-13, 4 R, 8 X, 16 XXX, 32 blocked.
SFW_IMAGE_LEVEL = 2
IMAGE_WIDTH = 450

#: Tests replace this with an httpx.MockTransport; None is the network.
ASYNC_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None

#: A search asks for this many inside the camera's families, and this many
#: across every base model (`search`).
SEARCH_LIMIT = 40
SEARCH_OTHER_LIMIT = 20

_VPRED = re.compile(r"v-?pred", re.I)
_KREA_INT4 = re.compile(r"int4|convrot", re.I)
_KREA_OTHER = re.compile(r"w4a8|w6a8|nf4|nvfp4|int8|fp8|q\d|gguf", re.I)
_SVDQUANT = re.compile(r"svdquant|nunchaku", re.I)


# --- what this build would do with a listed checkpoint -------------------------

#: The file types that are a checkpoint's weights. A version also carries its
#: VAE, text encoder and config as files of their own; Krea 2 and Anima exports
#: are usually filed as "Diffusion Model".
WEIGHT_TYPES = ("Model", "Pruned Model", "Diffusion Model")


def _model_files(version: dict) -> list[dict]:
    return [f for f in version.get("files") or []
            if str(f.get("name", "")).endswith(".safetensors")
            and f.get("type", "Model") in WEIGHT_TYPES]


def _primary(files: list[dict]) -> Optional[dict]:
    return next((f for f in files if f.get("primary")), files[0] if files else None)


def _images(version: dict) -> list[dict]:
    """A card's previews, in the gallery's order: the first few safe ones and
    the first few others. Counted apart, because a gallery that opens on R and
    X shots often has its one PG shot eighth — and the page shows only safe
    ones while NSFW is off."""
    out, kept = [], {True: 0, False: 0}
    for image in version.get("images") or []:
        level = int(image.get("nsfwLevel") or 1)
        if image.get("type", "image") != "image" or level >= 32 or not image.get("url"):
            continue
        raw_url = str(image["url"]).replace("/original=true/", f"/width={IMAGE_WIDTH}/")
        try:
            url = validate_https_url(raw_url, resolve_dns=False)
        except Refused:
            continue
        safe = level <= SFW_IMAGE_LEVEL
        if kept[safe] == PREVIEWS_PER_KIND:
            continue
        kept[safe] += 1
        out.append({"url": url, "nsfw_level": level})
    return out


def _is_krea_int4(name: str) -> bool:
    return bool(_KREA_INT4.search(name)) and not _KREA_OTHER.search(name)


def _judge(model: dict, version: dict, family: Family, f: dict) -> tuple[str, str]:
    """What this family's backend would do with one file of a version."""
    name = f["name"]
    if family.backend == "krea2":
        if not _is_krea_int4(name):
            return "no", ("Not an INT4 file. The krea2 backend reads only INT4 ConvRot "
                          "W4A4.")
        words = f"{model.get('name', '')} {version.get('name', '')} {name}"
        if _SVDQUANT.search(words):
            return "no", ("SVDQuant (Nunchaku) INT4, a different packing from ConvRot "
                          "W4A4. The krea2 backend can't read it.")
        if "convrot" in words.lower() or "dasiwa" in name.lower():
            return "best", ("INT4 ConvRot, the layout the krea2 backend runs. Needs the "
                            ".[forge-krea2] extra and access to the gated krea/Krea-2-Raw "
                            "repo on Hugging Face.")
        return "likely", ("An INT4 file. The krea2 backend runs only ConvRot W4A4; the "
                          "layout is checked once it's downloaded.")
    if family.backend == "anima":
        # the 2B transformer is ~4 GB at 16 bits: twice that in fp32 is still 2B
        wide = 2 if (f.get("metadata") or {}).get("fp") == "fp32" else 1
        size_gb = (f.get("sizeKB") or 0) / 1048576 / wide
        if size_gb > 4.5 or re.search(r"2\.9b|3\.8b", f"{version.get('name', '')} {name}", re.I):
            return "no", ("Not the 2B Anima. The anima backend builds the 2B model and "
                          "loads it strictly, so larger variants won't fit.")
        return "best", ("2B Anima. Loads as-is; its text encoder and VAE are fetched once "
                        "from Hugging Face.")
    if _VPRED.search(f"{version.get('name', '')} {name}"):
        return "caution", ("V-prediction. The SDXL backend samples it as epsilon, so "
                           "pictures may come out grey or washed out.")
    return NOTES[family.base_model]


def classify(model: dict, family: Family) -> Optional[dict]:
    """One listed model as a card: the version her camera would use, every
    weights file of it (`variants`, the best match first and recommended), and
    what this build will do with that best match. None when no version of it
    has a file this family's backend could even be pointed at."""
    for version in model.get("modelVersions") or []:
        if version.get("baseModel") != family.base_model:
            continue
        files = _model_files(version)
        if family.backend == "krea2" and not any(_is_krea_int4(f["name"]) for f in files):
            continue                     # an INT8/FP8/NVFP4/GGUF-only version
        if not files:
            return None
        judged = sorted(((f, *_judge(model, version, family, f)) for f in files),
                        key=lambda j: rank(family, j[0], j[1]))
        pick, status, note = judged[0]
        variants = [file_variant(f, s, n, recommended=f is pick, backend=family.backend, pick=pick)
                    for f, s, n in judged]
        return _card(model, version, pick, variants, family.label, family.base_model,
                     status, note)
    return None


def _paid(version: dict) -> Optional[dict]:
    """Whether Civitai charges Buzz for this version (Early Access): None, or
    the day it turns free, "" for never or not said. `availability` reads
    "Public" on these all the same, so `paidAccess` is what tells."""
    access = version.get("paidAccess")
    if not isinstance(access, dict):
        return None
    return {"until": "" if access.get("permanent") else str(access.get("endsAt") or "")[:10]}


def _card(model: dict, version: dict, pick: dict, variants: list[dict], family: str,
          base_model: str, status: str, note: str) -> dict:
    meta = pick.get("metadata") or {}
    stats = model.get("stats") or {}
    return {
        "origin": CIVITAI,
        "id": model.get("id"),
        "version_id": version.get("id"),
        "name": model.get("name") or "",
        "version": version.get("name") or "",
        "creator": (model.get("creator") or {}).get("username") or "",
        "downloads": int(stats.get("downloadCount") or 0),
        "family": family,
        "base_model": base_model,
        "status": status,
        "note": note,
        "file": pick["name"],
        "size_bytes": int((pick.get("sizeKB") or 0) * 1024),
        "precision": meta.get("fp") or "",
        "download_url": pick.get("downloadUrl") or "",
        "variants": variants,
        "nsfw": bool(model.get("nsfw")),
        "paid": _paid(version),
        "published": str(version.get("publishedAt") or "")[:10],
        "url": f"{SITE}/models/{model.get('id')}?modelVersionId={version.get('id')}",
        "images": _images(version),
    }


def classify_any(model: dict) -> Optional[dict]:
    """A model a search found, whatever it is built on: filed under the first
    family the camera loads a version of it in, or else a card that says why
    this build can't load it. None only when no version has a weights file."""
    tried: set[Family] = set()
    for version in model.get("modelVersions") or []:
        family = BY_BASE.get(version.get("baseModel") or "")
        if family is None or family in tried:
            continue
        tried.add(family)
        card = classify(model, family)
        if card is not None:
            return card
    for version in model.get("modelVersions") or []:
        pick = _primary(_model_files(version))
        if pick is None:
            continue
        base = str(version.get("baseModel") or "")
        family = BY_BASE.get(base)
        if family is not None:            # a Krea 2 model with no INT4 file
            label, base_model = family.label, base
            note = (f"None of its files is in a format the {family.backend} backend reads "
                    f"(it runs only INT4 ConvRot W4A4).")
        else:
            label, base_model = OTHER_FAMILY, base or "unknown"
            note = (f"Built on {base or 'a base model Civitai does not name'}, which her "
                    f"local camera doesn't load yet.")
        variants = [file_variant(pick, "no", note, recommended=True, backend="", pick=pick)]
        return _card(model, version, pick, variants, label, base_model, "no", note)
    return None


def build_catalog(listings: Iterable[tuple[Family, str, list[dict]]]) -> list[dict]:
    """Cards from (family, source, models) listings, in the order given — the
    first listing a version appears in is the one it is filed under."""
    seen: set[tuple[Any, Any]] = set()
    cards = []
    for family, source, models in listings:
        for model in models:
            card = classify(model, family)
            if card is None or (card["id"], card["version_id"]) in seen:
                continue
            seen.add((card["id"], card["version_id"]))
            card["source"] = source
            cards.append(card)
    return cards


async def fetch_catalog(api_key: str = "") -> tuple[list[dict], list[str]]:
    """Every family listed on Civitai, as cards, and which lists failed. Raises
    CatalogError when nothing could be listed."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    pulls: list[tuple[Family, str, dict]] = []
    for family in FAMILIES:
        base = {"types": "Checkpoint", "baseModels": family.base_model,
                "sort": "Most Downloaded", "nsfw": "true"}
        pulls.append((family, "top", {**base, "limit": family.top}))
        pulls.append((family, "week", {**base, "limit": family.week, "period": "Week"}))
    gate = asyncio.Semaphore(FETCH_CONCURRENCY)

    async def one(client: httpx.AsyncClient, params: dict) -> list[dict]:
        async with gate:
            response = await client.get(f"{API}/models", params=params)
            response.raise_for_status()
            return list(response.json().get("items") or [])

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), headers=headers,
                                 transport=ASYNC_TRANSPORT) as client:
        results = await asyncio.gather(*(one(client, p) for _, _, p in pulls),
                                       return_exceptions=True)
    listings, errors = [], []
    for (family, source, _), result in zip(pulls, results):
        if isinstance(result, BaseException):
            errors.append(f"{family.base_model} ({source}): {why(result, 'Civitai')}")
        else:
            listings.append((family, source, result))
    if not listings:
        raise CatalogError(errors[0] if errors else "no answer from Civitai")
    return build_catalog(listings), errors


async def search(query: str, api_key: str = "") -> list[dict]:
    """Ask Civitai for the checkpoints matching `query`, as cards (SPEC §11.5.6). Two asks:
    one inside the families the camera loads, so a common word isn't crowded
    out by base models it can't; and one across every base model, so a search
    for one of those still finds it and says it won't load. Raises
    CatalogError when neither answered."""
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    base = {"types": "Checkpoint", "query": query, "nsfw": "true"}
    asks = [{**base, "limit": SEARCH_LIMIT, "baseModels": [f.base_model for f in FAMILIES]},
            {**base, "limit": SEARCH_OTHER_LIMIT}]

    async def one(client: httpx.AsyncClient, params: dict) -> list[dict]:
        response = await client.get(f"{API}/models", params=params)
        response.raise_for_status()
        return list(response.json().get("items") or [])

    async with httpx.AsyncClient(timeout=httpx.Timeout(30.0), headers=headers,
                                 transport=ASYNC_TRANSPORT) as client:
        results = await asyncio.gather(*(one(client, p) for p in asks), return_exceptions=True)
    answered = [r for r in results if not isinstance(r, BaseException)]
    if not answered:
        raise CatalogError(why(next(r for r in results if isinstance(r, BaseException)), "Civitai"))
    cards, seen = [], set()
    for model in (m for listing in answered for m in listing):
        if model.get("id") in seen:
            continue
        seen.add(model.get("id"))
        card = classify_any(model)
        if card is not None:
            cards.append({**card, "source": "search"})
    return cards


def _refusal(response: httpx.Response) -> str:
    """Why a download was refused, in Civitai's own words where it gave any:
    a 403 is as often a model that costs Buzz as a key that is wrong."""
    raw = b""
    for chunk in response.iter_bytes(4096):
        raw += chunk
        if len(raw) >= 16384:
            break
    try:
        body = json.loads(raw)
    except ValueError:
        body = None
    body = body if isinstance(body, dict) else {}
    kind, said = (" ".join(str(body.get(k) or "").split())[:200] for k in ("error", "message"))
    if "early access" in f"{kind} {said}".lower():
        return ("this model is in Early Access, which Civitai charges Buzz for. Your API key is "
                "fine: buy access on its Civitai page and try again, or pick another model")
    quoted = f" (“{said or kind}”)" if said or kind else ""
    if response.status_code == 401:
        return f"Civitai didn't accept your API key{quoted}: check it, or make a new one"
    return (f"Civitai refused the download{quoted}: check your API key, and whether the model "
            f"asks you to sign in or accept its terms on the site first")


ORIGIN = Origin(
    CIVITAI, "Civitai", SITE + "/",
    takes_key=lambda host: host == "civitai.com" or host.endswith(".civitai.com"),
    refusal=_refusal)
