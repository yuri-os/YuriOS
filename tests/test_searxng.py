"""Her search instance as a managed container (SPEC §7.7).

The container is the one dependency in this project that can be *present but
wrong*, so most of these pin which sentence the user gets: a stopped container, a
missing one, and one that is up but refusing JSON are three different fixes, and
telling somebody the wrong one costs them an afternoon.

No Docker is invoked anywhere here — the runtime probes are patched, because a
test suite that needs a container daemon isn't offline (SPEC §27).
"""
from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from yurios import searxng


class Cfg:
    def __init__(self, backend="searxng", url="http://localhost:8080"):
        self.search_backend = backend
        self.searxng_url = url


@pytest.fixture(autouse=True)
def no_colima(monkeypatch):
    """A developer's own Colima must not be started by the suite."""
    monkeypatch.setattr(searxng, "wake_runtime", lambda: searxng.usable())


@pytest.fixture
def nodocker(monkeypatch):
    monkeypatch.setattr(searxng, "runtime", lambda: None)
    monkeypatch.setattr(searxng, "usable", lambda cmd=None: False)


REAL_WAKE = searxng.wake_runtime


def fake_state(monkeypatch, value):
    monkeypatch.setattr(searxng, "state", lambda cmd=None: value)


def fake_probe(monkeypatch, ok, why="because"):
    monkeypatch.setattr(searxng, "probe", lambda url, **kw: (ok, why))


# ------------------------------------------------------------------- basics

@pytest.mark.parametrize("url,local", [
    ("http://localhost:8080", True),
    ("http://127.0.0.1:8080", True),
    ("http://[::1]:8080", True),
    ("https://searx.example.com", False),
    ("http://192.168.1.50:8080", False),      # the LAN is somebody else's box
])
def test_only_a_loopback_instance_is_ours_to_manage(url, local):
    assert searxng.is_local(url) is local


@pytest.mark.parametrize("url,port", [
    ("http://localhost:8080", 8080),
    ("http://localhost", 8080),
    ("https://searx.example.com", 443),
])
def test_port_of(url, port):
    assert searxng.port_of(url) == port


def test_settings_are_written_once_and_never_overwritten(tmp_path):
    path, created = searxng.write_settings(tmp_path)
    assert created and path.is_file()
    assert "formats:" in path.read_text() and "json" in path.read_text()

    path.write_text("# the user's own edits\n")
    path2, created2 = searxng.write_settings(tmp_path)
    # A rerun of the installer must not revert somebody's engine choices.
    assert path2 == path and created2 is False
    assert path.read_text() == "# the user's own edits\n"


def test_each_install_gets_its_own_secret(tmp_path):
    a, _ = searxng.write_settings(tmp_path / "a")
    b, _ = searxng.write_settings(tmp_path / "b")
    assert a.read_text() != b.read_text()


# -------------------------------------------------------------------- probe

def probing(monkeypatch, response):
    def get(url, params=None, timeout=None):
        if isinstance(response, Exception):
            raise response
        return response
    monkeypatch.setattr(httpx, "get", get)


def test_probe_names_the_disabled_json_format_on_403(monkeypatch):
    """The trap: HTML works, JSON is 403, and the status code points at auth."""
    probing(monkeypatch, httpx.Response(403))
    ok, why = searxng.probe("http://localhost:8080")
    assert ok is False and "search.formats" in why


def test_probe_is_happy_with_real_json(monkeypatch):
    probing(monkeypatch, httpx.Response(200, json={"results": []}))
    assert searxng.probe("http://localhost:8080") == (True, "answering JSON")


def test_probe_rejects_a_200_that_is_not_json(monkeypatch):
    """A captive portal or a reverse proxy's error page answers 200 cheerfully."""
    probing(monkeypatch, httpx.Response(200, text="<html>hi</html>"))
    ok, why = searxng.probe("http://localhost:8080")
    assert ok is False and "not JSON" in why


def test_probe_reports_an_unreachable_instance(monkeypatch):
    probing(monkeypatch, httpx.ConnectError("refused"))
    ok, why = searxng.probe("http://localhost:8080")
    assert ok is False and "not reachable" in why


# ------------------------------------------------------------------- status

def test_status_off_says_what_she_is_missing(tmp_path):
    info = searxng.status(Cfg(backend="off"), tmp_path)
    assert info["live"] is False and "no web hands" in info["detail"]


def test_status_fake_is_a_working_configuration(tmp_path):
    info = searxng.status(Cfg(backend="fake"), tmp_path)
    assert info["live"] is True


def test_status_asks_the_instance_before_it_blames_the_container(monkeypatch, tmp_path):
    """Somebody running SearXNG via compose, systemd, or a differently-named
    container has a perfectly good instance. Telling them to rerun install.sh
    would be both wrong and expensive."""
    fake_probe(monkeypatch, True, "answering JSON")
    fake_state(monkeypatch, "missing")
    info = searxng.status(Cfg(), tmp_path)
    assert info["live"] is True
    assert info["container"].startswith("not ours")


def test_status_blames_the_container_only_when_it_is_not_answering(monkeypatch, tmp_path):
    fake_probe(monkeypatch, False, "not reachable (ConnectError)")
    fake_state(monkeypatch, "exited")
    info = searxng.status(Cfg(), tmp_path)
    assert info["live"] is False
    assert "yurios start" in info["detail"]


def test_status_missing_container_points_at_the_installer(monkeypatch, tmp_path):
    fake_probe(monkeypatch, False, "not reachable")
    fake_state(monkeypatch, "missing")
    info = searxng.status(Cfg(), tmp_path)
    assert "install.sh" in info["detail"]


def test_status_no_docker_points_at_docker(monkeypatch, tmp_path):
    fake_probe(monkeypatch, False, "not reachable")
    fake_state(monkeypatch, "no-docker")
    info = searxng.status(Cfg(), tmp_path)
    assert "Docker" in info["detail"]


def test_a_remote_instance_is_reported_never_managed(monkeypatch, tmp_path):
    fake_probe(monkeypatch, True, "answering JSON")
    monkeypatch.setattr(searxng, "state",
                        lambda cmd=None: pytest.fail("touched the container"))
    info = searxng.status(Cfg(url="https://searx.example.com"), tmp_path)
    assert info["live"] is True and info["container"] == "not ours (remote instance)"


# ------------------------------------------------------------ ensure_running

def test_ensure_does_nothing_when_search_is_off(tmp_path, monkeypatch):
    monkeypatch.setattr(searxng, "probe",
                        lambda *a, **k: pytest.fail("probed a disabled backend"))
    assert searxng.ensure_running(Cfg(backend="off"), tmp_path) == (True, "")


def test_ensure_is_a_no_op_when_it_is_already_answering(monkeypatch, tmp_path):
    fake_probe(monkeypatch, True)
    monkeypatch.setattr(searxng, "start",
                        lambda cmd=None: pytest.fail("started a running instance"))
    assert searxng.ensure_running(Cfg(), tmp_path) == (True, "")


def test_ensure_starts_a_stopped_container(monkeypatch, tmp_path):
    started = []
    fake_probe(monkeypatch, False, "not reachable")
    fake_state(monkeypatch, "exited")
    monkeypatch.setattr(searxng, "start",
                        lambda cmd=None: (started.append(1), (True, "started"))[1])
    monkeypatch.setattr(searxng, "wait_ready",
                        lambda url, seconds=0: (True, "answering JSON"))
    ok, _why = searxng.ensure_running(Cfg(), tmp_path)
    assert ok is True and started == [1]


def test_ensure_never_makes_a_missing_container_fatal(monkeypatch, tmp_path):
    """A search instance that won't come up must not stop her booting — the
    voice stack's rule, applied to a service."""
    fake_probe(monkeypatch, False, "not reachable")
    fake_state(monkeypatch, "missing")
    ok, why = searxng.ensure_running(Cfg(), tmp_path)
    assert ok is False and "install.sh" in why      # a sentence, not an exception


def test_ensure_reports_a_dead_remote_instance_without_touching_docker(
        monkeypatch, tmp_path):
    fake_probe(monkeypatch, False, "not reachable (ConnectError)")
    monkeypatch.setattr(searxng, "state",
                        lambda cmd=None: pytest.fail("touched the container"))
    ok, why = searxng.ensure_running(Cfg(url="https://searx.example.com"), tmp_path)
    assert ok is False and "searx.example.com" in why


def test_a_missing_runtime_is_a_message_not_a_traceback(nodocker, tmp_path):
    assert searxng.state() == "no-docker"
    ok, why = searxng.create(tmp_path, url="http://localhost:8080")
    assert ok is False and "Docker" in why


def test_searxng_container_binds_loopback_pins_digest_disables_proxy_and_chmods(
        monkeypatch, tmp_path):
    """HIGH-11: loopback-only bind, image_proxy disabled, digest-pinned image, 0o600 settings."""
    import stat
    import subprocess

    calls: list[tuple[str, ...]] = []
    monkeypatch.setattr(searxng, "runtime", lambda: "docker")
    monkeypatch.setattr(searxng, "usable", lambda cmd=None: True)
    monkeypatch.setattr(
        searxng, "_run",
        lambda cmd, *args, timeout=30: (
            calls.append((cmd, *args)),
            subprocess.CompletedProcess([cmd, *args], 0, "", ""),
        )[1],
    )

    ok, _msg = searxng.create(tmp_path, url="http://localhost:8080", pull=True)
    assert ok is True
    assert "@sha256:" in searxng.IMAGE
    run_cmd = next(c for c in calls if "run" in c)
    assert "-p" in run_cmd
    port_arg = run_cmd[run_cmd.index("-p") + 1]
    assert port_arg == "127.0.0.1:8080:8080"

    settings = searxng.settings_path(tmp_path)
    content = settings.read_text(encoding="utf-8")
    assert "image_proxy: false" in content
    assert "image_proxy: true" not in content
    assert stat.S_IMODE(settings.stat().st_mode) == 0o600


# ------------------------------------------------- the VM Docker runs in on a Mac

def test_a_stopped_colima_is_started_and_nothing_else_is(monkeypatch):
    """After a reboot the VM the installer put Docker in is off."""
    ran, up = [], []
    monkeypatch.setattr(searxng, "usable", lambda cmd=None: bool(up))
    monkeypatch.setattr(searxng.subprocess, "run",
                        lambda args, **kw: (ran.append(args), up.append(1)))
    monkeypatch.setattr(searxng.shutil, "which", lambda name: None)
    assert REAL_WAKE() is False and ran == []           # Docker Desktop is theirs
    monkeypatch.setattr(searxng.shutil, "which", lambda name: f"/x/{name}")
    assert REAL_WAKE() is True and ran == [["colima", "start"]]
    assert REAL_WAKE() is True and len(ran) == 1        # already answering


def test_ensure_wakes_the_runtime_then_starts_the_container(monkeypatch, tmp_path):
    fake_probe(monkeypatch, False)
    states = iter(["no-docker", "exited"])
    monkeypatch.setattr(searxng, "state", lambda cmd=None: next(states))
    monkeypatch.setattr(searxng, "wake_runtime", lambda: True)
    monkeypatch.setattr(searxng, "start", lambda cmd=None: (True, "started"))
    monkeypatch.setattr(searxng, "wait_ready", lambda url, **kw: (True, "answering JSON"))
    assert searxng.ensure_running(Cfg(), tmp_path) == (True, "")


# ------------------------------------------------------- what install.sh does with it

INSTALLER = (Path(__file__).resolve().parent.parent / "install.sh").read_text(encoding="utf-8")


def _function(name: str) -> str:
    start = INSTALLER.index(f"\n{name}() {{") + 1
    return INSTALLER[start:INSTALLER.index("\n}\n", start) + 3]


def _closing() -> str:
    start = INSTALLER.index('if [ "$WEB_SEARCH_READY" = true ]; then')
    return INSTALLER[start:INSTALLER.index("\nfi\n", start) + 4]


def _install(tmp_path, *, env="SEARCH_BACKEND=off\n", answers=None, have=(), web="", platform="macos",
             docker_answers=False):
    """The web-search half of install.sh, in its own order, on a machine that
    has only the commands named in `have`. `answers=None` is an unattended run."""
    import os
    import pty
    import subprocess

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    calls = tmp_path / "calls"
    calls.touch()
    up = tmp_path / "up"
    if docker_answers:
        up.touch()
    # `brew install` puts the two commands there; `colima start` is what makes
    # Docker answer; "python" is yurios.searxng, answering for both.
    scripts = {
        "brew": 'for c in colima docker; do mv "$BIN/.$c" "$BIN/$c"; done',
        "colima": 'touch "$UP"',
        "docker": '[ -e "$UP" ]',
        "python": 'case "$3" in check) [ -e "$UP" ] ;; setup) exit "${SETUP:-0}" ;; esac',
    }
    for name, body in scripts.items():
        path = bin_dir / (name if name in have or name == "python" else f".{name}")
        path.write_text(f'#!/bin/bash\necho "{name} $*" >> "$CALLS"\n{body}\n')
        path.chmod(0o755)
    (tmp_path / ".env").write_text(env)
    script = "set -euo pipefail\n" + "".join(
        _function(f) for f in ("log", "set_env_value", "has_container_runtime",
                               "can_install_docker", "select_docker", "select_web_search",
                               "install_docker", "web_search_off", "setup_web_search")) + f"""
PLATFORM={platform}; SKIP_SYSTEM=false; INSTALL_COLIMA=false; SEARXNG_PORT=8080
WEB_SEARCH={web or "false"}; WEB_SEARCH_EXPLICIT={"true" if web else "false"}
WEB_SEARCH_READY=false; WEB_SEARCH_PROBLEM=""; WEB_SEARCH_URL=""
PYTHON="$BIN/python"; ROOT_DIR="$PWD"
select_web_search
select_docker
setup_web_search
""" + _closing()
    stdin, master = subprocess.DEVNULL, None
    if answers is not None:
        master, stdin = pty.openpty()
        os.write(master, answers.encode())
    try:
        out = subprocess.run(
            ["/bin/bash", "-c", script], cwd=tmp_path, stdin=stdin, text=True,
            capture_output=True, timeout=30,
            env={"PATH": f"{bin_dir}:/usr/bin:/bin", "BIN": str(bin_dir),
                 "CALLS": str(calls), "UP": str(up)})
    finally:
        if master is not None:
            os.close(master)
            os.close(stdin)
    assert out.returncode == 0, out.stderr
    return out, (tmp_path / ".env").read_text(), calls.read_text()


@pytest.fixture
def no_real_docker():
    if any(Path(d, c).exists() for d in ("/usr/bin", "/bin") for c in ("docker", "podman", "brew")):
        pytest.skip("a container runtime in /usr/bin stands in for the missing one")


def test_yes_on_a_mac_without_docker_installs_it_and_ends_with_search_on(tmp_path, no_real_docker):
    """24 Dec, a Mac with no Docker: the question said so, a line in the middle
    of the install said so again, and the end said to run the installer."""
    out, env, calls = _install(tmp_path, answers="y\n\n", have=("brew",))
    assert "this script offers to install it" in out.stderr
    assert "brew install colima docker" in calls and "colima start" in calls
    assert "SEARCH_BACKEND=searxng" in env and "SEARXNG_URL=http://localhost:8080" in env
    assert "She can search the web" in out.stdout


@pytest.mark.parametrize("run,said", [
    (dict(answers="y\nn\n", have=("brew",)), "Docker is not installed"),      # declined
    (dict(web="true", have=("brew",)), "Docker is not installed"),             # unattended
    (dict(answers="y\n", platform="linux"), "Docker is not installed"),
    (dict(answers="y\n", have=("docker",)), "Docker is installed but not answering"),
])
def test_search_asked_for_and_not_set_up_says_why_at_the_end(tmp_path, no_real_docker, run, said):
    out, env, calls = _install(tmp_path, **run)
    end = out.stdout[out.stdout.index("You asked for web search, and it is still OFF"):]
    assert said in end
    assert "SEARCH_BACKEND=off" in env and "brew" not in calls


def test_a_rerun_keeps_web_search_that_is_already_on(tmp_path):
    env = "SEARCH_BACKEND=searxng\nSEARXNG_URL=http://10.0.0.2:8888\n"
    for i, answers in enumerate((None, "\n")):
        (tmp_path / str(i)).mkdir()
        out, after, _calls = _install(tmp_path / str(i), env=env, answers=answers)
        assert after == env
        assert "Web search stays on, through http://10.0.0.2:8888" in out.stdout


def test_no_web_search_still_turns_it_off(tmp_path):
    _out, env, _calls = _install(tmp_path, env="SEARCH_BACKEND=searxng\n", web="false")
    assert "SEARCH_BACKEND=off" in env
