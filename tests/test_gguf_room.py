"""Room on the disk before a GGUF download (SPEC §2.4, app/providers/gguf_room.py).

On 11 Dec 2026 a Windows install downloaded YuriCore's 5.8 GB Q4_K_M into WSL
with 5.3 GB free on C:. Inside WSL `df` said 951 GB free (the virtual disk's
ceiling), so nothing could have warned, and the transfer would have filled the
Windows drive near the end. These pin the check that now runs first.
"""
from __future__ import annotations

import shutil
import sys
from collections import namedtuple
from types import SimpleNamespace

import pytest

from yurios.app.config import Config
from yurios.app.providers import gguf, gguf_room

Usage = namedtuple("Usage", "total used free")
GB = 1000 * 1000 * 1000

REG = (
    "\r\nHKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Lxss\r\n"
    "    DefaultDistribution    REG_SZ    {955598a6}\r\n\r\n"
    "HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Lxss\\{11111111}\r\n"
    "    BasePath    REG_SZ    C:\\Users\\Grant\\AppData\\Local\\Packages\\Debian\\LocalState\r\n"
    "    DistributionName    REG_SZ    Debian\r\n\r\n"
    "HKEY_CURRENT_USER\\Software\\Microsoft\\Windows\\CurrentVersion\\Lxss\\{955598a6}\r\n"
    "    BasePath    REG_SZ    \\\\?\\D:\\WSL\\Ubuntu\r\n"
    "    DistributionName    REG_SZ    Ubuntu\r\n"
    "    Version    REG_DWORD    0x2\r\n")


@pytest.fixture(autouse=True)
def fresh():
    # no monkeypatch here: it must undo a patched wsl_host_drive before this
    # teardown runs, which it only does when it was set up after this fixture
    real = gguf_room.wsl_host_drive
    real.cache_clear()
    yield
    real.cache_clear()


def test_the_distributions_own_drive_is_read_from_the_registry():
    assert gguf_room.parse_base_path_drive(REG, "Ubuntu") == "D"     # moved, \\?\ form
    assert gguf_room.parse_base_path_drive(REG, "Debian") == "C"
    assert gguf_room.parse_base_path_drive(REG, "Arch") is None


def test_outside_wsl_there_is_no_windows_drive_to_ask(monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    assert gguf_room.wsl_host_drive() is None


def test_under_wsl_the_system_drive_answers_when_windows_cant_be_asked(monkeypatch):
    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    monkeypatch.setattr(gguf_room, "_base_path_drive", lambda distro: None)
    monkeypatch.setattr(gguf_room, "_mount_of", lambda letter: f"/mnt/{letter.lower()}")
    assert gguf_room.wsl_host_drive() == ("C", "/mnt/c")


def _disks(monkeypatch, tmp_path, *, linux: int, windows: int | None):
    host = tmp_path / "mnt-c"
    host.mkdir()
    free = {str(tmp_path / "cache"): linux, str(host): windows}
    monkeypatch.setattr(gguf_room.shutil, "disk_usage",
                        lambda p: Usage(0, 0, free.get(str(p), linux)))
    monkeypatch.setattr(gguf_room, "wsl_host_drive",
                        lambda: None if windows is None else ("C", str(host)))
    (tmp_path / "cache").mkdir()
    return tmp_path / "cache"


def test_under_wsl_the_windows_drive_is_the_room_that_counts(tmp_path, monkeypatch):
    cache = _disks(monkeypatch, tmp_path, linux=951 * GB, windows=5 * GB)
    free, where = gguf_room.free_space(cache)
    assert free == 5 * GB
    assert where.startswith("Windows drive C:")


def test_linux_answers_when_it_has_less_room_than_windows(tmp_path, monkeypatch):
    cache = _disks(monkeypatch, tmp_path, linux=2 * GB, windows=40 * GB)
    assert gguf_room.free_space(cache)[0] == 2 * GB


def test_a_cache_folder_not_made_yet_is_measured_on_its_parent(tmp_path, monkeypatch):
    monkeypatch.setattr(gguf_room, "wsl_host_drive", lambda: None)
    seen = []
    monkeypatch.setattr(gguf_room.shutil, "disk_usage",
                        lambda p: seen.append(p) or Usage(0, 0, 10 * GB))
    gguf_room.free_space(tmp_path / "models" / "hub")
    assert seen == [tmp_path]


def test_a_file_that_does_not_fit_is_refused_with_both_numbers(tmp_path, monkeypatch):
    cache = _disks(monkeypatch, tmp_path, linux=951 * GB, windows=int(5.3 * GB))
    with pytest.raises(RuntimeError) as refused:
        gguf_room.check_room(cache, int(5.8 * GB), "YuriCore-9B-Q4_K_M.gguf")
    message = str(refused.value)
    assert "YuriCore-9B-Q4_K_M.gguf" in message
    assert "needs 5.8 GB" in message and "has 5.3 GB free" in message
    assert "Windows drive C:" in message


def test_a_file_that_fits_with_headroom_passes(tmp_path, monkeypatch):
    cache = _disks(monkeypatch, tmp_path, linux=951 * GB, windows=7 * GB)
    gguf_room.check_room(cache, int(5.8 * GB), "YuriCore-9B-Q4_K_M.gguf")
    with pytest.raises(RuntimeError):                  # fits, but not with headroom
        gguf_room.check_room(cache, 7 * GB - gguf_room.HEADROOM // 2, "x.gguf")


def test_an_unknown_size_is_not_refused(tmp_path, monkeypatch):
    cache = _disks(monkeypatch, tmp_path, linux=1, windows=1)
    gguf_room.check_room(cache, 0, "x.gguf")


# ---- the fetch asks before it downloads ------------------------------------

MODEL = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"
FILE = "YuriCore-9B-Q4_K_M.gguf"


def _hub(monkeypatch, *, size: int, cached: str | None = None):
    downloads = []

    class HfApi:
        def list_repo_files(self, **kwargs):
            return [FILE]

        def get_paths_info(self, repo, paths, **kwargs):
            return [SimpleNamespace(size=size)]

    def download(**kwargs):
        downloads.append(kwargs)
        raise OSError("the test hub has no bytes")

    monkeypatch.setitem(sys.modules, "huggingface_hub", SimpleNamespace(
        HfApi=HfApi, hf_hub_download=download,
        try_to_load_from_cache=lambda repo, filename, cache_dir=None: cached))
    return downloads


def test_a_download_the_disk_cant_hold_never_starts(tmp_path, monkeypatch):
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    downloads = _hub(monkeypatch, size=int(5.8 * GB))
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (int(5.3 * GB), "Windows drive C:"))

    with pytest.raises(RuntimeError, match="not enough disk space for YuriCore-9B-Q4_K_M.gguf"):
        gguf.resolve_model_file(MODEL, cfg)
    assert downloads == []


def test_hub_default_uses_the_download_volume_for_progress_space_and_records(tmp_path, monkeypatch):
    cfg = Config(_env_file=None, gguf_cache_dir="")
    downloads = _hub(monkeypatch, size=6 * GB)
    cache = tmp_path / "모델 저장소" / "hub"
    monkeypatch.setitem(sys.modules, "huggingface_hub.constants",
                        SimpleNamespace(HF_HUB_CACHE=str(cache)))
    blobs = cache / "models--Yuri-OS--YuriCore-9B-GGUF" / "blobs"
    blobs.mkdir(parents=True)
    (blobs / "etag.0123abcd.incomplete").write_bytes(b"partial")
    checked = []
    monkeypatch.setattr(gguf_room, "check_room",
                        lambda base, size, name: checked.append((base, size)))
    with pytest.raises(OSError, match="no bytes"):
        gguf.resolve_model_file(MODEL, cfg)
    assert checked == [(cache, 6 * GB)]
    assert downloads[0]["cache_dir"] is None
    assert gguf._store_path_for(cfg, blobs / FILE) == cache / "yurios-gguf.json"


def test_an_interrupted_download_needs_room_for_the_whole_file_again(tmp_path, monkeypatch):
    """The hub starts each attempt at the first byte, under a name of its own.
    Counting an old partial as progress let a download begin that couldn't fit."""
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    downloads = _hub(monkeypatch, size=int(5.8 * GB))
    monkeypatch.setattr(gguf, "_partials", lambda cfg, repo: {tmp_path / "x": int(4 * GB)})
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (int(3 * GB), "Windows drive C:"))

    with pytest.raises(RuntimeError, match="not enough disk space"):
        gguf.resolve_model_file(MODEL, cfg)
    assert downloads == []


def test_a_killed_downloads_leftovers_go_and_one_being_written_stays(tmp_path, monkeypatch):
    """Only a process that died mid-transfer leaves a partial: gigabytes no later
    attempt can use. The cache can be shared, so a partial whose lock is held
    belongs to a download still running, perhaps another program's."""
    from huggingface_hub.utils import WeakFileLock

    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    folder = "models--Yuri-OS--YuriCore-9B-GGUF"
    blobs, locks = tmp_path / folder / "blobs", tmp_path / ".locks" / folder
    blobs.mkdir(parents=True)
    locks.mkdir(parents=True)
    dead, live = blobs / "aaaa.0123abcd.incomplete", blobs / "bbbb.89abcdef.incomplete"
    whole, unknown = blobs / "aaaa", blobs / "resumable.incomplete"
    other = tmp_path / "models--someone--else" / "blobs" / "cccc.0123abcd.incomplete"
    other.parent.mkdir(parents=True)
    for path in (dead, live, whole, unknown, other):
        path.write_bytes(b"partial")

    with WeakFileLock(locks / "bbbb.lock"):
        gguf._sweep_partials(cfg, "Yuri-OS/YuriCore-9B-GGUF")
    assert not dead.exists()
    assert all(path.exists() for path in (live, whole, unknown, other))


def test_a_file_the_hub_already_has_needs_no_room(tmp_path, monkeypatch):
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    downloads = _hub(monkeypatch, size=int(5.8 * GB), cached=str(tmp_path / FILE))
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (0, "Windows drive C:"))

    with pytest.raises(OSError, match="no bytes"):
        gguf.resolve_model_file(MODEL, cfg)
    assert len(downloads) == 1


def test_free_space_is_measured_for_real_off_wsl(tmp_path, monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    free, where = gguf_room.free_space(tmp_path)
    assert abs(free - shutil.disk_usage(tmp_path).free) < 100 * 1000 * 1000
    assert str(tmp_path) in where


def test_cleanup_never_follows_a_link_in_the_cache(tmp_path):
    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    repo = "Yuri-OS/YuriCore-9B-GGUF"
    folder = tmp_path / "models--Yuri-OS--YuriCore-9B-GGUF"
    folder.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    partial = outside / "aaaa.0123abcd.incomplete"
    partial.write_bytes(b"unrelated")
    try:
        (folder / "blobs").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("cannot create symlinks")
    gguf._sweep_partials(cfg, repo)
    assert partial.read_bytes() == b"unrelated"
    assert not gguf._partials(cfg, repo)
    (folder / "blobs").unlink()
    (folder / "blobs").mkdir()
    (folder / "blobs" / partial.name).symlink_to(partial)
    (folder / "blobs" / "notes.0123abcd.incomplete").touch()
    gguf._sweep_partials(cfg, repo)
    assert (folder / "blobs" / partial.name).is_symlink()
    assert (folder / "blobs" / "notes.0123abcd.incomplete").exists()


def test_yuricore_preview_counts_whole_file_on_model_drive(tmp_path, monkeypatch):
    from yurios.app.providers import gguf_library
    from yurios.models import YURICORE_QUANTS

    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    seen = []
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (seen.append(d) or 7 * GB, "drive"))
    downloads = _hub(monkeypatch, size=0)
    (tmp_path / "old.incomplete").write_bytes(b"partial")
    estimate = gguf_library.yuricore_space(cfg)
    assert seen == [tmp_path] and estimate["free_bytes"] == 7 * GB
    assert estimate["required_bytes"][MODEL] == YURICORE_QUANTS[1].size + gguf_room.HEADROOM
    gguf_library.check_yuricore_space(MODEL, cfg)
    with pytest.raises(gguf_library.Changed, match="Free up 3.30 GB"):
        gguf_library.check_yuricore_space(MODEL.replace("Q4_K_M", "Q8_0"), cfg)
    assert not downloads


def test_the_space_estimate_counts_what_the_next_download_clears(tmp_path, monkeypatch):
    """An interrupted 5.8 GB download made the retry look too big for the drive,
    when starting it would have removed the leftover first (SPEC §2.4)."""
    from huggingface_hub.utils import WeakFileLock

    from yurios.app.providers import gguf_library
    from yurios.models import YURICORE_REPO

    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (GB, "drive"))
    _hub(monkeypatch, size=0)
    folder = "models--" + YURICORE_REPO.replace("/", "--")
    blobs, locks = tmp_path / folder / "blobs", tmp_path / ".locks" / folder
    blobs.mkdir(parents=True)
    locks.mkdir(parents=True)
    dead, live = blobs / "aaaa.0123abcd.incomplete", blobs / "bbbb.89abcdef.incomplete"
    dead.write_bytes(bytes(300_000))
    live.write_bytes(bytes(500_000))
    with WeakFileLock(locks / "bbbb.lock"):                 # somebody is still writing it
        measured = gguf._partials(cfg, YURICORE_REPO)[dead]
        assert gguf_library.yuricore_space(cfg)["free_bytes"] == GB + measured
    assert measured >= 300_000 and dead.exists() and live.exists()


def test_a_refused_copy_needs_a_whole_download_but_choosing_it_starts_none(tmp_path, monkeypatch):
    import json

    from yurios.app.providers import gguf_library
    from yurios.models import YURICORE_QUANTS

    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (1, "drive"))
    path = tmp_path / FILE
    path.write_bytes(b"broken")
    _hub(monkeypatch, size=0, cached=str(path))
    repo, quant = MODEL.removeprefix("gguf/").split(":")
    (tmp_path / gguf._STORE_NAME).write_text(json.dumps({"refused": {f"{repo} :: {quant}": str(path)}}))
    estimate = gguf_library.yuricore_space(cfg)
    assert estimate["required_bytes"][MODEL] == YURICORE_QUANTS[1].size + gguf_room.HEADROOM
    gguf_library.check_yuricore_space(MODEL, cfg)           # it is refused again, not fetched


def test_space_preview_unknown_and_cached(tmp_path, monkeypatch):
    from dataclasses import replace

    from yurios.app.providers import gguf_library
    from yurios.models import YURICORE_QUANTS

    cfg = Config(_env_file=None, gguf_cache_dir=str(tmp_path))

    def unavailable(_):
        raise OSError("no stats")

    monkeypatch.setattr(gguf_room, "free_space", unavailable)
    _hub(monkeypatch, size=0)
    assert gguf_library.yuricore_space(cfg)["free_bytes"] is None
    gguf_library.check_yuricore_space(MODEL, cfg)
    monkeypatch.setattr(gguf_room, "free_space", lambda d: (1, "drive"))
    path = tmp_path / FILE
    monkeypatch.setattr(gguf_library, "YURICORE_QUANTS", (replace(YURICORE_QUANTS[1], size=1024),))
    path.write_bytes(bytes(1024))
    _hub(monkeypatch, size=0, cached=str(path))
    assert gguf_library.yuricore_space(cfg)["required_bytes"][MODEL] == 0
    gguf_library.check_yuricore_space(MODEL, cfg)
    path.write_bytes(b"unfinished")
    with pytest.raises(gguf_library.Changed):
        gguf_library.check_yuricore_space(MODEL, cfg)
