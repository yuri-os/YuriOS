"""Recorded models in two separate installations. Only temporary, synthetic weights."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from tests.test_gguf_audit import F32, _write_gguf
from tests.test_model_setup import _first_run_client
from yurios import paths
from yurios.app.providers import gguf, gguf_library as library
from yurios.world.host import storage

MODEL = "gguf/test/demo:Q4_K_M"
KEY = "test/demo :: Q4_K_M"


def cached(root, layout="xet"):
    cache = root / "models"
    repo = cache / "models--test--demo"
    snap = repo / "snapshots" / ("f" * 40) / "demo-Q4_K_M.gguf"
    snap.parent.mkdir(parents=True)
    blob = repo / "blobs" / ("1" * 64)
    blob.parent.mkdir()
    if layout == "xet":
        path = cache / "blobs/ab" / ("ab" * 32)
        path.parent.mkdir(parents=True)
        (cache / "blobs/.huggingface-shared-blobs").write_text("1\n")
        path.with_suffix(".refs").write_text(str(blob.relative_to(cache)) + "\n")
        blob.symlink_to(os.path.relpath(path, blob.parent))
    else:
        path = snap if layout == "direct" else blob
    if path != snap:
        snap.symlink_to(os.path.relpath(blob, snap.parent))
    _write_gguf(path, tensors=[("weights", (512, 512), F32)])
    (cache / "yurios-gguf.json").write_text(json.dumps({
        "resolved": {KEY: str(path)}, "probed": {json.dumps([str(path), 1024]): [1],
                                                 "unrelated": [2]}}))
    return path, snap


@pytest.fixture
def separate(tmp_path, monkeypatch):
    home = tmp_path / "home"
    source = home / "git/YuriOS"
    source.mkdir(parents=True)
    (source / "pyproject.toml").touch()
    root = home / "App Data"
    root.mkdir()
    monkeypatch.setattr(paths, "platform_data_dir", lambda: root)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("YURIOS_ROOT", str(root))
    monkeypatch.setattr(gguf, "_fetches", {})
    monkeypatch.chdir(root)
    return root, source


def test_storage_counts_shared_payload_once_and_skips_manifests_links_and_strays(tmp_path, cfg):
    path, _ = cached(tmp_path)
    cache = tmp_path / "models"
    (cache / "copy.gguf").hardlink_to(path)
    (path.parent / ("ab" + "3" * 62)).symlink_to(path)
    (path.parent / ("c" * 64)).write_bytes(b"wrong prefix")
    (cache / "blobs/ff").symlink_to(tmp_path, target_is_directory=True)
    (tmp_path / ("f" * 64)).write_bytes(b"outside")
    hub = cache / "huggingface/hub"
    voice = hub / "blobs/de" / ("de" * 32)
    voice.parent.mkdir(parents=True)
    voice.write_bytes(b"voice")
    report = storage.usage(tmp_path, cfg.data_dir, [cache, hub], tmp_path / "checkpoints")
    assert report["bytes"]["models"] == path.stat().st_size + 5
    assert not report["partial"]
    assert "1.08 MB" in storage.retained(tmp_path)


@pytest.mark.parametrize("layout", ["xet", "legacy", "direct"])
@pytest.mark.parametrize("remove_source", [True, False])
def test_separate_names_share_storage_and_survive_removing_either(
        separate, cfg, layout, remove_source):
    root, source = separate
    original, snap = cached(source, layout)
    offer, = library.offers(root, cfg)
    assert offer["source"] == "Git checkout" and not offer["local"]
    library.reuse(root, cfg, MODEL, offer["id"])
    link = gguf.resolve_model_file(MODEL, cfg)
    assert link.samefile(original) and link.parent == root / "models"
    assert library.offers(root, cfg)[0]["local"]
    removed, kept = (source, link) if remove_source else (root, original)
    file, = library.inventory(removed, cfg, [])["files"]
    assert file["shared"] and not file["blocked"]
    result = library.remove(removed, cfg, file["id"], list)
    assert result["shared"] and kept.is_file()
    assert not (original if remove_source else link).exists()
    assert snap.exists() != remove_source
    record = json.loads((removed / "models/yurios-gguf.json").read_text())
    assert record["resolved"] == {}
    if remove_source:
        assert record["probed"] == {"unrelated": [2]}
    gguf._validate_gguf_file(kept)


def test_a_changed_or_failed_link_never_replaces_another_file(separate, cfg, monkeypatch):
    root, source = separate
    original, _ = cached(source)
    token = library.offers(root, cfg)[0]["id"]
    monkeypatch.setattr(library, "_save", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        library.reuse(root, cfg, MODEL, token)
    assert list((root / "models").iterdir()) == []
    assert original.stat().st_nlink == 1
    original.write_bytes(b"replacement")
    with pytest.raises(library.Changed):
        library.reuse(root, cfg, MODEL, token)
    assert not gguf.downloaded(MODEL, cfg)


def test_reuse_before_saving_setup_never_calls_the_network(separate, cfg, monkeypatch):
    root, source = separate
    original, _ = cached(source)
    monkeypatch.setattr(gguf, "ensure_downloaded", lambda *a, **kw: pytest.fail("download"))
    client, env = _first_run_client(cfg, root, monkeypatch)
    with client:
        offer, = client.get("/api/onboarding").json()["local_models"]
        saved = client.post("/api/onboarding", json={"model": MODEL, "reuse_id": offer["id"]})
        assert saved.status_code == 200 and saved.json()["state"] == "ready"
        assert f"CHAT_MODEL={MODEL}" in env.read_text()
        assert gguf.resolve_model_file(MODEL, cfg).samefile(original)


def test_failed_audit_and_wrong_model_leave_setup_unchanged(
        separate, cfg, monkeypatch):
    root, source = separate
    original, _ = cached(source)
    original.write_bytes(b"x" * original.stat().st_size)
    client, env = _first_run_client(cfg, root, monkeypatch)
    with client:
        before = env.read_bytes()
        offer, = client.get("/api/onboarding").json()["local_models"]
        for model, status in [(MODEL + "2", 409), (MODEL, 422)]:
            response = client.post("/api/onboarding", json={"model": model, "reuse_id": offer["id"]})
            assert response.status_code == status
        assert env.read_bytes() == before
        assert not (root / "models/yurios-gguf.json").exists()


def test_shared_references_or_unrecognized_links_cannot_be_removed(separate, cfg):
    root, _ = separate
    path, snap = cached(root)
    other = root / "models/models--other--repo/blobs" / ("2" * 64)
    other.parent.mkdir(parents=True)
    other.symlink_to(path)
    manifest = path.with_suffix(".refs")
    manifest.write_text(manifest.read_text() + str(other.relative_to(root / "models")) + "\n")
    item, = library.inventory(root, cfg, [])["files"]
    assert item["blocked"]
    with pytest.raises(library.Changed):
        library.remove(root, cfg, item["id"], list)
    assert path.is_file() and snap.is_file() and other.is_file()
    other.unlink()
    snap.unlink()
    snap.symlink_to(root / ".env")
    with pytest.raises(library.Changed):
        library.remove(root, cfg, item["id"], list)
    assert path.is_file() and snap.is_symlink()


def test_protects_resident_fallback_and_downloading_models(separate, cfg, monkeypatch):
    root, _ = separate
    path, _ = cached(root)
    fallback = cfg.model_copy(update={"chat_model": "lm_studio/test/demo"})
    row, = library.inventory(root, cfg, [("House", fallback)])["files"]
    assert row["uses"] == ["House · chat fallback"]
    monkeypatch.setattr(gguf, "_registry", {(path,): (MODEL, cfg)})
    fetch = gguf.Fetch(MODEL, "test/demo", "Q4_K_M")
    gguf._fetches[gguf._fetch_key(MODEL, cfg)] = fetch
    row, = library.inventory(root, cfg, [])["files"]
    assert len(row["uses"]) == 2
    with pytest.raises(library.Changed):
        library.remove(root, cfg, row["id"], list)
    assert path.is_file()
    gguf._registry.clear()
    fetch.move(gguf.READY)
    library.remove(root, cfg, row["id"], list)
    assert not path.exists() and gguf.fetch_for(MODEL, cfg) is None


def test_reuse_rejects_pending_folder_change_without_registering_or_downloading(
        separate, cfg, monkeypatch):
    root, source = separate
    original, _ = cached(source)
    client, env = _first_run_client(cfg, root, monkeypatch, "GGUF_CACHE_DIR=elsewhere\n")
    monkeypatch.setattr(gguf, "ensure_downloaded", lambda *a, **kw: pytest.fail("download"))
    with client:
        offer, = client.get("/api/onboarding").json()["local_models"]
        response = client.post("/api/onboarding", json={"model": MODEL, "reuse_id": offer["id"]})
        assert response.status_code == 409
        assert env.read_text() == "GGUF_CACHE_DIR=elsewhere\n"
        assert original.stat().st_nlink == 1


def test_malformed_sidecar_and_external_symlinks_are_never_adopted(separate, cfg):
    root, source = separate
    source_path, _ = cached(source)
    record = source / "models/yurios-gguf.json"
    record.write_text("not json")
    assert not library.offers(root, cfg)
    record.write_text(json.dumps({"resolved": {KEY: str(source_path)}}))
    cache = root / "models"
    cache.symlink_to(source / "models", target_is_directory=True)
    assert not library.offers(root, cfg)
    file, = library.inventory(root, cfg, [])["files"]
    assert file["blocked"]
    with pytest.raises(library.Changed):
        library.remove(root, cfg, file["id"], list)
    assert source_path.exists()


def test_busy_hub_lock_prevents_file_or_record_removal(separate, cfg):
    from huggingface_hub.utils import WeakFileLock

    root, _ = separate
    original, snap = cached(root)
    cache = root / "models"
    lock = cache / ".locks/models--test--demo" / ("1" * 64 + ".lock")
    lock.parent.mkdir(parents=True)
    file, = library.inventory(root, cfg, [])["files"]
    record = cache / "yurios-gguf.json"
    before = record.read_bytes()
    with WeakFileLock(lock), pytest.raises(TimeoutError):
        library.remove(root, cfg, file["id"], list)
    assert original.exists() and snap.exists() and record.read_bytes() == before
