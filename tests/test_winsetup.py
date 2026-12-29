"""The Windows install around the program (SPEC §45.9): which install this is,
the login entry it owns, and the `current` link every entry goes through.

The registry is a fake with the real one's three operations; `current` is a
symbolic link here where Windows makes a junction.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from yurios import launcher, winsetup

BUILD = {"version": "0.3.0", "target": "windows-x86_64"}
ROOT = Path(__file__).resolve().parent.parent


class Registry:
    def __init__(self, values=None):
        self.values: dict[tuple[str, str], object] = dict(values or {})

    def get(self, key, name):
        return self.values.get((key, name))

    def set(self, key, name, value):
        self.values[(key, name)] = value

    def delete(self, key, name):
        self.values.pop((key, name), None)


def install(tmp_path) -> tuple[Path, Path]:
    base = tmp_path / "Programs" / "YuriOS"
    program = base / "app-0.3.0" / "program"
    (program / "yurios").mkdir(parents=True)
    winsetup.point_current(base, program.parent)
    return base, program


def test_the_install_is_found_from_the_program_inside_it(tmp_path):
    base, program = install(tmp_path)
    assert winsetup.install_dir(program, BUILD) == base
    assert winsetup.install_dir(program, {**BUILD, "target": "linux-x86_64-appimage"}) is None
    assert winsetup.install_dir(program, {}) is None                # no build file: a checkout
    loose = tmp_path / "unzipped" / "app-0.3.0" / "program"
    loose.mkdir(parents=True)
    assert winsetup.install_dir(loose, BUILD) is None       # no `current`: not installed


def test_the_login_entry_starts_her_through_current_and_opens_nothing(tmp_path):
    base, _ = install(tmp_path)
    registry = Registry()
    assert winsetup.login_state(registry) == "off"
    assert winsetup.login_on(base, registry) == "on"
    value = registry.get(winsetup.RUN_KEY, winsetup.VALUE)
    assert value == f'"{base / "current" / "python" / "pythonw.exe"}" -X utf8 -m yurios start'
    assert winsetup.login_off(registry) and winsetup.login_state(registry) == "off"
    assert not winsetup.login_off(registry)


def test_someone_elses_login_value_is_never_touched(tmp_path):
    base, _ = install(tmp_path)
    registry = Registry({(winsetup.RUN_KEY, winsetup.VALUE): r"C:\other\thing.exe"})
    assert winsetup.login_state(registry) == "foreign"
    with pytest.raises(FileExistsError):
        winsetup.login_on(base, registry)
    assert not winsetup.login_off(registry)
    assert registry.get(winsetup.RUN_KEY, winsetup.VALUE) == r"C:\other\thing.exe"


def test_a_login_entry_switched_off_in_settings_stays_off(tmp_path):
    """Settings → Apps → Startup keeps the value and marks it off: that is the
    person's answer, and a refresh or `on` here must not undo it."""
    base, _ = install(tmp_path)
    registry = Registry()
    winsetup.login_on(base, registry)
    registry.set(winsetup.APPROVED_KEY, winsetup.VALUE, b"\x03" + b"\0" * 11)
    assert winsetup.login_state(registry) == "switched-off"
    assert winsetup.login_on(base, registry) == "switched-off"
    registry.set(winsetup.APPROVED_KEY, winsetup.VALUE, b"\x02" + b"\0" * 11)
    assert winsetup.login_state(registry) == "on"


def test_current_is_repointed_without_touching_either_version(tmp_path):
    base, program = install(tmp_path)
    newer = base / "app-0.10.0"
    (newer / "python").mkdir(parents=True)
    winsetup.point_current(base, newer)
    assert winsetup.current(base) == newer.resolve()
    assert program.is_dir() and not (base / ".current.new").exists()
    assert [p.name for p in winsetup.versions(base)] == ["app-0.3.0", "app-0.10.0"]


def test_a_folder_where_the_link_belongs_is_never_removed(tmp_path):
    base, _ = install(tmp_path)
    (base / ".current.new").mkdir()
    with pytest.raises(OSError, match="not a link"):
        winsetup.point_current(base, base / "app-0.3.0")
    assert (base / ".current.new").is_dir()


def test_a_windowed_launch_runs_her_house_on_the_console_python(tmp_path):
    folder = tmp_path / "python"
    folder.mkdir()
    (folder / "python.exe").write_bytes(b"")
    (folder / "pythonw.exe").write_bytes(b"")
    assert launcher.console_python(str(folder / "pythonw.exe")) == str(folder / "python.exe")
    assert launcher.console_python(str(folder / "python.exe")) == str(folder / "python.exe")
    assert launcher.console_python("/usr/bin/python3") == str(Path("/usr/bin/python3"))


def test_the_build_file_puts_the_packaged_tools_first_and_sets_what_is_unset(
        tmp_path, monkeypatch):
    from yurios import firstrun, paths

    program = tmp_path / "app" / "program"
    (program.parent / "git" / "cmd").mkdir(parents=True)
    program.mkdir()
    monkeypatch.setattr(paths, "PROGRAM_DIR", program)
    monkeypatch.setattr(paths, "build_info", lambda path=None: {
        "path": ["../git/cmd", "../node"], "env": {"GIT_CONFIG_NOSYSTEM": "1", "KEEP": "new"}})
    monkeypatch.setenv("PATH", "/usr/bin")
    monkeypatch.setenv("KEEP", "mine")
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM", raising=False)
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    firstrun.environment(tmp_path / "house")
    import os
    assert os.environ["PATH"].split(os.pathsep) == [str((program.parent / "git" / "cmd")
                                                         .resolve()), "/usr/bin"]
    assert os.environ["GIT_CONFIG_NOSYSTEM"] == "1" and os.environ["KEEP"] == "mine"
    firstrun.environment(tmp_path / "house")                  # twice: not added twice
    assert os.environ["PATH"].count("cmd") == 1


def test_her_window_icon_on_windows_is_an_ico_made_from_her_portrait(tmp_path, monkeypatch):
    """WinForms throws on a PNG icon and takes her window with it (SPEC §45.9)."""
    from PIL import Image

    from yurios.world import window

    portrait = tmp_path / "yuri.png"
    Image.new("RGBA", (300, 200), (200, 40, 120, 255)).save(portrait)
    monkeypatch.setattr(window.sys, "platform", "linux")
    assert window._window_icon(portrait, tmp_path / "w") == str(portrait)   # Qt/GTK: as is
    monkeypatch.setattr(window.sys, "platform", "win32")
    made = Path(window._window_icon(portrait, tmp_path / "w"))
    assert made == tmp_path / "w" / "icon.ico"
    with Image.open(made) as icon:
        assert icon.format == "ICO" and (256, 256) in icon.info["sizes"]
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"not a picture")
    assert window._window_icon(broken, tmp_path / "w2") == ""


def windows_build():
    """packaging/windows/build.py, which is a script rather than a module."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "windows_build", Path(__file__).parents[1] / "packaging" / "windows" / "build.py")
    assert spec and spec.loader
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


def test_the_windows_build_leaves_out_what_only_a_compiler_reads(tmp_path):
    """Headers and link libraries are 10,000 files Defender scans on every
    install and update; the DLLs and Python beside them all stay (SPEC §45.9)."""
    build = windows_build()
    python = tmp_path / "python"
    kept = ["python.exe", "python312.dll", "DLLs/_ssl.pyd", "Lib/os.py",
            "Lib/site-packages/torch/lib/torch_cpu.dll",
            "Lib/site-packages/torch/__init__.py",
            "Lib/site-packages/numpy/_core/_multiarray_umath.pyd",
            "Lib/site-packages/torch/headers.py"]
    gone = ["include/Python.h", "libs/python312.lib",
            "Lib/site-packages/torch/include/ATen/ATen.h",
            "Lib/site-packages/torch/include/README",
            "Lib/site-packages/torch/lib/torch_cpu.lib",
            "Lib/site-packages/numpy/_core/include/numpy/ndarrayobject.h",
            "Lib/site-packages/numpy/_core/lib/npymath.LIB",
            "Lib/site-packages/thing/kernel.cuh", "Lib/site-packages/thing/libx.a"]
    for name in kept + gone:
        (python / name).parent.mkdir(parents=True, exist_ok=True)
        (python / name).write_bytes(b"12345")

    assert build.prune_build_only(python) == (len(gone), 5 * len(gone))
    assert all((python / name).is_file() for name in kept)
    assert not any((python / name).exists() for name in gone)
    assert not (python / "include").exists() and not (python / "libs").exists()
    assert not (python / "Lib/site-packages/torch/include").exists()


def test_the_windows_build_carries_the_gpu_llama_cpp_where_the_program_looks(tmp_path):
    """The Vulkan build sits beside python\\ and program\\, and the build file
    names it the way `llama_build.gpu_dir` resolves it (SPEC §45.9, §45.6)."""
    from yurios.app.providers import llama_build

    build = windows_build()
    app = tmp_path / "app-0.3.0"
    program = app / "program"
    (program / "yurios").mkdir(parents=True)
    (app / build.LLAMA_GPU_DIR / "llama_cpp").mkdir(parents=True)
    info = build.write_build_file(program, "0.3.0", "abc", "today", {})
    assert llama_build.gpu_dir(info, program) == (app / build.LLAMA_GPU_DIR).resolve()


def test_the_windows_gpu_llama_cpp_keeps_only_what_its_loader_reads(tmp_path):
    """The wheel's top-level bin, include and lib are copies and build files for
    C programs; `llama_cpp` loads its own lib folder's DLLs (SPEC §45.9)."""
    build = windows_build()
    gpu = tmp_path / "llama-vulkan"
    kept = ["llama_cpp/__init__.py", "llama_cpp/lib/llama.dll",
            "llama_cpp/lib/ggml-vulkan.dll", "llama_cpp_python-0.3.38.dist-info/METADATA"]
    gone = ["bin/llama.dll", "bin/ggml-vulkan.dll", "include/llama.h",
            "lib/llama.lib", "lib/cmake/llama/llama-config.cmake",
            "llama_cpp/lib/llama.lib", "llama_cpp/lib/ggml-vulkan.lib"]
    for name in kept + gone:
        (gpu / name).parent.mkdir(parents=True, exist_ok=True)
        (gpu / name).write_bytes(b"12345")
    assert build.prune_build_only(gpu, build.GPU_UNUSED_DIRS) == (len(gone), 5 * len(gone))
    assert all((gpu / name).is_file() for name in kept)
    assert not any((gpu / name).exists() for name in gone)


def test_setup_offers_sign_in_start_unticked_and_never_undoes_a_later_choice():
    """Setup remembered its first answer and applied it again at every repair,
    over whatever `yurios autostart` or Windows' settings had said since (SPEC §45.9)."""
    setup = (ROOT / "packaging/windows/yurios.iss").read_text(encoding="utf-8")
    line = {name: next(row for row in setup.splitlines() if row.startswith(f'Name: "{name}"'))
            for name in ("autostart", "keepautostart")}
    assert "UsePreviousTasks=no" in setup
    assert line["autostart"].endswith("Flags: unchecked; Check: LoginEntryIs('off')")
    assert line["keepautostart"].endswith("\"; Check: LoginEntryIs('on')")
    on = next(row for row in setup.splitlines() if "yurios autostart on" in row and "Filename" in row)
    assert on.endswith("Tasks: autostart; Check: LoginEntryIs('off')")
    off = next(row for row in setup.splitlines() if "yurios autostart off" in row and "Filename" in row)
    assert off.endswith("Tasks: not keepautostart; Check: LoginEntryIs('on')")
    # Setup reads the entry by the program's own rule.
    assert winsetup.RUN_KEY in setup and winsetup.APPROVED_KEY in setup
    assert f"Pos('{winsetup._OURS}', Command)" in setup


def test_every_window_library_the_packaged_builds_add_is_pinned():
    """Two builds of one commit must carry the same window: the Windows and Mac
    builds install pywebview by name, held to constraints.txt (SPEC §45.9)."""
    build = windows_build()
    for name in ("pywebview", "pythonnet", "clr-loader", "bottle", "proxy-tools",
                 "pyobjc-framework-webkit"):
        assert build.constraint(name)


def test_the_windows_build_can_be_started_from_a_mac():
    """macOS's mktemp has no --suffix, and that was the script's first step."""
    script = (ROOT / "packaging/windows/build.sh").read_text(encoding="utf-8")
    assert "mktemp -d" in script and "mktemp --" not in script


def test_the_pinned_llama_cpp_has_a_reviewed_windows_vulkan_wheel():
    """Moving the pin without the Windows wheel's hash would fail the release
    build; add it to LLAMA_VULKAN_WIN_SHA256 beside install.sh's (SPEC §45.9)."""
    build = windows_build()
    pin = build.constraint("llama-cpp-python")
    assert len(build.LLAMA_VULKAN_WIN_SHA256.get(pin, "")) == 64, (
        f"no reviewed Windows Vulkan wheel hash for llama-cpp-python {pin}")


def engine(program: Path) -> tuple[Path, Path]:
    """An engine package and npm's link to it, as `npm ci` leaves them."""
    package = program / "engine" / "packages" / "core"
    (package / "src").mkdir(parents=True)
    (package / "src" / "index.ts").write_text("export const here = 1;\n")
    link = program / "engine" / "node_modules" / "@yuri3d" / "core"
    link.parent.mkdir(parents=True)
    winsetup._make_link(package, link)            # a junction on Windows, as npm makes
    return package, link


def test_the_windows_package_lists_its_links_and_the_house_makes_them_again(tmp_path):
    """Setup and the update zip packed a copy of each engine package where npm had
    a junction, and Node runs no TypeScript from a real folder in `node_modules`:
    no World started from an installed 0.2.0 (SPEC §45.9)."""
    build = windows_build()
    program = tmp_path / "app-0.3.0" / "program"
    (program / "yurios").mkdir(parents=True)
    package, link = engine(program)

    links = build.take_links(program)
    assert links == {"engine/node_modules/@yuri3d/core": "engine/packages/core"}
    assert build.links_in(program) == [] and not link.exists()
    assert (package / "src" / "index.ts").is_file()          # the link went, not its folder

    info = build.write_build_file(program, "0.3.0", "abc", "today", links)
    assert winsetup.link_program(program, info) == 1
    assert link.resolve() == package.resolve()
    assert winsetup.link_program(program, info) == 0         # every later start


def test_a_copy_where_a_link_belongs_is_replaced(tmp_path):
    """What the first Windows package left behind: Setup run again over it writes
    into the same folder and wouldn't remove it (SPEC §45.9)."""
    program = tmp_path / "program"
    package, link = engine(program)
    winsetup._remove_link(link)
    (link / "src").mkdir(parents=True)
    (link / "src" / "index.ts").write_text("a copy")
    info = {"links": {"engine/node_modules/@yuri3d/core": "engine/packages/core"}}
    assert winsetup.link_program(program, info) == 1
    assert winsetup._is_link(link) and (link / "src" / "index.ts").read_text() != "a copy"


LINK, FOLDER = "engine/node_modules/@yuri3d/core", "engine/packages/core"


@pytest.mark.parametrize("name, folder", [
    ("C:/Users/x/Documents", FOLDER), ("C:\\Users\\x\\Documents", FOLDER), ("C:x", FOLDER),
    ("\\\\nas\\share", FOLDER), ("//nas/share", FOLDER), ("/etc", FOLDER), ("..\\..\\x", FOLDER),
    ("../x", FOLDER), ("engine/node_modules/../../yurios", FOLDER),
    ("engine/node_modules/.. /x", FOLDER), ("engine/node_modules/x.", FOLDER),
    ("engine/node_modules/C:/x", FOLDER), ("engine/node_modules\\x", FOLDER),
    ("engine/node_modules/", FOLDER), ("engine/node_modules", FOLDER), ("", FOLDER),
    ("yurios", FOLDER), ("engine/packages/core", FOLDER), (3, FOLDER),
    (LINK, "C:/Users/x"), (LINK, "../x"), (LINK, "yurios"), (LINK, "engine/node_modules/y"), (LINK, 3),
])
def test_only_the_engines_own_links_are_made(tmp_path, name, folder):
    """What stands in a link's place is deleted. A Windows drive path read as a
    relative one, and joining it to the program left the program (SPEC §45.9)."""
    assert winsetup._link_and_folder(tmp_path.resolve(), name, folder) is None
    assert winsetup.link_program(tmp_path, {"links": {name: folder}}) == 0


def test_a_refused_link_deletes_nothing(tmp_path):
    program = tmp_path / "program"
    engine(program)
    hers = tmp_path / "hers"
    hers.mkdir()
    for folder in (hers, program / "yurios"):
        folder.mkdir(exist_ok=True)
        (folder / "kept").write_text("still here")
    for links in ({"../hers": FOLDER}, {str(hers): FOLDER}, {"yurios": FOLDER}, ["in"], None):
        assert winsetup.link_program(program, {"links": links}) == 0
    # A link on the way there leads out of the program too.
    winsetup._make_link(hers, program / "engine" / "node_modules" / "@away")
    (hers / "core").mkdir()
    assert winsetup.link_program(program, {"links": {"engine/node_modules/@away/core": FOLDER}}) == 0
    assert (hers / "core").is_dir() and not winsetup._is_link(hers / "core")
    assert (hers / "kept").exists() and (program / "yurios" / "kept").exists()


def test_the_build_leaves_no_link_a_house_would_refuse(tmp_path):
    build = windows_build()
    assert build.ENGINE_LINKS == winsetup.ENGINE_LINKS
    program = tmp_path / "program"
    engine(program)
    winsetup._make_link(program / "engine" / "packages", program / "stray")
    with pytest.raises(SystemExit, match="no house makes again"):
        build.take_links(program)


def test_a_link_out_of_the_program_stops_the_windows_build(tmp_path):
    build = windows_build()
    program = tmp_path / "program"
    program.mkdir()
    (tmp_path / "elsewhere").mkdir()
    winsetup._make_link(tmp_path / "elsewhere", program / "stray")
    with pytest.raises(SystemExit, match="doesn't carry"):
        build.take_links(program)


def test_a_checksum_file_reads_the_same_on_every_system(tmp_path, monkeypatch):
    """Made on Windows, it ended in a carriage return, which `shasum -c` took for
    part of the file's name (SPEC §45.9)."""
    monkeypatch.setattr("os.linesep", "\r\n")
    made = tmp_path / "setup.exe"
    made.write_bytes(b"program")
    seen = {}
    real = Path.write_text
    monkeypatch.setattr(Path, "write_text", lambda self, *a, **k: seen.update(k) or real(self, *a, **k))
    windows_build().write_sha256(made)
    assert seen["newline"] == "\n"
    assert (tmp_path / "setup.exe.sha256").read_bytes().endswith(b"  setup.exe\n")


def test_the_windows_cpu_llama_cpp_runs_without_avx_512(tmp_path):
    """The published CPU wheel's `ggml-cpu.dll` is compiled for AVX-512, which most
    home processors don't have; the GPU wheel's isn't (SPEC §45.9)."""
    build = windows_build()
    name = Path("llama_cpp/lib/ggml-cpu.dll")
    python, gpu = tmp_path / "python", tmp_path / build.LLAMA_GPU_DIR
    for folder, body in ((python / "Lib" / "site-packages", b"avx512"), (gpu, b"avx2")):
        (folder / name).parent.mkdir(parents=True)
        (folder / name).write_bytes(body)
    build.portable_cpu(python, gpu)
    assert (python / "Lib" / "site-packages" / name).read_bytes() == b"avx2"
    source = (ROOT / "packaging/windows/build.py").read_text(encoding="utf-8")
    assert "llama_print_system_info" in source and "'AVX512' not in said" in source
