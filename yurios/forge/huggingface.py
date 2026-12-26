"""Checkpoints from Hugging Face for her local camera (SPEC §11.5.9, §11.5.10).

Hugging Face hosts most of what Civitai does and asks for no key, but it is a file
host, not a model shop: a listing says who uploaded what, and nothing about
whether a file is a whole checkpoint, which family it is, or what its pictures
are rated. So this module settles for itself what Civitai's listing would say:

- **What a file is** comes from the file. A safetensors header is a few hundred
  kB at the front of it, so a range request reads one without the 7 GB behind
  it, and `sniff.judge_header` gives the same verdict the camera will. A verdict is
  remembered by the file's SHA-256, so a refresh reads only what is new.
- **What it is built on** comes only from what its page declares: the base models it
  names and its tags. Never the title. The camera words a picture from this
  (cards.py), and an SDXL model that declares nothing keeps the camera's own.
- **Previews** are wherever the uploader put them: the example outputs, the
  repo's own images, the model card. None carries a rating, so each is marked
  `unrated` and the page veils it while NSFW is off.
- **The same upload many times over** is one card. Popular checkpoints are
  re-uploaded byte for byte; the most downloaded copy is kept.

Everything is asked for without the token, except a file the owner's token is
needed for (a gated or private repo). It is read by the caller and passed in, and
goes to huggingface.co only: the file itself is served from another host, by a
redirect that isn't sent it.
"""
from __future__ import annotations

import asyncio
import json
import re
import struct
from collections import Counter
from pathlib import PurePosixPath
from typing import Any, Iterable, Optional
from urllib.parse import quote, unquote, urljoin, urlsplit

import httpx

from .backends.sniff import VERDICTS_VERSION, Verdict, judge_header
from .cards import (BY_BASE, HUGGINGFACE, NOTES, OTHER_FAMILY, PREVIEWS_PER_KIND, UNNAMED_FAMILY,
                    UNNAMED_SDXL, CatalogError, Family, file_variant, rank)
from .downloads import Origin, Refused, safe_name, validate_https_url, why

SITE = "https://huggingface.co"
API = f"{SITE}/api/models"
LABEL = "Hugging Face"

#: Tests replace this with an httpx.MockTransport; None is the network.
ASYNC_TRANSPORT: Optional[httpx.AsyncBaseTransport] = None

#: Requests in flight at once, and the repos one refresh or search opens. Without a
#: token Hugging Face allows 500 API calls in five minutes; a refresh makes about
#: 160 at most, and a search about twenty.
FETCH_CONCURRENCY = 10
MAX_REPOS = 150
SEARCH_REPOS = 16
#: Files of one repo a list looks into, and a link does.
MAX_FILES = 4
LINK_FILES = 12
#: Smaller than any checkpoint the camera loads: a LoRA, a VAE, a text encoder.
MIN_BYTES = 1_500_000_000
#: The first read of a file. Most SDXL headers fit in it whole.
HEADER_READ = 448 * 1024
HEADER_MAX = 16 * 1024 * 1024
#: An image bigger than this is a poor thumbnail: Hugging Face serves originals.
PREVIEW_MAX_BYTES = 6_000_000

_FIELDS = ("siblings", "sha", "tags", "gated", "cardData", "downloads", "downloadsAllTime",
           "lastModified", "author", "pipeline_tag")

_REPO = re.compile(r"^[A-Za-z0-9][\w.-]{0,95}/[A-Za-z0-9][\w.-]{0,95}$")
#: A part of a model rather than a whole one, by where it is or what it is called.
_PART_DIR = re.compile(r"(^|/)(unet|vae|vae_approx|text_encoders?(_\d)?|clip(_vision)?|loras?|"
                       r"transformer|controlnet|embeddings?|tokenizer|upscale_models)/", re.I)
_PART_NAME = re.compile(r"(^|[-_. ])(loras?|locon|lycoris|controlnet|vae|ip-?adapter|refiner|"
                        r"text_?encoder|embeddings?)([-_. ]|$)", re.I)
_SHARD = re.compile(r"-\d{5}-of-\d{5}", re.I)
#: A file called only what it is. Saved as itself it would say nothing, and the
#: next one like it would be the same name.
_GENERIC = re.compile(r"^(model|checkpoint|diffusion_pytorch_model|pytorch_model|weights|final|"
                      r"last)(?P<rest>([-_.](fp16|fp32|bf16|ema|pruned))*)$", re.I)
_IMAGE = (".png", ".jpg", ".jpeg", ".webp")
_README_IMAGE = re.compile(r"!\[[^\]]*\]\(\s*<?([^)\s>]+)|<img[^>]+?src\s*=\s*[\"']([^\"']+)", re.I)
_NSFW = re.compile(r"nsfw|porn|hentai|nude|nudity|xxx|erotic|lewd|lustify|uncensored", re.I)
#: Distilled to draw in a few steps. The SDXL backend can't tell from the weights.
_DISTILLED = re.compile(r"turbo|lightning|hyper|lcm|dmd|\dsteps?(?![a-z])", re.I)
_DTYPES = {"F16": "fp16", "BF16": "bf16", "F32": "fp32", "F8_E4M3": "fp8", "F8_E5M2": "fp8"}

#: What a base model declared by its repo id, or a tag, says about the family.
#: Narrowest first: NoobAI is built on Illustrious, and everything on SDXL.
_DECLARED_BASE = (("NoobAI", re.compile(r"noob-?ai", re.I)),
                  ("Illustrious", re.compile(r"illustrious", re.I)),
                  ("Pony", re.compile(r"pony", re.I)),
                  ("SDXL 1.0", re.compile(r"stable-diffusion-xl-base", re.I)))
_DECLARED_TAG = {"noobai": "NoobAI", "noobai-xl": "NoobAI", "noob-ai": "NoobAI",
                 "illustrious": "Illustrious", "illustrious-xl": "Illustrious",
                 "illustriousxl": "Illustrious", "pony": "Pony", "pony-diffusion": "Pony"}


class LinkError(ValueError):
    """A pasted link that leads to nothing her camera can use, and why."""


# --- the lists -------------------------------------------------------------------------

def _lists() -> list[dict[str, str]]:
    """What a refresh asks for: the most downloaded SDXL pipelines, what is
    trending, and each family by name. A repo that is one bare file has no
    pipeline tag, so the names find what the first list can't."""
    image = {"filter": "text-to-image", "sort": "downloads"}
    sdxl = "text-to-image,diffusers:StableDiffusionXLPipeline"
    return [{**image, "filter": sdxl, "limit": "50"},
            {"filter": sdxl, "sort": "trendingScore", "limit": "25"},
            *({**image, "search": word, "limit": "40"}
              for word in ("illustrious", "noobai", "pony", "sdxl", "anima")),
            {"filter": "base_model:circlestone-labs/Anima", "sort": "downloads", "limit": "40"}]


async def fetch_catalog(token: str, headers: dict) -> tuple[list[dict], list[str]]:
    """The checkpoints worth showing, as cards, and which lists failed. `headers`
    is what is already known about files (`remembered`), and learns more. Raises
    CatalogError when nothing could be listed."""
    async with _client() as client:
        asks = _lists()
        answers = await asyncio.gather(*(_list(client, a) for a in asks), return_exceptions=True)
        listings = [a for a in answers if isinstance(a, list)]
        failed = [a for a in answers if isinstance(a, BaseException)]
        if not listings:
            raise CatalogError(why(failed[0], LABEL))
        repos = _in_turn(listings)[:MAX_REPOS]
        made = await _cards(client, repos, token, headers)
    # A gated repo that says nothing about itself may be anything at all.
    cards = [{**c, "source": "top"} for c in made
             if c["status"] != "no" and c["family"] != OTHER_FAMILY]
    errors = [f"{LABEL}: {why(e, LABEL)}" for e in failed[:1]]
    return without_copies(cards), errors


async def search(query: str, token: str, headers: dict) -> list[dict]:
    """The checkpoints matching `query`, as cards. One this build can't load
    is kept and says so, like Civitai's. Raises CatalogError."""
    async with _client() as client:
        try:
            found = await _list(client, {"search": query, "sort": "downloads", "limit": "40"})
        except (httpx.HTTPError, ValueError) as exc:
            raise CatalogError(why(exc, LABEL)) from exc
        made = await _cards(client, _in_turn([found])[:SEARCH_REPOS], token, headers)
    return without_copies([{**c, "source": "search"} for c in made])


def _in_turn(listings: list[list[dict]]) -> list[dict]:
    """The repos that may hold a whole checkpoint, taking the first of each, then the second:
    one family's fortieth shouldn't crowd out another's best. Their tags are
    no help here: plenty of 7 GB checkpoints are tagged `lora` by the template
    their page was made from, and the size settles it."""
    seen: dict[str, dict] = {}
    for place in range(max((len(x) for x in listings), default=0)):
        for listing in listings:
            if place < len(listing):
                repo = listing[place]
                if _REPO.match(str(repo.get("id") or "")) and _whole_files(repo):
                    seen.setdefault(repo["id"], repo)
    return list(seen.values())


def without_copies(cards: list[dict]) -> list[dict]:
    """The same file uploaded by several people is one card: the most
    downloaded one's, saying how many others there are."""
    kept: dict[str, dict] = {}
    out = []
    for card in sorted(cards, key=lambda c: -c["downloads"]):
        sha = card["variants"][0].get("sha256")
        if sha and sha in kept:
            kept[sha]["copies"] += 1
            continue
        card = {**card, "copies": 0}
        if sha:
            kept[sha] = card
        out.append(card)
    return out


# --- a pasted link -----------------------------------------------------------------------

def parse_link(text: str) -> tuple[str, str, str]:
    """(repo, revision, file) from a Hugging Face address or a bare `owner/name`;
    the last two may be "". Raises LinkError."""
    text = str(text or "").strip()
    bare = re.sub(r"^https?://", "", text, flags=re.I)
    host, _, path = bare.partition("/")
    if host.lower() in ("huggingface.co", "www.huggingface.co", "hf.co"):
        path = path.split("?")[0].split("#")[0]
    elif bare == text and "?" not in text:
        path = text
    else:
        raise LinkError("that isn't a Hugging Face link")
    parts = [unquote(p) for p in path.split("/") if p]
    repo = "/".join(parts[:2])
    if not _REPO.match(repo) or parts[0].lower() in ("datasets", "spaces", "models", "docs",
                                                     "collections", "papers", "api"):
        raise LinkError("that isn't a model: paste the address of its page, or owner/name")
    rest = parts[2:]
    if len(rest) >= 2 and rest[0] in ("blob", "resolve", "tree", "raw"):
        file = "/".join(rest[2:]) if rest[0] != "tree" else ""
        if any(p in ("..", ".") for p in rest[1:]):
            raise LinkError("that isn't a file on Hugging Face")
        if file and not file.endswith(".safetensors"):
            raise LinkError("that file isn't a .safetensors, the only kind her camera reads")
        return repo, rest[1], file
    return repo, "", ""


async def from_link(text: str, token: str, headers: dict) -> dict:
    """The card for the model a link names, on the file it names if it names
    one. Raises LinkError with the reason when her camera can't use it, and
    CatalogError when Hugging Face can't be asked."""
    repo, revision, wanted = parse_link(text)
    async with _client() as client:
        try:
            detail = await _detail(client, repo, revision, token)
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (401, 403, 404):
                raise LinkError(f"there is no public model at {repo}"
                                + ("" if token else ". A private one needs a token")) from exc
            raise CatalogError(why(exc, LABEL)) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise CatalogError(why(exc, LABEL)) from exc
        names = [str(s.get("rfilename") or "") for s in detail.get("siblings") or []]
        if wanted and wanted not in names:
            raise LinkError(f"{repo} has no file called {wanted}")
        card = await _card(client, detail, token, headers, wanted=wanted, limit=LINK_FILES)
    if card is None:
        raise LinkError(_nothing_whole(repo, names))
    if card["status"] == "likely":               # nobody has seen what is in it
        raise LinkError(f"{repo} is gated, so the file can't be checked yet. Accept its terms on "
                        f"its page, " + ("then add the link again" if token else
                                         "save a Hugging Face token here, then add the link again"))
    if card["status"] == "no":
        raise LinkError(f"her camera can't load it: {card['note']}")
    return card


def _nothing_whole(repo: str, names: list[str]) -> str:
    if any(n.lower().endswith(".gguf") for n in names):
        reason = "its weights are GGUF, which her camera doesn't read"
    elif any(_SHARD.search(n) or _PART_DIR.search(n) for n in names):
        reason = "its weights are in separate parts, and her camera reads a single file"
    else:
        reason = "there is no checkpoint-sized .safetensors in it"
    return f"nothing in {repo} is a whole checkpoint: {reason}"


# --- one repo ------------------------------------------------------------------------------

def _tags(repo: dict) -> list[str]:
    return [str(t).lower() for t in repo.get("tags") or []]


def _whole_files(repo: dict) -> list[dict]:
    """The files that could be a whole checkpoint: the top folder's first, as
    the uploader ordered them. Sizes are only in a repo's own page."""
    files = [s for s in repo.get("siblings") or []
             if str(s.get("rfilename") or "").endswith(".safetensors")
             and not _PART_DIR.search(s["rfilename"]) and not _SHARD.search(s["rfilename"])
             and not _PART_NAME.search(PurePosixPath(s["rfilename"]).stem)
             and (s.get("size") is None or s["size"] >= MIN_BYTES)]
    return sorted(files, key=lambda s: s["rfilename"].count("/"))


async def _cards(client: httpx.AsyncClient, repos: list[dict], token: str,
                 headers: dict) -> list[dict]:
    gate = asyncio.Semaphore(FETCH_CONCURRENCY)

    async def one(repo: dict) -> Optional[dict]:
        async with gate:
            try:
                detail = await _detail(client, repo["id"], "", "")
                return await _card(client, detail, token, headers)
            except (httpx.HTTPError, ValueError):
                return None                  # one repo that won't answer isn't the list
    return [c for c in await asyncio.gather(*(one(r) for r in repos)) if c is not None]


async def _card(client: httpx.AsyncClient, repo: dict, token: str, headers: dict, *,
                wanted: str = "", limit: int = MAX_FILES) -> Optional[dict]:
    """A repo as a card, or None when it holds no whole checkpoint."""
    files = _whole_files(repo)
    if wanted:
        named = [s for s in repo.get("siblings") or [] if s.get("rfilename") == wanted]
        files = named + [s for s in files if s["rfilename"] != wanted]
    gated = bool(repo.get("gated"))
    judged = []
    for place, s in enumerate(files[:limit]):
        url = _file_url(repo, s["rfilename"])
        known = await _header(client, url, _sha(s), token if gated or repo.get("private") else "",
                              headers)
        f: dict[str, Any] = {"name": saved_name(repo["id"], s["rfilename"]), "sizeKB": (s.get("size") or 0) / 1024,
             "metadata": {"fp": known["precision"] if known else ""}, "type": "Model",
             "primary": place == 0, "downloadUrl": url, "hashes": {"SHA256": _sha(s)}}
        if f["name"]:
            judged.append((f, known, s["rfilename"]))
    if not judged:
        return None
    declared = _declared(repo)
    sorted_files: list[tuple[dict, Family, str, str, str, str, str]] = []
    for f, known, path in judged:
        family, label, base, status, note = _filed(known, declared, repo, path)
        sorted_files.append((f, family, label, base, status, note, path))
    if wanted:                                 # the one you asked for, whatever else is there
        sorted_files.sort(key=lambda j: j[6] != wanted)
    else:
        sorted_files.sort(key=lambda j: rank(j[1], j[0], j[4]))
    pick, family, label, base, status, note, _ = sorted_files[0]
    # A repo that has a file her camera loads needn't list the ones it can't.
    shown = [j for j in sorted_files if j[4] != "no" and j[2] == label] or sorted_files[:1]
    variants, names = [], set()
    for f, fam, _label, _base, st, nt, path in shown:
        if f["name"] in names:                 # a/x.safetensors and b/x.safetensors
            continue
        names.add(f["name"])
        variants.append({**file_variant(f, st, nt, recommended=f is pick, backend=fam.backend,
                                        pick=pick),
                         "label": PurePosixPath(path).stem})
    owner, _, name = repo["id"].partition("/")
    text = " ".join([repo["id"], *_tags(repo), *(v["file"] for v in variants)])
    return {
        "origin": HUGGINGFACE, "id": repo["id"], "version_id": f"hf:{repo['id']}",
        "name": name, "version": "", "creator": owner,
        "downloads": int(repo.get("downloadsAllTime") or repo.get("downloads") or 0),
        "family": label, "base_model": base, "status": status, "note": note,
        "file": pick["name"], "size_bytes": variants[0]["size_bytes"],
        "precision": pick["metadata"]["fp"], "download_url": pick["downloadUrl"],
        "variants": variants,
        "nsfw": "not-for-all-audiences" in _tags(repo) or bool(_NSFW.search(text)),
        "paid": None, "gated": gated, "copies": 0,
        "published": str(repo.get("lastModified") or "")[:10],
        "url": f"{SITE}/{repo['id']}", "images": await _previews(client, repo),
    }


def _sha(sibling: dict) -> str:
    return str((sibling.get("lfs") or {}).get("sha256") or "").lower()


def _file_url(repo: dict, path: str) -> str:
    """One file at the commit the page was read at: a repo that changes under a
    half-finished download can't hand it the other half of a different file."""
    return f"{SITE}/{repo['id']}/resolve/{quote(str(repo.get('sha') or 'main'))}/{quote(path)}"


def saved_name(repo: str, path: str) -> str:
    """What a file is called in the checkpoint folder: its own name, or the
    repo's for one called only `model.safetensors`. It depends on nothing but
    the two, because her prompts and ratings are kept by this name."""
    stem = PurePosixPath(path).stem
    generic = _GENERIC.match(stem)
    if generic:
        stem = repo.partition("/")[2] + generic["rest"]
    return safe_name(re.sub(r"[^\w.()+ -]", "_", stem).strip(". ")[:180] + ".safetensors")


def _declared(repo: dict) -> str:
    """The SDXL family a model's page names, or ""."""
    card = repo.get("cardData") if isinstance(repo.get("cardData"), dict) else {}
    named = (card or {}).get("base_model") or []
    bases = [str(b) for b in (named if isinstance(named, list) else [named])]
    bases += [t.rpartition(":")[2] for t in repo.get("tags") or []
              if str(t).startswith("base_model:")]
    bases.append(repo["id"] if repo["id"].lower() in _BASES_THEMSELVES else "")
    tagged = {_DECLARED_TAG[t] for t in _tags(repo) if t in _DECLARED_TAG}
    found = tagged | {family for family, pattern in _DECLARED_BASE
                      if any(pattern.search(b) for b in bases)}
    return next((family for family, _ in _DECLARED_BASE if family in found), "")


#: The families' own releases, which are built on something else or say nothing.
_BASES_THEMSELVES = {"onomaairesearch/illustrious-xl-early-release-v0", "laxhar/noobai-xl-1.0",
                     "laxhar/noobai-xl-1.1", "stabilityai/stable-diffusion-xl-base-1.0",
                     "astraliteheart/pony-diffusion-v6-xl"}


def _filed(known: Optional[dict], declared: str, repo: dict,
           path: str) -> tuple[Family, str, str, str, str]:
    """(family, label, base model, status, note) for one file, from its verdict."""
    named = BY_BASE.get(declared)
    unnamed = Family(UNNAMED_SDXL, UNNAMED_FAMILY, "diffusers")
    other = Family("unknown", OTHER_FAMILY, "")
    if known is None:
        family = named or other
        return (family, family.label, family.base_model, "likely",
                "Gated, so the file couldn't be checked. Accept its terms on its page and save "
                "a Hugging Face token; it is checked once it's downloaded.")
    arch, status, note = known["architecture"], known["status"], known["note"]
    if arch == "anima":
        family = BY_BASE["Anima"]
    elif arch == "krea2":
        turbo = any("krea-2-turbo" in t for t in _tags(repo))
        family = BY_BASE["Krea 2 Turbo" if turbo else "Krea 2"]
    elif arch == "sdxl":
        family = named or unnamed
    else:
        family = other
    if status == "unsupported":
        return family, family.label, family.base_model, "no", _sentence(note)
    if status == "warn":
        return family, family.label, family.base_model, "caution", _sentence(note)
    if arch == "sdxl":
        if _DISTILLED.search(path):
            return (family, family.label, family.base_model, "caution",
                    "A fast SDXL (Turbo, Lightning), made for a few steps at low guidance. Set "
                    "Steps and Guidance under Pictures to what its page says, or it burns.")
        said, words = NOTES[named.base_model] if named else (
            "works", "SDXL. Its page doesn't say which family it is, so the camera "
                     "keeps its usual wording.")
        return family, family.label, family.base_model, said, words
    words = ("2B Anima. Loads as-is; its text encoder and VAE are fetched once from Hugging Face."
             if arch == "anima" else
             "INT4 ConvRot, the layout the krea2 backend runs. Needs the .[forge-krea2] extra and "
             "access to the gated krea/Krea-2-Raw repo.")
    return family, family.label, family.base_model, "best", words


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:] + ("" if text.endswith(".") else ".")


# --- asking --------------------------------------------------------------------------------

def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(30.0), transport=ASYNC_TRANSPORT)


async def _list(client: httpx.AsyncClient, params: dict[str, str]) -> list[dict]:
    response = await client.get(API, params=httpx.QueryParams(
        [*params.items(), *(("expand[]", f) for f in _FIELDS)]))
    response.raise_for_status()
    found = response.json()
    if not isinstance(found, list):
        raise ValueError(f"{LABEL} sent something that isn't a list of models")
    return [m for m in found if isinstance(m, dict)]


async def _detail(client: httpx.AsyncClient, repo: str, revision: str, token: str) -> dict:
    where = f"{API}/{repo}" + (f"/revision/{quote(revision, safe='')}" if revision else "")
    response = await client.get(where, params=httpx.QueryParams(
                                    [("blobs", "true"),
                                     *(("expand[]", f) for f in (*_FIELDS, "private"))]),
                                headers={"Authorization": f"Bearer {token}"} if token else {})
    response.raise_for_status()
    found = response.json()
    if not isinstance(found, dict) or not _REPO.match(str(found.get("id") or "")):
        raise ValueError(f"{LABEL} sent something that isn't a model")
    return found


def remembered(catalog: Optional[dict]) -> dict:
    """What earlier reads found, by SHA-256 — unless the checker has changed its
    mind since about what loads."""
    kept = (catalog or {}).get("headers") or {}
    return dict(kept.get("files") or {}) if kept.get("version") == VERDICTS_VERSION else {}


def remember(catalog: dict, headers: dict) -> dict:
    known = {**remembered(catalog), **headers}
    return {**catalog, "headers": {"version": VERDICTS_VERSION, "files": known}}


async def _header(client: httpx.AsyncClient, url: str, sha: str, token: str,
                  headers: dict) -> Optional[dict]:
    """What the file at `url` is, read off its first few hundred kB. None when it
    is gated and the token (if any) doesn't open it."""
    if sha and sha in headers:
        return headers[sha]
    first = await _range(client, url, 0, HEADER_READ - 1, token)
    if first is None:
        return None
    size = struct.unpack("<Q", first[:8])[0] if len(first) >= 8 else 0
    header: Any = {}
    if 0 < size <= HEADER_MAX:
        blob = first[8:8 + size]
        if len(blob) < size:
            blob += await _range(client, url, 8 + len(blob), 8 + size - 1, token) or b""
        try:
            header = json.loads(blob)
        except ValueError:
            header = {}
    header = header if isinstance(header, dict) else {}
    verdict: Verdict = judge_header(header)
    known = {"architecture": verdict.architecture, "status": verdict.status,
             "note": verdict.note, "precision": _precision(header)}
    if sha:
        headers[sha] = known
    return known


def _precision(header: dict) -> str:
    """The precision most of the weights are in."""
    kinds = Counter(spec.get("dtype") for key, spec in header.items()
                    if key != "__metadata__" and isinstance(spec, dict)
                    and len(spec.get("shape") or ()) > 1)
    return _DTYPES.get(str(kinds.most_common(1)[0][0]), "") if kinds else ""


async def _range(client: httpx.AsyncClient, url: str, start: int, end: int,
                 token: str) -> Optional[bytes]:
    """Bytes `start` to `end` of a file, following the redirect to where it is
    kept. Never more than was asked for: a host that ignores the range would
    send all 7 GB. None when it is refused."""
    for _hop in range(5):
        headers = {"Range": f"bytes={start}-{end}"}
        if token and ORIGIN.takes_key((urlsplit(url).hostname or "").lower()):
            headers["Authorization"] = f"Bearer {token}"
        async with client.stream("GET", url, headers=headers) as response:
            if response.status_code in (301, 302, 303, 307, 308):
                try:
                    url = validate_https_url(urljoin(url, response.headers.get("location", "")))
                except Refused as exc:
                    raise ValueError(str(exc)) from exc
                continue
            if response.status_code in (401, 403):
                return None
            response.raise_for_status()
            if response.status_code != 206:
                raise ValueError(f"{LABEL} wouldn't send part of the file")
            got = b""
            async for chunk in response.aiter_bytes():
                got += chunk
                if len(got) > end - start:
                    break
            return got[:end - start + 1]
    raise ValueError(f"{LABEL} redirected too many times")


async def _previews(client: httpx.AsyncClient, repo: dict) -> list[dict]:
    """The first few pictures a model's page has: its example outputs, then the
    images beside its files, then the ones in its text."""
    base = f"{SITE}/{repo['id']}/resolve/{quote(str(repo.get('sha') or 'main'))}/"
    card = repo.get("cardData") if isinstance(repo.get("cardData"), dict) else {}
    widget = (card or {}).get("widget")
    found = [(w.get("output") or {}).get("url") for w in widget
             if isinstance(w, dict) and isinstance(w.get("output"), dict)] \
        if isinstance(widget, list) else []
    found += [quote(s["rfilename"]) for s in repo.get("siblings") or []
              if str(s.get("rfilename") or "").lower().endswith(_IMAGE)
              and (s.get("size") or 0) <= PREVIEW_MAX_BYTES]
    images = _addresses(found, base)
    if not images:
        try:
            text = await client.get(f"{SITE}/{repo['id']}/raw/"
                                    f"{quote(str(repo.get('sha') or 'main'))}/README.md")
            if text.status_code == 200:
                images = _addresses((a or b for a, b in _README_IMAGE.findall(text.text)), base)
        except httpx.HTTPError:
            pass
    return [{"url": url, "nsfw_level": None, "unrated": True} for url in images]


def _addresses(found: Iterable[Any], base: str) -> list[str]:
    """Picture addresses on Hugging Face's own hosts. A card's text can point
    anywhere, and the page would have your browser fetch it."""
    out: list[str] = []
    for raw in found:
        if not isinstance(raw, str) or len(out) == PREVIEWS_PER_KIND:
            continue
        try:
            url = validate_https_url(urljoin(base, raw.strip().replace(" ", "%20"))
                                     .replace("/blob/", "/resolve/"))
        except (Refused, ValueError):
            continue
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if (host == "huggingface.co" or host.endswith((".huggingface.co", ".hf.co"))) \
                and parts.path.lower().endswith(_IMAGE) and url not in out:
            out.append(url)
    return out


# --- downloads -------------------------------------------------------------------------------

def _refusal(response: httpx.Response) -> str:
    """Why a file was refused. Hugging Face says which of the three it is in a header."""
    code = response.headers.get("x-error-code", "")
    if code == "GatedRepo" and response.status_code == 403:
        return ("this model is gated and your token hasn't been let in yet: open its page while "
                "signed in, accept its terms, then try again")
    if code == "GatedRepo":
        return ("this model is gated: accept its terms on its page, then save a Hugging Face "
                "token here and try again")
    return ("Hugging Face refused the download: the model may be private or gone, or the token "
            "may be wrong")


ORIGIN = Origin(HUGGINGFACE, LABEL, SITE + "/",
                takes_key=lambda host: host == "huggingface.co", refusal=_refusal)
