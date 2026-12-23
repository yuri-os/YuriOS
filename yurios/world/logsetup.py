"""The server's log: what it says, and what it must never say (SPEC §11.7).

`.yurios/yurios.log` is a plain file anyone with the folder can read, kept for
weeks and pasted into bug reports. On 1 Dec 2026 it held her Telegram bot token
404 times: httpx logs every request at INFO with its full URL, and the Bot API
puts the token *in the path* (`https://api.telegram.org/bot<id>:<token>/…`), so
every long poll wrote it out again. A token in a log is a token anyone holding
the log can drive her bot with.

So two things, both here so every line the server writes passes through them:

- the per-request INFO chatter of `httpx` / `httpcore`, and of the `httpx2` /
  `httpcore2` that huggingface-hub and the OpenAI SDK use, is quieted to WARNING —
  it was the source, and a request line says nothing a failure line doesn't;
- every formatted line, traceback included, has anything shaped like a bot
  token replaced, and the signature of a signed download URL, because the next
  library to log a URL won't ask first.
"""
from __future__ import annotations

import logging
import re

FORMAT = "%(asctime)s %(name)s %(levelname)s: %(message)s"

#: Loggers whose INFO level is one line per HTTP request, URL and all.
#: Each is its own logger: quieting `httpx` does nothing for `httpx2`.
QUIET = ("httpx", "httpcore", "httpx2", "httpcore2")

#: A Telegram bot token, `<bot id>:<35-ish url-safe chars>` — on its own or
#: inside a `/bot<token>/` URL path. The id is kept: it is public (it is the
#: bot's user id), and it says which bot a line was about.
_BOT_TOKEN = re.compile(r"(?<![A-Za-z0-9_])(bot)?(\d{6,12}):[A-Za-z0-9_-]{30,}")
_BEARER_TOKEN = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{12,}")
_PROVIDER_KEY = re.compile(
    r"(?<![A-Za-z0-9_-])("
    r"sk-or-v1-[A-Za-z0-9]{16,}"
    r"|sk-ant-[A-Za-z0-9_-]{16,}"
    r"|sk-proj-[A-Za-z0-9_-]{16,}"
    r"|sk-[A-Za-z0-9]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|hf_[A-Za-z0-9]{20,}"
    r"|AIza[0-9A-Za-z_-]{30,}"
    r"|xox[baprs]-[A-Za-z0-9-]{16,}"
    r")"
)
_QUERY_TOKEN = re.compile(r"(?i)([?&](?:token|api_key|key|access_token)=)[^&\s\"']{12,}")
#: What makes a signed download URL work for whoever holds it: S3 and GCS
#: (`X-Amz-Signature`, `X-Goog-Signature`), CloudFront (`Signature`), Azure (`sig`).
_URL_SIGNATURE = re.compile(
    r"(?i)([?&](?:X-(?:Amz|Goog)-(?:Signature|Security-Token)|Signature|sig)=)[^&\s\"']+")
_ASSIGNED_SECRET = re.compile(
    r"(?i)(\b(?:OWNER_TOKEN|[A-Z0-9_]*(?:API_KEY|BOT_TOKEN|SECRET|PASSWORD))\s*[=:]\s*)([^\s\"',;]{12,})"
)


def redact(text: str) -> str:
    text = _BOT_TOKEN.sub(lambda m: f"{m.group(1) or ''}{m.group(2)}:<redacted>", text)
    text = _BEARER_TOKEN.sub(r"\1<redacted>", text)
    text = _PROVIDER_KEY.sub("<redacted>", text)
    text = _QUERY_TOKEN.sub(r"\1<redacted>", text)
    text = _URL_SIGNATURE.sub(r"\1<redacted>", text)
    text = _ASSIGNED_SECRET.sub(r"\1<redacted>", text)
    return text


class RedactingFormatter(logging.Formatter):
    """A formatter whose every line — message, args, traceback — is redacted."""

    def format(self, record: logging.LogRecord) -> str:
        return redact(super().format(record))


def configure(level: int = logging.INFO) -> None:
    """The server's logging: one root handler, redacted, with request chatter off."""
    logging.basicConfig(level=level, format=FORMAT)
    for handler in logging.getLogger().handlers:
        handler.setFormatter(RedactingFormatter(FORMAT))
    for name in QUIET:
        logging.getLogger(name).setLevel(logging.WARNING)
