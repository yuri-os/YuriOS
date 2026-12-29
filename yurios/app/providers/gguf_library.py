"""Local GGUF downloads, their ownership and opt-in reuse (SPEC §45.2).

The resolution record says which weights belong to a choice. It does not
authorize deleting a path. Check the cache layout independently, and issue
a new selection ID whenever the file, links or record change.
"""
from __future__ import annotations

import json
import math
import os
import re
import stat
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from yurios import paths
from yurios.app import vaultgit
from yurios.app.providers import gguf, gguf_room
from yurios.models import YURICORE_QUANTS, YURICORE_REPO, yuricore_model


class Changed(ValueError):
    """The choice on the page is no longer safe or possible."""


@dataclass(frozen=True)
class Entry:
    cache: Path
    repo: str
    quant: str
    path: Path
    size: int
    shared: bool
    id: str
    refused: bool

    @property
    def model(self) -> str:
        return gguf.join_model(self.repo, self.quant)

    @property
    def key(self) -> str:
        return f"{self.repo} :: {self.quant}"

    def matches(self, repo: str, quant: str) -> bool:
        if self.repo.casefold() != repo.casefold():
            return False
        if self.quant.casefold() == quant.casefold():
            return True
        # One pick can name the file explicitly and another just its quant.
        return bool(gguf._matching([self.quant], quant) or gguf._matching([quant], self.quant))


def _read(cache: Path) -> dict:
    store = cache / gguf._STORE_NAME
    if gguf._linked(store):
        raise Changed("The download record is linked. Manage this cache outside YuriOS.")
    try:
        info = store.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8 * 1024 * 1024:
            raise Changed("Unrecognized model download record.")
        data = json.loads(store.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (ValueError, RecursionError) as exc:
        raise Changed("Could not read the model download record.") from exc
    if not isinstance(data, dict) or not all(isinstance(data.get(k, {}), dict)
                                             for k in ("resolved", "probed", "refused")):
        raise Changed("Unrecognized model download record.")
    return data


def _entries(cache: Path, data: dict, *, refused: bool = False) -> list[Entry]:
    result = []
    for key, raw in data.get("refused" if refused else "resolved", {}).items():
        repo, _, quant = key.partition(" :: ")
        if (not gguf._REPO_ID.fullmatch(repo) or "--" in repo or ".." in repo
                or not re.fullmatch(r"[\w.+-]+", quant) or not isinstance(raw, str)):
            continue
        path = Path(raw)
        if not path.is_relative_to(cache) or ".." in path.parts or "\0" in raw:
            continue
        try:
            if any(gguf._linked(parent) for parent in reversed(path.parents) if parent != cache
                   and parent.is_relative_to(cache)) or gguf._linked(path):
                continue
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        token = gguf.selection_id(key, path, info, refused=refused)
        result.append(Entry(cache, repo, quant, path, info.st_size, info.st_nlink > 1, token, refused))
    return result


def _cache(root: Path, cfg) -> Path:
    return (root / gguf.cache_directory(cfg)).resolve()


def _owned(root: Path, cfg) -> bool:
    cache = root / gguf.cache_directory(cfg)
    return cache == root / "models" and not gguf._linked(cache)


def _sources(root: Path) -> dict[Path, str]:
    """Only conventional YuriOS roots and the checkout named by our launcher.
    A private YURIOS_ROOT remains isolated. Never search the home directory."""
    app = paths.platform_data_dir()
    root = root.resolve()
    if root not in (app.resolve(), paths.PROGRAM_DIR):
        return {}
    home = Path.home()
    sources = {app: "installed app", home / "YuriOS": "Git checkout",
               home / "git/YuriOS": "Git checkout", home / "source/repos/YuriOS": "Git checkout"}
    command = home / ".local/bin/yurios"
    if command.is_symlink():
        try:
            target = command.resolve(strict=True)
            if target.parts[-3:] == (".venv", "bin", "yurios"):
                sources[target.parents[2]] = "Git checkout"
        except (OSError, RuntimeError):
            pass
    # The Hub records canonical paths. Resolve home aliases only after
    # rejecting a linked installation, and never resolve a linked cache.
    result = {}
    for folder, label in sources.items():
        try:
            if gguf._linked(folder) or (folder != app and not (folder / "pyproject.toml").is_file()):
                continue
            canonical = folder.resolve()
            if canonical != root:
                result[canonical / "models"] = label
        except (OSError, RuntimeError):
            continue
    return result


@dataclass(frozen=True)
class Layout:
    snapshot: Path | None = None
    blob: Path | None = None
    shared_store: bool = False


def _target(link: Path) -> Path:
    return Path(os.path.abspath(link.parent / os.readlink(link)))


def _layout(item: Entry) -> Layout | None:
    """Accept one matching snapshot file, its repo blob and optional Xet
    payload. Never unlink directories, other revisions or arbitrary links."""
    cache, path = item.cache, item.path
    if path.parent == cache and re.fullmatch(r"yurios-[0-9a-f]{32}\.gguf", path.name):
        return Layout()
    repo = cache / ("models--" + item.repo.replace("/", "--"))
    snapshots, blobs = repo / "snapshots", repo / "blobs"
    if any(gguf._linked(p) for p in (repo, snapshots, blobs)):
        return None
    matches = []
    # Restrict mutations to single-file, top-level weights. Nested trees and
    # multiple references need a full cache manager to decide ownership.
    for revision in snapshots.iterdir():
        if revision.name == ".DS_Store":
            continue
        if gguf._linked(revision) or not revision.is_dir():
            return None
        for file in revision.iterdir():
            if file.is_symlink():
                blob = _target(file)
                if blob.parent != blobs or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", blob.name):
                    return None
                payload = _target(blob) if blob.is_symlink() else blob
            elif gguf._linked(file) or not file.is_file():
                return None
            else:
                payload, blob = file, None
            if payload == path:
                matches.append((file, blob))
    if len(matches) != 1:
        return None
    file, blob = matches[0]
    if not gguf._matching(gguf._weights([file.name]), item.quant):
        return None
    if blob is None or blob == path:
        return Layout(file, blob)
    from huggingface_hub.utils import _shared_blobs as hub
    if (not hub.is_shared_blobs_dir(cache / "blobs")
            or hub.shared_blob_target(blob, cache) != path
            or hub.expected_shared_blob_freed_size(path, blob_paths_to_delete={blob},
                                                    cache_dir=cache) != item.size):
        return None
    return Layout(file, blob, True)


def _compatible(item: Entry) -> bool:
    # The filename of a shared payload is an Xet identifier, not a checksum.
    for q in YURICORE_QUANTS:
        if item.matches(YURICORE_REPO, q.quant):
            return item.size == q.size
    return item.size >= 1024 * 1024


def yuricore_space(cfg) -> dict:
    """Local estimate for both buttons, without resolving a repo or starting a transfer.

    What an interrupted download left behind counts as free: the next one removes
    it before it needs the room. A refused copy is on disk and no use, so it
    still needs a whole download."""
    cache = gguf.cache_directory(cfg)
    try:
        free, _ = gguf_room.free_space(cache)
        free += gguf.abandoned_bytes(cfg, YURICORE_REPO)
    except (OSError, ValueError):
        free = None
    recorded, refused = _on_disk(cache)
    needed = {}
    for q in YURICORE_QUANTS:
        model = yuricore_model(q.quant)
        cached = model in recorded
        if not cached and model not in refused:
            # The Hub can already have the complete file without a YuriOS record.
            try:
                from huggingface_hub import try_to_load_from_cache

                path = try_to_load_from_cache(YURICORE_REPO, q.file, cache_dir=str(cache))
                cached = isinstance(path, str) and Path(path).stat().st_size == q.size
            except (ImportError, OSError, ValueError):
                pass
        needed[model] = 0 if cached else q.size + gguf_room.HEADROOM
    return {"free_bytes": free, "required_bytes": needed}


def _on_disk(cache: Path) -> tuple[set[str], set[str]]:
    """The models recorded as usable here, and the ones refused with no usable copy."""
    try:
        base = cache.resolve()
        data = _read(base)
        usable = {e.model for e in _entries(base, data) if _compatible(e)}
        return usable, {e.model for e in _entries(base, data, refused=True)} - usable
    except (OSError, ValueError, RuntimeError):
        return set(), set()


def check_yuricore_space(model: str, cfg) -> None:
    """Refuse a known shortfall before changing settings. A later fetch checks again.

    Choosing a refused copy again starts no transfer: it is refused again, with
    the way to replace it, and that download measures the room it finds."""
    if model not in {yuricore_model(q.quant) for q in YURICORE_QUANTS}:
        return
    fetch = gguf.fetch_for(model, cfg)
    if fetch is not None and fetch.active:
        return
    if model in _on_disk(gguf.cache_directory(cfg))[1]:
        return
    space = yuricore_space(cfg)
    free = space["free_bytes"]
    needed = space["required_bytes"][model]
    if free is not None and needed > free:
        raise Changed(f"Free up {math.ceil((needed - free) / 1e7) / 100:.2f} GB on the model "
                      "drive, then choose this model again. Your settings are unchanged.")


def offers(root: Path, cfg) -> list[dict]:
    """Lightweight local discovery. The full header audit runs on acceptance."""
    if not _owned(root, cfg):
        return []
    result: dict[str, dict] = {}
    here = _cache(root, cfg)
    try:
        device = (here if here.exists() else root).stat().st_dev
    except OSError:
        return []
    for cache, label in {here: "this installation", **_sources(root)}.items():
        try:
            if gguf._linked(cache) or cache.stat().st_dev != device:
                continue
            for item in _entries(cache, _read(cache)):
                if item.model in result or not _compatible(item):
                    continue
                if cache != here and _layout(item) is None:
                    continue
                result[item.model] = {"model": item.model, "bytes": item.size, "id": item.id,
                                      "source": label, "local": cache == here}
        except (OSError, ValueError, ImportError):
            continue
    return list(result.values())


def _current(cache: Path, token: str, *, include_refused: bool = False) -> Entry:
    data = _read(cache)
    entries = _entries(cache, data)
    if include_refused:
        entries.extend(_entries(cache, data, refused=True))
    for item in entries:
        if item.id == token:
            return item
    raise Changed("This file changed. Refresh the list and choose again.")


def _save(cache: Path, data: dict) -> None:
    vaultgit.atomic_write(cache / gguf._STORE_NAME, json.dumps(data, indent=1) + "\n")


def _active(item: Entry) -> bool:
    return any(f.active and item.matches(f.repo, f.quant) for f in gguf.fetches())


def reuse(root: Path, cfg, model: str, token: str) -> None:
    """Register a second name, never a dependency on the source installation.
    Failure must not save the model choice or fall through to a download."""
    if not _owned(root, cfg):
        raise Changed("Reuse needs this installation's own models folder.")
    here = _cache(root, cfg)
    for cache in (here, *_sources(root)):
        if gguf._linked(cache):
            continue
        try:
            item = _current(cache, token)
        except (OSError, Changed):
            continue
        if item.model != model or not _compatible(item):
            break
        if cache != here and _layout(item) is None:
            break
        if _active(item):
            raise Changed("A download or check is in progress. Wait for it to finish.")
        if cache == here:
            previous = gguf.fetch_for(model, cfg)
            if (previous and previous.state == gguf.FAILED
                    and not previous.retryable
                    and not (previous.refused or previous.discarded)):
                raise Changed("This file failed to load. Restart YuriOS or choose another model.")
            gguf._check_download(item.path, here / gguf._STORE_NAME, item.key)
            _current(cache, token)
            gguf.reused(model, cfg)
            return
        here.mkdir(mode=paths.PRIVATE_DIR_MODE, exist_ok=True)
        if gguf._linked(here):
            raise Changed("The destination changed. Refresh and choose again.")
        dest = here / f"yurios-{uuid.uuid4().hex}.gguf"
        _current(cache, token)
        os.link(item.path, dest, follow_symlinks=False)
        try:
            # Audit the name we actually keep. Never lock the sidecar during
            # a potentially slow header check.
            if gguf._linked(dest) or not dest.samefile(item.path):
                raise Changed("The original model changed. Refresh and try again.")
            gguf._validate_gguf_file(dest)
            with vaultgit.file_lock(here / gguf._STORE_NAME):
                data = _read(here)
                if (_active(item) or gguf._linked(here) or gguf._linked(dest)
                        or not dest.samefile(item.path)
                        or any(e.key == item.key for e in _entries(here, data))):
                    raise Changed("The destination changed. Refresh and choose again.")
                data.setdefault("resolved", {})[item.key] = str(dest)
                _save(here, data)
        except Exception:
            dest.unlink(missing_ok=True)
            raise
        gguf.reused(model, cfg)
        return
    raise Changed("The local model is no longer available. Refresh or choose a download.")


@contextmanager
def _hub_lock(item: Entry, layout: Layout):
    """Use the download's own lock before breaking its snapshot link."""
    if layout.blob is None:
        yield
        return
    from huggingface_hub.utils import WeakFileLock
    locks = item.cache / ".locks" / layout.blob.parent.parent.name
    lock = locks / f"{layout.blob.name}.lock"
    if any(gguf._linked(p) for p in (locks.parent, locks, lock)):
        raise Changed("The cache lock is linked. No files were removed.")
    locks.mkdir(parents=True, exist_ok=True)
    with WeakFileLock(lock, timeout=0.1):
        yield


def _selected(item: Entry, configurations) -> tuple[list[str], set[tuple[str, str]]]:
    """Who names this model and which repo/quant pairs they actually request."""
    uses = []
    choices = set()
    for name, cfg in configurations:
        for role, model in (("chat", cfg.chat_model), ("utility", cfg.utility_model)):
            if model.startswith("gguf/"):
                repo = gguf._repo_for(model, cfg)
            elif model.startswith("lm_studio/") and cfg.gguf_fallback:
                repo = gguf.fallback_repo(model, cfg)
                role += " fallback"
            else:
                continue
            quant = gguf._quant_for(model, cfg)
            if item.matches(repo, quant):
                uses.append(f"{name} · {role}")
                choices.add((repo, quant))
    return list(dict.fromkeys(uses)), choices


def _busy(item: Entry) -> list[str]:
    uses = []
    if _active(item):
        uses.append("Download or model check in progress")
    # A parked model will need its file again. Never wait for a long preflight.
    if not gguf._models_lock.acquire(blocking=False):
        uses.append("Model loading in progress")
    else:
        try:
            if any(key[0] == item.path for key in (*gguf._registry, *gguf._models)):
                uses.append("Loaded this session")
        finally:
            gguf._models_lock.release()
    return uses


def _blocked(item: Entry, owned: bool, data: dict, uses: list[str]) -> str:
    if not owned:
        return "Custom or linked cache. Manage this file where you store it."
    if uses:
        return "Switch models and restart YuriOS before removing this file."
    if sum(list(data.get(group, {}).values()).count(str(item.path))
           for group in ("resolved", "refused")) != 1:
        return "Several model choices share this file."
    try:
        if _layout(item) is not None:
            return ""
    except (ImportError, OSError, ValueError):
        pass
    return "Shared or unrecognized cache entry. YuriOS will leave it in place."


def inventory(root: Path, cfg, configurations) -> dict:
    cache = _cache(root, cfg)
    data = _read(cache)
    owned = _owned(root, cfg)
    files = []
    for item in _entries(cache, data) + _entries(cache, data, refused=True):
        # Being chosen protects a usable file. A refused one is no use to whoever
        # chose it, and discarding it is how they get a better copy.
        selected, _ = _selected(item, configurations)
        busy = _busy(item)
        files.append({"id": item.id, "model": item.model, "bytes": item.size,
                      "uses": selected + busy, "shared": item.shared, "refused": item.refused,
                      "blocked": _blocked(item, owned, data,
                                          busy if item.refused else selected + busy)})
    return {"cache": str(cache), "files": files,
            "available": [o for o in offers(root, cfg) if not o["local"]]}


def remove(root: Path, cfg, token: str, configurations, *, retry: gguf.Fetch | None = None) -> dict:
    if not _owned(root, cfg):
        raise Changed("Only files in this installation's own cache can be removed.")
    cache = _cache(root, cfg)
    store = cache / gguf._STORE_NAME
    item = _current(cache, token, include_refused=True)
    if retry is not None and (not item.refused or retry.discard_id != token
                              or retry.repo != item.repo or retry.quant != item.quant):
        raise Changed("Check the latest download before replacing this file.")
    layout = _layout(item)
    if layout is None:
        raise Changed("This cache entry is shared or has changed. No files were removed.")
    with _hub_lock(item, layout), vaultgit.file_lock(store):
        data = _read(cache)
        if retry is not None and gguf.fetch_for(retry.model, cfg) is not retry:
            raise Changed("This download changed. Refresh and check the latest message.")
        if item.refused:
            # Even a hand-edited refusal record must never authorize removal
            # of a usable model, particularly the currently selected one.
            try:
                gguf._validate_gguf_file(item.path)
            except gguf.BadGGUF:
                pass
            else:
                raise Changed("The file now passes its check. Leave it in place and restart YuriOS.")
        if (_current(cache, token, include_refused=True) != item or not _owned(root, cfg)
                or _layout(item) != layout):
            raise Changed("The file changed. Refresh and try again.")
        try:
            selected, choices = _selected(item, configurations())
        except (OSError, ValueError, RuntimeError):
            if not item.refused:
                raise
            selected = ["Unknown"]           # never a silent download, whoever it was for
            choices = {(item.repo, item.quant)}
        reason = _blocked(item, True, data, _busy(item) + ([] if item.refused else selected))
        if reason:
            raise Changed(reason)
        # Remove only this exact choice. A future download needs a fresh
        # preflight even if the Hub gives it the same path.
        records = data["refused" if item.refused else "resolved"]
        del records[item.key]
        for key in list(data.get("probed", {})):
            if key.startswith("[" + json.dumps(str(item.path)) + ","):
                del data["probed"][key]
        _save(cache, data)
        try:
            if layout.snapshot is None:
                item.path.unlink()
            else:
                layout.snapshot.unlink()
                if layout.blob is not None:
                    layout.blob.unlink()
                if layout.shared_store:
                    from huggingface_hub.utils import _shared_blobs as hub
                    hub.sweep_shared_blob(item.path, cache_dir=cache)
        except OSError:
            if item.path.is_file():
                records[item.key] = str(item.path)
                _save(cache, data)
            raise
    # A replacement inherits the live listeners. Plain removal retires the
    # previous status only for this installation's cache. If someone is still on
    # the model, what takes its place says so and waits for a click (SPEC §2.4).
    if retry is None:
        told = []
        directory = str(gguf.cache_directory(cfg))
        with gguf._fetches_lock:
            for key, fetch in list(gguf._fetches.items()):
                if (key[2] == directory and not fetch.active
                        and item.matches(fetch.repo, fetch.quant)
                        and (not item.refused or fetch.refused)):
                    if item.refused and (selected or fetch.waiting()):
                        gone = gguf.discarded(fetch.model, fetch.repo, fetch.quant, fetch)
                        gguf._fetches[key] = gone
                        told.append(gone)
                    else:
                        del gguf._fetches[key]
            # Offline characters and LM Studio fallbacks may never have
            # created a fetch in this process. Guard their actual lookup keys.
            if item.refused:
                for repo, quant in choices:
                    key = (repo, quant, directory)
                    if key not in gguf._fetches:
                        gguf._fetches[key] = gguf.discarded(gguf.join_model(repo, quant), repo, quant)
        for fetch in told:
            for board in fetch.waiting():
                fetch.listen(board)
    return {"removed": item.model, "shared": item.shared or item.path.exists()}
