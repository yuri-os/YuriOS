"""The macOS app around the program (SPEC §45.10): which app this is, where it
may run from, the login entry it owns, and what its build leaves in it.

launchd is asked only through `macsetup._launchctl_disabled`, which the tests
replace; everything else is files.
"""
from __future__ import annotations

import plistlib
import subprocess
from pathlib import Path

import pytest

from yurios import cli, launcher, macsetup

BUILD = {"version": "0.3.0", "target": "macos-arm64"}


def make_app(folder: Path, version: str = "0.3.0", name: str = "YuriOS.app") -> Path:
    app = folder / name
    program = app / "Contents" / "Resources" / "program"
    (program / "yurios").mkdir(parents=True)
    (program / "yurios" / "_build.json").write_text(
        f'{{"version": "{version}", "target": "macos-arm64"}}\n')
    entry = macsetup.executable(app)
    entry.parent.mkdir(parents=True)
    entry.write_bytes(b"#!/bin/sh\n")
    entry.chmod(0o755)
    return app


def test_the_app_is_found_from_the_program_inside_it(tmp_path):
    app = make_app(tmp_path / "Applications")
    program = app / "Contents" / "Resources" / "program"
    assert macsetup.app_bundle(program, BUILD) == app
    assert macsetup.app_bundle(program, {**BUILD, "target": "linux-x86_64-appimage"}) is None
    assert macsetup.app_bundle(program, None) is None
    loose = tmp_path / "copied" / "program"
    loose.mkdir(parents=True)
    assert macsetup.app_bundle(loose, BUILD) is None
    assert macsetup.executable(app) == app / "Contents" / "MacOS" / "YuriOS"


def test_an_app_on_the_disk_image_or_translocated_says_to_move_it(tmp_path, monkeypatch):
    app = make_app(tmp_path / "Applications")
    assert macsetup.misplaced(app) == ""
    translocated = Path("/private/var/folders/xy/T/AppTranslocation/1234-ABCD/d/YuriOS.app")
    assert "Applications" in macsetup.misplaced(translocated)
    monkeypatch.setattr(macsetup, "_read_only", lambda path: True)      # the mounted image
    assert "drag yurios into applications" in macsetup.misplaced(app).lower()


# ---- the login entry ----------------------------------------------------------

def test_the_login_entry_runs_the_apps_start_and_opens_nothing(tmp_path):
    env = {"HOME": str(tmp_path)}
    app = make_app(tmp_path / "Applications")
    assert macsetup.login_state(env, disabled=set()) == "off"
    assert macsetup.login_on(app, env, disabled=set()) == "on"
    path = tmp_path / "Library" / "LaunchAgents" / "io.github.yuri-os.yurios.plist"
    value = plistlib.loads(path.read_bytes())
    assert value == {"Label": macsetup.LABEL,
                     "ProgramArguments": [str(macsetup.executable(app)), "start"],
                     "RunAtLoad": True, "AbandonProcessGroup": True}
    assert macsetup.login_off(env) and not path.exists()
    assert macsetup.login_off(env) is False


def test_someone_elses_plist_is_never_touched(tmp_path):
    env = {"HOME": str(tmp_path)}
    path = macsetup.agent_path(env)
    path.parent.mkdir(parents=True)
    theirs = plistlib.dumps({"Label": macsetup.LABEL, "ProgramArguments": ["/bin/sh", "-c", "x"]})
    path.write_bytes(theirs)
    assert macsetup.login_state(env, disabled=set()) == "foreign"
    with pytest.raises(FileExistsError):
        macsetup.login_on(make_app(tmp_path / "Applications"), env)
    assert macsetup.login_off(env) is False
    assert macsetup.refresh(make_app(tmp_path / "Elsewhere"), env) is False
    assert path.read_bytes() == theirs


def test_a_login_item_switched_off_in_settings_stays_off(tmp_path):
    env = {"HOME": str(tmp_path)}
    app = make_app(tmp_path / "Applications")
    off = {macsetup.LABEL}
    macsetup.login_on(app, env, disabled=set())
    assert macsetup.login_state(env, disabled=off) == "switched-off"
    assert macsetup.login_on(app, env, disabled=off) == "switched-off"


def test_launchds_disabled_list_is_read(monkeypatch):
    printed = ('\tdisabled services = {\n'
               '\t\t"com.apple.Siri.agent" => disabled\n'
               '\t\t"io.github.yuri-os.yurios" => disabled\n'
               '\t\t"com.example.on" => enabled\n'
               '\t}\n')
    monkeypatch.setattr(macsetup.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(
        a[0], 0, printed, ""))
    assert macsetup._launchctl_disabled(501) == {"com.apple.Siri.agent", macsetup.LABEL}


def test_a_moved_app_repoints_the_login_entry_and_nothing_else(tmp_path):
    env = {"HOME": str(tmp_path)}
    macsetup.login_on(make_app(tmp_path / "Downloads"), env, disabled=set())
    path = macsetup.agent_path(env)
    value = plistlib.loads(path.read_bytes())
    path.write_bytes(plistlib.dumps({**value, "ProcessType": "Interactive"}))
    moved = make_app(tmp_path / "Applications")
    assert macsetup.refresh(moved, env) is True
    after = plistlib.loads(path.read_bytes())
    assert after["ProgramArguments"] == [str(macsetup.executable(moved)), "start"]
    assert after["ProcessType"] == "Interactive"                      # theirs, kept
    assert macsetup.refresh(moved, env) is False


def test_a_failed_launch_is_a_dialog_with_her_icon_that_does_not_wait(tmp_path, monkeypatch):
    app = make_app(tmp_path / "Applications")
    icon = app / "Contents" / "Resources" / "YuriOS.icns"
    icon.write_bytes(b"icns")
    started = []
    monkeypatch.setattr(macsetup.sys, "platform", "darwin")
    monkeypatch.setattr(macsetup.subprocess, "Popen",
                        lambda argv, **kw: started.append((argv, kw)))
    macsetup.message("YuriOS couldn't start", "the port is taken", app)
    (argv, kw), = started
    assert argv[0] == "osascript" and argv[3] == "YuriOS couldn't start\n\nthe port is taken"
    assert argv[4:] == [str(icon), "120"] and kw["start_new_session"] is True


# ---- the launcher and the CLI ---------------------------------------------------

@pytest.fixture
def packaged_app(tmp_path, monkeypatch):
    app = make_app(tmp_path / "Applications")
    monkeypatch.setattr(macsetup, "app_bundle", lambda *a, **k: app)
    monkeypatch.delenv("APPIMAGE", raising=False)
    return app


def test_the_house_is_started_through_the_apps_entry_point(packaged_app, tmp_path):
    entry = str(macsetup.executable(packaged_app))
    assert launcher.launch_path() == macsetup.executable(packaged_app)
    assert launcher.self_command() == [entry]
    assert launcher.supervisor_command(tmp_path / "house") == [
        entry, "daemon", "--root", str(tmp_path / "house")]


def test_the_command_hint_names_the_script_macos_puts_on_no_path(packaged_app, tmp_path,
                                                                  monkeypatch):
    monkeypatch.setattr(launcher.sys, "platform", "darwin")
    env = {"HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}
    assert launcher.cli_name(env) == launcher.shlex.quote(str(macsetup.executable(packaged_app)))
    launcher.install_command(env)
    assert launcher.cli_name(env) == "~/.local/bin/yurios"
    script = (tmp_path / ".local" / "bin" / "yurios").read_text()
    assert str(macsetup.executable(packaged_app)) in script


@pytest.mark.parametrize("argv", [["open"], ["start"], ["restart"], ["autostart", "on"],
                                  ["daemon"], []])
def test_disk_image_refuses_before_setup_or_changing_existing_entries(
        packaged_app, tmp_path, monkeypatch, capsys, argv):
    from yurios import firstrun

    said = []
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path / "house"))
    monkeypatch.delenv("YURIOS_NO_REFRESH", raising=False)
    monkeypatch.setattr(cli.paths, "packaged", lambda: True)
    monkeypatch.setattr(firstrun, "prepare", lambda root: pytest.fail("prepared the house"))
    monkeypatch.setattr(launcher, "notify", lambda *a: said.append(a))
    macsetup.login_on(packaged_app, disabled=set())
    command = launcher.install_command()
    entries = {path: path.read_bytes() for path in (macsetup.agent_path(), command)}
    mounted = make_app(tmp_path / "Volumes" / "YuriOS")
    monkeypatch.setattr(macsetup, "app_bundle", lambda *a, **k: mounted)
    monkeypatch.setattr(macsetup, "_read_only", lambda app: app == mounted)

    assert cli.main(argv) == 1
    reason = macsetup.misplaced(mounted)
    assert reason in capsys.readouterr().err
    assert said == ([("YuriOS can't start from here", reason)] if argv == ["open"] else [])
    assert all(path.read_bytes() == original for path, original in entries.items())


def test_version_refreshes_a_moved_app_but_never_a_disk_image(packaged_app, tmp_path,
                                                             monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("YURIOS_NO_REFRESH", raising=False)
    command = launcher.install_command()
    original = command.read_bytes()
    other = make_app(tmp_path / "Elsewhere")
    monkeypatch.setattr(macsetup, "app_bundle", lambda *a, **k: other)
    for read_only in (True, False):
        monkeypatch.setattr(macsetup, "_read_only", lambda app: read_only)
        with pytest.raises(SystemExit) as exit_info:
            cli.main(["--version"])
        assert exit_info.value.code == 0
        if read_only:
            assert command.read_bytes() == original
        else:
            assert str(macsetup.executable(other)) in command.read_text()


def test_autostart_on_a_mac_is_the_launch_agent(packaged_app, tmp_path, monkeypatch, capsys):
    import argparse

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(cli.sys, "platform", "darwin")
    monkeypatch.setattr(macsetup, "_launchctl_disabled", lambda uid: set())
    assert cli.command_autostart(argparse.Namespace(action="on")) == 0
    assert macsetup.ours(macsetup.agent_path())
    assert cli.command_autostart(argparse.Namespace(action="status")) == 0
    assert "start at login: on" in capsys.readouterr().out
    assert cli.command_autostart(argparse.Namespace(action="off")) == 0
    assert not macsetup.agent_path().exists()
    assert cli.command_desktop(argparse.Namespace(action="status")) == 0
    assert "the YuriOS app" in capsys.readouterr().out


def test_uninstall_on_a_mac_keeps_her_data_and_says_where_the_app_is(
        packaged_app, tmp_path, monkeypatch, capsys):
    import argparse

    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setattr(macsetup, "_launchctl_disabled", lambda uid: set())
    macsetup.login_on(packaged_app)
    launcher.install_command()
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    root = tmp_path / "house"
    (root / "data").mkdir(parents=True)
    assert cli._uninstall_packaged(argparse.Namespace(yes=True), root) == 0
    out = capsys.readouterr().out
    assert not macsetup.agent_path().exists()
    assert not (tmp_path / ".local" / "bin" / "yurios").exists()
    assert (root / "data").is_dir()
    assert f"Move {packaged_app} to the Bin" in out
    assert f"Language model downloads: {root / 'models'}" in out
    assert "Estimated model files: 0 B" in out


# ---- the build -----------------------------------------------------------------

def macos_build():
    """packaging/macos/build.py, which is a script rather than a module."""
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "macos_build", Path(__file__).parents[1] / "packaging" / "macos" / "build.py")
    assert spec and spec.loader
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    return build


def test_the_mac_build_names_the_same_bundle_the_program_looks_for():
    build = macos_build()
    assert build.BUNDLE_ID == macsetup.LABEL
    assert build.TARGET == macsetup.TARGET and build.APP_NAME == macsetup.APP_NAME


def test_the_pinned_llama_cpp_has_a_reviewed_metal_wheel():
    """Moving the pin without the Metal wheel's hash would fail the release
    build; add it to LLAMA_METAL_MAC_SHA256 beside the others (SPEC §45.10)."""
    build = macos_build()
    pin = build.constraint("llama-cpp-python")
    assert len(build.LLAMA_METAL_MAC_SHA256.get(pin, "")) == 64, (
        f"no reviewed macOS Metal wheel hash for llama-cpp-python {pin}")


def test_the_mac_build_leaves_out_the_llama_wheels_second_copy_and_headers(tmp_path):
    """The wheel's top-level lib and include are copies for C programs;
    `llama_cpp` loads its own lib folder (SPEC §45.10)."""
    build = macos_build()
    python = tmp_path / "python"
    site = python / "lib" / "python3.12" / "site-packages"
    kept = ["bin/python3.12", "lib/libpython3.12.dylib", "lib/python3.12/os.py",
            "lib/python3.12/site-packages/llama_cpp/lib/libllama.dylib",
            "lib/python3.12/site-packages/torch/lib/libtorch_cpu.dylib"]
    gone = ["include/python3.12/Python.h", "lib/pkgconfig/python3.pc",
            "lib/python3.12/config-3.12-darwin/libpython3.12.a",
            "lib/python3.12/site-packages/torch/include/ATen/ATen.h",
            "lib/python3.12/site-packages/lib/libllama.dylib",
            "lib/python3.12/site-packages/lib/cmake/llama/llama-config.cmake",
            "lib/python3.12/site-packages/include/llama.h"]
    for name in kept + gone:
        (python / name).parent.mkdir(parents=True, exist_ok=True)
        (python / name).write_bytes(b"12345")
    record = site / "llama_cpp_python-0.3.38.dist-info" / "RECORD"
    record.parent.mkdir(parents=True)
    record.write_text("llama_cpp/lib/libllama.dylib,sha256=x,5\nlib/libllama.dylib,sha256=x,5\n"
                      "lib/cmake/llama/llama-config.cmake,sha256=x,5\ninclude/llama.h,sha256=x,5\n")
    gone_count, size = build.prune_build_only(python)
    assert gone_count == len(gone) and size == 5 * len(gone)
    assert all((python / name).is_file() for name in kept)
    assert not any((python / name).exists() for name in gone)
    assert not (site / "lib").exists() and not (site / "include").exists()


def test_the_mac_build_file_puts_its_git_and_node_first(tmp_path, monkeypatch):
    """The build file's `path` reaches Resources/git/bin and Resources/node/bin
    from the program folder, as `firstrun.environment` resolves it."""
    build = macos_build()
    resources = tmp_path / "YuriOS.app" / "Contents" / "Resources"
    program = resources / "program"
    (program / "yurios").mkdir(parents=True)
    info = build.write_build_file(program, "0.3.0", "abc", "today")
    assert info["target"] == "macos-arm64" and "llama_gpu" not in info
    assert [(program / p).resolve() for p in info["path"]] == [
        (resources / "git" / "bin").resolve(), (resources / "node" / "bin").resolve()]
