"""House settings' Checkpoints page: Civitai, for her local camera (SPEC §11.5).

`forge/civitai.py` knows Civitai and the three checkpoint families; this is the
page's side of it — where the key and the folder come from, and the routes:

- `GET  /api/house/checkpoints` — the cached catalog, what is in the folder
  (each file's verdict), the downloads in flight, and which file her camera is
  set to. Never fetches: a catalog that is missing or a day old says so, and
  the page asks for a refresh, so opening the page is never fourteen API calls.
- `POST /api/house/checkpoints/refresh` — list Civitai again and cache it,
  keeping what earlier searches found.
- `POST /api/house/checkpoints/search` — ask Civitai for what the cached lists
  don't carry, and fold the answer into the cache.
- `PUT  /api/house/civitai-key` — `CIVITAI_API_KEY` into `.env` (null removes it).
- `GET  /api/house/checkpoints/downloads` — progress, which the page polls while
  something is downloading. A poll and not the `EventHub`: the hub is a
  character's, a download belongs to the house, and the boot panel set the
  precedent for a house page with no stream of its own (world/boot.py).
- `POST /api/house/checkpoints/downloads` — fetch one file of a listed version:
  the recommended one, or another of its variants by name. The file, size and
  address come from the cached catalog, never from the request.
- `DELETE /api/house/checkpoints/downloads/{file}` — stop one and drop its
  partial file.
- `POST /api/house/checkpoints/use` — check one file's header and point
  `SELFIE_LOCAL_MODEL` at it, and `SELFIE_BACKEND` at `diffusers` (which routes
  by header) when it named something that can't render it. `{"file": null}`
  stops using the one it is set to, and leaves the file alone.
- `DELETE /api/house/checkpoints/files/{file}` — delete one from the folder,
  finished or partial. Not the one her camera is set to.

The key and the folder are read from `.env` on every call, like the other house
files (house.py `_configured`), so a key saved here works at once and the page
never has to wait for a restart to download. Owner-or-loopback throughout: these
write `.env`, spend a stranger's bandwidth and fill a disk.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request

from yurios import envfile
from yurios.characters.registry import atomic_write_json
from yurios.forge import civitai, prompts, ratings
from yurios.forge.character import REGISTER_PATH
from yurios.forge.backends.sniff import verify_local_checkpoint
from yurios.security import json_object

from .hosting import CharacterHost
from .house import _configured, _env_path, _require_local, _resolve

DEFAULT_FOLDER = "models/checkpoints"
CATALOG_FILE = civitai.CATALOG_FILE
LOCAL_BACKENDS = ("diffusers", "krea2", "anima")


def _same_file(path: Path, setting: str) -> bool:
    """Whether a model setting names `path`: by the file itself, so a link or a
    different case on a disk that ignores it is still the same checkpoint."""
    if not setting:
        return False
    named = _resolve(setting)
    try:
        return path.samefile(named)
    except OSError:
        return path == named


def register(app: FastAPI, host: CharacterHost, require) -> None:  # noqa: ARG001
    base = host.base
    store = civitai.CatalogStore(Path(base.data_dir) / CATALOG_FILE)
    downloads = civitai.Downloads()
    app.state.checkpoint_downloads = downloads
    refreshing = asyncio.Lock()

    def api_key() -> str:
        return _configured("CIVITAI_API_KEY", getattr(base, "civitai_api_key", ""))

    def current() -> str:
        return _configured("SELFIE_LOCAL_MODEL", getattr(base, "selfie_local_model", ""))

    def folder() -> Path:
        raw = _configured("SELFIE_CHECKPOINT_DIR", getattr(base, "selfie_checkpoint_dir", ""))
        if raw:
            return _resolve(raw)
        model = current()
        return _resolve(model).parent if model else _resolve(DEFAULT_FOLDER)

    def catalog_view(catalog: dict | None) -> dict | None:
        if catalog is None:
            return None
        age = time.time() - float(catalog.get("fetched_at") or 0)
        return {**catalog, "stale": age > civitai.CATALOG_TTL_S
                or catalog.get("schema") != civitai.CATALOG_SCHEMA}

    @app.get("/api/house/checkpoints")
    async def checkpoints(request: Request):
        _require_local(request)
        where = folder()
        model = current()
        local = await asyncio.to_thread(civitai.scan_folder, where)
        running = str(getattr(base, "selfie_local_model", "") or "")
        return {
            "key_configured": bool(api_key()),
            "folder": str(where),
            "current": {"path": model, "file": Path(model).name if model else "",
                        "in_folder": bool(model) and _resolve(model).parent == where,
                        "pending": model != running},
            "hosted_model": _configured("SELFIE_MODEL", getattr(base, "selfie_model", "")),
            "backend": _configured("SELFIE_BACKEND", getattr(base, "selfie_backend", "off")),
            "catalog": catalog_view(await asyncio.to_thread(store.load)),
            "local": local,
            "free_bytes": await asyncio.to_thread(civitai.free_space, where),
            "downloads": downloads.snapshot(),
            "families": [*(f.label for f in civitai.FAMILIES), civitai.OTHER_FAMILY],
        }

    def rating_profile(model: str, update: dict | None = None) -> dict:
        # Keys are opaque: a hosted id may include slashes. They never name a path.
        if (not isinstance(model, str) or len(model) > 512 or not model.isprintable()
                or model.strip() != model):
            raise HTTPException(422, "Use a model id, filename or empty string for house defaults.")
        path = Path(base.data_dir) / ratings.FILE
        try:
            data = ratings.load(path)
            if update is not None:
                scope = data.setdefault("models", {}) if model else data
                if update["ratings"] is None:
                    scope.pop(model or "default", None)
                else:
                    scope[model or "default"] = ratings.Vocabulary(
                        ratings.rules(update["ratings"])).public()["ratings"]
            result = ratings.resolve(data, model)
            inherited = ratings.resolve(data, "") if model else ratings.Vocabulary()
            if update is not None:
                atomic_write_json(path, data)
            return {**result.public(), "model": model,
                    "inherited": inherited.public()["ratings"]}
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        except OSError as exc:
            raise HTTPException(500, f"Could not access selfie ratings: {exc}") from exc

    @app.get("/api/house/selfie-ratings")
    async def get_ratings(request: Request, model: str = ""):
        _require_local(request)
        return await asyncio.to_thread(rating_profile, model)

    @app.put("/api/house/selfie-ratings")
    async def put_ratings(request: Request):
        _require_local(request)
        body = await json_object(request)
        if not isinstance(body, dict) or set(body) != {"model", "ratings"}:
            raise HTTPException(422, "Supply both model and ratings.")
        async with app.state.prompt_writes:
            return await asyncio.to_thread(rating_profile, body["model"], body)

    def model_prompts(path: Path, edits: dict | None = None) -> dict:
        if not path.is_file():
            raise HTTPException(404, "Checkpoint is no longer in the folder.")
        verdict = verify_local_checkpoint(path)
        if not verdict.usable:
            raise HTTPException(422, verdict.note)
        file, arch = path.name, verdict.architecture
        house = Path(base.data_dir) / prompts.HOUSE_FILE
        sources = prompts.PromptSources(register=REGISTER_PATH, house=house,
                                        catalog=store.path)
        try:
            profile = prompts.load(house)
            if edits is not None:
                fields = {"quality_positive", "base_negative"}
                if set(edits) != fields or not all(isinstance(v, str) for v in edits.values()):
                    raise ValueError("Send both quality_positive and base_negative as text.")
                parsed = prompts.parse({"models": {file: edits}})
                cell = profile.models.setdefault(file, {})
                for key in fields:
                    cell.pop(key, None)
                cell.update(parsed.models.get(file, {}))
                if not cell:
                    del profile.models[file]
                prompts.write(house, profile)
        except (OSError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from exc
        # Show what clearing each override inherits, including the house's
        # architecture and all-model choices. Other model fields stay intact.
        overrides = profile.models.pop(file, {})
        shipped = sources.layers()[0]
        inherited = prompts.resolve([shipped, ("house", profile)], arch, file)
        return {"file": file, "architecture": arch,
                "fields": {key: {"override": overrides.get(key, ""),
                                 "inherited": inherited[key]["value"]}
                           for key in ("quality_positive", "base_negative")}}

    async def checkpoint_prompts(request: Request, file: str, edits: dict | None = None):
        _require_local(request)
        name = civitai.safe_name(file)
        if not name:
            raise HTTPException(422, "Name a checkpoint in the local folder.")
        async with app.state.prompt_writes:
            return await asyncio.to_thread(model_prompts, folder() / name, edits)

    @app.get("/api/house/checkpoints/prompts/{file}")
    async def get_prompts(file: str, request: Request):
        return await checkpoint_prompts(request, file)

    @app.put("/api/house/checkpoints/prompts/{file}")
    async def put_prompts(file: str, request: Request):
        _require_local(request)
        return await checkpoint_prompts(request, file, await json_object(request))

    @app.post("/api/house/checkpoints/refresh")
    async def refresh(request: Request):
        _require_local(request)
        async with refreshing:                  # a second press waits for the first
            try:
                catalog = await civitai.fetch_catalog(api_key())
            except civitai.CatalogError as exc:
                raise HTTPException(502, str(exc)) from exc
            catalog = civitai.carry_searches(await asyncio.to_thread(store.load), catalog)
            await asyncio.to_thread(store.save, catalog)
        return catalog_view(catalog)

    @app.post("/api/house/checkpoints/search")
    async def search(request: Request):
        _require_local(request)
        payload = await json_object(request)
        query = civitai.normalize_query(payload.get("query"))
        if len(query) < civitai.QUERY_MIN:
            raise HTTPException(422, "type at least two letters to search Civitai")
        try:
            found = await civitai.search(query, api_key())
        except civitai.CatalogError as exc:
            raise HTTPException(502, str(exc)) from exc
        async with refreshing:                  # one writer of the cache at a time
            catalog, added = civitai.merge_search(await asyncio.to_thread(store.load),
                                                  found, query)
            await asyncio.to_thread(store.save, catalog)
        return {"query": query, "found": len(found), "added": added,
                "catalog": catalog_view(catalog)}

    @app.put("/api/house/civitai-key")
    async def save_key(request: Request):
        _require_local(request)
        payload = await json_object(request)
        if "key" not in payload:
            raise HTTPException(422, "send key: your Civitai API key, or null to remove it")
        key = payload["key"]
        if key is not None:
            key = str(key).strip()
            if not key or any(c.isspace() for c in key):
                raise HTTPException(422, "paste the key on its own, with no spaces")
        try:
            envfile.apply(base, {"CIVITAI_API_KEY": key}, path=_env_path())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"key_configured": bool(api_key())}

    @app.get("/api/house/checkpoints/downloads")
    async def progress(request: Request):
        _require_local(request)
        return {"downloads": downloads.snapshot()}

    @app.post("/api/house/checkpoints/downloads")
    async def download(request: Request):
        _require_local(request)
        payload = await json_object(request)
        try:
            version_id = int(payload.get("version_id") or "")
        except (TypeError, ValueError):
            raise HTTPException(422, "version_id must be a Civitai model version id") from None
        catalog = await asyncio.to_thread(store.load) or {}
        card = next((m for m in catalog.get("models", [])
                     if m.get("version_id") == version_id), None)
        if card is None:
            raise HTTPException(404, "that version is not in the cached list — refresh it")
        variants = civitai.variants_of(card)
        want = payload.get("file") or variants[0]["file"]
        variant = next((v for v in variants if v["file"] == want), None)
        if variant is None:
            raise HTTPException(404, f"{want} is not one of that version's files")
        if not variant.get("loads"):
            raise HTTPException(422, "this build can't load that file yet")
        key = api_key()
        if not key:
            raise HTTPException(409, "add your Civitai API key first")
        fetch = {**card, "file": variant["file"], "size_bytes": variant["size_bytes"],
                 "download_url": variant["download_url"]}
        try:
            job = downloads.start(fetch, folder(), key)
        except FileExistsError:
            raise HTTPException(409, f"{card['file']} is already in the folder") from None
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return job.as_dict()

    @app.delete("/api/house/checkpoints/downloads/{file}")
    async def cancel(file: str, request: Request):
        _require_local(request)
        if not downloads.cancel(file):
            raise HTTPException(404, f"{file} isn't downloading")
        return {"cancelled": file}

    @app.delete("/api/house/checkpoints/files/{file}")
    async def delete(file: str, request: Request):
        _require_local(request)
        name = civitai.safe_name(file)
        if not name:
            raise HTTPException(422, "name a .safetensors file in the checkpoint folder")
        where = folder()
        if await asyncio.to_thread(_same_file, where / name, current()):
            raise HTTPException(409, f"her camera is set to {name}: choose another "
                                     f"checkpoint or stop using this one first")
        # What she booted with, when that isn't what is saved: she reads it
        # until the restart, so her pictures fail until then.
        running = await asyncio.to_thread(
            _same_file, where / name, str(getattr(base, "selfie_local_model", "") or ""))
        try:
            freed = await asyncio.to_thread(downloads.delete, name, where)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except FileNotFoundError:
            raise HTTPException(404, f"{name} is not in {where}") from None
        except OSError as exc:
            raise HTTPException(409, f"couldn't delete {name}: {exc.strerror or exc}") from exc
        return {"deleted": name, "freed_bytes": freed, "restart_required": running}

    def stop_using() -> dict:
        updates = {"SELFIE_LOCAL_MODEL": ""}
        # A blank folder setting means "beside the model", so clearing the model
        # would move the folder and hide every other file in it: name it first.
        if not _configured("SELFIE_CHECKPOINT_DIR", getattr(base, "selfie_checkpoint_dir", "")):
            updates["SELFIE_CHECKPOINT_DIR"] = str(folder())
        try:
            written, _ = envfile.apply(base, updates, path=_env_path())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"file": None, "path": "", "written": written, "verdict": None,
                "restart_required": True}

    @app.post("/api/house/checkpoints/use")
    async def use(request: Request):
        _require_local(request)
        payload = await json_object(request)
        if "file" in payload and payload["file"] is None:
            return stop_using()
        name = civitai.safe_name(payload.get("file", ""))
        if not name:
            raise HTTPException(422, "name a .safetensors file in the checkpoint folder")
        path = folder() / name
        if not path.is_file():
            raise HTTPException(404, f"{name} is not in {path.parent}")
        verdict = await asyncio.to_thread(verify_local_checkpoint, path)
        if not verdict.usable:
            raise HTTPException(422, f"{name}: {verdict.note}")
        updates = {"SELFIE_LOCAL_MODEL": str(path)}
        backend = _configured("SELFIE_BACKEND", getattr(base, "selfie_backend", "off"))
        named = {"sdxl": "diffusers"}.get(verdict.architecture, verdict.architecture)
        if backend not in LOCAL_BACKENDS or (backend != "diffusers" and backend != named):
            updates["SELFIE_BACKEND"] = "diffusers"   # routes by the file's header
        try:
            written, _ = envfile.apply(base, updates, path=_env_path())
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return {"file": name, "path": str(path), "written": written,
                "verdict": {"architecture": verdict.architecture,
                            "status": verdict.status, "note": verdict.note},
                "restart_required": True}
