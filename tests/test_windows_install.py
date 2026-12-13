"""Installing from a Windows clone: install.bat, line endings, and the parts of
install.sh a fresh WSL Ubuntu exercises.

A clone made by Git for Windows used to arrive with CRLF line endings, so
install.sh died in WSL on `bash\\r` and a copied .env carried a \\r on every
value. PyPI has only llama-cpp-python's source, and a fresh Ubuntu has no
compiler to build it. Each test here pins one of those fixes.
"""

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = (ROOT / "install.sh").read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = INSTALLER.index(f"{name}() {{")
    return INSTALLER[start:INSTALLER.index("\n}\n", start) + 3]


def _attr(path: str, attr: str) -> str:
    out = subprocess.run(["git", "check-attr", attr, "--", path], cwd=ROOT,
                         capture_output=True, text=True, check=True).stdout
    return out.rsplit(": ", 1)[-1].strip()


@pytest.mark.parametrize("path", [
    "install.sh", ".env.example", "scripts/docker-entrypoint.sh", "scripts/check.sh",
    "yurios/cli.py",
])
def test_linux_side_files_check_out_with_lf_on_every_platform(path):
    assert _attr(path, "eol") == "lf"


@pytest.mark.parametrize("path", ["install.bat", "scripts/windows/install.ps1"])
def test_windows_entry_points_check_out_with_crlf(path):
    """cmd.exe misparses labels and blocks in an LF batch file."""
    assert _attr(path, "eol") == "crlf"


@pytest.mark.parametrize("path", ["install.bat", "scripts/windows/install.ps1"])
def test_windows_entry_points_are_ascii(path):
    """Windows PowerShell 5.1 reads a script without a BOM in the ANSI code page,
    so one em dash can break the parse on a machine with another locale."""
    data = (ROOT / path).read_bytes()
    assert all(b < 0x80 for b in data), [
        (n, line) for n, line in enumerate(data.decode("utf-8").splitlines(), 1)
        if any(ord(c) >= 0x80 for c in line)]


def test_install_bat_runs_the_powershell_installer_with_its_arguments():
    bat = (ROOT / "install.bat").read_text(encoding="utf-8")
    assert r'-ExecutionPolicy Bypass -File "%~dp0scripts\windows\install.ps1" %*' in bat


def test_the_windows_installer_runs_install_sh_from_wsls_own_disk():
    ps1 = (ROOT / "scripts/windows/install.ps1").read_text(encoding="utf-8")
    assert "'--install', '--no-distribution'" in ps1          # asks first, see Install-Wsl
    assert "Ask 'Install WSL now?' $true" in ps1
    assert '$LinuxRepo = "$home_/$LinuxDirName"' in ps1
    assert "--cd $LinuxRepo --exec bash ./install.sh @pass" in ps1


def _fake_bin(tmp_path: Path, **scripts: str) -> Path:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    for name, body in scripts.items():
        path = bin_dir / name
        path.write_text("#!/bin/sh\n" + body + "\n", encoding="utf-8")
        path.chmod(0o755)
    return bin_dir


def test_git_bash_hands_the_install_to_install_bat(tmp_path):
    """PowerShell's `./install.sh` opens Git Bash in a window that closes as
    soon as the script exits: say where to go, and start install.bat."""
    calls = tmp_path / "calls"
    bin_dir = _fake_bin(
        tmp_path,
        uname="echo MINGW64_NT-10.0-26300",
        cygpath='echo "C:\\\\YuriOS\\\\install.bat"',
        sleep=":",
        **{"cmd.exe": f'echo "$@" >> "{calls}"'},
    )
    run = subprocess.run(["bash", str(ROOT / "install.sh"), "--thin"],
                         env={**os.environ, "PATH": f"{bin_dir}:/usr/bin:/bin"},
                         capture_output=True, text=True)

    assert run.returncode == 1
    assert "install.bat" in run.stderr
    assert calls.read_text().split() == [
        "//c", "start", "YuriOS", "installer", "C:\\YuriOS\\install.bat", "--thin"]


def test_env_written_from_a_windows_checkout_has_no_carriage_returns(tmp_path):
    (tmp_path / ".env.example").write_bytes(
        b"CHAT_MODEL=NONE\r\nLMSTUDIO_BASE_URL=http://localhost:1234/v1\r\n")
    script = ("set -Eeuo pipefail\nlog() { :; }\nENV_CREATED=false\n"
              + _function("prepare_local_state") + "prepare_local_state\n")
    subprocess.run(["bash", "-c", script], cwd=tmp_path, check=True,
                   env={**os.environ, "PYTHON": sys.executable})

    assert b"\r" not in (tmp_path / ".env").read_bytes()


def _install_llama(tmp_path, *, have: str = "", wheel_ok: bool = True,
                   pinned: bool = False, extras: str = "test,llm,voice") -> list[str]:
    """Run install_llama_cpp with uv and the venv's python faked; return what it ran."""
    (tmp_path / "constraints.txt").write_text("llama-cpp-python==0.3.38\nnumpy==2.0\n")
    python = tmp_path / "python"
    python.write_text(f"#!/bin/sh\n{'echo ' + have if have else 'exit 1'}\n")
    python.chmod(0o755)
    script = (
        "set -Eeuo pipefail\nlog() { echo \"log: $*\"; }\n"
        f'uv() {{ echo "uv: $*"; {"return 0" if wheel_ok else "return 1"}; }}\n'
        'install_build_tools() { echo "build tools"; }\n'
        f'ROOT_DIR="{tmp_path}"; PYTHON="{python}"; PLATFORM=wsl\n'
        f'EXTRAS="{extras}"; USE_PINS={"true" if pinned else "false"}\n'
        'LLAMA_CPU_WHEELS="https://abetlen.github.io/llama-cpp-python/whl/cpu"\n'
        + _function("install_llama_cpp") + "install_llama_cpp\n")
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                         check=True).stdout
    return [line for line in out.splitlines() if not line.startswith("log: ")]


def test_llama_cpp_comes_from_a_prebuilt_wheel_alone(tmp_path):
    ran = _install_llama(tmp_path)

    assert ran == ["uv: pip install --python {} --no-deps --only-binary llama-cpp-python "
                   "--index-url https://abetlen.github.io/llama-cpp-python/whl/cpu "
                   "llama-cpp-python>=0.3.38".format(tmp_path / "python")]


def test_llama_cpp_already_new_enough_is_kept(tmp_path):
    """A rerun must never replace a CUDA build somebody compiled by hand."""
    assert _install_llama(tmp_path, have="0.3.38") == []
    assert _install_llama(tmp_path, have="0.3.40") == []


def test_llama_cpp_older_than_the_floor_is_replaced(tmp_path):
    assert _install_llama(tmp_path, have="0.3.30")[0].endswith("llama-cpp-python>=0.3.38")


def test_pinned_install_takes_exactly_the_pinned_llama_cpp(tmp_path):
    assert _install_llama(tmp_path, have="0.3.40", pinned=True)[0].endswith(
        "llama-cpp-python==0.3.38")


def test_no_wheel_falls_back_to_installing_a_compiler(tmp_path):
    assert _install_llama(tmp_path, wheel_ok=False)[-1] == "build tools"


def test_no_llm_extra_installs_no_llama_cpp(tmp_path):
    assert _install_llama(tmp_path, extras="test,voice") == []
