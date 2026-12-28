"""How a packaged YuriOS launches and sits on the desktop (SPEC §45.6).

An AppImage is a mount that ends with the process that opened it, it moves
when a person moves one file, and a double-click has no terminal to print to.
These hold the launcher to those facts without building an image: the
supervisor is started through the AppImage itself, entries follow the file, a
person's own desktop files are never touched, and her room opens signed in
without the owner token ever reaching the browser.
"""
from __future__ import annotations

import errno
import json
import os
import shlex
import shutil
import subprocess
from argparse import Namespace
from pathlib import Path

import pytest
from PIL import Image

from yurios import cli, launcher, paths


@pytest.fixture
def packaged(monkeypatch, tmp_path):
    """A packaged program run from an AppImage file in tmp_path."""
    monkeypatch.setattr(cli.sys, "platform", "linux")        # an AppImage runs nowhere else
    build = tmp_path / "program" / "yurios" / "_build.json"
    build.parent.mkdir(parents=True)
    build.write_text(json.dumps({"version": "1.0.0", "commit": "0123456789abcdef0123"}))
    monkeypatch.setattr(paths, "BUILD_FILE", build)
    image = tmp_path / "apps" / "YuriOS-1.0.0-x86_64.AppImage"
    image.parent.mkdir()
    image.write_bytes(b"\x7fELF")
    monkeypatch.setenv("APPIMAGE", str(image))
    # Every AppImage launch writes its file-manager thumbnails: never into the
    # real ~/.cache.
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    return image


@pytest.fixture
def xdg(monkeypatch, tmp_path):
    """The desktop's folders, and a home of its own: the `yurios` command goes
    in `~/.local/bin`, and no test may write one into the real home."""
    data, config = tmp_path / "xdg-data", tmp_path / "xdg-config"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config))
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", "/usr/bin:/bin")
    return data, config


# ---- version -----------------------------------------------------------------

def test_the_version_is_the_build_files(packaged):
    assert launcher.version() == "1.0.0"
    assert launcher.version_text() == "YuriOS 1.0.0 (0123456789ab)"


def test_a_checkout_reports_its_own_version_and_no_commit():
    text = launcher.version_text()
    assert text.startswith("YuriOS ") and "(" not in text


def test_yurios_version_prints_it(capsys):
    with pytest.raises(SystemExit) as done:
        cli.main(["--version"])
    assert done.value.code == 0
    assert capsys.readouterr().out.startswith("YuriOS ")


# ---- the supervisor outlives the click -----------------------------------------

def test_an_appimage_starts_its_supervisor_through_the_appimage(packaged, tmp_path):
    """A supervisor forked from this process would lose its program files when
    the click's process exits and the image unmounts; a fresh run of the image
    holds a mount of its own."""
    root = tmp_path / "data"
    assert launcher.supervisor_command(root) == [str(packaged), "daemon", "--root", str(root)]
    assert launcher.self_command() == [str(packaged)]


def test_a_checkout_ignores_a_stray_appimage_variable(monkeypatch, tmp_path):
    stray = tmp_path / "Other.AppImage"
    stray.write_bytes(b"")
    monkeypatch.setenv("APPIMAGE", str(stray))
    assert launcher.appimage() is None
    command = launcher.supervisor_command(tmp_path)
    assert command[1:3] == ["-m", "yurios.daemon"]


def test_yurios_start_launches_what_the_launcher_names(packaged, tmp_path, monkeypatch, xdg):
    class Process:
        pid = 4321
        returncode = None

        def poll(self):
            return None

    launched = []
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.subprocess, "Popen",
                        lambda argv, **kwargs: launched.append(argv) or Process())
    monkeypatch.setattr(cli, "_wait_for_ready", lambda cfg, *, proc=None: None)

    assert cli.command_start(Namespace(foreground=False)) == 0
    assert launched == [[str(packaged), "daemon", "--root", str(tmp_path)]]


def test_the_hidden_daemon_command_runs_the_supervisor(monkeypatch, tmp_path):
    seen = []
    monkeypatch.setattr(cli.daemon, "main", lambda argv: seen.append(argv) or 0)
    assert cli.command_daemon(Namespace(root=str(tmp_path), server=[])) == 0
    assert seen == [["--root", str(tmp_path)]]


# ---- her room, signed in -----------------------------------------------------

@pytest.mark.parametrize("host, want", [
    ("127.0.0.1", "http://127.0.0.1:8768"),
    ("0.0.0.0", "http://127.0.0.1:8768"),
    ("::", "http://127.0.0.1:8768"),
    ("::1", "http://[::1]:8768"),
    ("localhost", "http://localhost:8768"),
])
def test_the_origin_reaches_a_wildcard_bind_on_loopback(host, want):
    assert launcher.origin(host, 8768) == want


def test_the_room_opens_with_a_single_use_code_never_the_token(monkeypatch):
    sent = {}

    class Response:
        status_code = 200

        def json(self):
            return {"code": "c0de/+"}

    def post(url, *, headers, **kwargs):
        sent["url"], sent["headers"], sent["kwargs"] = url, headers, kwargs
        return Response()

    import httpx
    monkeypatch.setattr(httpx, "post", post)
    url = launcher.signed_in_url("http://127.0.0.1:8768", "the-owner-token", "/")
    assert sent["url"] == "http://127.0.0.1:8768/api/auth/sign-in-code"
    assert sent["headers"] == {"Authorization": "Bearer the-owner-token"}
    assert url == "http://127.0.0.1:8768/auth?code=c0de%2F%2B&next=%2F"
    assert "the-owner-token" not in url
    # Never through HTTP_PROXY: httpx would send loopback there too.
    assert sent["kwargs"]["trust_env"] is False


@pytest.mark.parametrize("base", ["http://192.168.1.20:8768", "http://her.example:8768",
                                  "http://[fd00::1]:8768", "not a url"])
def test_the_owner_token_is_never_sent_off_loopback(monkeypatch, base):
    """The house mints codes only for direct-local callers, so a token sent to
    any other address buys nothing and is one more place it went (SPEC §11.1)."""
    import httpx

    def post(*args, **kwargs):
        raise AssertionError(f"the owner token was sent to {args[0]}")

    monkeypatch.setattr(httpx, "post", post)
    assert launcher.signed_in_url(base, "the-owner-token", "/") == f"{base}/"


@pytest.mark.parametrize("base", ["http://127.0.0.1:8768", "http://[::1]:8768",
                                  "http://localhost:8768"])
def test_every_loopback_spelling_gets_a_code(monkeypatch, base):
    import httpx

    class Response:
        status_code = 200

        def json(self):
            return {"code": "one"}

    monkeypatch.setattr(httpx, "post", lambda *a, **k: Response())
    assert launcher.signed_in_url(base, "tok", "/").startswith(f"{base}/auth?code=one")


def test_a_failed_trade_opens_the_page_to_sign_in_there(monkeypatch):
    import httpx

    def refuse(*args, **kwargs):
        raise httpx.ConnectError("no")

    monkeypatch.setattr(httpx, "post", refuse)
    assert launcher.signed_in_url("http://127.0.0.1:1", "tok", "/") == "http://127.0.0.1:1/"
    assert launcher.signed_in_url("http://127.0.0.1:1", "", "/") == "http://127.0.0.1:1/"


def test_open_starts_her_then_opens_the_house(packaged, tmp_path, monkeypatch, xdg):
    calls = []
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "command_start", lambda args: calls.append("start") or 0)
    monkeypatch.setattr(launcher, "signed_in_url", lambda base, token, path: f"{base}{path}#in")
    monkeypatch.setattr(launcher, "open_url", lambda url: calls.append(url) or True)

    assert cli.command_open(Namespace()) == 0
    assert calls == ["start", "http://127.0.0.1:8768/#in"]


def test_a_launch_that_fails_says_so_on_the_desktop(packaged, tmp_path, monkeypatch, xdg):
    """A double-click has no terminal: without the notification it would seem to
    do nothing at all."""
    import sys

    def fail(args):
        print("YuriOS failed to start: she answered 503: no active character.", file=sys.stderr)
        return 1

    told = []
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "command_start", fail)
    monkeypatch.setattr(launcher, "notify", lambda summary, body="": told.append((summary, body)))
    monkeypatch.setattr(launcher, "open_url", lambda url: pytest.fail("opened a dead house"))

    assert cli.command_open(Namespace()) == 1
    assert told[0][0] == "YuriOS couldn't start"
    assert "none of your characters are running" in told[0][1]
    assert "log" not in told[0][1].lower()
    assert "yurios start` in a terminal" in told[0][1]        # nothing has written a log yet


def test_a_launch_that_raises_says_so_on_the_desktop_too(packaged, tmp_path, monkeypatch,
                                                         xdg):
    """A `.env` that doesn't parse (say `PORT=eighty`) raises from loading the
    configuration, before anything returns a code: the click must still say so."""
    def broken(args):
        raise ValueError("PORT: Input should be a valid integer\nmore detail")

    told = []
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "command_start", broken)
    monkeypatch.setattr(launcher, "notify", lambda summary, body="": told.append((summary, body)))

    with pytest.raises(ValueError):
        cli.command_open(Namespace())
    assert len(told) == 1
    summary, body = told[0]
    assert summary == "YuriOS couldn't start"
    assert "Open it again" in body and "yurios start` in a terminal" in body
    assert "more detail" not in body


def test_launch_advice_names_a_bad_setting_without_showing_the_value(tmp_path):
    from pydantic import ValidationError

    with pytest.raises(ValidationError) as error:
        cli.Config(_env_file=None, port="private-value")
    advice = cli._launch_help(tmp_path, error.value)
    assert "PORT" in advice and ".env" in advice
    assert "private-value" not in advice
    assert "secret" not in cli._launch_help(tmp_path, PermissionError("permission secret"))
    assert "read and write" in cli._launch_help(tmp_path, PermissionError())
    assert "Free some space" in cli._launch_help(tmp_path, OSError(errno.ENOSPC, "secret"))


def test_a_desktop_entry_it_cannot_write_does_not_stop_her_opening(packaged, tmp_path,
                                                                    monkeypatch, xdg):
    def unwritable(root, env=None):
        raise PermissionError("read-only ~/.local/share")

    calls = []
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(launcher, "integrate", unwritable)
    monkeypatch.setattr(cli, "command_start", lambda args: calls.append("start") or 0)
    monkeypatch.setattr(launcher, "signed_in_url", lambda base, token, path: f"{base}{path}")
    monkeypatch.setattr(launcher, "open_url", lambda url: calls.append(url) or True)

    assert cli.command_open(Namespace()) == 0
    assert calls == ["start", "http://127.0.0.1:8768/"]


def test_any_command_from_a_moved_appimage_repoints_the_entries(packaged, xdg, monkeypatch,
                                                                tmp_path):
    """Not only `start` and `open`: a person who moved the file and ran `status`
    from its new place would otherwise keep a login entry that starts nothing."""
    import yurios.firstrun

    launcher.install_entry("login", launcher.entry_command("login"))
    moved = tmp_path / "elsewhere" / "YuriOS-1.1.0-x86_64.AppImage"
    moved.parent.mkdir()
    packaged.rename(moved)
    monkeypatch.setenv("APPIMAGE", str(moved))
    root = tmp_path / "data"
    root.mkdir()
    monkeypatch.chdir(tmp_path)                     # main() enters the installation
    monkeypatch.setenv("HF_HOME", str(tmp_path / "hf"))
    monkeypatch.setattr(cli, "_root", lambda: root)
    monkeypatch.setattr(yurios.firstrun, "prepare", lambda root: None)
    monkeypatch.setattr(cli, "command_status", lambda args: 0)

    assert cli.main(["status"]) == 0
    assert str(moved) in launcher.login_path().read_text()


@pytest.mark.parametrize("host, want", [
    ("::1", "http://[::1]:8768/api/health"),
    ("0.0.0.0", "http://127.0.0.1:8768/api/health"),
    ("192.168.1.20", "http://192.168.1.20:8768/api/health"),
])
def test_the_cli_reaches_her_on_any_bind(host, want, lan):
    """`http://::1:8768` is not a URL httpx will open: `start` and `open` would
    fail their readiness wait on an IPv6 bind before reaching the browser."""
    import httpx

    from yurios.world.config import Config

    cfg = Config.model_construct(host=host, port=8768)
    assert cli._base(cfg) + "/api/health" == want
    httpx.URL(want)                                 # and it parses


def test_apprun_never_runs_a_yurios_from_the_working_directory(tmp_path):
    """`python -m` puts the working directory first on sys.path, so launched from
    inside a YuriOS checkout the image would run the checkout's code."""
    import sys
    from pathlib import Path

    repo = Path(__file__).resolve().parents[1]
    appdir = tmp_path / "AppDir"
    (appdir / "usr" / "python" / "bin").mkdir(parents=True)
    shutil.copy(repo / "packaging" / "appimage" / "AppRun", appdir / "AppRun")
    python = appdir / "usr" / "python" / "bin" / "python3"
    # Stands in for the image's interpreter: this one has yurios installed too.
    python.write_text(f"#!/bin/sh\nexec {sys.executable} \"$@\"\n")
    python.chmod(0o755)
    checkout = tmp_path / "checkout"
    (checkout / "yurios").mkdir(parents=True)
    (checkout / "yurios" / "__init__.py").write_text("")
    (checkout / "yurios" / "__main__.py").write_text("print('the checkout ran')\n")

    done = subprocess.run(["sh", str(appdir / "AppRun"), "--version"], cwd=checkout,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("YuriOS ")
    assert "the checkout ran" not in done.stdout


def test_the_cli_reaches_her_only_through_ask():
    """`_ask` is where the address is checked, pinned and sent to without a
    proxy (SPEC §11.1, §45.6). Read from the source, so a request added later
    beside it — an `httpx.get` with a URL built some other way — fails here."""
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(cli))
    ask = next(node for node in tree.body
               if isinstance(node, ast.FunctionDef) and node.name == "_ask")
    inside = {id(node) for node in ast.walk(ask)}
    verbs = {"get", "post", "put", "patch", "delete", "request", "stream",
             "Client", "AsyncClient"}
    stray = [node.lineno for node in ast.walk(tree)
             if isinstance(node, ast.Attribute) and node.attr in verbs
             and isinstance(node.value, ast.Name) and node.value.id == "httpx"
             and id(node) not in inside]
    assert stray == [], f"cli.py talks to her outside _ask at lines {stray}"


def test_ask_sends_the_token_to_the_checked_number_without_a_proxy(monkeypatch):
    import httpx

    from yurios.world.config import Config

    sent = []
    monkeypatch.setattr(httpx, "get", lambda url, **kw: sent.append((url, kw)) or "ok")
    cfg = Config.model_construct(host="localhost", port=8768, owner_token="t")
    assert cli._ask(cfg, "GET", "/api/health", timeout=1.0) == "ok"
    assert sent == [("http://127.0.0.1:8768/api/health",
                     {"timeout": 1.0, "headers": {"Authorization": "Bearer t"},
                      "trust_env": False})]


@pytest.mark.parametrize("host, mine", [
    ("127.0.0.1", True), ("::1", True), ("localhost", True),
    ("192.0.2.20", False),              # TEST-NET-1: never any machine's own
    ("2001:db8::20", False),            # the IPv6 documentation prefix
    ("", False), ("no-such-host.invalid", False),
])
def test_this_machine_is_what_the_kernel_lets_us_bind(host, mine):
    from yurios.security import is_this_machine

    assert is_this_machine(host) is mine


def test_an_address_on_one_of_its_interfaces_is_this_machine():
    import socket

    from yurios.security import is_this_machine

    try:                                 # the source address a route would use;
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))          # a UDP connect sends nothing
            address = probe.getsockname()[0]
    except OSError:
        pytest.skip("no IPv4 route on this machine")
    if address.startswith("127."):
        pytest.skip("only loopback here")
    assert is_this_machine(address)


@pytest.fixture
def lan(monkeypatch):
    """This machine holds 192.168.1.20 (and loopback), read from its tables."""
    import ipaddress

    from yurios import security

    held = {ipaddress.ip_address("192.168.1.20")}
    monkeypatch.setattr(security, "_kernel_local_addresses", lambda: set(held))
    return held


def test_a_lan_bound_house_gets_the_token_from_its_own_cli(lan, monkeypatch):
    """It asks the token of every caller — the CLI arrives from that address,
    not loopback — so it is sent there while the address is this machine's."""
    from yurios.ctl.client import HostClient
    from yurios.world.config import Config

    import httpx

    cfg = Config.model_construct(host="192.168.1.20", port=8768, owner_token="the-owner-token")
    asked = []
    monkeypatch.setattr(httpx, "get", lambda url, **kw: asked.append((url, kw["headers"])))
    cli._ask(cfg, "GET", "/api/health", timeout=1.0)
    assert asked == [("http://192.168.1.20:8768/api/health",
                      {"Authorization": "Bearer the-owner-token"})]
    seen = []
    transport = httpx_mock(lambda request: seen.append(request) or (200, {}))
    with HostClient(cfg, transport=transport) as client:
        client.get("/api/health")
    assert seen[0].headers["Authorization"] == "Bearer the-owner-token"


def test_a_stale_host_gets_no_request_at_all(lan, monkeypatch, tmp_path, capsys):
    """DHCP moved the box: 192.168.1.30 may be somebody else's now. Not the
    token, not her documents, not a health probe whose answer would read as
    "running" — nothing is sent (SPEC §45.6)."""
    import httpx

    from yurios.ctl.client import HostClient, HostDown
    from yurios.world.config import Config

    cfg = Config.model_construct(host="192.168.1.30", port=8768, owner_token="the-owner-token")
    monkeypatch.setattr(httpx, "get", lambda *a, **k: pytest.fail(f"sent to {a[0]}"))
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail(f"sent to {a[0]}"))
    with pytest.raises(cli.NotThisMachine):
        cli._ask(cfg, "POST", "/api/pairing/token", timeout=1.0)
    with pytest.raises(httpx.HTTPError):          # what every caller already handles
        cli._ask(cfg, "GET", "/api/health", timeout=1.0)

    sent = []
    transport = httpx_mock(lambda request: sent.append(request) or (200, {"ok": True}))
    with HostClient(cfg, transport=transport) as client:
        with pytest.raises(HostDown, match="not an address of this machine"):
            client.post("/api/documents", content=b"her private notes")
        with pytest.raises(HostDown):
            list(client.stream_ndjson("POST", "/api/characters/import", content=b"card"))
    assert sent == []

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_configured_cfg", lambda root: cfg)
    assert cli.command_status(Namespace()) == 1
    out = capsys.readouterr().out
    assert "HOST=192.168.1.30 is not an address of this machine" in out


def test_the_ctl_client_checks_every_request_not_only_the_first(lan):
    """A client lives for a command; an address can leave the machine meanwhile."""
    from yurios.ctl.client import HostClient, HostDown
    from yurios.world.config import Config

    cfg = Config.model_construct(host="192.168.1.20", port=8768, owner_token="t")
    sent = []
    transport = httpx_mock(lambda request: sent.append(request) or (200, {}))
    with HostClient(cfg, transport=transport) as client:
        client.get("/api/health")
        lan.clear()                                # the lease is gone
        with pytest.raises(HostDown):
            client.get("/api/health")
    assert len(sent) == 1


def test_a_name_is_resolved_once_and_the_checked_address_is_used(monkeypatch, lan):
    """httpx resolving the name again could land somewhere the check never saw."""
    import socket

    from yurios import security

    answers = [[(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0))],
               [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.66", 0))]]
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *a, **k: answers.pop(0))
    assert launcher.local_origin("her-box.lan", 8768) == "http://192.168.1.20:8768"
    assert answers                                  # one lookup, not two


def test_a_name_with_any_address_off_the_machine_is_refused(monkeypatch, lan):
    import socket

    from yurios import security

    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.0.2.66", 0))])
    assert security.local_address("her-box.lan") is None


def test_a_nonlocal_bind_does_not_make_an_address_this_machines(monkeypatch):
    """With net.ipv4.ip_nonlocal_bind on, Linux binds any address: on Linux the
    answer comes from the kernel's address tables, never from a bind."""
    from yurios import security

    monkeypatch.setattr(security.sys, "platform", "linux")
    monkeypatch.setattr(security, "_kernel_local_addresses", lambda: set())
    monkeypatch.setattr(security, "_bound_here", lambda family, address: True)
    assert not security.is_this_machine("192.0.2.20")
    assert security.is_this_machine("127.0.0.1")


def test_a_name_that_turns_local_later_is_still_never_sent_to(monkeypatch, lan):
    """The client was made while `her-box.lan` resolved elsewhere, so its base
    is the bare name. Were the per-request check to resolve the name and pass
    it, httpx would resolve it again on connecting — to wherever DNS says by
    then. Only a checked number passes the hook."""
    import socket

    from yurios import security
    from yurios.ctl.client import HostClient, HostDown
    from yurios.world.config import Config

    answer = [("192.0.2.66", 0)]
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", answer[0])])
    cfg = Config.model_construct(host="her-box.lan", port=8768, owner_token="t")
    sent = []
    with HostClient(cfg, transport=httpx_mock(lambda r: sent.append(r) or (200, {}))) as client:
        assert client.base == "http://her-box.lan:8768"
        answer[0] = ("192.168.1.20", 0)            # …and now it looks like ours
        with pytest.raises(HostDown):
            client.get("/api/health")
    assert sent == []


def test_localhost_is_pinned_to_the_ipv4_loopback_she_binds(monkeypatch):
    """uvicorn binds a host without a `:` as IPv4, whatever order the resolver
    lists `localhost`'s addresses in."""
    import socket

    from yurios import security

    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *a, **k: [
        (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::1", 0, 0, 0)),
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0))])
    assert security.local_address("localhost") == "127.0.0.1"
    assert launcher.local_origin("localhost", 8768) == "http://127.0.0.1:8768"


def test_starlettes_testclient_marker_is_no_address_to_send_to(monkeypatch):
    """`is_loopback` trusts it for an incoming peer; outbound, it is a name like
    any other, and with nothing behind it nothing is sent."""
    import socket

    import httpx

    from yurios import pairing, security
    from yurios.world.config import Config

    def nowhere(*args, **kwargs):
        raise socket.gaierror("no such name")

    monkeypatch.setattr(security.socket, "getaddrinfo", nowhere)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: pytest.fail(f"sent to {a[0]}"))
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail(f"sent to {a[0]}"))
    assert security.local_address("testclient") is None
    assert pairing.sign_in_code("http://testclient:8768", "the-owner-token") == ""
    with pytest.raises(cli.NotThisMachine):
        cli._ask(Config.model_construct(host="testclient", port=8768, owner_token="t"),
                 "GET", "/api/health", timeout=1.0)


def test_the_sign_in_trade_goes_to_the_checked_loopback_number(monkeypatch):
    import httpx

    sent = []

    class Response:
        status_code = 200

        def json(self):
            return {"code": "one"}

    monkeypatch.setattr(httpx, "post", lambda url, **kw: sent.append(url) or Response())
    from yurios import pairing

    assert pairing.sign_in_code("http://localhost:8768", "tok") == "one"
    assert sent == ["http://127.0.0.1:8768/api/auth/sign-in-code"]


def test_a_health_check_on_a_name_looks_it_up_once(monkeypatch, lan):
    import socket

    import httpx

    from yurios import security
    from yurios.world.config import Config

    lookups = []
    monkeypatch.setattr(security.socket, "getaddrinfo", lambda *a, **k: lookups.append(a[0]) or [
        (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.1.20", 0))])
    monkeypatch.setattr(httpx, "get", lambda url, **kw: url)
    cfg = Config.model_construct(host="her-box.lan", port=8768, owner_token="t")
    assert cli._ask(cfg, "GET", "/api/health", timeout=1.0) == "http://192.168.1.20:8768/api/health"
    assert lookups == ["her-box.lan"]


def httpx_mock(answer):
    import httpx

    def handle(request):
        status, body = answer(request)
        return httpx.Response(status, json=body)

    return httpx.MockTransport(handle)


def test_the_ctl_client_skips_the_proxy_and_brackets_ipv6():
    from yurios.ctl.client import HostClient
    from yurios.world.config import Config

    with HostClient(Config.model_construct(host="::1", port=8768, owner_token="")) as client:
        assert client.base == "http://[::1]:8768"
        assert client._client.trust_env is False


def test_her_hands_keep_the_interpreters_isolation():
    """The MCP SDK spawns her tool server with a sanitized environment; the
    image's PYTHONNOUSERSITE and PYTHONSAFEPATH must survive it, or ~/.local's
    packages and the working directory come first in that one process."""
    from yurios.world.tools.client import server_environment

    default = {"PATH": "/usr/bin", "HOME": "/home/her"}
    packaged = {"PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1", "SECRET": "no"}
    env = server_environment(default, {"TIMER_X": "1"}, packaged)
    assert env == {"PATH": "/usr/bin", "HOME": "/home/her", "TIMER_X": "1",
                   "PYTHONNOUSERSITE": "1", "PYTHONSAFEPATH": "1"}
    # A checkout sets neither, and gets neither: it may need its own folder.
    assert server_environment(default, None, {}) == default


def test_version_and_help_repoint_the_entries_too(packaged, xdg, monkeypatch, tmp_path):
    """Both exit inside argument parsing; the refresh comes before it."""
    launcher.install_entry("login", launcher.entry_command("login"))
    moved = tmp_path / "elsewhere" / "YuriOS-1.1.0-x86_64.AppImage"
    moved.parent.mkdir()
    packaged.rename(moved)
    monkeypatch.setenv("APPIMAGE", str(moved))

    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert str(moved) in launcher.login_path().read_text()


# ---- desktop entries ---------------------------------------------------------

@pytest.mark.parametrize("arg, want", [
    ("/apps/YuriOS.AppImage", '"/apps/YuriOS.AppImage"'),
    ("/my apps/Yuri's", '"/my apps/Yuri\'s"'),
    ('/a"b', '"/a\\\\"b"'),
    ("/a$b`c", '"/a\\\\$b\\\\`c"'),
    ("/a\\b", '"/a\\\\\\\\b"'),
    ("/100%", '"/100%%"'),
])
def test_exec_arguments_are_quoted_per_the_desktop_entry_spec(arg, want):
    assert launcher.exec_quote(arg) == want


@pytest.mark.skipif(shutil.which("desktop-file-validate") is None,
                    reason="desktop-file-utils not installed")
@pytest.mark.parametrize("kind", ["menu", "login"])
def test_the_entries_are_valid_desktop_files(tmp_path, kind):
    entry = tmp_path / "yurios.desktop"
    entry.write_text(launcher.entry_text(["/my apps/Yuri $1.AppImage", "open"], kind=kind))
    done = subprocess.run(["desktop-file-validate", str(entry)], capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_menu_entry_opens_her_and_the_login_entry_only_starts_her(packaged):
    assert launcher.entry_command("menu") == [str(packaged), "open"]
    assert launcher.entry_command("login") == [str(packaged), "start"]
    login = launcher.entry_text(launcher.entry_command("login"), kind="login")
    assert "NoDisplay=true" in login and '"start"' in login


def test_entries_and_icon_land_in_the_xdg_folders(packaged, xdg):
    data, config = xdg
    menu = launcher.install_entry("menu", launcher.entry_command("menu"))
    login = launcher.install_entry("login", launcher.entry_command("login"))
    assert menu == data / "applications" / "yurios.desktop"
    assert login == config / "autostart" / "yurios.desktop"
    icon = launcher.icon_path()
    assert icon == data / "icons" / "hicolor" / "256x256" / "apps" / "yurios.png"
    with Image.open(icon) as png:
        assert png.size == (256, 256)
    assert menu.stat().st_mode & 0o777 == 0o644

    assert launcher.remove_entry("menu") and launcher.remove_entry("login")
    assert not menu.exists() and not login.exists() and not icon.exists()
    assert not launcher.remove_entry("menu")


def test_a_persons_own_entry_is_never_overwritten_or_removed(packaged, xdg):
    data, _ = xdg
    theirs = data / "applications" / "yurios.desktop"
    theirs.parent.mkdir(parents=True)
    theirs.write_text("[Desktop Entry]\nType=Application\nName=My Yuri\nExec=mine\n")
    with pytest.raises(FileExistsError):
        launcher.install_entry("menu", launcher.entry_command("menu"))
    assert not launcher.remove_entry("menu")
    assert "My Yuri" in theirs.read_text()


def test_entries_follow_the_appimage_when_it_moves(packaged, xdg, monkeypatch, tmp_path):
    launcher.install_entry("login", launcher.entry_command("login"))
    moved = tmp_path / "elsewhere" / "YuriOS-1.1.0-x86_64.AppImage"
    moved.parent.mkdir()
    packaged.rename(moved)
    monkeypatch.setenv("APPIMAGE", str(moved))

    changed = launcher.refresh_entries()
    assert changed == [launcher.login_path()]
    assert str(moved) in launcher.login_path().read_text()
    assert launcher.refresh_entries() == []                 # nothing more to do
    assert not launcher.menu_path().exists()                # and nothing invented


@pytest.mark.parametrize("switch", ["X-GNOME-Autostart-enabled=false", "Hidden=true"])
def test_a_refresh_keeps_the_desktops_off_switch(packaged, xdg, monkeypatch, tmp_path,
                                                 capsys, switch):
    """GNOME's Startup Applications and Tweaks, and KDE, switch an autostart
    entry off in place. A refresh changes only `Exec=`: rewriting the whole file
    would turn her back on at login behind the person's back."""
    path = launcher.install_entry("login", launcher.entry_command("login"))
    text = path.read_text().replace("X-GNOME-Autostart-enabled=true\n", "")
    path.write_text(text + switch + "\n")
    before = path.read_text()

    assert launcher.refresh_entries() == []                 # not moved: untouched
    assert path.read_text() == before
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    assert cli.command_autostart(Namespace(action="status")) == 0
    assert "start at login: off — turned off in your desktop's settings" in capsys.readouterr().out

    moved = tmp_path / "elsewhere" / "YuriOS-1.1.0-x86_64.AppImage"
    moved.parent.mkdir()
    packaged.rename(moved)
    monkeypatch.setenv("APPIMAGE", str(moved))
    assert launcher.refresh_entries() == [path]
    after = path.read_text()
    assert launcher.exec_line([str(moved), "start"]) + "\n" in after
    assert switch in after and launcher.switched_off(path, "login")
    assert after.replace(launcher.exec_line([str(moved), "start"]),
                         launcher.exec_line([str(packaged), "start"])) == before

    # `autostart on` is the person asking for it back: the whole entry, on again.
    assert cli.command_autostart(Namespace(action="on")) == 0
    assert not launcher.switched_off(path, "login")


def test_a_menu_entry_hidden_by_a_menu_editor_reads_as_off(packaged, xdg):
    path = launcher.install_entry("menu", launcher.entry_command("menu"))
    assert not launcher.switched_off(path, "menu")
    path.write_text(path.read_text() + "NoDisplay=true\n")
    assert launcher.switched_off(path, "menu")
    # …while the login entry's own NoDisplay=true is ours, not a switch.
    login = launcher.install_entry("login", launcher.entry_command("login"))
    assert not launcher.switched_off(login, "login")


def test_the_first_launch_adds_the_menu_entry_once(packaged, xdg, tmp_path):
    root = tmp_path / "data"
    assert launcher.integrate(root) == launcher.menu_path()
    assert launcher.integrate(root) is None                 # already there

    # Removed on purpose: a later double-click must not put it back.
    launcher.remove_entry("menu")
    launcher.remember(root, menu=False)
    assert launcher.integrate(root) is None
    assert not launcher.menu_path().exists()


def test_a_checkout_launch_adds_nothing(xdg, tmp_path):
    assert launcher.integrate(tmp_path) is None
    assert not launcher.menu_path().exists()


def test_the_desktop_commands(packaged, xdg, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    assert cli.command_autostart(Namespace(action="status")) == 0
    assert "start at login: off" in capsys.readouterr().out
    assert cli.command_autostart(Namespace(action="on")) == 0
    assert launcher.ours(launcher.login_path())
    assert cli.command_autostart(Namespace(action="off")) == 0
    assert not launcher.login_path().exists()

    assert cli.command_desktop(Namespace(action="on")) == 0
    assert launcher.ours(launcher.menu_path())
    assert cli.command_desktop(Namespace(action="off")) == 0
    assert not launcher.menu_path().exists()
    # …and the choice is remembered, so the next double-click leaves it off.
    assert launcher.integrate(tmp_path) is None


def test_uninstalling_a_packaged_program_keeps_her_data(packaged, xdg, monkeypatch,
                                                        tmp_path, capsys):
    root = tmp_path / "data"
    (root / "data").mkdir(parents=True)
    launcher.install_entry("menu", launcher.entry_command("menu"))
    launcher.install_entry("login", launcher.entry_command("login"))
    monkeypatch.setattr(cli, "_root", lambda: root)
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)

    assert cli.command_uninstall(Namespace(yes=True)) == 0
    out = capsys.readouterr().out
    assert not launcher.menu_path().exists() and not launcher.login_path().exists()
    assert str(packaged) in out and str(root.resolve()) in out
    assert (root / "data").is_dir()


# ---- the `yurios` command -------------------------------------------------------

def test_the_first_double_click_puts_yurios_on_the_path_once(packaged, xdg, tmp_path):
    """A double-clicked AppImage leaves no `yurios` in any terminal (SPEC §45.6):
    the first open writes ~/.local/bin/yurios, which runs this file."""
    root = tmp_path / "data"
    command = launcher.integrate_command(root)
    assert command == Path(os.environ["HOME"]) / ".local" / "bin" / "yurios"
    assert os.access(command, os.X_OK)
    text = command.read_text()
    assert text.startswith("#!/bin/sh\n")
    assert f"exec {packaged} \"$@\"" in text or f"exec '{packaged}' \"$@\"" in text
    assert launcher.integrate_command(root) is None          # already there

    # Removed on purpose: a later double-click must not put it back.
    command.unlink()
    assert launcher.integrate_command(root) is None
    assert not command.exists()


def test_the_command_runs_the_appimage_with_its_arguments(packaged, xdg, tmp_path):
    """Run for real: the script hands every argument, spaces and all, to the file."""
    image = tmp_path / "my apps" / "Yuri $1.AppImage"
    image.parent.mkdir()
    image.write_text("#!/bin/sh\nfor a in \"$@\"; do echo \"[$a]\"; done\n")
    image.chmod(0o755)
    command = launcher.command_path()
    command.parent.mkdir(parents=True)
    command.write_text(launcher.command_text([str(image)]))
    command.chmod(0o755)
    out = subprocess.run([str(command), "log", "-n", "two words"], capture_output=True,
                         text=True, check=True).stdout
    assert out.splitlines() == ["[log]", "[-n]", "[two words]"]


def test_someone_elses_yurios_is_never_replaced(packaged, xdg, tmp_path):
    """install.sh links a checkout's venv there; a person may keep their own."""
    command = launcher.command_path()
    command.parent.mkdir(parents=True)
    venv = tmp_path / "checkout" / ".venv" / "bin" / "yurios"
    venv.parent.mkdir(parents=True)
    venv.write_text("#!/bin/sh\n")
    command.symlink_to(venv)
    assert launcher.integrate_command(tmp_path / "data") is None
    assert command.is_symlink() and command.resolve() == venv
    with pytest.raises(FileExistsError):
        launcher.install_command()
    assert launcher.remove_command() is False
    assert launcher.refresh_entries() == []
    assert command.resolve() == venv

    command.unlink()
    command.write_text("#!/bin/sh\necho mine\n")
    assert launcher.integrate_command(tmp_path / "data2") is None
    assert command.read_text() == "#!/bin/sh\necho mine\n"


def test_the_command_follows_the_appimage_when_it_moves(packaged, xdg, monkeypatch, tmp_path):
    command = launcher.install_command()
    moved = tmp_path / "elsewhere" / "YuriOS.AppImage"
    moved.parent.mkdir()
    moved.write_bytes(b"\x7fELF")
    monkeypatch.setenv("APPIMAGE", str(moved))
    assert command in launcher.refresh_entries()
    assert str(moved) in command.read_text()
    assert launcher.refresh_entries() == []                  # nothing more to do


def test_a_checkout_writes_no_command(xdg, tmp_path):
    assert launcher.integrate_command(tmp_path) is None
    assert not launcher.command_path().exists()


def test_hints_name_a_command_this_terminal_can_run(packaged, xdg, monkeypatch, tmp_path):
    """`yurios pair` printed to a terminal with no `yurios` was the AppImage's
    first hint and its first dead end."""
    home = os.environ["HOME"]
    assert launcher.cli_name() == shlex.quote(str(packaged))       # nothing written yet
    launcher.install_command()
    # Written, but this terminal's PATH predates the folder: the full path.
    assert launcher.cli_name() == "~/.local/bin/yurios"
    # A terminal opened after the next login finds it by name.
    monkeypatch.setenv("PATH", f"{home}/.local/bin:/usr/bin:/bin")
    assert launcher.cli_name() == "yurios"


def test_a_yurios_that_belongs_to_another_install_is_not_recommended(packaged, xdg,
                                                                     monkeypatch, tmp_path):
    """A checkout's launcher first on the PATH manages the checkout's house, so
    `yurios stop` in a hint would stop the wrong one."""
    checkout_bin = tmp_path / "checkout-bin"
    checkout_bin.mkdir()
    other = checkout_bin / "yurios"
    other.write_text("#!/bin/sh\n")
    other.chmod(0o755)
    home = os.environ["HOME"]
    monkeypatch.setenv("PATH", f"{checkout_bin}:{home}/.local/bin:/usr/bin:/bin")
    assert launcher.cli_name() == shlex.quote(str(packaged))
    launcher.install_command()
    assert launcher.cli_name() == "~/.local/bin/yurios"
    # The AppImage itself, linked in as `yurios`, is this program.
    other.unlink()
    other.symlink_to(packaged)
    assert launcher.cli_name() == "yurios"


def test_the_first_open_tells_a_terminal_about_the_command_but_raises_no_notification(
        packaged, xdg, monkeypatch, tmp_path, capsys):
    """A double-click that opens her has nothing to report about a terminal
    nobody has opened: the line goes to a terminal, if there is one."""
    said: list[tuple[str, str]] = []
    monkeypatch.setattr(launcher, "notify", lambda summary, body="": said.append((summary, body)))
    command = launcher.install_command()
    cli._announce_command(command)
    assert said == []
    out = capsys.readouterr().out
    assert "next login" in out and "~/.local/bin/yurios stop" in out


def test_a_launch_notification_shows_yurios_icon(monkeypatch, tmp_path):
    """By path. Not by the `desktop-entry` hint: GNOME 50 shows no banner at
    all for a notification that carries it."""
    monkeypatch.setattr(launcher.sys, "platform", "linux")   # else a Mac shows a real dialog
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    calls = []
    monkeypatch.setattr(launcher.shutil, "which", lambda name: "/usr/bin/notify-send")
    monkeypatch.setattr(launcher.subprocess, "run", lambda argv, **k: calls.append(argv))
    launcher.notify("YuriOS couldn't start", "-the reason")
    argv = calls[0]
    icon = tmp_path / "cache" / "yurios" / "icon.png"
    assert f"--icon={icon}" in argv and icon.is_file()
    assert not any(arg.startswith("--hint") for arg in argv)
    assert argv[-3:] == ["--", "YuriOS couldn't start", "-the reason"]


def test_the_notification_icon_is_drawn_once_and_again_for_a_newer_program(monkeypatch,
                                                                           tmp_path):
    env = {"XDG_CACHE_HOME": str(tmp_path / "cache")}
    drawn = []
    real = launcher.write_icon
    monkeypatch.setattr(launcher, "write_icon", lambda path, size=256: (drawn.append(1),
                                                                         real(path, size)))
    first = launcher.notify_icon(env)
    assert launcher.notify_icon(env) == first and len(drawn) == 1
    os.utime(first, (0, 0))                       # older than the program
    launcher.notify_icon(env)
    assert len(drawn) == 2


def test_uninstall_takes_the_command_back_too(packaged, xdg, monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli, "_root", lambda: tmp_path / "data")
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    command = launcher.install_command()
    assert cli._uninstall_packaged(Namespace(yes=True), tmp_path / "data") == 0
    assert not command.exists()
    assert "the `yurios` command" in capsys.readouterr().out


def test_a_reinstall_after_uninstall_is_a_first_launch_again(packaged, xdg, monkeypatch,
                                                            tmp_path):
    """Found on a fresh Ubuntu: uninstall, reboot, double-click — she started,
    and neither the command nor the menu entry came back, because the choices
    file still said both had been added once and then taken away."""
    root = tmp_path / "data"
    monkeypatch.setattr(cli, "_root", lambda: root)
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    assert launcher.integrate(root) is not None
    assert launcher.integrate_command(root) is not None
    assert cli._uninstall_packaged(Namespace(yes=True), root) == 0
    assert not launcher.menu_path().exists() and not launcher.command_path().exists()

    assert launcher.integrate(root) is not None
    assert launcher.integrate_command(root) is not None
    assert launcher.menu_path().exists() and launcher.command_path().exists()


def test_a_command_the_person_removed_stays_removed(packaged, xdg, tmp_path):
    root = tmp_path / "data"
    command = launcher.integrate_command(root)
    command.unlink()                                  # theirs to take away
    assert launcher.integrate_command(root) is None
    assert not command.exists()


def test_the_app_icon_is_yuris_portrait_framed_as_an_app_icon(tmp_path):
    """The AppImage's icon and its menu entry's is her face (SPEC §45.6), on a
    rounded tile inset like the desktop's own icons — not the portrait cropped
    square, which read as a photo dropped on the dock. The tray keeps the ◇."""
    launcher.write_icon(tmp_path / "yurios.png")
    with Image.open(tmp_path / "yurios.png") as png:
        assert png.size == (256, 256) and png.mode == "RGBA"
        assert png.getpixel((128, 128))[3] == 255                 # her face, solid
        assert png.getpixel((2, 2))[3] == 0                       # the inset is clear
        assert png.getpixel((24, 24))[3] < 255                    # the corner is rounded
        r, g, b, _ = png.getpixel((128, 128))
        assert not (r == g == b)                                  # a picture, not a mark


def test_the_menu_entry_names_its_icon_by_path_and_claims_her_window(packaged, xdg):
    menu = launcher.install_entry("menu", launcher.entry_command("menu"))
    text = menu.read_text()
    assert f"Icon={launcher.icon_path()}" in text
    assert "StartupWMClass=yurios" in text
    login = launcher.install_entry("login", launcher.entry_command("login"))
    assert "StartupWMClass" not in login.read_text()


def _thumbnail_text(path):
    with Image.open(path) as png:
        return dict(png.text), png.size


def test_the_appimage_file_gets_her_icon_in_the_file_manager(packaged, xdg, tmp_path):
    """GNOME Files draws an executable with a gear and ignores a custom-icon
    tag, but draws a file's cached thumbnail (the freedesktop thumbnail spec)."""
    import hashlib

    assert launcher.write_thumbnails() is True
    uri = packaged.resolve().as_uri()
    name = hashlib.md5(uri.encode()).hexdigest() + ".png"
    cache = tmp_path / "xdg-cache" / "thumbnails"
    for folder, size in launcher.THUMBNAIL_SIZES:
        text, dimensions = _thumbnail_text(cache / folder / name)
        assert dimensions == (size, size)
        with Image.open(cache / folder / name) as png:
            assert png.mode == "RGB"                  # opaque: no checkerboard in Files
        assert text["Thumb::URI"] == uri
        assert text["Thumb::MTime"] == str(int(packaged.stat().st_mtime))
        assert (cache / folder / name).stat().st_mode & 0o777 == 0o600
    assert launcher.write_thumbnails() is False                   # current: left alone


def test_a_replaced_appimage_gets_fresh_thumbnails(packaged, xdg):
    launcher.write_thumbnails()
    stamp = packaged.stat().st_mtime + 60
    os.utime(packaged, (stamp, stamp))                            # a newer download
    assert launcher.write_thumbnails() is True


def test_every_appimage_launch_refreshes_the_thumbnails(packaged, xdg, monkeypatch):
    calls = []
    monkeypatch.setattr(launcher, "write_thumbnails", lambda env=None: calls.append(1))
    with pytest.raises(SystemExit):
        cli.main(["--version"])
    assert calls == [1]


def test_uninstall_takes_the_thumbnails_back(packaged, xdg, monkeypatch, tmp_path):
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    launcher.write_thumbnails()
    assert cli._uninstall_packaged(Namespace(yes=True), tmp_path / "data") == 0
    assert not list((tmp_path / "xdg-cache" / "thumbnails").rglob("*.png"))


def test_no_thumbnails_outside_an_appimage(monkeypatch, tmp_path):
    monkeypatch.delenv("APPIMAGE", raising=False)
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    assert launcher.write_thumbnails() is False
    assert not (tmp_path / "cache").exists()


def test_without_the_portrait_the_app_icon_is_the_tray_mark(tmp_path, monkeypatch):
    from yurios.characters import defaults

    monkeypatch.setattr(defaults, "default_portrait_bytes", lambda: None)
    launcher.write_icon(tmp_path / "yurios.png")
    with Image.open(tmp_path / "yurios.png") as png:
        assert png.mode == "RGBA"
        assert png.getpixel((128, 128))[3] == 255          # the ◇'s heart is opaque
        assert png.getpixel((2, 2))[3] == 0                 # the corner is not


def test_launch_advice_fits_what_went_wrong(tmp_path, monkeypatch):
    """The port's own error is only in the log the last exit kept, and it used to
    come out as advice about a recent settings change."""
    from yurios import daemon

    log = daemon.log_path(tmp_path)
    log.parent.mkdir(parents=True)
    log.write_text("x")
    looped = "YuriOS failed to start: daemon exited with status 1.\n6 starts in a row died"
    for tail, expected in (("[Errno 98] ...: address already in use", "PORT"),
                           ("[winerror 10048] Only one usage of each socket address", "PORT"),
                           ("ImportError: no module", "failed starts")):
        daemon.exit_path(tmp_path).write_text(json.dumps({"log_tail": tail}))
        assert expected in cli._refused_start(tmp_path, looped)
    for reason, expected in (("she answered 404: Not Found", "Another program"),
                             ("she answered 401: owner authentication required", "owner token"),
                             ("she answered 503: no active character", "characters")):
        assert expected in cli._refused_start(tmp_path, f"YuriOS failed to start: {reason}.")
    assert str(log) in cli._where_to_look(tmp_path)


def test_launch_advice_for_a_first_run_that_could_not_make_her(tmp_path, monkeypatch):
    from yurios import seed

    monkeypatch.setattr(paths, "packaged", lambda: False)
    assert "Install git" in cli._launch_help(tmp_path, seed.NoGit("git init failed"))
    monkeypatch.setattr(paths, "packaged", lambda: True)
    assert "Download YuriOS again" in cli._launch_help(tmp_path, seed.NoGit("git init failed"))
    missing = FileNotFoundError(2, "No such file or directory", "git")
    assert "copy of git" in cli._launch_help(tmp_path, missing)
    assert "git" not in cli._launch_help(tmp_path, FileNotFoundError(2, "Missing", "model"))
    assert "Download YuriOS again" in cli._launch_help(tmp_path, seed.SeedError("no soul.yaml"))
    assert "Finish restoring it" in cli._launch_help(tmp_path, seed.AlreadySeeded("holds files"))
