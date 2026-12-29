"""Before the web server is available, double-clicks share an optional panel."""
from argparse import Namespace
from pathlib import Path
from queue import Empty, Queue
from types import SimpleNamespace

import pytest

from yurios import cli, launcher, startup


def test_fast_open_finishes_without_loading_the_webview(tmp_path, monkeypatch):
    import sys

    monkeypatch.setitem(sys.modules, "webview", None)
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    monkeypatch.setattr(startup.sys, "stdin", (tmp_path / "pipe").open("w+b"))
    with startup.sys.stdin as pipe:
        pipe.write(b'{"stage":"Starting"}\n{"stage":"Opening"}\n')
        pipe.seek(0)
        startup._window()


def test_progress_uses_one_deadline_and_keeps_only_the_latest_step(monkeypatch):
    now = iter([10.0, 11.0, 11.5])
    monkeypatch.setattr(startup, "time", SimpleNamespace(monotonic=lambda: next(now)))
    waits = []

    def get(timeout):
        waits.append(timeout)
        if len(waits) == 1:
            return {"stage": "Starting"}
        raise Empty

    step = startup._pending(SimpleNamespace(get=get), {"stage": "Preparing"},
                            10.0 + startup._PROGRESS_DELAY)
    assert waits == [1.5, 0.5]
    assert step == {"stage": "Starting"}
    # Browser handoff during webview initialization must not flash a late window.
    messages = Queue()
    messages.put(None)
    assert startup._pending(messages, step, 0) is None


def test_failure_interrupts_progress_delay(monkeypatch):
    monkeypatch.setattr(startup, "time", SimpleNamespace(monotonic=lambda: 5))
    error = {"title": "Failed", "advice": "Try again"}
    messages = Queue()
    messages.put(error)
    messages.put(None)
    assert startup._pending(messages, {"stage": "Preparing"}, 6.5) == error
    assert messages.qsize() == 1


@pytest.mark.parametrize("renderer, shown", [("mshtml", False), ("edgechromium", True)])
def test_an_engine_that_cannot_run_the_page_never_claims_the_error_was_shown(
        tmp_path, monkeypatch, capsys, renderer, shown):
    """Windows without WebView2 gets Internet Explorer's engine. It loads the page
    and runs none of it: "shown" there kept the message box away, and a failed
    launch was an empty window (SPEC §45.9)."""
    import sys
    import threading

    closed = threading.Event()
    events = SimpleNamespace(loaded=threading.Event(), closed=closed)
    drawn = []
    window = SimpleNamespace(
        events=events, destroy=closed.set, hide=lambda: None, run_js=drawn.append,
        show=lambda: drawn.append("window"),
        dom=SimpleNamespace(get_element=lambda name: SimpleNamespace(on=lambda *a: None)))
    webview = SimpleNamespace(renderer=None, create_window=lambda *a, **kw: window)

    def start(**kw):
        webview.renderer = renderer
        events.loaded.set()
        assert closed.wait(5)

    webview.start = start
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setenv("YURIOS_ROOT", str(tmp_path))
    (tmp_path / ".yurios").mkdir()
    (tmp_path / startup._LOCK).touch()

    def messages(queue):
        queue.put({"title": "Failed", "advice": "Try again"})
        queue.put(None)

    monkeypatch.setattr(startup, "_read_messages", messages)
    monkeypatch.setattr("yurios.desktop.window._pick_gui", lambda *a: None)
    startup._window()
    assert ("shown" in capsys.readouterr().out) is shown and bool(drawn) is shown


@pytest.fixture
def panels(monkeypatch):
    created = []

    class View:
        def __init__(self, root: Path):
            self.root = root
            self.retry = self.closed = False
            self.last = ""
            self.sent = []
            created.append(self)

        def send(self, **fields):
            self.sent.append(fields)
            return True

        def failure(self, title, advice, detail):
            self.sent.append((title, advice, detail))
            self.retry = len(created) == 1
            return True

        def close(self):
            self.closed = True

    monkeypatch.setattr(startup, "available", lambda: True)
    monkeypatch.setattr(startup, "Panel", View)
    return created


def test_startup_serializes_double_clicks_only_during_a_launch(tmp_path, panels):
    def launch():
        assert startup.run(tmp_path, lambda: pytest.fail("second launch")) == 0
        return 0

    assert startup.run(tmp_path, launch) == 0
    assert len(panels) == 1 and panels[0].closed
    assert startup.run(tmp_path, lambda: 0) == 0
    assert len(panels) == 2 and panels[1].closed


@pytest.mark.parametrize("writable", [True, False])
def test_second_click_on_windows_signals_the_existing_launch(tmp_path, monkeypatch, panels, writable):
    touched = []

    def windows_utime(path, *, follow_symlinks=True):
        if not follow_symlinks:
            raise NotImplementedError("follow_symlinks unavailable")
        if not writable:
            raise PermissionError("access refused")
        touched.append(path)

    monkeypatch.setattr(startup.os, "utime", windows_utime)

    def launch():
        return startup.run(tmp_path, lambda: pytest.fail("duplicate launch"))

    assert startup.run(tmp_path, launch) == 0
    assert len(panels) == 1
    assert touched == ([tmp_path / ".yurios/open.lock"] if writable else [])


def test_retry_rechecks_the_house_and_mints_the_link_only_after_success(tmp_path, monkeypatch, panels):
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(launcher, "integrate", lambda root: None)
    monkeypatch.setattr(launcher, "integrate_command", lambda root: None)
    monkeypatch.setattr(launcher, "notify", lambda *a: pytest.fail("duplicate notification"))
    calls = []

    def start(args):
        calls.append("start")
        if len(calls) == 1:
            raise ValueError("secret setting value")
        return 0

    monkeypatch.setattr(cli, "command_start", start)
    monkeypatch.setattr(launcher, "signed_in_url", lambda base, token, path: "single-use-code")
    monkeypatch.setattr(launcher, "open_url", lambda url: calls.append(url) or True)
    assert startup.run(tmp_path, lambda: cli.command_open(Namespace())) == 0
    assert calls == ["start", "start", "single-use-code"]
    assert len(panels) == 2 and all(panel.closed for panel in panels)
    assert panels[-1].sent[-1] == {"stage": "Opening the switchboard…"}
    for panel in panels:
        assert "secret" not in str(panel.sent) and "single-use-code" not in str(panel.sent)


def test_boot_progress_is_generic_and_deduplicated(tmp_path, panels):
    log = tmp_path / "boot.log"

    def launch():
        watch = cli._BootWatch(log, echo=lambda _: None)
        log.write_text("boot: private · language model… (private account)\n" * 2
                       + "An unrelated message\n")
        assert watch.poll()
        return 0

    assert startup.run(tmp_path, launch) == 0
    assert panels[0].sent == [{"stage": "Preparing your data…"},
                              {"stage": "Preparing the chat model…"}]


def test_a_broken_view_falls_back_to_notifications(tmp_path, monkeypatch, panels):
    def broken(*a):
        raise OSError("no backend")

    told = []
    monkeypatch.setattr(startup, "Panel", broken)
    monkeypatch.setattr(launcher, "notify", lambda *args: told.append(args))
    assert not startup.run(tmp_path, lambda: startup.failed("Failed", "Try again"))
    assert told == [("Failed", "Try again")]


def test_an_open_with_no_desktop_never_starts_a_window(tmp_path, monkeypatch, panels):
    monkeypatch.setattr(startup, "available", lambda: False)
    assert startup.run(tmp_path, lambda: 3) == 3
    assert not panels


def test_windows_without_webview2_shares_launch_and_reports_one_error(tmp_path, monkeypatch):
    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    monkeypatch.setattr(startup, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(startup.winsetup, "webview2", lambda: False)
    monkeypatch.setattr(startup, "Panel", lambda root: pytest.fail("no window engine"))
    notices = []
    monkeypatch.setattr(launcher, "notify", lambda *args: notices.append(args))

    def launch():
        assert startup.run(tmp_path, lambda: pytest.fail("duplicate launch")) == 0
        startup.failed("Failed", "Try again")
        return 1

    assert startup.run(tmp_path, launch) == 1
    assert notices == [("Failed", "Try again")]
    assert startup.run(tmp_path, lambda: 3) == 3  # a later click can retry


def test_start_and_other_commands_skip_the_panel(tmp_path, monkeypatch, panels):
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_dispatch", lambda args, root: 0)
    assert cli.main(["start"]) == cli.main(["status"]) == 0
    assert not panels
    assert cli.main(["open"]) == 0
    assert len(panels) == 1


@pytest.mark.parametrize("reply, handled, retry", [
    ("shown retry", True, True),
    ("shown close", True, False),
    ("shown", True, False),  # Cmd+Q / Alt+F4: child exits without a button click
    ("", False, False),      # failed before the message appeared
])
def test_real_panel_protocol_handles_failure_or_missing_display(monkeypatch, tmp_path, reply, handled, retry):
    import sys

    spawn = startup.subprocess.Popen
    code = ("import sys; sys.stdin.readline()\n"
            f"for action in {reply!r}.split(): print(action, flush=True)\n")

    def fake(command, **kwargs):
        assert command[-2:] == ["-m", "yurios.startup"]
        return spawn([sys.executable, "-c", code], **kwargs)

    monkeypatch.setattr(startup.subprocess, "Popen", fake)
    notices = []
    monkeypatch.setattr(launcher, "notify", lambda *args: notices.append(args))
    panel = startup.Panel(tmp_path)
    token = startup._current.set(panel)
    try:
        assert startup.failed("Error", "Check this", "More information") is handled
        assert panel.retry is retry
        assert len(notices) == (0 if handled else 1)
    finally:
        startup._current.reset(token)
        panel.close()
    assert panel.child.poll() is not None


@pytest.mark.parametrize("after", [None, 5679, 5678])
def test_browser_quit_only_stops_the_original_lock_holder(tmp_path, monkeypatch, after):
    path = cli._pid_path(tmp_path)
    path.parent.mkdir()
    path.write_text("5678")
    assert cli._browser_quit(tmp_path) is None  # stale file, even with a listener
    pid = 5678
    stops = []
    monkeypatch.setattr(cli, "_read_pid", lambda p: pid)
    monkeypatch.setattr(cli.processes, "request_stop", stops.append)
    monkeypatch.setattr(cli, "_wait_for_exit", lambda p: True)
    stop = cli._browser_quit(tmp_path)
    pid = after
    assert stop()[0] == (after == 5678)
    assert stops == ([5678] if after == 5678 else [])


def test_startup_report_cancel_save_and_quit_are_explicit(tmp_path, monkeypatch):
    from yurios import support

    panel = startup.Panel.__new__(startup.Panel)
    panel.root = tmp_path
    panel.replies = Queue()
    sent = []
    panel.send = lambda **fields: sent.append(fields) or True
    report = support.Report({"README.txt": "test"}, "summary")
    monkeypatch.setattr(support, "prepare_report", lambda root: report)
    stops = []
    panel.quit_service = lambda: (True, stops.append(True) or "stopped")
    for action in b"shown preview cancel save preview save quit quit close".split():
        panel.replies.put(action)
    assert panel.failure("Title", "Advice", "")
    assert sent[0]["canQuit"] and len(stops) == 1
    assert [item["files"] for item in sent if "files" in item] == [report.parts] * 2
    assert len([item for item in sent if "saved" in item]) == 1
    assert len(list(tmp_path.rglob("*.zip"))) == 1
