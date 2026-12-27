"""The program folder and her data folder are two places (SPEC §45).

A checkout is both at once, which is why nothing noticed when code wrote into the
program or found its files through the working directory. A packaged program
is read-only and may be replaced at any time, so these tests hold the line:
where each kind of path resolves, what a first run creates, and that preparing
an installation writes nothing into the program.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest
from dotenv import dotenv_values
from fastapi.testclient import TestClient

from yurios import daemon, firstrun, paths, private_state, support
from yurios import seed as seed_module
from yurios.desktop.voice.backends.fakes import FakeBrain
from yurios.world import live2d_vendor
from yurios.world.main import create_app

REPO = Path(__file__).resolve().parent.parent


# ---- where things resolve ----------------------------------------------------

@pytest.mark.parametrize("system, env, expected", [
    ("Linux", {}, "home/.local/share/YuriOS"),
    ("Linux", {"XDG_DATA_HOME": "relative/is/ignored"}, "home/.local/share/YuriOS"),
    ("Darwin", {}, "home/Library/Application Support/YuriOS"),
    ("Windows", {"APPDATA": "relative"}, "home/AppData/Roaming/YuriOS"),
    ("Windows", {}, "home/AppData/Roaming/YuriOS"),
])
def test_platform_data_dir(tmp_path, system, env, expected):
    home = tmp_path / "home"
    got = paths.platform_data_dir(system, env, home)
    assert got == tmp_path / expected


@pytest.mark.parametrize("system, key", [("Windows", "APPDATA"), ("Linux", "XDG_DATA_HOME")])
def test_platform_accepts_absolute_data_home(tmp_path, system, key):
    base = tmp_path / "유리의 집"
    assert paths.platform_data_dir(system, {key: str(base)}) == base / "YuriOS"


def test_install_root_order(tmp_path):
    program = tmp_path / "program"
    program.mkdir()
    cwd = tmp_path / "cwd"
    # 1. YURIOS_ROOT wins over everything.
    assert paths.install_root({"YURIOS_ROOT": str(tmp_path / "x")}, program_dir=program,
                              is_packaged=True) == (tmp_path / "x").resolve()
    # 4. Nothing to go on: the working directory.
    assert paths.install_root({}, program_dir=program, is_packaged=False, cwd=cwd) == cwd
    # 3. A checkout is its own installation.
    (program / "pyproject.toml").write_text("")
    assert paths.install_root({}, program_dir=program, is_packaged=False, cwd=cwd) == program
    # 2. A packaged program never is, even with a pyproject beside it.
    env = {"XDG_DATA_HOME": str(tmp_path / "xdg")}
    got = paths.install_root(env, program_dir=program, is_packaged=True, cwd=cwd)
    assert got == paths.platform_data_dir(env=env)
    assert not paths.is_relative_to(got, program)


def test_the_installation_does_not_follow_the_working_directory(monkeypatch, tmp_path):
    monkeypatch.delenv("YURIOS_ROOT")
    first = daemon.install_root()
    monkeypatch.chdir(tmp_path)
    assert daemon.install_root() == first == paths.PROGRAM_DIR


def test_packaged_is_the_build_file(tmp_path):
    build = tmp_path / "_build.json"
    assert not paths.packaged(build) and paths.build_info(build) is None
    build.write_text(json.dumps({"version": "1.0.0", "commit": "abc1234"}))
    assert paths.packaged(build)
    assert paths.build_info(build) == {"version": "1.0.0", "commit": "abc1234"}
    build.write_text("not json")
    assert paths.build_info(build) is None
    # The checkout this suite runs in has none, and must not ship one.
    assert not paths.packaged()


def test_versions_come_from_the_build_file_without_git(monkeypatch, tmp_path):
    monkeypatch.setattr(paths, "build_info",
                        lambda path=None: {"version": "1.0.0", "commit": "abc1234"})
    info = support.versions(tmp_path)
    assert info["commit"] == "abc1234" and info["version"] == "1.0.0" and info["packaged"]


# ---- the first run -----------------------------------------------------------

def _read_only_program(tmp_path: Path) -> Path:
    """A program folder like a packaged one: the shipped template and SOUL, no write bit."""
    program = tmp_path / "program"
    program.mkdir()
    shutil.copy2(REPO / ".env.example", program / ".env.example")
    shutil.copytree(REPO / "soul-src", program / "soul-src")
    for folder, dirs, files in os.walk(program):
        for name in files:
            (Path(folder) / name).chmod(0o444)
        Path(folder).chmod(0o555)
    return program


def _writable(program: Path) -> None:
    for folder, dirs, files in os.walk(program):
        Path(folder).chmod(0o755)


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0,
                    reason="needs POSIX permissions that bind this user")
def test_first_run_prepares_her_data_folder_and_writes_nothing_into_the_program(
        tmp_path, monkeypatch):
    program = _read_only_program(tmp_path)
    monkeypatch.setattr(paths, "PROGRAM_DIR", program)
    monkeypatch.delenv("OWNER_TOKEN", raising=False)
    root = tmp_path / "data" / "YuriOS"
    try:
        created = firstrun.prepare(root)
    finally:
        _writable(program)
    assert created == [str(root), ".env", "vault"]
    env = dotenv_values(root / ".env")
    assert len(env["OWNER_TOKEN"] or "") >= 32
    assert stat.S_IMODE((root / ".env").stat().st_mode) == 0o600
    assert (root / "vault" / "soul" / "soul.yaml").is_file()
    assert (root / "vault" / ".git").is_dir()
    for file in (root / "vault" / "soul").iterdir():
        assert stat.S_IMODE(file.stat().st_mode) == 0o600, file
    for private in (root, root / "vault", root / "vault" / "soul"):
        assert stat.S_IMODE(private.stat().st_mode) == 0o700, private
    assert sorted(p.name for p in program.iterdir()) == [".env.example", "soul-src"]


def test_moving_a_packaged_program_keeps_the_same_editable_house(tmp_path, monkeypatch):
    program = tmp_path / "YuriOS 1"
    program.mkdir()
    shutil.copyfile(REPO / ".env.example", program / ".env.example")
    shutil.copytree(REPO / "soul-src", program / "soul-src")
    (program / "_build.json").write_text("{}")
    template = program / "soul-src" / "USER.md"
    template.chmod(0o444)
    home = tmp_path / "유리의 집"
    home.mkdir()
    monkeypatch.delenv("YURIOS_ROOT")
    for key in ("HOME", "USERPROFILE", "APPDATA", "XDG_DATA_HOME"):
        monkeypatch.setenv(key, str(home))
    root = paths.platform_data_dir()
    assert root.is_relative_to(home)
    monkeypatch.setattr(paths, "PROGRAM_DIR", program)
    monkeypatch.setattr(paths, "BUILD_FILE", program / "_build.json")
    monkeypatch.chdir(tmp_path)
    try:
        assert paths.install_root() == root
        firstrun.prepare(root)
        env = (root / ".env").read_bytes()
        profile = root / "vault" / "soul" / "USER.md"
        profile.write_text("My nickname is 유리.", encoding="utf-8")
        assert template.read_bytes() == (REPO / "soul-src" / "USER.md").read_bytes()
        moved = program.rename(tmp_path / "YuriOS 2")
        template = moved / "soul-src" / "USER.md"
        monkeypatch.setattr(paths, "PROGRAM_DIR", moved)
        monkeypatch.setattr(paths, "BUILD_FILE", moved / "_build.json")
        monkeypatch.chdir(moved)
        assert paths.packaged()
        assert firstrun.prepare(paths.install_root()) == []
        assert (root / ".env").read_bytes() == env
        assert profile.read_text(encoding="utf-8") == "My nickname is 유리."
        assert not (moved / ".env").exists()
    finally:
        template.chmod(0o644)


def test_first_run_is_idempotent_and_keeps_what_is_there(tmp_path, monkeypatch):
    root = tmp_path / "YuriOS"
    firstrun.prepare(root)
    (root / ".env").write_text("OWNER_TOKEN=" + "k" * 40 + "\nCHAT_MODEL=mine\n")
    facts = root / "vault" / "memory" / "semantic" / "facts.md"
    facts.write_text("she likes tea\n")
    assert firstrun.prepare(root) == []
    assert dotenv_values(root / ".env")["CHAT_MODEL"] == "mine"
    assert facts.read_text() == "she likes tea\n"


@pytest.mark.parametrize("marker", ["data/layout.json", "data/characters.json"])
def test_first_run_never_seeds_over_a_house_that_has_a_mind(tmp_path, marker):
    root = tmp_path / "YuriOS"
    (root / marker).parent.mkdir(parents=True)
    (root / marker).write_text("{}")
    assert "vault" not in firstrun.prepare(root)
    assert not (root / "vault").exists()


# ---- what the program used to write into itself ------------------------------

def test_fetched_live2d_files_belong_to_the_data_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    assert live2d_vendor.vendor_dir() == tmp_path.resolve() / "live2d" / "vendor"
    # A checkout that is its own installation keeps the folder it always had.
    monkeypatch.delenv("YURIOS_ROOT")
    assert live2d_vendor.vendor_dir() == paths.PROGRAM_DIR / "web" / "live2d" / "vendor"


def test_the_data_folder_rigs_are_served_where_the_page_asks(cfg, tmp_path, monkeypatch):
    vendor = tmp_path / "live2d" / "vendor"
    monkeypatch.setattr(live2d_vendor, "VENDOR", vendor)
    app = create_app(cfg.model_copy(update={"tools_backend": "off", "mind_enabled": False}),
                     brain=FakeBrain())
    assert vendor.is_dir()                       # made, so a miss is a 404, not a 500
    with TestClient(app, base_url="http://127.0.0.1:8768", client=("127.0.0.1", 5555)) as c:
        assert c.get("/live2d/vendor/pixi.min.js").status_code == 404
        (vendor / "pixi.min.js").write_text("// pixi")
        r = c.get("/live2d/vendor/pixi.min.js")
        assert r.status_code == 200 and r.text == "// pixi"
        assert c.get("/live2d/").status_code == 200   # the page itself still comes from the program


# ---- the review's six (each reproduces the failure it was found with) ---------

def test_a_partly_restored_vault_is_never_seeded_over(tmp_path):
    root = tmp_path / "YuriOS"
    facts = root / "vault" / "memory" / "semantic" / "facts.md"
    facts.parent.mkdir(parents=True)
    facts.write_text("she likes tea\n")                 # her memories, but no soul/ yet
    assert "vault" not in firstrun.prepare(root)
    assert facts.read_text() == "she likes tea\n"
    with pytest.raises(seed_module.AlreadySeeded, match="partial restore"):
        seed_module.seed(REPO / "soul-src", root / "vault")
    assert facts.read_text() == "she likes tea\n"


def test_an_empty_vault_folder_is_seeded(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    seed_module.seed(REPO / "soul-src", vault)
    assert (vault / "soul" / "soul.yaml").is_file()


def _no_staging_left(parent: Path) -> bool:
    return not list(parent.glob(f".vault{seed_module.STAGING_PREFIX}*"))


@pytest.mark.parametrize("failure", ["no git", "disk full", "git records nothing"])
def test_a_seed_that_fails_part_way_leaves_nothing_and_the_retry_finishes(
        tmp_path, monkeypatch, failure):
    root = tmp_path / "YuriOS"
    vaultgit = seed_module.vaultgit
    if failure == "no git":
        def broken(*args, **kwargs):
            raise FileNotFoundError(2, "No such file or directory", "git")
        monkeypatch.setattr(vaultgit, "ensure_repo", broken)
        expected: type[BaseException] = FileNotFoundError
    elif failure == "disk full":
        real = vaultgit.atomic_write

        def full(path, text):
            if Path(path).name == "facts.md":
                raise OSError(28, "No space left on device")
            real(path, text)
        monkeypatch.setattr(vaultgit, "atomic_write", full)
        expected = OSError
    else:
        monkeypatch.setattr(vaultgit, "head", lambda vault: None)
        expected = seed_module.SeedError
    with pytest.raises(expected):
        firstrun.prepare(root)
    assert not (root / "vault").exists() and _no_staging_left(root)
    monkeypatch.undo()
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path / "elsewhere"))   # conftest's, restored
    assert "vault" in firstrun.prepare(root)
    assert (root / "vault" / "soul" / "soul.yaml").is_file()
    assert seed_module.vaultgit.head(root / "vault")


def test_a_killed_seed_is_swept_up_on_the_next_run(tmp_path):
    root = tmp_path / "YuriOS"
    stale = root / f".vault{seed_module.STAGING_PREFIX}dead"
    (stale / "soul").mkdir(parents=True)
    (stale / "soul" / "soul.yaml").write_text("half")
    (stale / seed_module.STAGING_MARKER).write_text(seed_module._MARKER_TEXT)
    assert "vault" in firstrun.prepare(root)
    assert _no_staging_left(root)


def test_a_registry_outside_data_is_a_mind(tmp_path, monkeypatch):
    root = tmp_path / "YuriOS"
    root.mkdir()
    elsewhere = tmp_path / "elsewhere-data"
    elsewhere.mkdir()
    (elsewhere / "characters.json").write_text("{}")
    (root / ".env").write_text(f"OWNER_TOKEN={'k' * 40}\nDATA_DIR={elsewhere}\n")
    assert "vault" not in firstrun.prepare(root)
    assert not (root / "vault").exists()
    # The environment outranks .env, and its key is case-insensitive like Config's.
    (root / ".env").write_text(f"OWNER_TOKEN={'k' * 40}\n")
    monkeypatch.setenv("data_dir", str(elsewhere))
    assert "vault" not in firstrun.prepare(root)


def test_the_vault_is_seeded_where_vault_dir_says(tmp_path):
    root = tmp_path / "YuriOS"
    root.mkdir()
    (root / ".env").write_text(f"OWNER_TOKEN={'k' * 40}\nVAULT_DIR=./her-vault\n")
    assert "vault" in firstrun.prepare(root)
    assert (root / "her-vault" / "soul" / "soul.yaml").is_file()
    assert not (root / "vault").exists()


def _import_defaults(cwd: Path, root: Path) -> list[str]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("HF_HUB_DISABLE_TELEMETRY", "LITELLM_LOCAL_MODEL_COST_MAP")}
    env["YURIOS_ROOT"] = str(root)
    out = subprocess.run(
        [sys.executable, "-I", "-c", "import os, yurios; print(os.environ['HF_HUB_DISABLE_TELEMETRY'],"
         " os.environ['LITELLM_LOCAL_MODEL_COST_MAP'])"],
        cwd=cwd, env=env, capture_output=True, text=True, timeout=60, check=True)
    return out.stdout.split()


def test_a_stray_env_where_a_command_is_typed_cannot_switch_privacy_off(tmp_path):
    stray = tmp_path / "somewhere"
    stray.mkdir()
    (stray / ".env").write_text("HF_HUB_DISABLE_TELEMETRY=0\nLITELLM_LOCAL_MODEL_COST_MAP=False\n")
    root = tmp_path / "YuriOS"
    root.mkdir()
    assert _import_defaults(stray, root) == ["1", "True"]
    # …while the installation's own .env is still the owner's to change.
    (root / ".env").write_text("HF_HUB_DISABLE_TELEMETRY=0\n")
    assert _import_defaults(stray, root) == ["0", "True"]


def test_a_relative_yurios_root_is_pinned_where_it_was_first_read(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("YURIOS_ROOT", "house")
    first = paths.install_root()
    assert first == (tmp_path / "house").resolve()
    assert os.environ["YURIOS_ROOT"] == str(first)       # children inherit the pinned path
    first.mkdir()
    monkeypatch.chdir(first)                             # the CLI enters the installation
    assert paths.install_root() == first == daemon.install_root()


def test_a_second_first_run_never_replaces_the_first_ones_env(tmp_path, monkeypatch):
    root = tmp_path / "YuriOS"
    root.mkdir()
    winner = f"OWNER_TOKEN={'a' * 40}\n"

    def racing():
        # The other process finishes its .env between this one's check and its write.
        (root / ".env").write_text(winner)
        return "b" * 40
    monkeypatch.delenv("OWNER_TOKEN", raising=False)
    monkeypatch.setattr(private_state, "generate_owner_token", racing)
    private_state.install(root)
    assert (root / ".env").read_text() == winner
    assert not list(root.glob(".env.*.new"))


def test_first_runs_take_turns(tmp_path):
    lock = tmp_path / firstrun.LOCK_NAME
    entered = threading.Event()

    def second():
        with firstrun.locked(lock):
            entered.set()
    with firstrun.locked(lock):
        other = threading.Thread(target=second)
        other.start()
        assert not entered.wait(0.3)                      # held: the second waits
    assert entered.wait(10)
    other.join(10)


def test_a_new_env_comes_from_the_programs_template_never_a_leftover(tmp_path, monkeypatch):
    root = tmp_path / "YuriOS"
    root.mkdir()
    stale = "x" * 40
    (root / ".env.example").write_text(f"CHAT_MODEL=old/model\nOWNER_TOKEN={stale}\n")
    monkeypatch.delenv("OWNER_TOKEN", raising=False)
    private_state.install(root)
    env = dotenv_values(root / ".env")
    assert env["CHAT_MODEL"] == dotenv_values(REPO / ".env.example")["CHAT_MODEL"]
    assert env["OWNER_TOKEN"] and env["OWNER_TOKEN"] != stale


@pytest.mark.skipif(os.name != "posix", reason="POSIX modes")
def test_a_prepared_house_is_left_exactly_as_it_is(tmp_path):
    root = tmp_path / "YuriOS"
    firstrun.prepare(root)
    shutil.rmtree(root / ".yurios")
    (root / ".env").chmod(0o644)                         # the owner's own choice
    assert firstrun.prepare(root) == []                  # every packaged command, doctor too
    assert stat.S_IMODE((root / ".env").stat().st_mode) == 0o644
    assert not (root / ".yurios").exists()               # not even a lock file


def test_versions_never_report_the_installations_git(tmp_path, monkeypatch):
    house = tmp_path / "house"
    house.mkdir()
    subprocess.run(["git", "init", "-q", str(house)], check=True)
    subprocess.run(["git", "-C", str(house), "-c", "user.name=t", "-c", "user.email=t@t",
                    "commit", "-q", "--allow-empty", "-m", "dotfiles"], check=True)
    monkeypatch.setattr(paths, "PROGRAM_DIR", tmp_path / "site-packages")   # a wheel: no .git
    info = support.versions(house)
    assert info["commit"] is None and "packages" in info


# ---- the third review ----------------------------------------------------------

def _git_repo(folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q", str(folder)], check=True)
    subprocess.run(["git", "-C", str(folder), "config", "user.name", "the-owner"], check=True)
    subprocess.run(["git", "-C", str(folder), "config", "user.email", "owner@example.test"],
                   check=True)
    subprocess.run(["git", "-C", str(folder), "commit", "-q", "--allow-empty", "-m", "mine"],
                   check=True)


def _git_out(folder: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *args], capture_output=True,
                          text=True, check=True).stdout.strip()


def test_sweep_never_deletes_a_folder_yurios_did_not_make(tmp_path):
    root = tmp_path / "YuriOS"
    backup = root / f".vault{seed_module.STAGING_PREFIX}backup"
    backup.mkdir(parents=True)
    (backup / "letters.txt").write_text("keep me")
    assert "vault" in firstrun.prepare(root)
    assert (backup / "letters.txt").read_text() == "keep me"


def test_sweep_matches_its_own_prefix_not_a_glob(tmp_path):
    vault = tmp_path / "vault[1]"
    neighbour = tmp_path / f".vault1{seed_module.STAGING_PREFIX}x"   # `vault[1]` as a glob
    neighbour.mkdir()
    (neighbour / seed_module.STAGING_MARKER).write_text(seed_module._MARKER_TEXT)
    seed_module.sweep(vault)
    assert neighbour.is_dir()


def test_a_seeded_vault_carries_no_staging_marker(tmp_path):
    vault = tmp_path / "vault"
    seed_module.seed(REPO / "soul-src", vault)
    assert not (vault / seed_module.STAGING_MARKER).exists()
    assert seed_module.STAGING_MARKER not in _git_out(vault, "ls-files")


def test_a_failed_git_init_never_touches_the_repo_around_her(tmp_path, monkeypatch):
    parent = tmp_path / "dotfiles"
    _git_repo(parent)
    root = parent / "YuriOS"
    vaultgit = seed_module.vaultgit
    real = vaultgit._git

    def init_fails(vault, *args):
        if args[:1] == ("init",):
            return subprocess.CompletedProcess(args, 1, "", "fatal: cannot init")
        return real(vault, *args)
    monkeypatch.setattr(vaultgit, "_git", init_fails)
    with pytest.raises(seed_module.SeedError, match="git init failed"):
        firstrun.prepare(root)
    assert _git_out(parent, "config", "user.name") == "the-owner"
    assert _git_out(parent, "rev-list", "--count", "HEAD") == "1"
    assert not (root / "vault").exists() and _no_staging_left(root)


def test_vault_git_never_climbs_into_an_enclosing_repo(tmp_path):
    parent = tmp_path / "dotfiles"
    _git_repo(parent)
    vault = parent / "vault"                              # her folder, its .git lost
    vault.mkdir()
    (vault / "facts.md").write_text("she likes tea\n")
    vaultgit = seed_module.vaultgit
    assert vaultgit.head(vault) is None
    with pytest.raises(RuntimeError):
        vaultgit.commit(vault, "turn", now=True)
    assert _git_out(parent, "rev-list", "--count", "HEAD") == "1"
    assert _git_out(parent, "status", "--porcelain") == "?? vault/"


def test_an_env_write_that_fails_without_hard_links_leaves_nothing_to_keep(
        tmp_path, monkeypatch):
    import errno
    root = tmp_path / "YuriOS"
    root.mkdir()
    monkeypatch.delenv("OWNER_TOKEN", raising=False)

    def no_links(src, dst, **kwargs):
        raise OSError(errno.EPERM, "Operation not permitted")
    real_replace = os.replace

    def disk_full(src, dst):
        if Path(dst).name == ".env":
            raise OSError(errno.ENOSPC, "No space left on device")
        real_replace(src, dst)
    monkeypatch.setattr(os, "link", no_links)
    monkeypatch.setattr(os, "replace", disk_full)
    with pytest.raises(OSError):
        private_state.install(root)
    assert not (root / ".env").exists() and not list(root.glob(".env.*"))
    monkeypatch.setattr(os, "replace", real_replace)    # the disk has room again
    private_state.install(root)                           # still no hard links
    assert len(dotenv_values(root / ".env")["OWNER_TOKEN"] or "") >= 32


def test_a_blank_data_dir_is_the_installation_as_the_server_reads_it(tmp_path):
    root = tmp_path / "YuriOS"
    root.mkdir()
    (root / "characters.json").write_text("{}")         # her registry, DATA_DIR= puts it here
    (root / ".env").write_text(f"OWNER_TOKEN={'k' * 40}\nDATA_DIR=\n")
    assert firstrun.configured_dirs(root) == (root / ".", root / "vault")
    assert "vault" not in firstrun.prepare(root)
    assert not (root / "vault").exists()


def test_a_env_the_server_cannot_read_seeds_nothing(tmp_path):
    root = tmp_path / "YuriOS"
    root.mkdir()
    (root / ".env").write_text(f"OWNER_TOKEN={'k' * 40}\nPORT=not-a-port\n")
    assert firstrun.configured_dirs(root) is None
    assert firstrun.prepare(root) == []
    assert not (root / "vault").exists()


def test_the_server_reads_its_installation_not_the_launch_folder(tmp_path, monkeypatch):
    # The suite replaces dotenv loading (conftest), so what is pinned here is the
    # thing that decides which .env a real Config reads: where it is built.
    from yurios import doctor
    from yurios.world import __main__ as entry

    house = tmp_path / "house"
    house.mkdir()
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.setenv("YURIOS_ROOT", str(house))
    monkeypatch.chdir(elsewhere)
    built_in = []
    real = entry.Config

    def config(*args, **kwargs):
        built_in.append(Path.cwd())
        return real(*args, **kwargs)
    monkeypatch.setattr(entry, "Config", config)
    monkeypatch.setattr(doctor, "collect", lambda cfg: [])
    monkeypatch.setattr(doctor, "report", lambda rows, **_: 0)
    with pytest.raises(SystemExit):
        entry.main(["--check"])
    assert built_in == [house.resolve()]
