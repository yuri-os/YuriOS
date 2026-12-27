"""Portable Vaults need no writable Git configuration outside the installation."""
from yurios.app import vaultgit


def test_git_trusts_just_the_current_vault_without_writing_a_shim(tmp_path, monkeypatch):
    state = tmp_path / "unwritable state"
    state.write_text("this is not a directory")
    monkeypatch.setenv("XDG_STATE_HOME", str(state))
    global_config = tmp_path / "global config"
    global_config.write_text("[user]\n\tname = owner\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    vault = tmp_path / "vault # one"
    vault.mkdir()
    vaultgit.ensure_repo(vault)

    def verify(folder):
        parsed = vaultgit._git(folder, "config", "--get", "safe.directory")
        assert parsed.returncode == 0
        assert parsed.stdout.strip() == folder.resolve().as_posix()
        assert vaultgit._git(folder, "config", "--get", "core.hooksPath").stdout.strip() == "/dev/null"

    verify(vault)
    folder = vault.rename(tmp_path / "유리 # two")
    verify(folder)
    vaultgit.atomic_write(folder / "memory.md", "A durable shared event.\n")
    assert vaultgit.commit(folder, "seed")
    assert vaultgit.read_at(folder, "memory.md", rev="HEAD")["text"] == (
        "A durable shared event.\n")
    assert global_config.read_text() == "[user]\n\tname = owner\n"
