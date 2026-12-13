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


LLAMA_FUNCTIONS = ("llama_vulkan_sha256", "nvidia_card", "wants_gpu_llama",
                   "llama_offloads", "install_llama_vulkan", "install_llama_cpp")
VULKAN_SHA = "0529ca02aa28116b417d54214c2c722405b8d416b8bed14348abe82e203ed899"


def _install_llama(tmp_path, *, have: str = "", wheel_ok: bool = True,
                   pinned: bool = False, extras: str = "test,llm,voice",
                   platform: str = "wsl", card: bool = False, have_gpu: bool = False,
                   vulkan_ok: bool = True, pin: str = "0.3.38") -> list[str]:
    """Run install_llama_cpp with uv, nvidia-smi and the venv's python faked.

    Returns what it ran: each uv command, and a requirement file's contents
    after it. The fake python offloads when *have_gpu* is installed, or once a
    Vulkan install has gone in and *vulkan_ok* says that build loads."""
    (tmp_path / "constraints.txt").write_text(f"llama-cpp-python=={pin}\nnumpy==2.0\n")
    built = tmp_path / "built"
    built.write_text("gpu" if have_gpu else "cpu")
    python = tmp_path / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$*" in\n'
        f'  *supports_gpu_offload*) [ "$(cat {built})" = gpu ] ;;\n'
        f"  *) {'echo ' + have if have else 'exit 1'} ;;\n"
        "esac\n")
    python.chmod(0o755)
    on_vulkan = f'echo {"gpu" if vulkan_ok else "cpu"} > "{built}"'
    script = (
        "set -Eeuo pipefail\nlog() { echo \"log: $*\"; }\n"
        'uv() { echo "uv: $*"; local a prev=""; for a in "$@"; do\n'
        '  [ "$prev" = -r ] && sed "s/^/req: /" "$a"; prev="$a"; done\n'
        '  case "$*" in\n'
        f'    *whl/vulkan*) {on_vulkan}; return 0 ;;\n'
        f'    *) echo cpu > "{built}"; {"return 0" if wheel_ok else "return 1"} ;;\n'
        "  esac; }\n"
        f"nvidia-smi() {{ {'return 0' if card else 'return 1'}; }}\n"
        'install_build_tools() { echo "build tools"; }\n'
        f'ROOT_DIR="{tmp_path}"; PYTHON="{python}"; PLATFORM={platform}\n'
        f'EXTRAS="{extras}"; USE_PINS={"true" if pinned else "false"}\n'
        'LLAMA_CPU_WHEELS="https://abetlen.github.io/llama-cpp-python/whl/cpu"\n'
        'LLAMA_VULKAN_WHEELS="https://abetlen.github.io/llama-cpp-python/whl/vulkan"\n'
        + "".join(_function(name) for name in LLAMA_FUNCTIONS) + "install_llama_cpp\n")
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


def _cpu_wheel(tmp_path, *extra: str) -> str:
    return ("uv: pip install --python {} --no-deps --only-binary llama-cpp-python {}"
            "--index-url https://abetlen.github.io/llama-cpp-python/whl/cpu "
            "llama-cpp-python>=0.3.38").format(tmp_path / "python",
                                               "".join(f"{e} " for e in extra))


def test_a_linux_gpu_gets_the_prebuilt_vulkan_wheel_by_hash(tmp_path):
    """SPEC §2.4: a GPU machine must not get the CPU build because CUDA needs a compiler."""
    ran = _install_llama(tmp_path, platform="linux", card=True)

    assert len(ran) == 2
    assert ran[0].startswith("uv: pip install --python {} --no-deps --only-binary "
                             "llama-cpp-python ".format(tmp_path / "python"))
    assert "--index-url https://abetlen.github.io/llama-cpp-python/whl/vulkan" in ran[0]
    assert "--require-hashes" in ran[0]
    assert ran[1] == f"req: llama-cpp-python==0.3.38 --hash=sha256:{VULKAN_SHA}"


def test_a_vulkan_build_that_cannot_reach_the_gpu_falls_back_to_the_cpu_wheel(tmp_path):
    """No libvulkan.so.1, or no Vulkan driver for the card: she still gets a llama.cpp."""
    ran = _install_llama(tmp_path, platform="linux", card=True, vulkan_ok=False)

    assert "whl/vulkan" in ran[0]
    assert ran[-1] == _cpu_wheel(tmp_path, "--reinstall-package llama-cpp-python")


def test_a_version_with_no_reviewed_vulkan_wheel_takes_the_cpu_wheel(tmp_path):
    """A pin moved past the hash table is never installed unchecked."""
    ran = _install_llama(tmp_path, platform="linux", card=True, pin="0.3.39")

    assert not any("whl/vulkan" in line for line in ran)
    assert ran[-1].endswith("llama-cpp-python>=0.3.39")
    assert "whl/cpu" in ran[-1]


def test_a_cpu_build_beside_a_card_is_replaced_by_the_gpu_build(tmp_path):
    """What every GPU install had before this: a rerun puts the card to work."""
    ran = _install_llama(tmp_path, platform="linux", card=True, have="0.3.38")

    assert "whl/vulkan" in ran[0]


def test_a_gpu_build_already_installed_is_kept(tmp_path):
    """Including a CUDA build somebody compiled by hand."""
    assert _install_llama(tmp_path, platform="linux", card=True, have="0.3.38",
                          have_gpu=True) == []


def test_without_a_card_linux_keeps_the_cpu_wheel(tmp_path):
    assert _install_llama(tmp_path, platform="linux") == [_cpu_wheel(tmp_path)]


def test_wsl_with_a_card_takes_the_cpu_wheel_and_leaves_the_gpu_to_lm_studio(tmp_path):
    """Under WSL the card belongs to LM Studio on Windows, the recommended road."""
    assert _install_llama(tmp_path, card=True) == [_cpu_wheel(tmp_path)]


def _bridge_answer(tmp_path, answer: str) -> str:
    """Ask select_lmstudio_bridge on a terminal (script(1)) and answer it."""
    script = tmp_path / "ask.sh"
    script.write_text("set -Eeuo pipefail\nlog() { :; }\nPLATFORM=wsl; LMSTUDIO_BRIDGE=\"\"\n"
                      + _function("select_lmstudio_bridge")
                      + 'select_lmstudio_bridge\necho "bridge=$LMSTUDIO_BRIDGE"\n')
    out = subprocess.run(["script", "-qec", f"bash {script}", "/dev/null"], cwd=tmp_path,
                         input=answer + "\n", capture_output=True, text=True, check=True)
    return out.stdout


@pytest.mark.skipif(sys.platform != "linux", reason="needs util-linux script(1) for a tty")
def test_windows_recommends_lm_studio_and_takes_it_on_enter(tmp_path):
    shown = _bridge_answer(tmp_path, "")
    assert "Run her model in LM Studio on Windows? (recommended)" in shown
    assert "[Y/n]" in shown and "bridge=true" in shown
    assert "bridge=false" in _bridge_answer(tmp_path, "n")


def test_the_pinned_llama_cpp_has_a_reviewed_gpu_wheel():
    """Moving the pin without the Vulkan wheel's hash quietly puts every GPU
    install back on the CPU (SPEC §2.4). Add the new hash to llama_vulkan_sha256."""
    pin = next(line.split("==", 1)[1].strip()
               for line in (ROOT / "constraints.txt").read_text().splitlines()
               if line.startswith("llama-cpp-python=="))
    script = _function("llama_vulkan_sha256") + f"llama_vulkan_sha256 {pin}\n"
    out = subprocess.run(["bash", "-c", script], capture_output=True, text=True)

    assert out.returncode == 0, f"no reviewed Vulkan wheel hash for llama-cpp-python {pin}"
    assert len(out.stdout.strip()) == 64


def _lm_studio_first(tmp_path, *, platform: str = "linux", card: bool = False,
                     vendors: tuple[str, ...] = ()) -> str:
    for i, vendor in enumerate(vendors):
        device = tmp_path / "drm" / f"card{i}" / "device"
        device.mkdir(parents=True)
        (device / "vendor").write_text(vendor + "\n")
    script = (f"set -Eeuo pipefail\nPLATFORM={platform}; DRM_DIR={tmp_path / 'drm'}\n"
              f"nvidia-smi() {{ {'return 0' if card else 'return 1'}; }}\n"
              + "".join(_function(name) for name in ("nvidia_card", "amd_gpu",
                                                      "lm_studio_first"))
              + "lm_studio_first\n")
    return subprocess.run(["bash", "-c", script], capture_output=True, text=True,
                          check=True).stdout.strip()


def test_lm_studio_is_recommended_on_windows_and_beside_an_amd_gpu(tmp_path):
    """SPEC §2.4: the GPU llama.cpp is installed for NVIDIA only."""
    assert _lm_studio_first(tmp_path / "w", platform="wsl") == "windows"
    assert _lm_studio_first(tmp_path / "a", vendors=("0x1002",)) == "amd"
    # An NVIDIA card gets the Vulkan wheel, even beside a Radeon iGPU.
    assert _lm_studio_first(tmp_path / "n", card=True, vendors=("0x1002",)) == ""
    assert _lm_studio_first(tmp_path / "i", vendors=("0x8086",)) == ""
    assert _lm_studio_first(tmp_path / "m", platform="macos", vendors=("0x1002",)) == ""
