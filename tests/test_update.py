"""Updates and rollback for a packaged program (SPEC §45.8).

Manifests are signed with a key made here; the network is an httpx
MockTransport; "programs" are files whose behaviour a fake runner supplies, so
every phase of an apply, and every way it can be cut off, runs offline.
"""
from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from yurios import datalayout, release_keys, update, update_cli

KEY = Ed25519PrivateKey.generate()
PUBLIC = base64.b64encode(KEY.public_key().public_bytes(
    serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
TARGET = "linux-x86_64-appimage"
PAYLOAD = b"the new program" * 1000


@pytest.fixture(autouse=True)
def trusted(monkeypatch):
    monkeypatch.setattr(release_keys, "KEYS", {"test-key": PUBLIC})


def manifest(version="0.3.0", *, payload=PAYLOAD, url="https://example.org/new.AppImage",
             **extra) -> bytes:
    doc = {"schema": 1, "version": version, "date": "2027-01-10", "notes": "- better",
           "layout": 1, "artifacts": {TARGET: {
               "name": f"YuriOS-{version}-x86_64.AppImage", "url": url, "size": len(payload),
               "sha256": hashlib.sha256(payload).hexdigest()}}}
    doc.update(extra)
    return json.dumps(doc).encode()


def sign(body: bytes, key=KEY, key_id="test-key") -> bytes:
    return json.dumps({"key": key_id,
                       "signature": base64.b64encode(key.sign(body)).decode()}).encode()


# ---- the manifest ------------------------------------------------------------

def test_a_manifest_signed_by_a_shipped_key_is_believed():
    body = manifest()
    assert update.verify(body, sign(body)) == "test-key"


@pytest.mark.parametrize("change, said", [
    (lambda body, sig: (body.replace(b"0.3.0", b"0.3.1"), sig), "doesn't match"),
    (lambda body, sig: (body, sign(body, Ed25519PrivateKey.generate())), "doesn't match"),
    (lambda body, sig: (body, sign(body, key_id="somebody")), "doesn't know"),
    (lambda body, sig: (body, b"not json"), "malformed"),
])
def test_anything_else_is_refused(change, said):
    body, sig = change(manifest(), sign(manifest()))
    with pytest.raises(update.UpdateError, match=said):
        update.verify(body, sig)


def test_the_releases_shipped_key_is_a_real_ed25519_key():
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    import importlib
    keys = importlib.reload(release_keys).KEYS
    assert keys, "the program must ship at least one release key"
    for value in keys.values():
        Ed25519PublicKey.from_public_bytes(base64.b64decode(value))


@pytest.mark.parametrize("bad", [
    {"schema": 2},
    {"version": "latest"},
    {"layout": 0},
    {"artifacts": {TARGET: {"name": "x", "url": "http://plain.example/x", "size": 1,
                            "sha256": "0" * 64}}},
    {"artifacts": {TARGET: {"name": "../x", "url": "https://e.org/x", "size": 1,
                            "sha256": "0" * 64}}},
    {"artifacts": {TARGET: {"name": "x", "url": "https://e.org/x", "size": 1,
                            "sha256": "nothex"}}},
])
def test_a_manifest_with_a_bad_field_is_refused(bad):
    with pytest.raises(update.UpdateError):
        update.parse(manifest(**bad))


def test_fetch_reads_the_manifest_and_its_signature():
    body = manifest()

    def serve(request):
        if request.url.path.endswith(".sig"):
            return httpx.Response(200, content=sign(body))
        return httpx.Response(200, content=body)

    client = httpx.Client(transport=httpx.MockTransport(serve))
    release = update.fetch(client, "https://feed.example/yurios-release.json")
    assert release.version == "0.3.0" and release.key == "test-key"
    assert release.artifacts[TARGET].size == len(PAYLOAD)


def test_no_release_yet_says_so():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(404)))
    with pytest.raises(update.UpdateError, match="No release"):
        update.fetch(client, "https://feed.example/yurios-release.json")


def test_only_a_newer_version_is_offered():
    release = update.parse(manifest("0.3.0"))
    assert update.offer(release, current="0.2.0", build=TARGET).verdict == "newer"
    assert update.offer(release, current="0.3.0", build=TARGET).verdict == "current"
    assert update.offer(release, current="0.10.0", build=TARGET).verdict == "older"
    assert update.offer(release, current="0.2.0", build="windows-x86_64").verdict == "no-artifact"


def test_release_notes_are_the_versions_changelog_section():
    changelog = ("# Changelog\n\n## Unreleased\n\n- soon\n\n## 0.3.0 — 2027-01-10\n\n"
                 "- updates\n- rollback\n\n## 0.2.0 — 2026-07-29\n\nold\n")
    assert update.notes_for(changelog, "0.3.0") == "- updates\n- rollback"
    assert update.notes_for(changelog, "0.9.9") == ""


# ---- the download ------------------------------------------------------------

def artifact(payload=PAYLOAD) -> update.Artifact:
    return update.parse(manifest(payload=payload)).artifacts[TARGET]


def test_a_download_is_kept_only_once_it_matches(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=PAYLOAD)))
    seen = []
    path = update.download(artifact(), tmp_path, client=client,
                           progress=lambda done, total: seen.append(done))
    assert path.read_bytes() == PAYLOAD and path.name == "YuriOS-0.3.0-x86_64.AppImage"
    assert seen[-1] == len(PAYLOAD) and not list(tmp_path.glob("*.part"))


def test_a_cut_off_download_resumes_where_it_stopped(tmp_path):
    (tmp_path / "YuriOS-0.3.0-x86_64.AppImage.part").write_bytes(PAYLOAD[:5000])
    asked = []

    def serve(request):
        asked.append(request.headers.get("range"))
        return httpx.Response(206, content=PAYLOAD[5000:])

    update.download(artifact(), tmp_path, client=httpx.Client(transport=httpx.MockTransport(serve)))
    assert asked == ["bytes=5000-"]
    assert (tmp_path / "YuriOS-0.3.0-x86_64.AppImage").read_bytes() == PAYLOAD


def test_a_server_that_ignores_the_range_starts_it_again(tmp_path):
    (tmp_path / "YuriOS-0.3.0-x86_64.AppImage.part").write_bytes(b"x" * 100)
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=PAYLOAD)))
    assert update.download(artifact(), tmp_path, client=client).read_bytes() == PAYLOAD


def test_a_download_that_does_not_match_is_deleted(tmp_path):
    client = httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(200, content=b"x" * len(PAYLOAD))))
    with pytest.raises(update.UpdateError, match="checksum"):
        update.download(artifact(), tmp_path, client=client)
    assert list(tmp_path.iterdir()) == []


# ---- snapshots ---------------------------------------------------------------

def house(root: Path) -> Path:
    (root / "data" / "characters" / "yuri").mkdir(parents=True)
    (root / "data" / "characters" / "yuri" / "memory.md").write_text("she likes rain")
    (root / ".env").write_text("OWNER_TOKEN=x\n")
    (root / "models").mkdir()
    (root / "models" / "huge.gguf").write_bytes(b"w" * 1000)
    (root / ".yurios").mkdir()
    (root / ".yurios" / "yurios.log").write_text("log")
    (root / ".yurios" / "desktop.json").write_text("{}")
    return root


def test_a_snapshot_holds_her_data_and_not_weights_logs_or_updates(tmp_path):
    root = house(tmp_path)
    made = update.snapshot(root, "0.2.0-to-0.3.0")
    import tarfile
    names = set(tarfile.open(made).getnames())
    assert "data/characters/yuri/memory.md" in names and ".env" in names
    assert ".yurios/desktop.json" in names
    assert not any(n.startswith(("models", ".yurios/updates", ".yurios/yurios.log"))
                   for n in names)
    assert update.snapshot_size(root) < 1000


def test_restoring_puts_the_data_back_and_sets_aside_what_it_replaces(tmp_path):
    root = house(tmp_path)
    made = update.snapshot(root, "before")
    (root / "data" / "characters" / "yuri" / "memory.md").write_text("changed by 0.3")
    (root / "data" / "new.json").write_text("{}")
    aside = update.restore(root, made)
    assert (root / "data" / "characters" / "yuri" / "memory.md").read_text() == "she likes rain"
    assert not (root / "data" / "new.json").exists()
    assert (aside / "data" / "new.json").exists()                      # set aside, not lost
    assert made.exists() and (root / "models" / "huge.gguf").exists()  # untouched


# ---- applying ----------------------------------------------------------------

class Programs:
    """A fake runner: how each program file answers each command."""

    def __init__(self, *, new_version="0.3.0", new_starts=True, on_new_start=None):
        self.calls: list[tuple[str, str]] = []
        self.new_version, self.new_starts, self.on_new_start = new_version, new_starts, on_new_start

    def __call__(self, argv, timeout):
        program, command = Path(argv[0]), argv[1]
        self.calls.append((program.name, command))
        newer = "0.3.0" in program.name
        if command == "--version":
            return subprocess.CompletedProcess(argv, 0, f"YuriOS {self.new_version if newer else '0.2.0'}\n", "")
        if command == "start" and newer:
            if self.on_new_start:
                self.on_new_start()
            return subprocess.CompletedProcess(argv, 0 if self.new_starts else 1, "",
                                               "" if self.new_starts else "she did not come up")
        return subprocess.CompletedProcess(argv, 0, "", "")


def setup_apply(tmp_path, runner, running=True):
    root = house(tmp_path / "home")
    apps = tmp_path / "Downloads"
    apps.mkdir()
    old = apps / "YuriOS-0.2.0-x86_64.AppImage"
    old.write_bytes(b"old program")
    staged = update.updates_dir(root) / "downloads" / "YuriOS-0.3.0-x86_64.AppImage"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(PAYLOAD)
    return root, old, update.Apply(root=root, old=old, staged=staged, version="0.3.0",
                                   from_version="0.2.0", from_layout=1, run=runner,
                                   is_running=lambda: running)


def test_an_update_puts_the_new_program_in_place_and_keeps_the_old_one(tmp_path):
    runner = Programs()
    root, old, job = setup_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "done" and state["was_running"] is True
    new = old.parent / "YuriOS-0.3.0-x86_64.AppImage"
    assert new.read_bytes() == PAYLOAD and not old.exists()
    assert (update.updates_dir(root) / "programs" / old.name).read_bytes() == b"old program"
    assert Path(state["snapshot"]).is_file() and not job.staged.exists()
    assert runner.calls == [(job.staged.name, "--version"), (old.name, "stop"),
                            (new.name, "start")]
    assert update.read_state(root)["phase"] == "done"


def test_a_house_that_was_stopped_is_left_stopped(tmp_path):
    runner = Programs()
    _, old, job = setup_apply(tmp_path, runner, running=False)
    assert job.go()["phase"] == "done"
    assert (old.name, "stop") not in runner.calls
    assert runner.calls[-1] == ("YuriOS-0.3.0-x86_64.AppImage", "stop")   # started to check


def test_a_new_program_that_does_not_run_changes_nothing(tmp_path):
    runner = Programs(new_version="0.2.9")
    root, old, job = setup_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "failed" and "nothing was changed" in state["error"]
    assert old.read_bytes() == b"old program" and runner.calls == [(job.staged.name, "--version")]
    assert not (update.updates_dir(root) / "snapshots").exists()


def test_a_new_program_that_does_not_start_is_undone(tmp_path):
    runner = Programs(new_starts=False)
    root, old, job = setup_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "rolled-back" and "did not come up" in state["error"]
    assert old.read_bytes() == b"old program"
    assert not (old.parent / "YuriOS-0.3.0-x86_64.AppImage").exists()
    assert runner.calls[-1] == (old.name, "start")
    assert "set_aside" not in state                     # the data never moved on


def test_data_the_failed_version_moved_on_is_restored(tmp_path):
    memory = tmp_path / "home" / "data" / "characters" / "yuri" / "memory.md"

    def migrate():
        memory.write_text("rewritten by 0.3")
        (memory.parents[3] / ".yurios" / "data-layout.json").write_text(
            json.dumps({"layout": 2, "applied": []}))

    root, old, job = setup_apply(tmp_path, Programs(new_starts=False, on_new_start=migrate))
    state = job.go()
    assert state["phase"] == "rolled-back"
    assert memory.read_text() == "she likes rain"
    assert datalayout.read(root)["layout"] == 1
    assert (Path(state["set_aside"]) / "data" / "characters" / "yuri" / "memory.md").exists()


# ---- an apply cut off part-way -------------------------------------------------

def cut_off(tmp_path, phase):
    root, old, job = setup_apply(tmp_path, Programs())
    job.state = {"from_version": "0.2.0", "to_version": "0.3.0", "from_layout": 1,
                 "old": str(old), "new": str(job.new), "kept": str(job.kept)}
    job.phase(phase)
    return root, old, job


def test_cut_off_before_the_swap_nothing_changed(tmp_path):
    root, old, _ = cut_off(tmp_path, "snapshot")
    (update.updates_dir(root) / "snapshots").mkdir(parents=True)
    (update.updates_dir(root) / "snapshots" / "x.tar.part").write_bytes(b"half")
    assert "nothing was changed" in update.recover(root, old)
    assert update.read_state(root)["phase"] == "failed"
    assert not list((update.updates_dir(root) / "snapshots").iterdir())


def test_cut_off_mid_swap_the_new_program_finishes_it(tmp_path):
    root, old, job = cut_off(tmp_path, "swapping")
    update._place(job.staged, job.new)                 # the new one landed; the old is still there
    update.recover(root, job.new)
    assert update.read_state(root)["phase"] == "done"
    assert not old.exists() and job.kept.read_bytes() == b"old program"


def test_cut_off_mid_swap_the_old_program_keeps_itself(tmp_path):
    root, old, job = cut_off(tmp_path, "swapping")
    update._place(job.staged, job.new)
    update.recover(root, old)
    assert update.read_state(root)["phase"] == "rolled-back"
    assert old.exists() and not job.new.exists()


# ---- rolling back ----------------------------------------------------------------

def updated(tmp_path):
    root, old, job = setup_apply(tmp_path, Programs())
    job.go()
    return root, job.new


def test_rollback_puts_the_previous_program_back(tmp_path):
    root, new = updated(tmp_path)
    calls = Programs()
    result = update.rollback(root, new, run=calls, is_running=lambda: True)
    previous = new.parent / "YuriOS-0.2.0-x86_64.AppImage"
    assert previous.read_bytes() == b"old program" and not new.exists()
    assert (update.updates_dir(root) / "programs" / new.name).exists()   # can go forward again
    assert calls.calls == [(new.name, "stop"), (previous.name, "start")]
    assert result["to"] == previous.name
    state = update.read_state(root)
    assert state["phase"] == "rolled-back" and state["rolled_back_to_version"] == "0.2.0"


def test_a_release_files_version_is_read_from_its_name():
    assert update.version_of("YuriOS-0.2.1-x86_64.AppImage") == "0.2.1"
    assert update.version_of("YuriOS-1.0.0rc1-x86_64.AppImage") == "1.0.0rc1"
    assert update.version_of("something-else.AppImage") is None


def test_rollback_past_a_data_change_needs_the_snapshot_and_says_why(tmp_path):
    root, new = updated(tmp_path)
    (root / datalayout.RECORD).write_text(json.dumps({"layout": 2, "applied": []}))
    with pytest.raises(update.UpdateError, match="--restore-data"):
        update.rollback(root, new, run=Programs(), is_running=lambda: False)
    memory = root / "data" / "characters" / "yuri" / "memory.md"
    memory.write_text("since the update")
    result = update.rollback(root, new, restore_data=True, run=Programs(),
                             is_running=lambda: False)
    assert memory.read_text() == "she likes rain"
    assert (Path(result["set_aside"]) / "data" / "characters" / "yuri" / "memory.md"
            ).read_text() == "since the update"


def test_with_nothing_to_go_back_to_it_says_so(tmp_path):
    with pytest.raises(update.UpdateError, match="no previous version"):
        update.rollback(house(tmp_path), tmp_path / "x.AppImage", run=Programs())


# ---- the command -----------------------------------------------------------------

def test_a_checkout_is_told_to_use_git(capsys, monkeypatch):
    monkeypatch.setattr(update_cli.paths, "packaged", lambda: False)
    import argparse
    assert update_cli.command_update(argparse.Namespace(update_action="install")) == 0
    assert "git pull" in capsys.readouterr().out


def test_a_test_feed_on_this_machine_may_be_plain_http_and_nothing_else_may():
    local = manifest(url="http://127.0.0.1:8099/YuriOS-0.3.0-x86_64.AppImage")
    assert update.parse(local).artifacts[TARGET].url.startswith("http://127.0.0.1:")
    with pytest.raises(update.UpdateError):
        update.parse(manifest(url="http://127.0.0.1.evil.example/x"))
    with pytest.raises(update.UpdateError, match="https"):
        update.fetch(httpx.Client(), "http://feed.example/yurios-release.json")



def test_an_update_that_fails_keeps_the_rollback_the_last_one_left(tmp_path):
    """0.2.0 → 0.3.0 kept 0.2.0; then 0.3.0 → 0.4.0 doesn't start. Undoing it
    must leave 0.2.0 kept, not delete it to make room for a swap that failed."""
    root, new = updated(tmp_path)
    programs = update.updates_dir(root) / "programs"
    assert [p.name for p in programs.iterdir()] == ["YuriOS-0.2.0-x86_64.AppImage"]
    staged = update.updates_dir(root) / "downloads" / "YuriOS-0.4.0-x86_64.AppImage"
    staged.write_bytes(b"newest")

    def runner(argv, timeout):
        program, command = Path(argv[0]).name, argv[1]
        if command == "--version":
            return subprocess.CompletedProcess(argv, 0, "YuriOS 0.4.0\n", "")
        failed = command == "start" and "0.4.0" in program
        return subprocess.CompletedProcess(argv, 1 if failed else 0, "", "no")

    job = update.Apply(root=root, old=new, staged=staged, version="0.4.0",
                       from_version="0.3.0", from_layout=1, run=runner,
                       is_running=lambda: True)
    assert job.go()["phase"] == "rolled-back"
    assert sorted(p.name for p in programs.iterdir()) == ["YuriOS-0.2.0-x86_64.AppImage"]
    assert new.read_bytes() == PAYLOAD
    assert not (update.updates_dir(root) / "retiring").exists()


def test_a_cut_off_swap_puts_the_set_aside_program_back(tmp_path):
    root, new = updated(tmp_path)
    retiring = update.updates_dir(root) / "retiring"
    retiring.mkdir()
    kept = update.updates_dir(root) / "programs" / "YuriOS-0.2.0-x86_64.AppImage"
    kept.rename(retiring / kept.name)
    update.write_state(root, {"phase": "swapping", "old": str(new),
                              "new": str(new.parent / "YuriOS-0.4.0-x86_64.AppImage"),
                              "kept": str(kept.parent / new.name), "pid": 0})
    update.recover(root, new)
    assert kept.is_file() and not retiring.exists()


def test_a_second_install_while_one_holds_the_lock_changes_nothing(tmp_path, monkeypatch,
                                                                    capsys):
    from yurios import update_cli
    root = house(tmp_path / "home")
    monkeypatch.setattr(update_cli, "_root", lambda: root)
    update.write_state(root, {"phase": "done", "to_version": "0.2.0"})
    with update.update_lock(root):
        assert update_cli._install(type("Args", (), {"yes": True})()) == 1
    assert "already running" in capsys.readouterr().err
    assert update.read_state(root)["phase"] == "done"


def test_the_outcome_is_worded_for_a_person():
    from yurios import update_cli
    failed = update_cli._outcome({"phase": "rolled-back", "from_version": "0.2.0",
                                  "error": "The new version didn't start: no display."})
    assert failed == ("YuriOS wasn't updated",
                      "The new version didn't start: no display. YuriOS 0.2.0 is back.")
    assert update_cli._outcome({"phase": "rolled-back", "rolled_back_to_version": "0.2.1"}) \
        == ("Back on YuriOS 0.2.1", "")
    assert update_cli._sentence(*failed) == ("YuriOS wasn't updated. The new version didn't "
                                             "start: no display. YuriOS 0.2.0 is back.")


# ---- the Windows install: version folders and `current` (SPEC §45.9) ---------
#
# Junctions are Windows'; here `current` is a symbolic link, which winsetup
# makes and removes the same way. A "program" is a folder whose python.exe the
# fake runner answers for.

class Folders:
    """Answers `<folder>/python/python.exe -m yurios <command>` like Programs."""

    def __init__(self, *, new_version="0.3.0", new_starts=True):
        self.calls: list[tuple[str, str]] = []
        self.new_version, self.new_starts = new_version, new_starts

    def __call__(self, argv, timeout):
        folder, command = Path(argv[0]).parent.parent, argv[3]
        assert argv[1:3] == ["-m", "yurios"]
        self.calls.append((folder.name, command))
        newer = folder.name == "app-0.3.0"
        if command == "--version":
            return subprocess.CompletedProcess(
                argv, 0, f"YuriOS {self.new_version if newer else '0.2.0'}\n", "")
        if command == "start" and newer and not self.new_starts:
            return subprocess.CompletedProcess(argv, 1, "", "she did not come up")
        return subprocess.CompletedProcess(argv, 0, "", "")


def windows_install(tmp_path):
    from yurios import winsetup

    base = tmp_path / "Programs" / "YuriOS"
    old = base / "app-0.2.0"
    (old / "python").mkdir(parents=True)
    (old / "python" / "python.exe").write_bytes(b"old")
    winsetup.point_current(base, old)
    return base, old


def release_zip(path: Path, folder="app-0.3.0", extra: dict | None = None) -> Path:
    import zipfile

    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as bundle:
        bundle.writestr(f"{folder}/python/python.exe", "new")
        bundle.writestr(f"{folder}/program/yurios/__init__.py", "")
        for name, text in (extra or {}).items():
            bundle.writestr(name, text)
    return path


def setup_folder_apply(tmp_path, runner, running=True):
    root = house(tmp_path / "home")
    base, old = windows_install(tmp_path)
    staged = release_zip(update.updates_dir(root) / "downloads" / "YuriOS-0.3.0-windows-x64.zip")
    job = update.FolderApply(root=root, old=old, staged=staged, version="0.3.0",
                             from_version="0.2.0", from_layout=1, run=runner,
                             is_running=lambda: running)
    return root, base, old, job


def test_a_windows_update_unpacks_beside_the_old_version_and_points_current_at_it(tmp_path):
    from yurios import winsetup

    (tmp_path / "Programs" / "YuriOS" / "app-0.1.0").mkdir(parents=True)   # from before
    runner = Folders()
    root, base, old, job = setup_folder_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "done" and state["kind"] == "folders"
    new = base / "app-0.3.0"
    assert winsetup.current(base) == new.resolve()
    assert (new / "python" / "python.exe").read_text() == "new"
    assert old.is_dir()                                  # kept in place, for a rollback
    assert not (base / "app-0.1.0").exists()             # older than both: pruned
    assert not job.staged.exists() and Path(state["snapshot"]).is_file()
    assert runner.calls == [("app-0.3.0", "--version"), ("app-0.2.0", "stop"),
                            ("app-0.3.0", "start")]


def test_a_windows_version_that_does_not_answer_is_deleted_and_nothing_changes(tmp_path):
    from yurios import winsetup

    root, base, old, job = setup_folder_apply(tmp_path, Folders(new_version="0.2.9"))
    state = job.go()
    assert state["phase"] == "failed" and "nothing was changed" in state["error"]
    assert not (base / "app-0.3.0").exists()
    assert winsetup.current(base) == old.resolve()


def test_a_windows_version_that_does_not_start_is_undone(tmp_path):
    from yurios import winsetup

    runner = Folders(new_starts=False)
    root, base, old, job = setup_folder_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "rolled-back" and "did not come up" in state["error"]
    assert winsetup.current(base) == old.resolve()
    assert not (base / "app-0.3.0").exists()
    assert runner.calls[-1] == ("app-0.2.0", "start")


def test_a_zip_that_is_not_the_releases_folder_is_refused(tmp_path):
    root, base, old, job = setup_folder_apply(tmp_path, Folders())
    release_zip(job.staged, extra={"../outside.txt": "x"})
    state = job.go()
    assert state["phase"] == "failed" and "unpacked" in state["error"]
    assert not (base / "app-0.3.0").exists() and not (base.parent / "outside.txt").exists()


@pytest.mark.parametrize("phase, running_new, current_after, outcome", [
    ("snapshot", False, "app-0.2.0", "failed"),
    ("swapping", False, "app-0.2.0", "rolled-back"),     # cut off mid-swap, old relaunched
    ("starting", True, "app-0.3.0", "done"),             # the new one is what came back up
])
def test_a_cut_off_windows_update_is_finished_or_undone(tmp_path, phase, running_new,
                                                        current_after, outcome):
    from yurios import winsetup

    root, base, old, job = setup_folder_apply(tmp_path, Folders())
    new = base / "app-0.3.0"
    update.unpack(job.staged, new)
    if phase in ("swapping", "starting"):
        winsetup.point_current(base, new)
    update.write_state(root, {"phase": phase, "kind": "folders", "old": str(old),
                              "new": str(new), "kept": str(old), "pid": 1})
    update.recover(root, new if running_new else old)
    assert update.read_state(root)["phase"] == outcome
    assert winsetup.current(base) == (base / current_after).resolve()
    assert new.exists() is running_new and old.is_dir()


def test_a_windows_rollback_points_current_back_and_keeps_both(tmp_path):
    from yurios import winsetup

    runner = Folders()
    root, base, old, job = setup_folder_apply(tmp_path, runner)
    assert job.go()["phase"] == "done"
    new = base / "app-0.3.0"
    assert update.previous_program(root, new) == old
    result = update.rollback(root, new, run=runner, is_running=lambda: True)
    assert winsetup.current(base) == old.resolve() and new.is_dir()
    assert result["to"] == "app-0.2.0" and runner.calls[-1] == ("app-0.2.0", "start")
    assert update.read_state(root)["rolled_back_to_version"] == "0.2.0"


def test_a_windows_version_folder_names_its_version():
    assert update.version_of("app-0.2.1") == "0.2.1"
    assert update.version_of("app-1.0.0rc1") == "1.0.0rc1"
    assert update.version_of("app-") is None


def test_a_windows_update_whose_snapshot_fails_changes_nothing_and_starts_her_again(
        tmp_path, monkeypatch):
    from yurios import winsetup

    runner = Folders()
    root, base, old, job = setup_folder_apply(tmp_path, runner)

    def no_room(root, label):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(update, "snapshot", no_room)
    state = job.go()
    assert state["phase"] == "failed" and "nothing was changed" in state["error"]
    assert winsetup.current(base) == old.resolve() and not (base / "app-0.3.0").exists()
    assert runner.calls[-2:] == [("app-0.2.0", "stop"), ("app-0.2.0", "start")]


def test_room_counts_only_what_is_left_to_download_and_what_a_windows_zip_unpacks_to(tmp_path):
    root = house(tmp_path / "home")
    artifact = update.Artifact("windows-x86_64", "YuriOS-0.3.0-windows-x64.zip", "https://x",
                               1000, "0" * 64)
    base = update.snapshot_size(root) + update.SPARE_BYTES
    assert update.room_needed(root, artifact) == base + 1000
    assert update.room_needed(root, artifact, unpacked=True) == base + 1000 + 2500
    downloads = update.updates_dir(root) / "downloads"
    downloads.mkdir(parents=True)
    (downloads / (artifact.name + ".part")).write_bytes(b"x" * 400)
    assert update.room_needed(root, artifact) == base + 600
    (downloads / artifact.name).write_bytes(b"x" * 1000)
    assert update.room_needed(root, artifact, unpacked=True) == base + 2500


# ---- the macOS app (SPEC §45.10) ------------------------------------------------
# An "app" is a folder with an entry point and a build file naming its version;
# the fake runner answers for whichever app an entry point is inside.

class Apps:
    """Answers `<app>/Contents/MacOS/YuriOS <command>` by the app's own version."""

    def __init__(self, *, new_version="0.3.0", new_starts=True):
        self.calls: list[tuple[str, str, str]] = []
        self.new_version, self.new_starts = new_version, new_starts

    def __call__(self, argv, timeout):
        app, command = Path(argv[0]).parents[2], argv[1]
        assert Path(argv[0]).relative_to(app).as_posix() == "Contents/MacOS/YuriOS"
        version = update.app_version(app)
        self.calls.append((app.name, version, command))
        if command == "--version":
            said = self.new_version if version == "0.3.0" else version
            return subprocess.CompletedProcess(argv, 0, f"YuriOS {said}\n", "")
        if command == "start" and version == "0.3.0" and not self.new_starts:
            return subprocess.CompletedProcess(argv, 1, "", "she did not come up")
        return subprocess.CompletedProcess(argv, 0, "", "")


def make_app(folder: Path, version: str) -> Path:
    from yurios import macsetup

    program = folder / "Contents" / "Resources" / "program" / "yurios"
    program.mkdir(parents=True)
    (program / "_build.json").write_text(json.dumps({"version": version,
                                                     "target": "macos-arm64"}))
    entry = macsetup.executable(folder)
    entry.parent.mkdir(parents=True)
    entry.write_text(version)
    entry.chmod(0o755)
    (folder / "Contents" / "Resources" / "python" / "bin").mkdir(parents=True)
    (folder / "Contents" / "Resources" / "python" / "bin" / "python3").symlink_to("python3.12")
    return folder


def release_tar(path: Path, version="0.3.0", *, extra: dict | None = None,
                link: str | None = None) -> Path:
    import io
    import tarfile

    import shutil

    shutil.rmtree(path.parent / f"built-{version}", ignore_errors=True)
    built = make_app(path.parent / f"built-{version}" / "YuriOS.app", version)
    with tarfile.open(path, "w:gz") as archive:
        archive.add(built, arcname="YuriOS.app")
        for name, text in (extra or {}).items():
            data = text.encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        if link:
            info = tarfile.TarInfo("YuriOS.app/Contents/escape")
            info.type, info.linkname = tarfile.SYMTYPE, link
            archive.addfile(info)
    return path


def setup_bundle_apply(tmp_path, runner, running=True):
    root = house(tmp_path / "home")
    old = make_app(tmp_path / "Applications" / "YuriOS.app", "0.2.0")
    staged = release_tar(update.updates_dir(root) / "downloads"
                         / "YuriOS-0.3.0-macos-arm64.tar.gz")
    job = update.BundleApply(root=root, old=old, staged=staged, version="0.3.0",
                             from_version="0.2.0", from_layout=1, run=runner,
                             is_running=lambda: running)
    return root, old, job


def test_a_mac_update_puts_the_new_app_at_the_apps_own_path_and_keeps_the_old(tmp_path):
    runner = Apps()
    root, old, job = setup_bundle_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "done" and state["kind"] == "bundle"
    assert update.app_version(old) == "0.3.0"                       # same path, new app
    assert (old / "Contents/Resources/python/bin/python3").readlink() == Path("python3.12")
    assert {(p.stat().st_mode & 0o777) for p in [old, *old.rglob("*")] if p.is_dir()} == {0o755}
    kept = update.updates_dir(root) / "programs" / "YuriOS-0.2.0-macos-arm64.app"
    assert update.app_version(kept) == "0.2.0"
    assert not (old.parent / ".YuriOS-0.3.0.app").exists()
    assert not job.staged.exists() and Path(state["snapshot"]).is_file()
    assert runner.calls == [(".YuriOS-0.3.0.app", "0.3.0", "--version"),
                            ("YuriOS.app", "0.2.0", "stop"), ("YuriOS.app", "0.3.0", "start")]
    assert update.previous_program(root, old) == kept


def test_a_mac_app_that_does_not_answer_is_deleted_and_nothing_changes(tmp_path):
    root, old, job = setup_bundle_apply(tmp_path, Apps(new_version="0.2.9"))
    state = job.go()
    assert state["phase"] == "failed" and "nothing was changed" in state["error"]
    assert update.app_version(old) == "0.2.0"
    assert sorted(p.name for p in old.parent.iterdir()) == ["YuriOS.app"]


def test_a_mac_app_that_does_not_start_is_undone(tmp_path):
    runner = Apps(new_starts=False)
    root, old, job = setup_bundle_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "rolled-back" and "did not come up" in state["error"]
    assert update.app_version(old) == "0.2.0"
    assert sorted(p.name for p in old.parent.iterdir()) == ["YuriOS.app"]
    assert not any((update.updates_dir(root) / "programs").iterdir())
    assert runner.calls[-1] == ("YuriOS.app", "0.2.0", "start")


@pytest.mark.parametrize("extra, link", [({"elsewhere.txt": "x"}, None),
                                         ({"YuriOS.app/../../outside.txt": "x"}, None),
                                         (None, "/etc/passwd"),
                                         (None, "../../../outside")])
def test_an_archive_that_is_not_one_app_or_reaches_outside_it_is_refused(tmp_path, extra, link):
    root, old, job = setup_bundle_apply(tmp_path, Apps())
    release_tar(job.staged, extra=extra, link=link)
    state = job.go()
    assert state["phase"] == "failed" and "unpacked" in state["error"]
    assert update.app_version(old) == "0.2.0"
    assert sorted(p.name for p in old.parent.iterdir()) == ["YuriOS.app"]
    assert not (tmp_path / "outside.txt").exists()


@pytest.mark.parametrize("phase, swapped, kept, running_new, version_after, outcome", [
    ("snapshot", False, False, False, "0.2.0", "failed"),
    ("swapping", True, False, False, "0.2.0", "rolled-back"),   # exchanged, old relaunched
    ("swapping", True, False, True, "0.3.0", "done"),           # exchanged, new came up
    ("starting", True, True, True, "0.3.0", "done"),
    ("starting", True, True, False, "0.2.0", "rolled-back"),
])
def test_a_cut_off_mac_update_is_finished_or_undone(tmp_path, phase, swapped, kept,
                                                    running_new, version_after, outcome):
    root, old, job = setup_bundle_apply(tmp_path, Apps())
    update.unpack_app(job.staged, job.unpacked)
    if swapped:
        update.exchange(old, job.unpacked)
    if kept:
        update._move(job.unpacked, job.kept)
    update.write_state(root, {"phase": phase, "kind": "bundle", "old": str(old),
                              "new": str(old), "kept": str(job.kept), "to_version": "0.3.0",
                              "pid": 1})
    # What came back up: the app at its path (the new one, if it was exchanged in),
    # or something else (None), which finishes nothing.
    update.recover(root, old if running_new else None)
    assert update.read_state(root)["phase"] == outcome
    assert update.app_version(old) == version_after
    assert not job.unpacked.exists()
    if outcome == "done":
        assert update.app_version(job.kept) == "0.2.0"


def test_a_mac_rollback_exchanges_the_kept_app_back_and_keeps_the_newer(tmp_path):
    runner = Apps()
    root, old, job = setup_bundle_apply(tmp_path, runner)
    assert job.go()["phase"] == "done"
    result = update.rollback(root, old, run=runner, is_running=lambda: True)
    assert update.app_version(old) == "0.2.0" and result["program"] == str(old)
    newer = update.updates_dir(root) / "programs" / "YuriOS-0.3.0-macos-arm64.app"
    assert update.app_version(newer) == "0.3.0"
    assert not (update.updates_dir(root) / "programs" / "YuriOS-0.2.0-macos-arm64.app").exists()
    assert runner.calls[-1] == ("YuriOS.app", "0.2.0", "start")
    assert update.previous_program(root, old) == newer          # and forward again


def test_exchange_swaps_two_folders(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    (a / "one").mkdir(parents=True)
    (b / "two").mkdir(parents=True)
    update.exchange(a, b)
    assert (a / "two").is_dir() and (b / "one").is_dir()


def test_a_mac_app_is_run_by_its_entry_point_and_names_its_version():
    app = Path("/Applications/YuriOS.app")
    assert update.program_argv(app) == ["/Applications/YuriOS.app/Contents/MacOS/YuriOS"]
    assert update.version_of("YuriOS-0.2.0-macos-arm64.app") == "0.2.0"


def test_timeout_during_start_triggers_rollback_instead_of_escaping(tmp_path):
    """Finding 8: TimeoutExpired during new start must roll back cleanly."""
    def runner(argv, timeout):
        cmd = argv[-1]
        if cmd == "--version":
            return subprocess.CompletedProcess(argv, 0, "YuriOS 0.3.0\n", "")
        if cmd == "start" and "0.3.0" in argv[0]:
            raise subprocess.TimeoutExpired(argv, timeout)
        return subprocess.CompletedProcess(argv, 0, "", "")

    root, old, job = setup_apply(tmp_path, runner)
    state = job.go()
    assert state["phase"] == "rolled-back"
    assert "timed out" in state["error"]
    assert old.is_file() and not job.new.exists()


def test_recover_restores_data_snapshot_after_layout_upgrade(tmp_path):
    """Finding 9: crash recovery rollback must restore snapshot when layout advanced."""
    root, old, job = setup_apply(tmp_path, Programs())
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "data" / "note.txt").write_text("before", encoding="utf-8")
    (root / datalayout.RECORD).write_text(json.dumps({"layout": 1, "applied": []}))
    snap = update.snapshot(root, "0.2.0-to-0.3.0")
    # Simulate new version advancing data layout and modifying data before crash.
    (root / "data" / "note.txt").write_text("upgraded", encoding="utf-8")
    (root / datalayout.RECORD).write_text(json.dumps({"layout": 2, "applied": []}))
    new = job.new
    new.write_bytes(b"new")
    kept = job.kept
    kept.parent.mkdir(parents=True, exist_ok=True)
    old.replace(kept)
    update.write_state(root, {
        "phase": "starting", "kind": "file", "from_layout": 1,
        "snapshot": str(snap), "old": str(old), "new": str(new), "kept": str(kept),
        "to_version": "0.3.0", "pid": 1,
    })
    update.recover(root, None)
    assert update.read_state(root)["phase"] == "rolled-back"
    assert datalayout.read(root)["layout"] == 1
    assert (root / "data" / "note.txt").read_text(encoding="utf-8") == "before"


def test_try_suppresses_desktop_entry_refresh_and_staging_paths_skip_refresh(tmp_path, monkeypatch):
    """Finding 10: preflight --version must not rewrite desktop/LaunchAgent entries."""
    import os

    from yurios import cli, launcher

    seen_env = []

    def runner(argv, timeout):
        seen_env.append(os.environ.get("YURIOS_NO_REFRESH"))
        return subprocess.CompletedProcess(argv, 0, "YuriOS 0.3.0\n", "")

    root, old, job = setup_apply(tmp_path, runner, running=False)
    assert job._try(job.staged) == ""
    assert seen_env == ["1"]
    assert "YURIOS_NO_REFRESH" not in os.environ

    refreshed = []
    monkeypatch.setattr(launcher, "launch_path",
                        lambda: tmp_path / ".yurios" / "updates" / "downloads" / "YuriOS-0.3.0.AppImage")
    monkeypatch.setattr(launcher, "refresh_entries", lambda: refreshed.append(True))
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert refreshed == []


def test_rollback_checks_snapshot_before_stopping_and_checks_stop_start_errors(tmp_path):
    """Finding 11: rollback validates snapshot first and respects stop/start failures."""
    root, old, _job = setup_apply(tmp_path, Programs())
    kept = update.updates_dir(root) / "programs" / "YuriOS-0.1.0-x86_64.AppImage"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_bytes(b"old")
    calls = []

    def stop_fails(argv, timeout):
        calls.append(argv[-1])
        return subprocess.CompletedProcess(argv, 1, "", "refused to stop")

    # Missing snapshot must fail BEFORE calling stop
    with pytest.raises(update.UpdateError, match="no snapshot"):
        update.rollback(root, old, restore_data=True, run=stop_fails, is_running=lambda: True)
    assert calls == []

    # Stop failure must raise without swapping programs
    with pytest.raises(update.UpdateError, match="couldn't be stopped"):
        update.rollback(root, old, restore_data=False, run=stop_fails, is_running=lambda: True)
    assert old.is_file() and kept.is_file()

    # Start failure must raise and write phase="failed"
    def start_fails(argv, timeout):
        return subprocess.CompletedProcess(argv, 1 if argv[-1] == "start" else 0, "", "crash")

    with pytest.raises(update.UpdateError, match="didn't start"):
        update.rollback(root, old, restore_data=False, run=start_fails, is_running=lambda: True)
    assert update.read_state(root)["phase"] == "failed"


def test_failed_stop_abandons_unpacked_folder_and_install_preserves_rollback_metadata(tmp_path, monkeypatch):
    """Findings 12, 16, 17: failed stop cleans staged folder; no-op install keeps rollback metadata; notify runs unlocked."""
    from types import SimpleNamespace

    from yurios import launcher, update_cli

    def stop_refused(argv, timeout):
        cmd = argv[3]
        if cmd == "--version":
            return subprocess.CompletedProcess(argv, 0, "YuriOS 0.3.0\n", "")
        if cmd == "stop":
            return subprocess.CompletedProcess(argv, 1, "", "still busy")
        return subprocess.CompletedProcess(argv, 0, "", "")

    # Finding 16: failed stop abandons unpacked folder so previous_program isn't poisoned
    root, _base, old, job = setup_folder_apply(tmp_path, stop_refused)
    state = job.go()
    assert state["phase"] == "failed"
    assert not job.new.exists()
    assert update.previous_program(root, old) is None

    # Finding 17: no-op install preserves from_layout / snapshot / old in state.json
    update.write_state(root, {
        "phase": "done", "from_layout": 2, "snapshot": "/tmp/snap.tar", "old": str(old),
    })
    monkeypatch.setattr(update_cli, "_root", lambda: root)
    monkeypatch.setattr(update_cli, "_fetch", lambda: update.Offer(
        verdict="current", current="0.3.0",
        release=update.Release(version="0.3.0", date="2026-12-21", notes="", layout=2, artifacts={}),
        artifact=None,
    ))
    assert update_cli._install(SimpleNamespace(yes=True)) == 0
    after = update.read_state(root)
    assert after["from_layout"] == 2
    assert after["snapshot"] == "/tmp/snap.tar"
    assert after["old"] == str(old)

    # Finding 12: _apply releases update_lock BEFORE calling launcher.notify()
    lock_held_during_notify = []
    monkeypatch.setattr(update, "running_program", lambda: old)
    monkeypatch.setattr(update, "FolderApply", lambda **kw: SimpleNamespace(
        go=lambda: {"phase": "done", "to_version": "0.4.0"}))
    def check_unlocked(title, body):
        with update.update_lock(root) as mine:
            lock_held_during_notify.append(not mine)
    monkeypatch.setattr(launcher, "notify", check_unlocked)
    assert update_cli._apply(tmp_path / "staged.zip", "0.4.0") == 0
    assert lock_held_during_notify == [False]


def test_unattended_source_uninstall_and_failed_start_graceful_stop(tmp_path, monkeypatch, capsys):
    """Findings 1 & 18: unattended uninstall doesn't shadow launcher; failed start uses request_stop."""
    import io
    import sys
    from types import SimpleNamespace

    from yurios import cli, daemon, paths, proc as processes

    # Finding 18: unattended uninstall returns 2 cleanly without AttributeError
    fake_venv = tmp_path / ".venv"
    (fake_venv / "bin").mkdir(parents=True)
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(paths, "packaged", lambda: False)
    monkeypatch.setattr(sys, "prefix", str(fake_venv))
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    rc = cli.command_uninstall(SimpleNamespace(yes=False))
    assert rc == 2
    assert "uninstall --yes" in capsys.readouterr().err

    # Finding 1: failed start signals graceful stop via processes.request_stop before terminate
    events = []
    class _FakeProc:
        pid = 4242
        def poll(self):
            return None
        def wait(self, timeout=None):
            events.append(("wait", timeout))
            return 0
        def terminate(self):
            events.append(("terminate",))

    from yurios.world.config import Config
    monkeypatch.setattr(cli, "_configured_cfg", lambda r: Config(
        port=8768, host="127.0.0.1", owner_token="", data_dir=tmp_path / "data", _env_file=None))
    monkeypatch.setattr(cli, "_pid_path", lambda r: tmp_path / "yurios.pid")
    monkeypatch.setattr(cli, "_read_pid", lambda p: None)
    monkeypatch.setattr(daemon, "unlocked_pid", lambda p: None)
    monkeypatch.setattr(daemon, "log_path", lambda r: tmp_path / "yurios.log")
    monkeypatch.setattr(daemon, "last_exit", lambda r: None)
    monkeypatch.setattr(cli, "_finish_cut_off_update", lambda r: None)
    monkeypatch.setattr(cli, "_wait_for_ready", lambda cfg, proc=None: "timed out")
    monkeypatch.setattr(processes, "spawn_detached", lambda *a, **kw: _FakeProc())
    monkeypatch.setattr(processes, "request_stop", lambda pid: events.append(("request_stop", pid)))
    assert cli.command_start(SimpleNamespace(foreground=False)) == 1
    assert ("request_stop", 4242) in events
    assert ("terminate",) not in events
