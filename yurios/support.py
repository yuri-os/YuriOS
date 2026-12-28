"""`yurios doctor --bundle` — a support bundle you read before you share it (SPEC §36.7).

When something is wrong the useful answer is usually spread over five places:
which versions are installed, what `.env` selects and what is importable, why
the supervisor last stopped her, what the log said just before, and whether the
disk is full. This puts all of it in one zip, on this machine, and stops there.
Nothing is uploaded and nothing is sent: attaching it to an issue is a choice
the person makes after opening it.

What goes in is the machine, not the person. Her Vault, memories, journals,
prompts, traces, corpus, ratings, selfies, uploads and cards are never read.
Secrets are withheld at the source and scrubbed again from every line of text:
every `.env` value whose name says it is a key, a token, a secret or a password,
every such Config field, the owner token, and anything shaped like a bot token,
a bearer token or a provider key. The person's own name is replaced wherever it
appears as a word, and their home directory is written `~`. The log tail is the
one part that can still carry something personal — the URL of a page she read, a
character's name — and the README in the bundle says so, in its first lines.
"""
from __future__ import annotations

import datetime
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections import Counter
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from yurios import daemon, paths
from yurios.world.logsetup import redact as redact_bot_tokens

#: How much of her log the bundle carries, and how far back it looks for errors.
LOG_LINES = 400
ERROR_SCAN_LINES = 20_000
MAX_ERRORS = 50
MAX_LINE_CHARS = 2_000
#: Only a bundle made by House settings participates in its rolling retention.
HOUSE_BUNDLE = b"YuriOS House settings"
#: Below either, background work is worth pausing (YIP C4): say so up front.
LOW_DISK_BYTES = 5 * 1024 ** 3
LOW_DISK_FRACTION = 0.05

#: The same rule the settings page uses to render a field write-only (envfile.py).
SECRET_SUFFIXES = ("_api_key", "_token", "_secret", "_password")
#: Config values that describe the person or her, not the machine. Reported as
#: set-or-not, never by value.
PERSONAL = frozenset({
    "user_name", "companion_name", "telegram_chat_id", "telegram_character",
    "qwen_ref_text", "qwen_instruct", "sovits_prompt_text", "selfie_character",
    "selfie_templates_extra", "mcp_servers",
})
#: Packages whose versions decide most bug reports. Read from metadata, never imported.
PACKAGES = (
    "yurios", "fastapi", "uvicorn", "pydantic", "pydantic-settings", "httpx", "litellm",
    "llama_cpp_python", "sentence-transformers", "transformers", "huggingface-hub",
    "torch", "faster-whisper", "kokoro", "silero-vad", "mcp", "pywebview", "PySide6",
)

_BEARER = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
_PROVIDER_KEY = re.compile(r"\b(?:sk|pk|rk|hf|gh[pousr]|xox[abp])[-_][A-Za-z0-9_-]{12,}")
_URL_USERINFO = re.compile(r"(\b[a-z][a-z0-9+.-]*://)[^/\s:@]+:[^/\s@]+@")
_SIGN_IN = re.compile(r"(?i)([?&]code=)[^&\s\"']+")
_ASSIGNED = re.compile(
    r"(?i)\b([A-Za-z0-9_-]*(?:api[_-]?key|token|secret|password|passwd))\b(\s*[=:]\s*)"
    r"(\"?)[^\s\"&,;]+")
_ERROR_LINE = re.compile(r"^\S+ \S+ (?P<logger>\S+) (?P<level>ERROR|CRITICAL): (?P<msg>.*)$")
_NUMBERS = re.compile(r"\d+")


# ---- what counts as secret ---------------------------------------------------


def _is_secret(name: str) -> bool:
    return name.lower().endswith(SECRET_SUFFIXES)


def _env_values(env_path: Path) -> dict[str, str]:
    """`.env` as KEY -> value, parsed by the same python-dotenv the server reads
    it with — so `KEY=secret  # note` yields `secret`, the value that actually
    reaches a log line, and not a string that never appears anywhere."""
    from dotenv import dotenv_values

    try:
        if not env_path.is_file():
            return {}
        parsed = dotenv_values(env_path, encoding="utf-8")
    except (OSError, UnicodeError):
        return {}
    return {key: value for key, value in parsed.items() if value is not None}


_SECRET_PARTS = frozenset({"KEY", "TOKEN", "SECRET", "PASSWORD", "PASSWD"})


def _profile_key_names(data_dir: Path) -> set[str]:
    """The `.env` names connection profiles keep their keys under (§31.1) —
    chosen by the person, so no naming rule finds them."""
    try:
        data = json.loads((data_dir / "connections.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    names: set[str] = set()

    def walk(value: Any) -> None:
        if isinstance(value, Mapping):
            for key, inner in value.items():
                if key == "api_key_env" and isinstance(inner, str) and inner:
                    names.add(inner)
                else:
                    walk(inner)
        elif isinstance(value, list):
            for inner in value:
                walk(inner)

    walk(data)
    return names


def secret_values(cfg: Any, env_path: Path, data_dir: Path | None = None) -> set[str]:
    """Every value this install holds that must not leave in a bundle: each
    secret-named Config field, and each secret-named `.env` line — which is
    where a character's own bot token and a connection profile's key live,
    under names Config does not know. A name is secret when one of its parts is
    KEY, TOKEN, SECRET or PASSWORD (so `OWNER_TOKEN` and `TELEGRAM_BOT_TOKEN_EVE`
    are, and `MIND_DAILY_TOKENS` is not), or it is a chat id, or a profile
    names it."""
    found: set[str] = set()
    for name in getattr(type(cfg), "model_fields", {}):
        if _is_secret(name) or name == "telegram_chat_id":
            value = getattr(cfg, name, "")
            if isinstance(value, str) and value:
                found.add(value)
    named = _profile_key_names(data_dir) if data_dir is not None else set()
    for mapping in (_env_values(env_path), os.environ):
        for key, value in mapping.items():
            if value and (_SECRET_PARTS & set(key.upper().split("_"))
                          or key.upper().endswith("_CHAT_ID") or key in named):
                found.add(value)
    return found


def redactor(secrets: Iterable[str], *, user_name: str = "",
             home: str | None = None) -> Callable[[str], str]:
    """One function every line of text in the bundle passes through."""
    values = sorted({s for s in secrets if len(s) >= 6}, key=len, reverse=True)
    name = (re.compile(rf"\b{re.escape(user_name)}\b", re.IGNORECASE)
            if len(user_name.strip()) >= 2 else None)

    def clean(text: str) -> str:
        for value in values:
            text = text.replace(value, "<redacted>")
        text = redact_bot_tokens(text)
        text = _BEARER.sub(r"\1<redacted>", text)
        text = _PROVIDER_KEY.sub("<redacted>", text)
        text = _URL_USERINFO.sub(r"\1<redacted>@", text)
        text = _SIGN_IN.sub(r"\1<redacted>", text)
        text = _ASSIGNED.sub(r"\1\2\3<redacted>", text)
        if home:
            text = text.replace(home, "~")
        if name is not None:
            text = name.sub("<user>", text)
        return text

    return clean


def _scrub(value: Any, clean: Callable[[str], str]) -> Any:
    if isinstance(value, str):
        return clean(value)
    if isinstance(value, Mapping):
        return {str(k): _scrub(v, clean) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_scrub(v, clean) for v in value]
    return value


# ---- the parts ---------------------------------------------------------------


def config_shape(cfg: Any, clean: Callable[[str], str]) -> dict[str, Any]:
    """Every Config field: numbers and switches as they are, secrets and
    personal text as set-or-not, everything else through the redactor."""
    shape: dict[str, Any] = {}
    for name in getattr(type(cfg), "model_fields", {}):
        value = getattr(cfg, name, None)
        if _is_secret(name):
            shape[name] = {"set": bool(value)}
        elif name in PERSONAL:
            shape[name] = {"set": bool(value), "chars": len(str(value or ""))}
        elif isinstance(value, (bool, int, float)) or value is None:
            shape[name] = value
        elif isinstance(value, str) and re.search(r"\s", value.strip()):
            shape[name] = {"text": True, "chars": len(value)}
        else:
            shape[name] = clean(str(value))
    return shape


def characters_shape(data_dir: Path) -> list[dict[str, Any]]:
    """Each character's wiring — models, loop switches, lifecycle, voice and
    body backends — read from the registry file. Never her name, notes, paths
    or anything under her root."""
    try:
        data = json.loads((data_dir / "characters.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    rows = data.get("characters") if isinstance(data, Mapping) else None
    if isinstance(rows, Mapping):
        rows = list(rows.values())
    out: list[dict[str, Any]] = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, Mapping):
            continue

        def part(key: str, *fields: str, row: Mapping = row) -> dict[str, Any]:
            section = row.get(key)
            section = section if isinstance(section, Mapping) else {}
            return {f: section.get(f) for f in fields}

        out.append({
            "id": row.get("id"),
            "models": part("models", "chat", "utility"),
            "loops": part("loops", "mind", "utility", "dream", "hands"),
            "lifecycle": part("lifecycle", "enabled", "autostart", "review_required"),
            "voice": part("voice", "stt_backend", "tts_backend"),
            "body": part("body", "backend"),
            "connection": part("connection", "profile"),
        })
    return out


def versions(root: Path) -> dict[str, Any]:
    """Versions and the program's commit. A packaged program has no git: its
    commit is the one the packager wrote down (SPEC §45)."""
    packages: dict[str, str | None] = {}
    for name in PACKAGES:
        try:
            packages[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            packages[name] = None
    build = paths.build_info()
    if build is not None:
        return {"python": sys.version.split()[0], "platform": platform.platform(),
                "machine": platform.machine(), "commit": build.get("commit"),
                "version": build.get("version"), "packaged": True, "packages": packages}
    # The program's own checkout or nothing: an installed wheel has no git, and
    # whatever repo the installation folder sits in says nothing about the build.
    program = paths.PROGRAM_DIR
    commit = None
    if not (program / ".git").exists():
        return {"python": sys.version.split()[0], "platform": platform.platform(),
                "machine": platform.machine(), "commit": None, "packages": packages}
    try:
        head = subprocess.run(["git", "-C", str(program), "rev-parse", "--short", "HEAD"],
                              capture_output=True, text=True, timeout=5)
        dirty = subprocess.run(["git", "-C", str(program), "status", "--porcelain",
                                "--untracked-files=no"],
                               capture_output=True, text=True, timeout=5)
        if head.returncode == 0:
            commit = head.stdout.strip() + ("-dirty" if dirty.stdout.strip() else "")
    except (OSError, subprocess.SubprocessError):
        pass
    return {"python": sys.version.split()[0], "platform": platform.platform(),
            "machine": platform.machine(), "commit": commit, "packages": packages}


def disk(places: Mapping[str, Path]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for label, path in places.items():
        try:
            usage = shutil.disk_usage(path if path.exists() else path.parent)
        except OSError as exc:
            out[label] = {"error": str(exc)}
            continue
        low = usage.free < LOW_DISK_BYTES or usage.free < usage.total * LOW_DISK_FRACTION
        out[label] = {"total_bytes": usage.total, "free_bytes": usage.free,
                      "free_percent": round(100 * usage.free / usage.total, 1)
                      if usage.total else None, "low": low}
    return out


def recent_errors(lines: list[str],
                  clean: Callable[[str], str] = lambda text: text) -> list[dict[str, Any]]:
    """ERROR lines, newest last, folded by message shape so one error repeated
    sixty thousand times is one row with a count, not the whole bundle.

    Each kept line is cleaned whole and only then cut to MAX_LINE_CHARS: cut
    first, and a secret straddling the cut no longer matches its own value."""
    counts: Counter[tuple[str, str]] = Counter()
    last: dict[tuple[str, str], tuple[int, str]] = {}
    for at, line in enumerate(lines):
        match = _ERROR_LINE.match(line)
        if match is None:
            continue
        key = (match["logger"], _NUMBERS.sub("#", match["msg"])[:300])
        counts[key] += 1
        last[key] = (at, line)
    order = sorted(last, key=lambda k: last[k][0])
    rows = [{"logger": k[0], "count": counts[k],
             "last": clean(last[k][1])[:MAX_LINE_CHARS]} for k in order]
    return rows[-MAX_ERRORS:]


def doctor_text(cfg: Any) -> str:
    """The `yurios doctor` table, captured rather than printed."""
    from yurios import doctor
    out = io.StringIO()
    try:
        # A report must work offline, even with a remote search service configured.
        doctor.report(doctor.collect(cfg), network=doctor.engine_lines()
                      + doctor.network_lines(cfg), out=out, cfg=cfg)
    except Exception as exc:  # noqa: BLE001 — a bundle with a broken doctor still ships
        out.write(f"\n(doctor failed: {exc!r})\n")
    return out.getvalue()


README = """\
YuriOS support bundle — made {made} on this machine. Nothing was sent anywhere.

Read it before you attach it to an issue. It holds:

  system.json        versions, the install's commit, disk space
  daemon.json        whether she was running and why she last stopped
  doctor.txt         `yurios doctor`: what .env selects vs what is installed
  config.json        every setting — secrets and personal text as set/unset only
  characters.json    each character's models, loop switches, voice and body backends
  layout.json        the data layout and migration record
  log-tail.txt       the last {log_lines} lines of .yurios/yurios.log
  recent-errors.json ERROR lines from the last {scan} log lines, folded with counts

The log tail is the part that can still say something personal: the address of
a page she read, a character's name, the gist of an error. Secrets are scrubbed
from it (keys, tokens, passwords, your .env's secret values), your name is
written <user> and your home folder ~, but read it.

Never included: her Vault, memories, journals, prompts, traces, corpus,
ratings, selfies, uploads, cards, .env itself, or any API key or token.
"""


def _log_lines(path: Path, count: int) -> list[str]:
    try:
        return daemon.tail(path, count).splitlines()
    except OSError:
        return []


@dataclass(frozen=True)
class Report:
    """A redacted snapshot. The preview and the ZIP use exactly the same text."""

    parts: dict[str, str]
    summary: str


def prepare_report(root: Path, *, cfg: Any = None,
                   now: datetime.datetime | None = None) -> Report:
    """Collect once, without creating files. Invalid settings must not leak into diagnostics."""
    root = Path(root)
    made = now or datetime.datetime.now().astimezone()
    if cfg is None:
        try:
            from yurios.world.config import Config
            cfg = Config(_env_file=root / ".env")  # type: ignore[call-arg]  # pydantic-settings
        except (ImportError, OSError, ValueError):
            # Without the real config we cannot identify all personal values,
            # profile secrets or log entries, so omit those sources entirely.
            summary = "YuriOS couldn’t read its settings. This limited report contains only system information."
            clean = redactor([], home=str(Path.home()))
            return Report({"README.txt": summary + "\nNothing was sent anywhere.\n",
                           "system.json": _json(_scrub(versions(root), clean))}, summary)

    data_dir = Path(getattr(cfg, "data_dir", root / "data"))
    if not data_dir.is_absolute():
        data_dir = root / data_dir
    home = str(Path.home())
    clean = redactor(secret_values(cfg, root / ".env", data_dir),
                     user_name=str(getattr(cfg, "user_name", "") or ""),
                     home=home if len(home) > 1 else None)

    log_path = daemon.log_path(root)
    scanned = _log_lines(log_path, ERROR_SCAN_LINES)
    # Clean whole lines, then cut: see recent_errors.
    tail = [clean(line)[:MAX_LINE_CHARS] for line in scanned[-LOG_LINES:]]
    errors = _scrub(recent_errors(scanned, clean), clean)
    pid = daemon.running_pid(daemon.pid_path(root))
    layout: Any
    try:
        layout = json.loads((data_dir / "layout.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        layout = {"error": f"no readable layout.json: {type(exc).__name__}"}

    drives = disk({"install": root, "data": data_dir})
    parts: dict[str, str] = {
        "README.txt": README.format(made=made.isoformat(timespec="seconds"),
                                    log_lines=LOG_LINES, scan=ERROR_SCAN_LINES),
        "system.json": _json(_scrub({**versions(root), "disk": drives}, clean)),
        "daemon.json": _json(_scrub({"running": pid is not None, "pid": pid,
                                     "last_exit": daemon.last_exit(root)}, clean)),
        "doctor.txt": clean(doctor_text(cfg)),
        "config.json": _json(config_shape(cfg, clean)),
        "characters.json": _json(_scrub(characters_shape(data_dir), clean)),
        "layout.json": _json(_scrub(layout, clean)),
        "log-tail.txt": "\n".join(tail) + ("\n" if tail else ""),
        "recent-errors.json": _json(errors),
    }
    free = drives["data"].get("free_bytes")
    space = f"{free / 1e9:.1f} GB free on the data drive" if free is not None else "Free space unknown"
    state = "running" if pid is not None else "stopped"
    count = sum(e["count"] for e in errors)
    summary = f"YuriOS is {state}. {space}. {count} recent error{'s' if count != 1 else ''} listed."
    return Report(parts, summary)


def write_bundle(root: Path, dest: Path | None = None, *, cfg: Any = None,
                 now: datetime.datetime | None = None, from_house: bool = False,
                 report: Report | None = None, exclusive: bool = False) -> Path:
    """Save only the snapshot the user reviewed, or collect one for the CLI."""
    made = now or datetime.datetime.now().astimezone()
    report = report or prepare_report(root, cfg=cfg, now=made)
    stamp = made.strftime("%Y%m%d-%H%M%S")
    if dest is None:
        dest = daemon.runtime_dir(root) / "support" / f"yurios-support-{stamp}.zip"
        if (from_house or exclusive) and dest.parent.is_symlink():
            raise OSError("cannot write to a linked support folder")
    elif dest.is_dir() or dest.suffix.lower() != ".zip":
        dest = dest / f"yurios-support-{stamp}.zip"
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(
        prefix=f".{dest.name}.", suffix=".tmp", dir=dest.parent)
    os.close(fd)
    temporary = Path(tmp_name)
    try:
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            if from_house:
                archive.comment = HOUSE_BUNDLE
            for name, text in report.parts.items():
                archive.writestr(f"yurios-support-{stamp}/{name}", text)
        if from_house or exclusive:
            # The terminal may have written the same second's filename.
            dest.touch(mode=0o600, exist_ok=False)
        try:
            temporary.replace(dest)
        except OSError:
            if from_house or exclusive:
                dest.unlink(missing_ok=True)
            raise
    finally:
        temporary.unlink(missing_ok=True)
    return dest


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n"
