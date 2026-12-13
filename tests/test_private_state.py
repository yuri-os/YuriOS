"""Installation and startup on private and shared storage."""
import os
from pathlib import Path
import stat
import subprocess
import sys
from types import SimpleNamespace

from dotenv import dotenv_values
import pytest

from yurios import cli, doctor, envfile, models, private_state
from yurios.security import MIN_TOKEN_LENGTH, OwnerBoundary

ROOT = Path(__file__).resolve().parents[1]


def mode(path):
    return stat.S_IMODE(path.stat().st_mode)


def run_installer(root, **extra):
    script = (ROOT / "install.sh").read_text()
    start = script.index("prepare_local_state() {")
    body = script[start:script.index("\n}\n", start) + 3]
    run = subprocess.run(
        ["bash", "-ec", "umask 000\nlog() { echo \"$@\"; }\nENV_CREATED=false\n"
         + body + "prepare_local_state\nmkdir data-test; touch data-test/log\n"],
        cwd=root, env={"PATH": os.defpath, "PYTHON": sys.executable, **extra},
        text=True, capture_output=True, check=True)
    assert mode(root / "data-test") == 0o700
    assert mode(root / "data-test/log") == 0o600
    (root / "data-test/log").unlink()
    (root / "data-test").rmdir()
    return run.stdout + run.stderr


def test_native_installer_seeds_without_disclosing_and_preserves_on_upgrade(tmp_path):
    (tmp_path / ".env.example").write_bytes((ROOT / ".env.example").read_bytes())
    output = run_installer(tmp_path)
    path = tmp_path / ".env"
    token = dotenv_values(path)["OWNER_TOKEN"]
    assert token and len(token) >= MIN_TOKEN_LENGTH
    assert token not in output and "/auth?" not in output
    assert mode(path) == 0o600
    boundary = OwnerBoundary(token)
    assert boundary.authenticates({"authorization": f"Bearer {token}"})
    assert not boundary.authenticates({})
    original = path.read_bytes()
    path.chmod(0o644)
    assert token not in run_installer(tmp_path)
    assert path.read_bytes() == original
    assert mode(path) == 0o600


def test_injected_secret_is_neither_copied_nor_printed(tmp_path):
    (tmp_path / ".env.example").write_text("OWNER_TOKEN=\n")
    token = "an-externally-managed-token-of-sufficient-length"
    assert token not in run_installer(tmp_path, OWNER_TOKEN=token)
    assert dotenv_values(tmp_path / ".env")["OWNER_TOKEN"] == ""


def test_upgrade_keeps_a_tokenless_install_and_warns(tmp_path):
    path = tmp_path / ".env"
    path.write_text("HOST=127.0.0.1\nOWNER_TOKEN=\n")
    original = path.read_bytes()
    private_state.install(tmp_path)
    assert path.read_bytes() == original
    lines = private_state.permission_lines(tmp_path, SimpleNamespace(owner_token=""))
    assert "Other local accounts" in "\n".join(lines)


@pytest.mark.parametrize("relative", [
    ".env", ".yurios/yurios.log", "data/characters.json", "data/connections.json",
    "vault/state/conversation.jsonl", "tool-logs/calls.jsonl", "traces/prompts.jsonl",
    "corpus/turns.jsonl", "data/characters/yuri/vault/state/conversation.jsonl",
    "data/characters/yuri/traces/context.jsonl",
])
def test_upgrade_restricts_only_known_state(tmp_path, relative):
    path = tmp_path / relative
    path.parent.mkdir(exist_ok=True, parents=True)
    path.write_text("kept")
    path.chmod(0o664)
    other = path.with_name("unrelated")
    other.write_text("other")
    other.chmod(0o644)
    private_state.tighten(tmp_path)
    assert mode(path) == 0o600
    assert mode(path.parent) == 0o700
    assert path.read_text() == "kept"
    assert mode(other) == 0o644


def test_repair_never_chmods_links_or_their_targets(tmp_path):
    outside = tmp_path / "external"
    outside.mkdir()
    outside.chmod(0o755)
    secret = outside / "connections.json"
    secret.write_text("unrelated")
    secret.chmod(0o644)
    (tmp_path / "data").symlink_to(outside)
    (tmp_path / ".env").hardlink_to(secret)
    (tmp_path / ".yurios").mkdir()
    (tmp_path / ".yurios/yurios.log").symlink_to(secret)
    private_state.tighten(tmp_path)
    assert mode(outside) == 0o755
    assert mode(secret) == 0o644
    lines = "\n".join(private_state.permission_lines(tmp_path, SimpleNamespace(owner_token="set")))
    assert ".env" in lines and "data" in lines and ".yurios/yurios.log" in lines


def test_credentials_remain_private_through_rotation_save_and_removal(tmp_path):
    path = tmp_path / ".env"
    before = os.umask(0)
    try:
        envfile.update_env(path, {"OWNER_TOKEN": "a" * 43})
        assert mode(path) == 0o600
        path.chmod(0o644)
        envfile.update_env(path, {"OWNER_TOKEN": "b" * 43})
        assert mode(path) == 0o600
        models.update_env(path, {"LMSTUDIO_API_KEY": "fake"})
        assert mode(path) == 0o600
        envfile.remove_env(path, ["LMSTUDIO_API_KEY"])
        assert mode(path) == 0o600
        assert dotenv_values(path) == {"OWNER_TOKEN": "b" * 43}
    finally:
        os.umask(before)


def test_start_and_restart_protect_existing_and_new_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    path = tmp_path / ".env"
    token = "a" * 43
    path.write_text(f"OWNER_TOKEN={token}\n")
    monkeypatch.setattr(cli, "_read_pid", lambda path: None)
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    monkeypatch.setattr(cli, "_start_search_instance", lambda root: None)
    monkeypatch.setattr(cli, "_report_character_connections", lambda *a: None)
    monkeypatch.setattr(cli, "_report_tray", lambda cfg: None)
    monkeypatch.setattr(cli, "_wait_for_ready", lambda *a, **kw: None)
    log = tmp_path / ".yurios/yurios.log"

    def launch(*args, **kwargs):
        assert mode(path) == 0o600
        assert mode(log.parent) == 0o700
        log.touch()
        assert mode(log) == 0o600
        return SimpleNamespace(pid=1)

    monkeypatch.setattr(cli.subprocess, "Popen", launch)
    previous = os.umask(0)
    try:
        assert cli.main(["start"]) == 0
        log.chmod(0o666)
        log.parent.chmod(0o755)
        assert cli.main(["restart"]) == 0
        assert dotenv_values(path)["OWNER_TOKEN"] == token
    finally:
        assert os.umask(previous) == 0


def test_shared_storage_is_advisory_and_doctor_never_repairs(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    token = "b" * 43
    cfg = SimpleNamespace(owner_token=token, data_dir=tmp_path / "elsewhere")
    cfg.data_dir.mkdir()
    cfg.data_dir.chmod(0o755)
    code = tmp_path / "yurios"
    code.mkdir()
    code.chmod(0o777)
    path = tmp_path / ".env"
    path.write_text(f"OWNER_TOKEN={token}\n")
    path.chmod(0o644)
    monkeypatch.setattr(private_state, "_probe", lambda root: False)
    monkeypatch.setattr("yurios.world.config.Config", lambda: cfg)
    monkeypatch.setattr(doctor, "collect", lambda cfg: [])
    monkeypatch.setattr(doctor, "report", lambda *a, **kw: 0)
    for name in ("search_lines", "network_lines", "engine_lines"):
        monkeypatch.setattr(doctor, name, lambda *a: [])
    assert doctor.main() == 0
    text = capsys.readouterr().out
    assert "does not enforce" in text and "yurios is group or world writable" in text
    assert ".env" in text and "DATA_DIR" in text and token not in text
    assert mode(path) == 0o644

    def unsupported(*args):
        raise PermissionError

    monkeypatch.setattr(os, "fchmod", unsupported)
    private_state.tighten(tmp_path)
    assert mode(code) == 0o777 and mode(cfg.data_dir) == 0o755
    assert mode(path) == 0o644


def test_probe_uses_only_disposable_file(tmp_path, monkeypatch):
    assert private_state._probe(tmp_path)
    assert not list(tmp_path.iterdir())
    monkeypatch.setattr(private_state, "_probe", lambda root: (_ for _ in ()).throw(OSError()))
    lines = private_state.permission_lines(tmp_path, SimpleNamespace(owner_token="set"))
    assert "Cannot verify" in "\n".join(lines)
