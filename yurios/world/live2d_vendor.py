"""The Live2D room's third-party half: the runtime and the default rig (SPEC §6.6).

The Live2D client lives under web/live2d/, but the Cubism Core runtime and the
rigs are third-party, two pieces proprietary-but-free-to-use, so they are never
committed: they are *fetched* into web/live2d/vendor/ (exactly how AIRI keeps
them in a .cache). Two callers, one implementation:

  - the host, when a Live2D room opens on a house that has never fetched them
    (`ensure_default`, single-flighted by `Fetcher`, behind
    `POST /api/live2d/runtime` in world/host/bodies.py) — the runtime and Hiyori
    only, so an opened room is never a blank stage;
  - `python scripts/fetch_live2d.py` (`main`), which also takes a local Hiyori
    zip or AIRI checkout and adds the alternative sample rigs:

    python scripts/fetch_live2d.py                 # runtime + every rig
    python scripts/fetch_live2d.py --model-zip path/to/hiyori_free_zh.zip

What lands in web/live2d/vendor/:
  live2dcubismcore.min.js   Live2D Cubism Core — PROPRIETARY, free under the
                            Live2D Proprietary Software License for businesses
                            under ¥10M JPY annual revenue; larger orgs need a
                            Cubism SDK Release License. (live2d.com)
  pixi.min.js               PixiJS v6 — MIT
  cubism4.min.js            pixi-live2d-display, Cubism 4 build — MIT
  hiyori/runtime/…          Hiyori Free — a Live2D sample model. Free for
                            individuals and small businesses under Live2D's
                            "Free Material" license; illustration by Kani Biimu,
                            model by Live2D. (live2d.com/en/learn/sample)

The runtime is pinned to reviewed SHA-256s; the rigs are data, checked by
`_preflight_archive` before a byte of them is written. If a download fails
(offline, CDN moved), the room still runs voice-only and its stage says why.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath
from typing import Any

from yurios import paths
from yurios.desktop.avatar_models import MODELS

def vendor_dir() -> Path:
    """Where fetched rigs and runtime scripts go, always served at /live2d/vendor/.

    Fetched at runtime, so they belong to her data folder rather than the program
    (SPEC §45): `<data>/live2d/vendor`. A checkout that is its own installation
    keeps the folder it always had, `web/live2d/vendor` beside the page, so an
    existing checkout doesn't fetch 46 MB again. `MODELS` paths are relative to
    the folder above this one, so its last component stays `vendor`.
    """
    root = paths.install_root()
    if root == paths.PROGRAM_DIR:
        return paths.PROGRAM_DIR / "web" / "live2d" / "vendor"
    return root / "live2d" / "vendor"


VENDOR = vendor_dir()

# PixiJS v6 is required by pixi-live2d-display (it targets Pixi v6, not v7+).
# Use the Cubism-4-ONLY build (cubism4.min.js): the combined index.min.js bundle
# also demands the old Cubism 2 runtime (live2d.min.js) and throws at load without
# it, leaving PIXI.live2d.Live2DModel undefined. Hiyori is a Cubism 4 (.moc3) model,
# so cubism4.min.js needs only live2dcubismcore.min.js, which we fetch below.
JS = {
    "pixi.min.js": "https://cdnjs.cloudflare.com/ajax/libs/pixi.js/6.5.10/browser/pixi.min.js",
    "cubism4.min.js": "https://cdn.jsdelivr.net/npm/pixi-live2d-display@0.4.0/dist/cubism4.min.js",
    "live2dcubismcore.min.js": "https://cubism.live2d.com/sdk-web/cubismcore/live2dcubismcore.min.js",
}

# Reviewed HTTPS bytes, 2026-11-10. Fail closed if a CDN changes the runtime.
JS_SHA256 = {
    "pixi.min.js": "403f2f2ee8145fa17f60c5c89403056efe2680e5096ec2762036486914ed19c5",
    "cubism4.min.js": "af1267e6d52759b245766c578d905bfa025b532d5c3cc727c370957c4409e21b",
    "live2dcubismcore.min.js": "25ae938cb4fe282ce189b357bcc97e603d1e1f7ec78bf04150d401c23cdc792f",
}

# Optional local AIRI checkout as a model source (pass via --airi).
DEFAULT_AIRI: Path | None = None
AIRI_HIYORI_ZIP = "packages/stage-ui/src/assets/live2d/models/hiyori_free_zh.zip"

# AIRI also vendors the Cubism SDK for Web, whose Samples/Resources ship several
# free sample rigs. We copy them in as *alternative* bodies (pick one with
# AVATAR_MODEL in .env, → desktop/avatar_models.py). Each is a directory of a
# .moc3 + textures + motions; we mirror it to web/vendor/<key>/runtime/. These
# are Live2D sample material (free to use; see live2d.com/en/learn/sample), kept
# out of git like everything else in web/live2d/vendor/ (B2 §8.2). key → SDK sample folder:
AIRI_SDK_SAMPLES = "apps/stage-web/.cache/assets/js/CubismSdkForWeb-5-r.3/Samples/Resources"
SAMPLE_MODELS = {
    "haru": "Haru",
    "mao": "Mao",
    "mark": "Mark",
    "natori": "Natori",
    "rice": "Rice",
    "wanko": "Wanko",
}

# The prettier, modern female rigs. These aren't in the SDK's Samples/Resources —
# they live in Live2D's "Sample Data" collection (live2d.com/en/learn/sample), and
# we pull each straight from Live2D's CDN so no local checkout is needed. Same
# Free Material license as Hiyori (commercial OK under ¥10M JPY annual revenue).
# Note the moc3 versions: Miara is v3 (Cubism 4) and renders on our pinned
# pixi-live2d-display; Kei (v5) and Ren (v6) are Cubism 5 and rely on the current
# live2dcubismcore.min.js we fetch above — newer than the display lib's era, so
# they may need a Core/lib bump on some setups. key → (CDN zip stem, model3.json).
CDN_BASE = "https://cubism.live2d.com/sample-data/bin/{stem}/{stem}_en.zip"
CDN_SAMPLES = {
    "miara": ("miara", "miara_pro_t03.model3.json"),
    "kei":   ("kei",   "kei_basic_free.model3.json"),
    "ren":   ("ren",   "ren.model3.json"),
}

HIYORI_MODEL3 = "hiyori_free_t08.model3.json"
# Hiyori is in the same Sample Data collection: this one zip carries both
# hiyori_pro/ and hiyori_free/, and HIYORI_MODEL3 is the anchor that picks the
# free rig out of it (checked 2026-12-14: ~46 MB, most of it the .cmo3 sources,
# which `_preflight_archive` leaves behind). It is what a room fetches by itself.
HIYORI_CDN = CDN_BASE.format(stem="hiyori")

# Verified HTTPS SHA-256 digests for Live2D Sample Data ZIPs (2026-12-15).
# Fail closed if the CDN archive changes unexpectedly (MED-12).
CDN_SAMPLE_SHA256 = {
    "hiyori": "1e4254d561f2a151562aa67036d78e17e4ffee08869b8ce10ab6052a05e2b3a4",
    "miara":  "021f44d062d7cc1cbe6ac13e25ef7e1b981db187b8b5c4af521f2cba3613d9a4",
    "kei":    "5b615a94b64808aac218ea4f4b7d5058e9af11345ca707d68da1e7369a37f71b",
    "ren":    "fd4c8a363178669721a71e57b32959d0f1da660ed1c16f08f88ba13c966388dc",
}

# Only static Live2D runtime assets may be extracted into the same-origin web
# root under web/live2d/vendor/<model>/runtime/ (MED-12).
ALLOWED_LIVE2D_EXTENSIONS = frozenset({
    ".moc3", ".json", ".png", ".jpg", ".jpeg", ".webp",
    ".wav", ".mp3", ".ogg", ".bin",
})

# Downloads and archives are untrusted input. These limits are deliberately well
# above the current runtime and sample sizes, but low enough to bound a bad CDN or
# a deceptively small ZIP before it fills the installation disk.
DOWNLOAD_CHUNK_SIZE = 64 * 1024
MAX_JS_BYTES = 16 * 1024 * 1024
MAX_ARCHIVE_BYTES = 256 * 1024 * 1024
MAX_ARCHIVE_MEMBERS = 4096
MAX_MEMBER_BYTES = 128 * 1024 * 1024
MAX_EXTRACTED_BYTES = 512 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200


def _content_length(response: Any) -> int | None:
    value = response.headers.get("Content-Length")
    if value is None:
        return None
    try:
        length = int(value)
    except (TypeError, ValueError) as exc:
        raise RuntimeError(f"invalid Content-Length: {value!r}") from exc
    if length < 0:
        raise RuntimeError(f"invalid Content-Length: {value!r}")
    return length


def _download(url: str, directory: Path, max_bytes: int, timeout: int) -> Path:
    """Stream *url* to a temporary file in *directory*, bounded by metadata and bytes."""
    directory.mkdir(parents=True, exist_ok=True)
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    temp_path: Path | None = None
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            declared = _content_length(response)
            if declared is not None and declared > max_bytes:
                raise RuntimeError(
                    f"download is {declared} bytes; limit is {max_bytes} bytes"
                )
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=".live2d-download-", dir=directory, delete=False
            ) as target:
                temp_path = Path(target.name)
                received = 0
                while chunk := response.read(
                    min(DOWNLOAD_CHUNK_SIZE, max_bytes - received + 1)
                ):
                    received += len(chunk)
                    if received > max_bytes:
                        raise RuntimeError(f"download exceeds {max_bytes} byte limit")
                    target.write(chunk)
            if declared is not None and received != declared:
                raise RuntimeError(
                    f"incomplete download: expected {declared} bytes, received {received}"
                )
        return temp_path
    except Exception:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
        raise


def _download_atomic(url: str, dest: Path, max_bytes: int, timeout: int,
                     expected_sha256: str | None = None) -> None:
    temp_path = _download(url, dest.parent, max_bytes, timeout)
    try:
        if expected_sha256 and hashlib.sha256(temp_path.read_bytes()).hexdigest() != expected_sha256:
            raise RuntimeError("download SHA-256 does not match the reviewed runtime")
        os.replace(temp_path, dest)
    finally:
        temp_path.unlink(missing_ok=True)


def _safe_member_path(info: zipfile.ZipInfo) -> tuple[str, ...]:
    name = info.filename
    if not name or "\x00" in name or "\\" in name:
        raise RuntimeError(f"unsafe ZIP member path: {name!r}")
    path = PurePosixPath(name)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise RuntimeError(f"unsafe ZIP member path: {name!r}")
    parts = tuple(part for part in path.parts if part not in ("", "."))
    if not parts or any(":" in part for part in parts):
        raise RuntimeError(f"unsafe ZIP member path: {name!r}")
    return parts


def _member_is_dir(info: zipfile.ZipInfo) -> bool:
    mode = (info.external_attr >> 16) & 0xFFFF
    kind = stat.S_IFMT(mode)
    if kind not in (0, stat.S_IFREG, stat.S_IFDIR):
        raise RuntimeError(f"ZIP member is a symlink or special file: {info.filename!r}")
    is_dir = info.is_dir() or kind == stat.S_IFDIR
    if is_dir and kind == stat.S_IFREG:
        raise RuntimeError(f"ZIP member has conflicting file type: {info.filename!r}")
    if not is_dir and kind == stat.S_IFDIR:
        raise RuntimeError(f"ZIP member has conflicting file type: {info.filename!r}")
    return is_dir


def _preflight_archive(
    archive: zipfile.ZipFile, expected_anchor: str
) -> list[tuple[zipfile.ZipInfo, tuple[str, ...]]]:
    infos = archive.infolist()
    if len(infos) > MAX_ARCHIVE_MEMBERS:
        raise RuntimeError(
            f"ZIP has {len(infos)} members; limit is {MAX_ARCHIVE_MEMBERS}"
        )

    seen: dict[str, tuple[str, ...]] = {}
    spellings: dict[str, tuple[str, ...]] = {}
    files: set[str] = set()
    directories: set[str] = set()
    checked: list[tuple[zipfile.ZipInfo, tuple[str, ...], bool]] = []
    total = 0
    for info in infos:
        parts = _safe_member_path(info)
        folded = "/".join(parts).casefold()
        for size in range(1, len(parts) + 1):
            spelling = parts[:size]
            spelling_key = "/".join(spelling).casefold()
            previous_spelling = spellings.get(spelling_key)
            if previous_spelling is not None and previous_spelling != spelling:
                raise RuntimeError(
                    f"case-colliding ZIP paths: {'/'.join(previous_spelling)!r} "
                    f"and {'/'.join(spelling)!r}"
                )
            spellings[spelling_key] = spelling
        previous = seen.get(folded)
        if previous is not None:
            if previous == parts:
                raise RuntimeError(f"duplicate ZIP member: {info.filename!r}")
            raise RuntimeError(
                f"case-colliding ZIP members: {'/'.join(previous)!r} and {info.filename!r}"
            )
        seen[folded] = parts

        is_dir = _member_is_dir(info)
        parent_keys = ["/".join(parts[:i]).casefold() for i in range(1, len(parts))]
        if any(parent in files for parent in parent_keys):
            raise RuntimeError(f"ZIP file/directory collision at {info.filename!r}")
        if is_dir:
            if folded in files:
                raise RuntimeError(f"ZIP file/directory collision at {info.filename!r}")
            directories.add(folded)
        else:
            if folded in directories:
                raise RuntimeError(f"ZIP file/directory collision at {info.filename!r}")
            files.add(folded)
            directories.update(parent_keys)
            if info.file_size > MAX_MEMBER_BYTES:
                raise RuntimeError(
                    f"ZIP member {info.filename!r} is {info.file_size} bytes; "
                    f"limit is {MAX_MEMBER_BYTES}"
                )
            total += info.file_size
            if total > MAX_EXTRACTED_BYTES:
                raise RuntimeError(
                    f"ZIP expands beyond {MAX_EXTRACTED_BYTES} byte aggregate limit"
                )
            ratio = info.file_size / max(info.compress_size, 1)
            if ratio > MAX_COMPRESSION_RATIO:
                raise RuntimeError(
                    f"ZIP member {info.filename!r} has compression ratio {ratio:.1f}; "
                    f"limit is {MAX_COMPRESSION_RATIO}"
                )
        checked.append((info, parts, is_dir))

    anchors = [
        parts
        for _info, parts, is_dir in checked
        if not is_dir and len(parts) >= 2
        and parts[-2] == "runtime" and parts[-1] == expected_anchor
    ]
    if len(anchors) != 1:
        raise RuntimeError(
            f"expected exactly one runtime/{expected_anchor} anchor in ZIP; "
            f"found {len(anchors)}"
        )
    prefix = anchors[0][:-1]
    selected = [
        (info, parts[len(prefix):])
        for info, parts, is_dir in checked
        if not is_dir and len(parts) > len(prefix) and parts[:len(prefix)] == prefix
    ]
    if not selected:
        raise RuntimeError(f"no files under selected runtime/{expected_anchor} anchor")
    for info, rel_parts in selected:
        suffix = Path(rel_parts[-1]).suffix.lower()
        if suffix not in ALLOWED_LIVE2D_EXTENSIONS:
            raise RuntimeError(
                f"disallowed file type in Live2D archive: {info.filename!r} "
                f"(allowed: {', '.join(sorted(ALLOWED_LIVE2D_EXTENSIONS))})"
            )
    return selected


def _atomic_replace_tree(staged: Path, dest: Path, work: Path) -> None:
    previous = work / "previous"
    had_previous = dest.exists() or dest.is_symlink()
    if had_previous:
        os.replace(dest, previous)
    try:
        os.replace(staged, dest)
    except Exception:
        if had_previous:
            os.replace(previous, dest)
        raise


def _install_archive(zip_path: Path, dest: Path, expected_anchor: str) -> int:
    if zip_path.stat().st_size > MAX_ARCHIVE_BYTES:
        raise RuntimeError(
            f"ZIP is {zip_path.stat().st_size} bytes; limit is {MAX_ARCHIVE_BYTES}"
        )
    dest.parent.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f".{dest.name}-install-", dir=dest.parent))
    try:
        staged = work / "new"
        runtime = staged / "runtime"
        with zipfile.ZipFile(zip_path) as archive:
            selected = _preflight_archive(archive, expected_anchor)
            written_total = 0
            for info, relative_parts in selected:
                out = runtime.joinpath(*relative_parts)
                out.parent.mkdir(parents=True, exist_ok=True)
                written = 0
                with archive.open(info) as source, out.open("xb") as target:
                    while chunk := source.read(DOWNLOAD_CHUNK_SIZE):
                        written += len(chunk)
                        written_total += len(chunk)
                        if written > MAX_MEMBER_BYTES or written_total > MAX_EXTRACTED_BYTES:
                            raise RuntimeError("ZIP exceeded extraction limits while streaming")
                        target.write(chunk)
                if written != info.file_size:
                    raise RuntimeError(
                        f"ZIP member {info.filename!r} size changed during extraction"
                    )
        _atomic_replace_tree(staged, dest, work)
        return len(selected)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def fetch_js() -> None:
    VENDOR.mkdir(parents=True, exist_ok=True)
    for name, url in JS.items():
        dest = VENDOR / name
        try:
            print(f"↓ {name}  ({url})")
            _download_atomic(url, dest, MAX_JS_BYTES, timeout=30,
                             expected_sha256=JS_SHA256[name])
        except Exception as e:
            print(f"  ! failed: {e} — the app will run voice-only until this exists",
                  file=sys.stderr)


def install_model(zip_path: Path) -> None:
    """Extract hiyori_free_zh/runtime/* → web/vendor/hiyori/runtime/*."""
    dest = VENDOR / "hiyori"
    count = _install_archive(zip_path, dest, HIYORI_MODEL3)
    print(f"✓ Hiyori installed → {dest}/runtime "
          f"({count} files) — model3: {HIYORI_MODEL3}")


def install_samples(airi: Path) -> None:
    """Mirror the Cubism SDK sample rigs → web/vendor/<key>/runtime/ (alt bodies)."""
    src_root = airi / AIRI_SDK_SAMPLES
    if not src_root.exists():
        print(f"  · no Cubism SDK samples at {src_root} — skipping alt models "
              f"(only Hiyori will be installed).", file=sys.stderr)
        return
    for key, folder in SAMPLE_MODELS.items():
        src = src_root / folder
        if not src.is_dir():
            print(f"  · sample {folder!r} missing — skipping.", file=sys.stderr)
            continue
        dest = VENDOR / key
        dest.parent.mkdir(parents=True, exist_ok=True)
        work = Path(tempfile.mkdtemp(prefix=f".{key}-install-", dir=dest.parent))
        try:
            staged = work / "new"
            shutil.copytree(src, staged / "runtime")
            _atomic_replace_tree(staged, dest, work)
        finally:
            shutil.rmtree(work, ignore_errors=True)
        print(f"✓ {folder} installed → {dest}/runtime  (AVATAR_MODEL={key})")


def _verify_archive_sha256(path: Path, expected_sha256: str) -> None:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(DOWNLOAD_CHUNK_SIZE):
            hasher.update(chunk)
    actual = hasher.hexdigest()
    if actual != expected_sha256.lower():
        raise RuntimeError(
            f"SHA-256 mismatch for Live2D archive: expected {expected_sha256}, got {actual}"
        )


def install_cdn_samples() -> None:
    """Download the modern female rigs from Live2D's Sample Data CDN → vendor/<key>."""
    for key, (stem, model3) in CDN_SAMPLES.items():
        url = CDN_BASE.format(stem=stem)
        try:
            print(f"↓ {key}  ({url})")
            archive_path = _download(url, VENDOR, MAX_ARCHIVE_BYTES, timeout=60)
            try:
                expected = CDN_SAMPLE_SHA256.get(key)
                if expected:
                    _verify_archive_sha256(archive_path, expected)
                count = _install_archive(archive_path, VENDOR / key, model3)
            finally:
                archive_path.unlink(missing_ok=True)
            print(f"✓ {key} installed → {VENDOR / key}/runtime  ({count} files, "
                  f"AVATAR_MODEL={key})")
        except Exception as e:
            print(f"  ! {key} failed: {e} — skipping (other rigs still install)",
                  file=sys.stderr)


def _fetch_hiyori(vendor: Path, timeout: int) -> int:
    """Hiyori from Live2D's Sample Data CDN → vendor/hiyori/runtime; files installed."""
    archive_path = _download(HIYORI_CDN, vendor, MAX_ARCHIVE_BYTES, timeout=timeout)
    try:
        expected = CDN_SAMPLE_SHA256.get("hiyori")
        if expected:
            _verify_archive_sha256(archive_path, expected)
        return _install_archive(archive_path, vendor / "hiyori", HIYORI_MODEL3)
    finally:
        archive_path.unlink(missing_ok=True)


def install_model_from_cdn() -> None:
    """Hiyori when no local zip was named: the same download a room makes."""
    try:
        print(f"↓ hiyori  ({HIYORI_CDN})")
        count = _fetch_hiyori(VENDOR, timeout=60)
        print(f"✓ Hiyori installed → {VENDOR / 'hiyori'}/runtime "
              f"({count} files) — model3: {HIYORI_MODEL3}")
    except Exception as e:
        print(f"  ! hiyori failed: {e} — the room will try again when it opens",
              file=sys.stderr)


def resolve_zip(args: argparse.Namespace) -> Path | None:
    """A local Hiyori zip to install from, if one was named or AIRI has one; else the CDN."""
    if args.model_zip:
        return Path(args.model_zip)
    cand = Path(args.airi) / AIRI_HIYORI_ZIP
    return cand if cand.exists() else None


# ---- the host's side: the default body, fetched the first time a room needs it ----

# The rig a room falls back to (avatar_models.DEFAULT), by the key `missing` names it.
DEFAULT_RIG = "hiyori"
# A partial download or half-built rig this old was left by a fetch that died; younger,
# it may be the CLI's, still running beside the host.
LEFTOVER_AGE_S = 600.0


def missing_runtime(vendor: Path | None = None) -> list[str]:
    """The runtime scripts `vendor` lacks, by file name — what the page cannot run without."""
    vendor = vendor or VENDOR
    return [name for name in JS if not (vendor / name).is_file()]


def missing(vendor: Path | None = None) -> list[str]:
    """What the default body lacks: the missing runtime scripts, then `hiyori` if her rig is."""
    vendor = vendor or VENDOR
    gaps = missing_runtime(vendor)
    # MODELS paths are relative to web/live2d/, the vendor folder's parent
    if not (vendor.parent / MODELS[DEFAULT_RIG]).is_file():
        gaps.append(DEFAULT_RIG)
    return gaps


def clear_leftovers(vendor: Path, *, older_than_s: float = LEFTOVER_AGE_S) -> None:
    """Drop what a fetch killed mid-way left in `vendor`: a partial download, a half-built rig."""
    cutoff = time.time() - older_than_s
    for path in [*vendor.glob(".live2d-download-*"), *vendor.glob(".*-install-*")]:
        try:
            if path.lstat().st_mtime > cutoff:
                continue
            if path.is_dir() and not path.is_symlink():
                shutil.rmtree(path, ignore_errors=True)
            else:
                path.unlink(missing_ok=True)
        except OSError:
            pass


def ensure_default(vendor: Path | None = None, *, timeout: int = 60) -> list[str]:
    """Fetch whatever of the default body `vendor` lacks; what was fetched, by name.

    Blocking network and disk work — call it off the loop (`Fetcher` does). Raises
    `RuntimeError` naming the piece that failed. A piece fetched before it stays,
    so the next call fetches only what is still missing.
    """
    vendor = vendor or VENDOR
    gaps = missing(vendor)
    if not gaps:
        return []
    try:
        vendor.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise RuntimeError(f"can't write {vendor}: {exc.strerror or exc}") from exc
    clear_leftovers(vendor)
    for name in gaps:
        try:
            if name == DEFAULT_RIG:
                _fetch_hiyori(vendor, timeout)
            else:
                _download_atomic(JS[name], vendor / name, MAX_JS_BYTES, timeout=30,
                                 expected_sha256=JS_SHA256[name])
        except Exception as exc:
            raise RuntimeError(f"{name}: {exc}") from exc
    return gaps


class Fetcher:
    """`ensure_default` for a whole house: one fetch at a time, which every room that
    asks while it runs waits on, and which a room closing mid-fetch does not stop.

    The work runs on a daemon thread rather than the loop's executor, so a house
    going down is not held open by a 46 MB download; what a fetch killed that way
    leaves behind, `clear_leftovers` sweeps up on the next one.
    """

    def __init__(self, vendor: Path) -> None:
        self.vendor = vendor
        self._pending: asyncio.Future[list[str]] | None = None

    async def ensure(self) -> list[str]:
        """What this call's fetch brought in — `[]` when nothing was missing.

        Raises what `ensure_default` raised; the next call tries again."""
        if self._pending is None or self._pending.done():
            if not missing(self.vendor):        # four stats: no thread for the common case
                return []
            self._pending = self._start()
        return await asyncio.shield(self._pending)

    def _start(self) -> asyncio.Future[list[str]]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future[list[str]] = loop.create_future()
        # a fetch every waiter gave up on still settles: mark its error as seen
        future.add_done_callback(lambda f: f.cancelled() or f.exception())
        vendor = self.vendor

        def settle(result: list[str], error: Exception | None) -> None:
            if future.done():
                return
            if error is not None:
                future.set_exception(error)
            else:
                future.set_result(result)

        def run() -> None:
            result: list[str] = []
            error: Exception | None = None
            try:
                result = ensure_default(vendor)
            except Exception as exc:            # noqa: BLE001 — every waiter is told
                error = exc
            try:
                loop.call_soon_threadsafe(settle, result, error)
            except RuntimeError:
                pass                            # the loop closed first: the house went down

        threading.Thread(target=run, name="live2d-fetch", daemon=True).start()
        return future


def main() -> None:
    ap = argparse.ArgumentParser(description="Fetch the Live2D avatar assets.")
    ap.add_argument("--airi", default="",
                    help="path to a local AIRI checkout that ships the Hiyori sample")
    ap.add_argument("--model-zip", help="explicit path to a hiyori_free_zh.zip "
                                        "(default: Live2D's Sample Data CDN)")
    ap.add_argument("--skip-js", action="store_true", help="only (re)install the model")
    ap.add_argument("--skip-samples", action="store_true",
                    help="install only Hiyori, not the Cubism SDK sample rigs")
    ap.add_argument("--skip-cdn-samples", action="store_true",
                    help="don't download the modern female rigs (miara/kei/ren)")
    args = ap.parse_args()

    if not args.skip_js:
        fetch_js()
    zip_path = resolve_zip(args)
    if zip_path is not None:
        install_model(zip_path)
    else:
        install_model_from_cdn()
    if not args.skip_samples and args.airi:
        install_samples(Path(args.airi))
    if not args.skip_cdn_samples:
        install_cdn_samples()
    print("\nDone. `python -m yurios.world` → open /live2d/ in a browser, or float her:\n"
          "`python -m yurios.world --window --body live2d`.\n"
          "Switch rigs with AVATAR_MODEL in .env (hiyori | miara | kei | ren | "
          "haru | mao | mark | natori | rice | wanko).\n"
          "Prettier female rigs: miara (safest), kei, ren — see avatar_models.py.\n"
          "Licenses: Cubism Core is Live2D-proprietary (free under ¥10M JPY revenue); "
          "Hiyori is a Live2D Free-Material sample. Neither is committed to git (B2 §8.2).")
