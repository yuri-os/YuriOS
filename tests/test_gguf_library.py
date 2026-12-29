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


def test_home_alias_finds_canonical_checkouts_but_not_a_linked_cache(separate, cfg, monkeypatch):
    root, source = separate
    home = root.parent
    alias = home.parent / "via-link"
    alias.symlink_to(home, target_is_directory=True)
    monkeypatch.setattr(Path, "home", lambda: alias)
    monkeypatch.setattr(paths, "platform_data_dir", lambda: alias / root.name)
    original, _ = cached(source)
    offer, = library.offers(root, cfg)
    library.reuse(alias / root.name, cfg, MODEL, offer["id"])
    assert gguf.resolve_model_file(MODEL, cfg).samefile(original)
    assert not library.offers(home.parent / "private", cfg)
    monkeypatch.setattr(paths, "PROGRAM_DIR", source)
    (source / "models").rename(source / "external")
    (source / "models").symlink_to(source / "external", target_is_directory=True)
    assert not library.offers(source, cfg)


@pytest.mark.parametrize("refused", [False, True])
def test_reload_after_failure_offers_reuse_and_clears_the_failed_transfer(
        separate, cfg, monkeypatch, refused):
    root, source = separate
    original, _ = cached(source)
    failures = []

    def fail(fetch, *args):
        failures.append(fetch)
        fetch.refused, fetch.retryable = refused, not refused
        fetch.move(gguf.FAILED, error="broken")

    monkeypatch.setattr(gguf, "_run_fetch", fail)
    client, _ = _first_run_client(cfg, root, monkeypatch)
    with client:
        client.post("/api/onboarding", json={"model": MODEL}).raise_for_status()
        from tests.test_gguf_fetch import _until
        _until(lambda: failures and failures[0].state == gguf.FAILED)
        setup = client.get("/api/onboarding").json()
        assert setup["download"]["state"] == "failed"
        offer, = setup["local_models"]
        saved = client.post("/api/onboarding", json={"model": MODEL, "reuse_id": offer["id"]})
        assert saved.json()["state"] == "ready"
        assert client.get("/api/models/gguf/downloads").json()["downloads"] == []
        assert client.get("/api/onboarding").json()["download"]["state"] == "ready"
        gguf.gate(MODEL, cfg)
        assert gguf.resolve_model_file(MODEL, cfg).samefile(original)
        assert len(failures) == 1


def test_reuse_after_failed_boot_wakes_the_live_board(separate, cfg, monkeypatch):
    from types import SimpleNamespace

    from tests.test_gguf_fetch import _until
    from yurios.world import runtime
    from yurios.world.boot import BootBoard

    root, source = separate
    cached(source)
    live = cfg.model_copy(update={"chat_model": MODEL})
    rt = SimpleNamespace(cfg=live, boot=BootBoard())
    loads = []
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    with monkeypatch.context() as patch:
        def offline(*args, **kw):
            raise OSError("offline")
        patch.setattr(gguf, "resolve_model_file", offline)
        runtime.fetch_gguf(rt, chat=True, utility=False)
        _until(lambda: rt.boot.snapshot()["services"][0]["state"] == "failed")
    offer, = library.offers(root, cfg)
    library.reuse(root, cfg, MODEL, offer["id"])
    _until(lambda: rt.boot.snapshot()["services"][0]["state"] == "ready")
    assert loads == [MODEL]
    gguf.gate(MODEL, live)


@pytest.mark.parametrize("layout", ["legacy", "xet", "direct"])
def test_discard_only_the_refused_file_then_verify_the_new_download(
        separate, cfg, monkeypatch, layout):
    import huggingface_hub as hub

    from tests.test_gguf_fetch import _until

    root, _ = separate
    path, snap = cached(root, layout)
    path.write_bytes(b"broken")
    # It was refused on first download, before any successful resolution.
    (root / "models/yurios-gguf.json").unlink()
    transfers = []
    monkeypatch.setattr(hub.HfApi, "list_repo_files", lambda *a, **kw: [snap.name])
    monkeypatch.setattr(gguf, "_check_room", lambda *a: None)
    monkeypatch.setattr(gguf, "_remote_size", lambda *a: 0)

    def transfer(**kwargs):
        transfers.append(snap.exists())
        if len(transfers) > 1:
            assert not path.exists() and not snap.is_symlink()
            _write_gguf(snap, tensors=[("weights", (512, 512), F32)])
        return str(snap)

    monkeypatch.setattr(hub, "hf_hub_download", transfer)
    client, env = _first_run_client(cfg, root, monkeypatch)
    with client:
        client.post("/api/onboarding", json={"model": MODEL}).raise_for_status()
        _until(lambda: gguf.fetch_for(MODEL, cfg).state == gguf.FAILED)
        before = env.read_bytes()
        failed = client.get("/api/onboarding").json()["download"]
        assert failed["refused"] and failed["discard_id"] and not failed["retryable"]
        assert not gguf.downloaded(MODEL, cfg) and not library.offers(root, cfg)
        row, = library.inventory(root, cfg, [("House", cfg)])["files"]
        assert row["refused"] and not row["blocked"] and row["id"] == failed["discard_id"]
        url = "/api/models/gguf/download"
        body = {k: failed[k] for k in ("model", "discard_id", "attempt_id")}
        assert client.post(url, json={"model": MODEL}).json()["refused"]
        assert client.post(url, json={**body, "attempt_id": "stale"}).status_code == 409
        assert client.post(url, json={**body, "discard_id": "other"}).status_code == 409
        assert path.exists() and transfers == [True]
        client.post(url, json=body).raise_for_status()
        _until(lambda: gguf.fetch_for(MODEL, cfg).state == gguf.READY)
        assert client.get("/api/onboarding").json()["download"]["state"] == "ready"
        assert client.post(url, json=body).status_code == 409
        assert gguf.resolve_model_file(MODEL, cfg) == snap
        assert transfers == [True, False] and env.read_bytes() == before


def test_refusal_record_cannot_delete_a_replaced_or_usable_file(separate, cfg):
    root, _ = separate
    original, snap = cached(root)
    original.write_bytes(b"broken")
    with pytest.raises(gguf.BadGGUF):
        gguf.resolve_model_file(MODEL, cfg)
    file, = library.inventory(root, cfg, [])["files"]
    assert file["refused"] and not gguf.downloaded(MODEL, cfg)
    _write_gguf(original, tensors=[("weights", (512, 512), F32)])
    with pytest.raises(library.Changed):
        library.remove(root, cfg, file["id"], list)
    current, = library.inventory(root, cfg, [])["files"]
    with pytest.raises(library.Changed, match="passes"):
        library.remove(root, cfg, current["id"], list)
    assert original.exists() and snap.exists()


def test_a_second_bad_download_is_rejected_again_under_the_real_hub_lock(
        separate, cfg, monkeypatch):
    from tests.test_gguf_fetch import MODEL as choice
    from tests.test_gguf_fetch import SIZE, _controlled_hub, _until

    root, _ = separate
    starts = []

    def transfer(url, output, **kw):
        starts.append(output.tell())
        output.write(b"x" * SIZE)

    _controlled_hub(monkeypatch, transfer)
    client, _ = _first_run_client(cfg, root, monkeypatch)
    with client:
        client.post("/api/onboarding", json={"model": choice}).raise_for_status()
        _until(lambda: gguf.fetch_for(choice, cfg).state == gguf.FAILED)
        first = gguf.fetch_for(choice, cfg)
        assert first.refused and first.discard_id
        body = {"model": choice, "attempt_id": first.attempt_id, "discard_id": first.discard_id}
        url = "/api/models/gguf/download"
        client.post(url, json=body).raise_for_status()
        _until(lambda: gguf.fetch_for(choice, cfg).state == gguf.FAILED)
        second = gguf.fetch_for(choice, cfg)
        assert second is not first and second.refused and second.discard_id
        assert client.post(url, json=body).status_code == 409
        assert not gguf.downloaded(choice, cfg)
        assert starts == [0, 0]
        row, = library.inventory(root, cfg, [])["files"]
        assert row["refused"] and row["id"] == second.discard_id
        library.remove(root, cfg, row["id"], list)
        assert not library.inventory(root, cfg, [])["files"]
        assert client.get("/api/onboarding").json()["download"]["state"] == "idle"


def refused_then_replaced(root, monkeypatch, layout="legacy"):
    """A copy on disk that fails its check, and a hub that now has a good one."""
    import huggingface_hub as hub

    path, snap = cached(root, layout)
    path.write_bytes(b"broken")
    asked = []
    monkeypatch.setattr(hub.HfApi, "list_repo_files",
                        lambda *a, **kw: asked.append("list") or [snap.name])
    monkeypatch.setattr(gguf, "_check_room", lambda *a: None)
    monkeypatch.setattr(gguf, "_remote_size", lambda *a: 0)

    def transfer(**kwargs):
        asked.append("download")
        new = snap.with_name("new-" + snap.name)
        _write_gguf(new, tensors=[("weights", (512, 512), F32)])
        return str(new)

    monkeypatch.setattr(hub, "hf_hub_download", transfer)
    return path, asked


def test_a_refused_copy_stays_refused_after_a_restart_without_asking_the_hub(
        separate, cfg, monkeypatch):
    """The refusal took the file out of the index, so the next start went back to
    the hub: a second whole download where the publisher had replaced the file,
    and "Connection refused" for the reason where there was no network (SPEC §2.4)."""
    root, _ = separate
    path, asked = refused_then_replaced(root, monkeypatch)
    for _ in range(3):                           # each start reads the record afresh
        with pytest.raises(gguf.BadGGUF) as refusal:
            gguf.resolve_model_file(MODEL, cfg)
        assert refusal.value.discard_id
    assert asked == [] and path.read_bytes() == b"broken"
    # A newer YuriOS that accepts the same file uses it as it is.
    _write_gguf(path, tensors=[("weights", (512, 512), F32)])
    assert gguf.resolve_model_file(MODEL, cfg) == path
    data = json.loads((root / "models/yurios-gguf.json").read_text())
    assert asked == [] and data["resolved"] == {KEY: str(path)} and data["refused"] == {}


@pytest.mark.parametrize("operation", ["stat", "open"])
def test_unreadable_refusal_never_falls_through_to_a_download(
        separate, cfg, monkeypatch, operation):
    from tests.test_gguf_fetch import _until

    root, _ = separate
    path, asked = refused_then_replaced(root, monkeypatch)
    with pytest.raises(gguf.BadGGUF):
        gguf.resolve_model_file(MODEL, cfg)
    original = getattr(Path, operation)

    def denied(self, *a, **kw):
        if self == path:
            raise PermissionError("temporarily locked")
        return original(self, *a, **kw)

    with monkeypatch.context() as patch:
        patch.setattr(Path, operation, denied)
        fetch = gguf.ensure_downloaded(MODEL, cfg, warm=False)
        _until(lambda: not fetch.active)
        assert not asked
        assert fetch.refused and not fetch.retryable and not fetch.discard_id
        assert fetch.snapshot()["unreadable"] and "access" in fetch.error
    with pytest.raises(gguf.BadGGUF) as checked:
        gguf.resolve_model_file(MODEL, cfg)
    assert checked.value.discard_id and not asked


def test_a_refused_copy_in_a_custom_folder_is_replaced_only_when_asked(
        separate, cfg, tmp_path, monkeypatch):
    """YuriOS may not delete from a folder it was pointed at, so there was no
    button at all; a restart was the only way to a corrected file (SPEC §2.4)."""
    from tests.test_gguf_fetch import _until

    root, _ = separate
    path, asked = refused_then_replaced(tmp_path / "shared", monkeypatch)
    custom = cfg.model_copy(update={"gguf_cache_dir": str(tmp_path / "shared/models")})
    with pytest.raises(gguf.BadGGUF):            # found out the last time it ran
        gguf.resolve_model_file(MODEL, custom)
    client, _ = _first_run_client(custom, root, monkeypatch)
    url = "/api/models/gguf/download"
    with client:
        client.post(url, json={"model": MODEL}).raise_for_status()
        _until(lambda: gguf.fetch_for(MODEL, custom).state == gguf.FAILED)
        failed = client.get("/api/models/gguf/downloads").json()["downloads"][0]
        assert failed["refused"] and failed["ask_again"] and not failed["discard_id"]
        assert asked == []
        # Neither a plain request, nor a stale page, nor a turn goes and gets it.
        assert client.post(url, json={"model": MODEL}).json()["attempt_id"] == failed["attempt_id"]
        body = {"model": MODEL, "attempt_id": failed["attempt_id"], "again": True}
        assert client.post(url, json={**body, "attempt_id": "stale"}).status_code == 409
        with pytest.raises(gguf.ModelNotReady, match="safety check"):
            gguf.gate(MODEL, custom)
        assert asked == []
        client.post(url, json=body).raise_for_status()
        _until(lambda: gguf.fetch_for(MODEL, custom).state == gguf.READY)
        assert client.post(url, json=body).status_code == 409
    assert "download" in asked and path.read_bytes() == b"broken"


def test_discarding_a_selected_model_waits_for_a_click_to_download_it(
        separate, cfg, monkeypatch):
    """Discarding from Downloaded models left neither file nor failure, and the
    next message fetched gigabytes inside the turn (SPEC §2.4)."""
    from types import SimpleNamespace

    from tests.test_gguf_fetch import _until
    from yurios.world import runtime
    from yurios.world.boot import BootBoard

    root, _ = separate
    path, asked = refused_then_replaced(root, monkeypatch)
    live = cfg.model_copy(update={"chat_model": MODEL})
    rt = SimpleNamespace(cfg=live, boot=BootBoard())
    loads = []
    monkeypatch.setattr(gguf, "_load_model", lambda model, cfg: loads.append(model))
    client, _ = _first_run_client(cfg, root, monkeypatch)
    line = lambda: rt.boot.snapshot()["services"][0]           # noqa: E731
    with client:
        runtime.fetch_gguf(rt, chat=True, utility=False)
        _until(lambda: line()["state"] == "failed")
        row, = library.inventory(root, cfg, [("Yuri", live)])["files"]
        assert row["uses"] == ["Yuri · chat"] and not row["blocked"]
        library.remove(root, cfg, row["id"], lambda: [("Yuri", live)])
        assert not path.exists()

        gone = gguf.fetch_for(MODEL, live)
        assert gone.discarded and gone.ask_again and "discarded" in line()["detail"]
        assert gguf.ensure_downloaded(MODEL, live) is gone      # a turn's way in
        with pytest.raises(gguf.ModelNotReady, match="download it again"):
            gguf.get_model(MODEL, live)
        assert asked == [] and loads == []

        for stale in ({}, {"attempt_id": gone.attempt_id}, {"attempt_id": "old", "again": True}):
            response = client.post("/api/models/gguf/download", json={"model": MODEL, **stale})
            assert response.status_code == 409
        assert gguf.fetch_for(MODEL, live) is gone and not asked
        body = {"model": MODEL, "attempt_id": gone.attempt_id, "again": True}
        client.post("/api/models/gguf/download", json=body).raise_for_status()
        _until(lambda: line()["state"] == "ready")
    assert "download" in asked and loads == [MODEL]


@pytest.mark.parametrize("choice", [MODEL, "lm_studio/test/demo", "unreadable"])
def test_discard_after_restart_protects_saved_choices_without_a_fetch(
        separate, cfg, monkeypatch, choice):
    from tests.test_gguf_fetch import _until

    root, _ = separate
    _, asked = refused_then_replaced(root, monkeypatch)
    cfg = cfg.model_copy(update={"chat_model": choice, "gguf_quant": "Q4_K_M",
                                 "gguf_fallback": True, "gguf_repo": "test/demo"})
    with pytest.raises(gguf.BadGGUF):
        gguf.resolve_model_file(MODEL, cfg)
    assert not gguf.fetches()

    def configurations():
        if choice == "unreadable":
            raise OSError("unreadable settings")
        return [("Offline", cfg)]

    row, = library.inventory(root, cfg, [])["files"]
    library.remove(root, cfg, row["id"], configurations)
    gone = gguf.fetch_for(MODEL, cfg)
    assert gone and gone.discarded and gone.model == MODEL
    with pytest.raises(gguf.ModelNotReady, match="discarded"):
        gguf.get_model(choice if choice != "unreadable" else MODEL, cfg)
    assert not asked
    # The model picker is an intentional selection, independent of retry controls.
    client, _ = _first_run_client(cfg, root, monkeypatch)
    with client:
        client.post("/api/onboarding", json={"model": MODEL}).raise_for_status()
        _until(lambda: gguf.fetch_for(MODEL, cfg).state == gguf.READY)
    assert asked == ["list", "download"]


@pytest.mark.parametrize("broken", [False, True])
def test_discarding_a_model_nobody_uses_leaves_nothing_behind(
        separate, cfg, monkeypatch, broken):
    """…and settings that can't be read count as somebody using it."""
    root, _ = separate
    refused_then_replaced(root, monkeypatch)
    fetch = gguf.Fetch(MODEL, "test/demo", "Q4_K_M")
    gguf._fetches[gguf._fetch_key(MODEL, cfg)] = fetch
    with pytest.raises(gguf.BadGGUF) as refusal:
        gguf.resolve_model_file(MODEL, cfg)
    fetch.refused, fetch.retryable = True, False
    fetch.discard_id = refusal.value.discard_id
    fetch.move(gguf.FAILED, error="truncated")

    def configurations():
        if broken:
            raise OSError("unreadable .env")
        return [("Yuri", cfg)]

    row, = library.inventory(root, cfg, [])["files"]
    library.remove(root, cfg, row["id"], configurations)
    left = gguf.fetch_for(MODEL, cfg)
    assert left.discarded if broken else left is None


def test_reselecting_the_same_file_cannot_bypass_a_failed_preflight(separate, cfg):
    root, _ = separate
    cached(root)
    fetch = gguf.Fetch(MODEL, "test/demo", "Q4_K_M")
    fetch.retryable = False
    fetch.move(gguf.FAILED, error="unsupported architecture")
    gguf._fetches[gguf._fetch_key(MODEL, cfg)] = fetch
    choice, = library.offers(root, cfg)
    with pytest.raises(library.Changed, match="Restart"):
        library.reuse(root, cfg, MODEL, choice["id"])
    assert gguf.fetch_for(MODEL, cfg) is fetch
