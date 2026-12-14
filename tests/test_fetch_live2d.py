from __future__ import annotations

import io
import stat
import warnings
import zipfile
from pathlib import Path
from types import SimpleNamespace

import pytest

from yurios.world import live2d_vendor as fetch


ANCHOR = fetch.HIYORI_MODEL3


class Response:
    def __init__(self, body: bytes, content_length: str | None = None):
        self._body = io.BytesIO(body)
        self.headers = {}
        if content_length is not None:
            self.headers["Content-Length"] = content_length
        self.read_sizes: list[int] = []

    def read(self, size: int = -1) -> bytes:
        self.read_sizes.append(size)
        return self._body.read(size)

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return None


def make_zip(
    path: Path,
    entries: list[tuple[str | zipfile.ZipInfo, bytes]],
    compression: int = zipfile.ZIP_STORED,
) -> Path:
    with zipfile.ZipFile(path, "w", compression=compression) as archive:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            for name, body in entries:
                archive.writestr(name, body)
    return path


def valid_entries(prefix: str = "package/runtime") -> list[tuple[str, bytes]]:
    return [
        (f"{prefix}/{ANCHOR}", b'{"Version": 3}'),
        (f"{prefix}/textures/texture_00.png", b"texture"),
    ]


def special_info(name: str, kind: int) -> zipfile.ZipInfo:
    info = zipfile.ZipInfo(name)
    info.create_system = 3
    info.external_attr = (kind | 0o755) << 16
    return info


def test_download_rejects_large_content_length_before_reading(tmp_path, monkeypatch):
    response = Response(b"not read", content_length="100")
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *_a, **_kw: response)

    with pytest.raises(RuntimeError, match="limit"):
        fetch._download("https://example.test/file", tmp_path, 10, 30)

    assert response.read_sizes == []
    assert list(tmp_path.iterdir()) == []


def test_download_stream_limit_preserves_atomic_destination(tmp_path, monkeypatch):
    response = Response(b"0123456789ABCDEF")
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *_a, **_kw: response)
    dest = tmp_path / "runtime.js"
    dest.write_bytes(b"prior")

    with pytest.raises(RuntimeError, match="exceeds"):
        fetch._download_atomic("https://example.test/file", dest, 8, 30)

    assert dest.read_bytes() == b"prior"
    assert response.read_sizes == [9]
    assert not list(tmp_path.glob(".live2d-download-*"))


def test_download_rejects_truncated_declared_body(tmp_path, monkeypatch):
    response = Response(b"short", content_length="10")
    monkeypatch.setattr(fetch.urllib.request, "urlopen", lambda *_a, **_kw: response)

    with pytest.raises(RuntimeError, match="incomplete"):
        fetch._download("https://example.test/file", tmp_path, 20, 30)

    assert not list(tmp_path.iterdir())


def test_install_selects_only_runtime_with_expected_anchor(tmp_path, monkeypatch):
    monkeypatch.setattr(fetch, "VENDOR", tmp_path / "vendor")
    archive = make_zip(
        tmp_path / "model.zip",
        valid_entries("right/runtime")
        + [
            ("wrong/runtime/not-the-model.model3.json", b"wrong"),
            ("wrong/runtime/unrelated.bin", b"unrelated"),
            ("right/readme.txt", b"outside"),
        ],
    )

    fetch.install_model(archive)

    runtime = fetch.VENDOR / "hiyori" / "runtime"
    assert (runtime / ANCHOR).read_bytes() == b'{"Version": 3}'
    assert (runtime / "textures" / "texture_00.png").read_bytes() == b"texture"
    assert not (runtime / "unrelated.bin").exists()
    assert not (fetch.VENDOR / "hiyori" / "readme.txt").exists()


def test_extraction_streams_members_instead_of_using_zipfile_read(tmp_path, monkeypatch):
    archive = make_zip(tmp_path / "model.zip", valid_entries())
    dest = tmp_path / "vendor" / "hiyori"

    def buffered_read_is_forbidden(*_args, **_kwargs):
        raise AssertionError("ZipFile.read buffered a complete member")

    monkeypatch.setattr(zipfile.ZipFile, "read", buffered_read_is_forbidden)
    assert fetch._install_archive(archive, dest, ANCHOR) == 2
    assert (dest / "runtime" / ANCHOR).exists()


@pytest.mark.parametrize(
    "unsafe_name",
    [
        "../escape",
        "/absolute/escape",
        "package/runtime/../../escape",
        "package\\runtime\\escape",
        "C:/escape",
        "package/runtime/file:stream",
    ],
)
def test_zip_slip_paths_are_rejected(tmp_path, unsafe_name):
    archive = make_zip(
        tmp_path / "model.zip", valid_entries() + [(unsafe_name, b"bad")]
    )

    with pytest.raises(RuntimeError, match="unsafe ZIP member path"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)

    assert not (tmp_path / "install").exists()
    assert not (tmp_path.parent / "escape").exists()


@pytest.mark.parametrize("kind", [stat.S_IFLNK, stat.S_IFIFO, stat.S_IFCHR])
def test_symlinks_and_special_files_are_rejected(tmp_path, kind):
    archive = make_zip(
        tmp_path / "model.zip",
        valid_entries() + [(special_info("package/runtime/device", kind), b"target")],
    )

    with pytest.raises(RuntimeError, match="symlink or special"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_duplicate_members_are_rejected(tmp_path):
    entries = valid_entries() + [(f"package/runtime/{ANCHOR}", b"second")]
    archive = make_zip(tmp_path / "model.zip", entries)

    with pytest.raises(RuntimeError, match="duplicate ZIP member"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


@pytest.mark.parametrize(
    "extra, message",
    [
        ([('PACKAGE/runtime/other.bin', b'x')], "case-colliding"),
        ([('package/runtime/textures', b'file')], "file/directory collision"),
    ],
)
def test_portable_path_collisions_are_rejected(tmp_path, extra, message):
    archive = make_zip(tmp_path / "model.zip", valid_entries() + extra)

    with pytest.raises(RuntimeError, match=message):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_member_count_is_bounded(tmp_path, monkeypatch):
    archive = make_zip(tmp_path / "model.zip", valid_entries())
    monkeypatch.setattr(fetch, "MAX_ARCHIVE_MEMBERS", 1)

    with pytest.raises(RuntimeError, match="members; limit"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_each_member_size_is_bounded(tmp_path, monkeypatch):
    archive = make_zip(tmp_path / "model.zip", valid_entries())
    monkeypatch.setattr(fetch, "MAX_MEMBER_BYTES", 4)

    with pytest.raises(RuntimeError, match="member.*limit"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_aggregate_expansion_is_bounded(tmp_path, monkeypatch):
    archive = make_zip(tmp_path / "model.zip", valid_entries())
    monkeypatch.setattr(fetch, "MAX_MEMBER_BYTES", 100)
    monkeypatch.setattr(fetch, "MAX_EXTRACTED_BYTES", 20)

    with pytest.raises(RuntimeError, match="aggregate limit"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_compression_ratio_is_bounded(tmp_path, monkeypatch):
    archive = make_zip(
        tmp_path / "model.zip",
        valid_entries() + [("package/runtime/bomb.bin", b"A" * 10_000)],
        compression=zipfile.ZIP_DEFLATED,
    )
    monkeypatch.setattr(fetch, "MAX_COMPRESSION_RATIO", 10)

    with pytest.raises(RuntimeError, match="compression ratio"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_ambiguous_expected_anchors_are_rejected(tmp_path):
    archive = make_zip(
        tmp_path / "model.zip",
        valid_entries("first/runtime") + valid_entries("second/runtime"),
    )

    with pytest.raises(RuntimeError, match="exactly one.*found 2"):
        fetch._install_archive(archive, tmp_path / "install", ANCHOR)


def test_failed_install_preserves_previous_tree(tmp_path):
    dest = tmp_path / "vendor" / "hiyori"
    dest.mkdir(parents=True)
    (dest / "prior.txt").write_bytes(b"keep me")
    archive = make_zip(
        tmp_path / "bad.zip", valid_entries() + [("../escape", b"bad")]
    )

    with pytest.raises(RuntimeError):
        fetch._install_archive(archive, dest, ANCHOR)

    assert (dest / "prior.txt").read_bytes() == b"keep me"
    assert not list(dest.parent.glob(".hiyori-install-*"))


def test_successful_install_atomically_replaces_previous_tree(tmp_path):
    dest = tmp_path / "vendor" / "hiyori"
    dest.mkdir(parents=True)
    (dest / "stale.txt").write_bytes(b"remove me")
    archive = make_zip(tmp_path / "good.zip", valid_entries())

    fetch._install_archive(archive, dest, ANCHOR)

    assert not (dest / "stale.txt").exists()
    assert (dest / "runtime" / ANCHOR).exists()
    assert not list(dest.parent.glob(".hiyori-install-*"))


def test_runtime_digest_mismatch_preserves_previous_file(tmp_path, monkeypatch):
    import hashlib
    destination = tmp_path / "pixi.min.js"
    destination.write_bytes(b"reviewed runtime")
    monkeypatch.setattr(fetch.urllib.request, "urlopen",
                        lambda *_a, **_k: Response(b"changed upstream runtime"))
    with pytest.raises(RuntimeError, match="SHA-256"):
        fetch._download_atomic("https://example.test/runtime", destination, 1024, 30,
                               hashlib.sha256(b"reviewed runtime").hexdigest())
    assert destination.read_bytes() == b"reviewed runtime"
    assert list(tmp_path.iterdir()) == [destination]


def test_browser_and_downloader_pin_the_same_runtime_bytes():
    import base64
    html = (Path(__file__).parents[1] / "web/live2d/index.html").read_text()
    for name, digest in fetch.JS_SHA256.items():
        sri = "sha256-" + base64.b64encode(bytes.fromhex(digest)).decode()
        assert f'src="vendor/{name}" integrity="{sri}"' in html


# ---- the host's side: a room that opens on a house without her body (SPEC §6.6) ----

def runtime_bytes(name: str) -> bytes:
    return f"// {name}".encode()


@pytest.fixture
def cdn(tmp_path, monkeypatch):
    """Live2D's CDN and the runtime's, served from memory: what each URL returns,
    and every URL asked for, in order."""
    import hashlib
    served: dict[str, bytes] = {url: runtime_bytes(name) for name, url in fetch.JS.items()}
    monkeypatch.setattr(fetch, "JS_SHA256", {
        name: hashlib.sha256(runtime_bytes(name)).hexdigest() for name in fetch.JS})
    hiyori_bytes = make_zip(
        tmp_path / "hiyori_en.zip",
        # the real zip's shape: the pro rig beside the free one the anchor picks
        [("hiyori_pro/runtime/hiyori_pro_t11.model3.json", b"pro")]
        + valid_entries("hiyori_free/runtime"),
    ).read_bytes()
    served[fetch.HIYORI_CDN] = hiyori_bytes
    monkeypatch.setattr(fetch, "CDN_SAMPLE_SHA256", {
        **fetch.CDN_SAMPLE_SHA256,
        "hiyori": hashlib.sha256(hiyori_bytes).hexdigest(),
    })
    asked: list[str] = []

    def urlopen(request, timeout=None):  # noqa: ARG001
        asked.append(request.full_url)
        if request.full_url not in served:
            raise OSError(f"nothing at {request.full_url}")
        body = served[request.full_url]
        return Response(body, content_length=str(len(body)))

    monkeypatch.setattr(fetch.urllib.request, "urlopen", urlopen)
    return SimpleNamespace(served=served, asked=asked)


def test_an_empty_house_is_missing_the_runtime_and_her_default_rig(tmp_path):
    vendor = tmp_path / "live2d" / "vendor"
    assert fetch.missing(vendor) == [*fetch.JS, "hiyori"]
    assert fetch.missing_runtime(vendor) == list(fetch.JS)


def test_ensure_default_fetches_the_runtime_and_hiyori_from_the_cdn(tmp_path, cdn):
    vendor = tmp_path / "live2d" / "vendor"

    assert fetch.ensure_default(vendor) == [*fetch.JS, "hiyori"]

    assert fetch.missing(vendor) == []
    for name in fetch.JS:
        assert (vendor / name).read_bytes() == runtime_bytes(name)
    rig = vendor.parent / fetch.MODELS["hiyori"]
    assert rig.read_bytes() == b'{"Version": 3}'          # the free rig, not the pro one
    assert not list(vendor.glob(".live2d-download-*"))   # the 46 MB zip is not kept
    assert fetch.ensure_default(vendor) == []            # and a second call is a no-op
    assert len(cdn.asked) == len(fetch.JS) + 1


def test_ensure_default_fetches_only_what_is_missing(tmp_path, cdn):
    vendor = tmp_path / "live2d" / "vendor"
    fetch.ensure_default(vendor)
    (vendor / "pixi.min.js").unlink()
    cdn.asked.clear()

    assert fetch.ensure_default(vendor) == ["pixi.min.js"]
    assert cdn.asked == [fetch.JS["pixi.min.js"]]


def test_a_failed_fetch_names_the_piece_and_keeps_what_landed(tmp_path, cdn):
    vendor = tmp_path / "live2d" / "vendor"
    del cdn.served[fetch.HIYORI_CDN]

    with pytest.raises(RuntimeError, match="^hiyori: nothing at"):
        fetch.ensure_default(vendor)

    assert fetch.missing(vendor) == ["hiyori"]           # the runtime stays fetched


def test_a_runtime_that_is_not_the_reviewed_bytes_is_refused(tmp_path, cdn):
    vendor = tmp_path / "live2d" / "vendor"
    cdn.served[fetch.JS["pixi.min.js"]] = b"// something else"

    with pytest.raises(RuntimeError, match="^pixi.min.js: .*SHA-256"):
        fetch.ensure_default(vendor)
    assert not (vendor / "pixi.min.js").exists()


def test_a_vendor_folder_it_cannot_write_is_named(tmp_path, cdn):  # noqa: ARG001
    blocker = tmp_path / "live2d"
    blocker.write_text("a file where the folder should be")
    with pytest.raises(RuntimeError, match="can't write"):
        fetch.ensure_default(blocker / "vendor")


def test_leftovers_of_a_killed_fetch_are_cleared_but_a_running_ones_are_not(tmp_path):
    import os
    import time
    stale_zip = tmp_path / ".live2d-download-old"
    stale_rig = tmp_path / ".hiyori-install-old"
    young_zip = tmp_path / ".live2d-download-new"
    stale_zip.write_bytes(b"partial")
    (stale_rig / "new").mkdir(parents=True)
    young_zip.write_bytes(b"still downloading")
    hour_ago = time.time() - 3600
    for path in (stale_zip, stale_rig):
        os.utime(path, (hour_ago, hour_ago))
    kept = tmp_path / "pixi.min.js"
    kept.write_bytes(b"runtime")
    os.utime(kept, (hour_ago, hour_ago))

    fetch.clear_leftovers(tmp_path)

    assert sorted(p.name for p in tmp_path.iterdir()) == [".live2d-download-new", "pixi.min.js"]


def test_rooms_opening_together_share_one_fetch(tmp_path, monkeypatch):
    import asyncio
    import threading
    vendor = tmp_path / "live2d" / "vendor"
    release = threading.Event()
    calls: list[Path] = []

    def slow_fetch(where):
        calls.append(where)
        release.wait(5)
        return ["hiyori"]

    monkeypatch.setattr(fetch, "ensure_default", slow_fetch)

    async def scenario():
        fetcher = fetch.Fetcher(vendor)
        rooms = [asyncio.create_task(fetcher.ensure()) for _ in range(3)]
        await asyncio.sleep(0.05)
        rooms[0].cancel()                     # one room closes mid-fetch…
        release.set()
        return await asyncio.gather(*rooms[1:])

    assert asyncio.run(scenario()) == [["hiyori"], ["hiyori"]]
    assert calls == [vendor]                  # …and the one download carried on for the rest


def test_a_failed_fetch_reaches_every_room_and_the_next_one_tries_again(tmp_path, monkeypatch):
    import asyncio
    vendor = tmp_path / "live2d" / "vendor"
    outcomes: list = [RuntimeError("hiyori: offline"), ["hiyori"]]

    def flaky_fetch(_where):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(fetch, "ensure_default", flaky_fetch)

    async def scenario():
        fetcher = fetch.Fetcher(vendor)
        with pytest.raises(RuntimeError, match="offline"):
            await fetcher.ensure()
        return await fetcher.ensure()

    assert asyncio.run(scenario()) == ["hiyori"]


def test_a_house_with_her_body_starts_no_fetch(tmp_path, monkeypatch):
    import asyncio
    vendor = tmp_path / "live2d" / "vendor"
    vendor.mkdir(parents=True)
    for name in fetch.JS:
        (vendor / name).write_text("//")
    rig = vendor.parent / fetch.MODELS["hiyori"]
    rig.parent.mkdir(parents=True)
    rig.write_text("{}")
    monkeypatch.setattr(fetch, "ensure_default", lambda _where: pytest.fail("fetched"))

    assert asyncio.run(fetch.Fetcher(vendor).ensure()) == []


def test_the_cli_takes_hiyori_from_the_cdn_without_a_local_zip(tmp_path):
    import argparse
    args = argparse.Namespace(model_zip=None, airi=str(tmp_path / "no-airi"))
    assert fetch.resolve_zip(args) is None
    args.model_zip = str(tmp_path / "hiyori_free_zh.zip")
    assert fetch.resolve_zip(args) == tmp_path / "hiyori_free_zh.zip"
