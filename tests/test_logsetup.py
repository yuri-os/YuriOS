"""The server log never carries a bot token (yurios/world/logsetup.py).

On 1 Dec 2026 `.yurios/yurios.log` held her Telegram bot token 404 times —
httpx's INFO line for every long poll, with the token in the URL path."""
from __future__ import annotations

import io
import logging

import pytest

from yurios.world import logsetup

TOKEN = "8561584689:AAGq1-not-a-real-token-but-shaped-like-one"


@pytest.fixture
def captured():
    root = logging.getLogger()
    saved = (root.level, list(root.handlers),
             {n: logging.getLogger(n).level for n in logsetup.QUIET})
    root.handlers = [logging.StreamHandler(io.StringIO())]
    logsetup.configure()
    yield root.handlers[0].stream
    root.setLevel(saved[0])
    root.handlers = saved[1]
    for name, level in saved[2].items():
        logging.getLogger(name).setLevel(level)


def test_a_polled_url_never_reaches_the_log(captured):
    logging.getLogger("httpx").info(
        'HTTP Request: POST https://api.telegram.org/bot%s/getUpdates "HTTP/1.1 200 OK"', TOKEN)
    assert captured.getvalue() == ""        # request chatter is off


def test_a_token_is_redacted_wherever_it_turns_up(captured):
    log = logging.getLogger("world.channels")
    log.warning("poll failed: https://api.telegram.org/bot%s/getUpdates", TOKEN)
    try:
        raise RuntimeError(f"Client error for url https://api.telegram.org/bot{TOKEN}/getMe")
    except RuntimeError:
        log.exception("telegram down")
    text = captured.getvalue()
    assert "not-a-real-token" not in text
    assert "bot8561584689:<redacted>/getUpdates" in text
    assert "bot8561584689:<redacted>/getMe" in text     # in the traceback too


def test_redaction_leaves_ordinary_lines_alone():
    line = "2026-12-01 08:11:04,579 world.boot INFO: boot: yuri · ready in 3s — 12:30:45"
    assert logsetup.redact(line) == line
