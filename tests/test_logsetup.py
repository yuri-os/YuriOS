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
    # basicConfig leaves the level alone when a handler is already there, and at
    # pytest's WARNING every "stays quiet" test below would pass on silence.
    root.setLevel(logging.INFO)
    logsetup.configure()
    logging.getLogger("world.boot").info("up")
    assert "up" in root.handlers[0].stream.getvalue()
    root.handlers[0].stream.truncate(0)
    root.handlers[0].stream.seek(0)
    yield root.handlers[0].stream
    root.setLevel(saved[0])
    root.handlers = saved[1]
    for name, level in saved[2].items():
        logging.getLogger(name).setLevel(level)


def test_a_polled_url_never_reaches_the_log(captured):
    logging.getLogger("httpx").info(
        'HTTP Request: POST https://api.telegram.org/bot%s/getUpdates "HTTP/1.1 200 OK"', TOKEN)
    assert captured.getvalue() == ""        # request chatter is off


SIGNATURE = "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize("name", ["httpx2", "httpcore2"])
def test_the_second_generation_clients_are_quiet_too(captured, name):
    """huggingface-hub 2.x downloads through httpx2, which has a logger of its own
    and follows the redirect to a signed CDN URL."""
    logging.getLogger(name).info(
        "HTTP Request: GET https://cdn.example/m.gguf?X-Amz-Signature=%s", SIGNATURE)
    assert captured.getvalue() == ""


@pytest.mark.parametrize("client", ["httpx", "httpx2"])
def test_a_real_request_leaves_no_line(captured, client):
    """Driven through the client itself, so a renamed logger fails here."""
    lib = pytest.importorskip(client)
    transport = lib.MockTransport(lambda request: lib.Response(200))
    with lib.Client(transport=transport) as http:
        assert http.get(f"https://cdn.example/m?Signature={SIGNATURE}").status_code == 200
    assert captured.getvalue() == ""


@pytest.mark.parametrize("key", [
    "X-Amz-Signature", "X-Amz-Security-Token", "X-Goog-Signature", "Signature", "sig"])
def test_a_signed_download_url_loses_its_signature(captured, key):
    logging.getLogger("world.models").warning(
        "403 for url https://cdn.example/m.gguf?Expires=1766&%s=%s&part=2", key, SIGNATURE)
    text = captured.getvalue()
    assert SIGNATURE not in text
    assert f"?Expires=1766&{key}=<redacted>&part=2" in text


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
