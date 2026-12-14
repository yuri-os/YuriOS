"""`install.sh` offers her desktop window (SPEC §6.5) instead of hiding it behind a flag.

The tray's menu already had a switch per character for floating her, and on an
install made without `--desktop` every one of them failed into the daemon's log:
the extra was only ever installed for someone who knew to ask. These run the
installer's own `select_desktop` in bash — the interactive cases on a
pseudo-terminal, since `[ -t 0 ]` is what decides whether anyone is there.
"""
from __future__ import annotations

import os
import pty
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
INSTALLER = (ROOT / "install.sh").read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = INSTALLER.index(f"\n{name}() {{\n") + 1
    return INSTALLER[start:INSTALLER.index("\n}\n", start) + 3]


def _select_desktop(tmp_path, *, answer: str | None = None, platform: str = "linux",
                    display: str | None = ":0", explicit: bool = False,
                    thin: bool = False, webview: bool = False) -> tuple[str, str]:
    """Run `select_desktop` as the installer would. Returns (result, prompt).

    `answer` None is an unattended run (stdin not a terminal); a string is typed
    at a terminal. `webview` plants a venv whose python says pywebview is there.
    """
    venv = tmp_path / ".venv"
    if webview:
        (venv / "bin").mkdir(parents=True)
        python = venv / "bin" / "python"
        python.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        python.chmod(0o755)
    script = ("set -Eeuo pipefail\nlog() { echo \"==> $*\"; }\n"
              + _function("desktop_window_possible") + _function("venv_has_webview")
              + _function("select_desktop")
              + 'EXTRAS="test,llm"\nselect_desktop\n'
                'echo "RESULT $INSTALL_DESKTOP $EXTRAS"\n')
    env = {k: v for k, v in os.environ.items() if k not in ("DISPLAY", "WAYLAND_DISPLAY")}
    env.update(PLATFORM=platform, VENV_DIR=str(venv), SKIP_SYSTEM="false",
               INSTALL_DESKTOP="true" if explicit else "false",
               DESKTOP_EXPLICIT="true" if explicit else "false",
               INSTALL_THIN="true" if thin else "false")
    if display:
        env["DISPLAY"] = display
    if answer is None:
        run = subprocess.run(["bash", "-c", script], env=env, stdin=subprocess.DEVNULL,
                             capture_output=True, text=True, check=True, timeout=30)
    else:
        primary, terminal = pty.openpty()
        try:
            os.write(primary, (answer + "\n").encode())
            run = subprocess.run(["bash", "-c", script], env=env, stdin=terminal,
                                 capture_output=True, text=True, check=True, timeout=30)
        finally:
            os.close(terminal)
            os.close(primary)
    result = next(line for line in run.stdout.splitlines() if line.startswith("RESULT "))
    return result.removeprefix("RESULT "), run.stderr


def test_someone_at_a_desktop_is_offered_her_window_and_enter_means_yes(tmp_path):
    result, prompt = _select_desktop(tmp_path, answer="")
    assert result == "true test,llm,desktop"
    assert "Float her on your desktop?" in prompt
    assert "~800 MB" in prompt                     # the size, before the answer
    assert "[Y/n]" in prompt


def test_no_leaves_her_in_the_browser(tmp_path):
    result, prompt = _select_desktop(tmp_path, answer="n")
    assert result == "false test,llm"
    assert "rerun with --desktop" in prompt


def test_an_unattended_run_is_never_asked_and_leaves_it_out(tmp_path):
    result, prompt = _select_desktop(tmp_path, answer=None)
    assert result == "false test,llm"
    assert "Float her" not in prompt


@pytest.mark.parametrize("case", [
    {"explicit": True},                            # --desktop/--no-desktop answered it
    {"thin": True},                                # the lean install
    {"platform": "wsl"},                           # her window there is a Windows browser
    {"display": None},                             # no screen to float her on
])
def test_it_is_not_asked_where_the_answer_cannot_matter(tmp_path, case):
    result, prompt = _select_desktop(tmp_path, answer="", **case)
    assert "Float her" not in prompt
    expected = "true test,llm" if case.get("explicit") else "false test,llm"
    assert result == expected                      # nothing appended twice, nothing added


def test_a_rerun_keeps_a_window_already_installed_without_asking(tmp_path):
    """Including unattended: the packages are there, and keeping the extra in
    the install keeps them current with everything else."""
    result, prompt = _select_desktop(tmp_path, answer=None, webview=True)
    assert result == "true test,llm,desktop"
    assert "Float her" not in prompt


def test_macos_is_offered_it_without_a_display_variable(tmp_path):
    result, _ = _select_desktop(tmp_path, answer="y", platform="macos", display=None)
    assert result == "true test,llm,desktop"


def test_it_is_asked_before_the_system_packages_it_decides():
    """`install_system_packages` adds Qt's libraries only when INSTALL_DESKTOP is
    true, so the question has to come first — and both before the pip install."""
    asked = INSTALLER.index("\nselect_desktop ")
    assert asked < INSTALLER.index("\n    install_system_packages\n")
    assert asked < INSTALLER.index('-e ".[$EXTRAS]"')


@pytest.mark.parametrize("flags, has_desktop", [
    ([], False),                                   # a dry run asks nobody
    (["--desktop"], True),
    (["--no-desktop"], False),
    (["--desktop", "--no-desktop"], False),        # the last word wins, as for --tray
])
def test_the_flags_answer_it_up_front(flags, has_desktop):
    extras = subprocess.run(
        ["bash", str(ROOT / "install.sh"), *flags, "--print-extras"],
        capture_output=True, text=True, check=True, timeout=30,
    ).stdout.strip().split(",")
    assert ("desktop" in extras) is has_desktop
