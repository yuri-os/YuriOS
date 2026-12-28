"""`yurios doctor --bundle`: what a support bundle carries, and what it never does (SPEC §36.7).

Every secret and every private string below is planted where this install
really keeps it — `.env`, the Vault, her traces, her corpus, the registry, the
log, the supervisor's exit record — and the test reads every byte of the
finished zip for it. A bundle is pasted into public issues; one leaked token is
a token anyone can drive her bot with.
"""
from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from yurios import support
from yurios.world.config import Config

OPENROUTER_KEY = "sk-or-v1-4f9c2b7a1e6d3c8b5a2f9e7d4c1b8a5f"
OWNER_TOKEN = "owner-Zq8tX3vN7pL2mR9k"
BOT_TOKEN = "7712345678:AAH3kd9fJ2lQ8xZr5Tq1Wm7Nb4Vc6Ys0PoE"
#: A token the log still holds from before it was rotated: `.env` no longer
#: knows it, so only its shape can find it.
OLD_BOT_TOKEN = "6601234567:AAFm2Lq9Xz4Rt7Wb1Nc8Vd3Ke6Jh5Gp0SuY"
PROFILE_KEY = "prov-Kd83hfQ92mZxw1"
CHAT_ID = "918273645"
BEARER = "eyJhbGciOiJIUzI1NiJ9.c2VjcmV0.abc123"
USER_NAME = "Marguerite"
PRIVATE = ["PRIVATE-MEMORY-marmalade-on-tuesdays", "PROMPT-TEXT-the-lighthouse-keeper",
           "CORPUS-LINE-she-hums-when-thinking", "Ophelia Quietwater"]
SECRETS = [OPENROUTER_KEY, OWNER_TOKEN, BOT_TOKEN, PROFILE_KEY, CHAT_ID, BEARER,
           OLD_BOT_TOKEN, "AAH3kd9fJ2lQ8xZr5Tq1Wm7Nb4Vc6Ys0PoE", "hunter2-password-x"]


@pytest.fixture
def install(tmp_path: Path):
    root = tmp_path / "yurios"
    (root / ".yurios").mkdir(parents=True)
    (root / ".env").write_text(
        f"OPENROUTER_API_KEY={OPENROUTER_KEY}\n"
        f"OWNER_TOKEN={OWNER_TOKEN}\n"
        f'TELEGRAM_BOT_TOKEN_EVE="{BOT_TOKEN}"\n'
        f"TELEGRAM_CHAT_ID={CHAT_ID}\n"
        f"MY_PROVIDER_CREDENTIAL={PROFILE_KEY}\n"
        "MIND_DAILY_TOKENS=200000\n"
        f"USER_NAME={USER_NAME}\n")
    data = root / "data"
    (data / "characters" / "eve" / "vault" / "memory").mkdir(parents=True)
    (data / "characters" / "eve" / "vault" / "USER.md").write_text(PRIVATE[0])
    (data / "characters" / "eve" / "traces").mkdir()
    (data / "characters" / "eve" / "traces" / "prompts.jsonl").write_text(
        json.dumps({"messages": [{"content": PRIVATE[1]}]}))
    (data / "characters" / "eve" / "corpus").mkdir()
    (data / "characters" / "eve" / "corpus" / "turns.jsonl").write_text(PRIVATE[2])
    (data / "characters.json").write_text(json.dumps({"schema_version": 1, "characters": [{
        "id": "eve", "display": {"name": PRIVATE[3]},
        "paths": {"root": "characters/eve"},
        "models": {"chat": "lmstudio/her-model", "utility": "", "options": {}},
        "loops": {"mind": True, "utility": True, "dream": False, "hands": True},
        "lifecycle": {"enabled": True, "autostart": True, "review_required": False},
        "voice": {"stt_backend": "fake", "tts_backend": "kokoro", "voice_id": "af"},
        "body": {"backend": "vrm", "vrm": "aria", "model": ""}}]}))
    (data / "connections.json").write_text(json.dumps({"profiles": [
        {"name": "mine", "base_url": "https://example.test/v1",
         "api_key_env": "MY_PROVIDER_CREDENTIAL"}]}))
    (data / "layout.json").write_text(json.dumps({"layout_version": "0.2",
                                                  "migration": {"status": "fresh"}}))
    home = str(Path.home())
    log = [
        f"2026-12-09 10:00:00,001 world.main INFO: connected with key {OPENROUTER_KEY}",
        f"2026-12-09 10:00:01,002 httpx INFO: POST https://api.telegram.org/bot{BOT_TOKEN}/getUpdates",
        f"2026-12-09 10:00:02,003 world.host INFO: owner token={OWNER_TOKEN} accepted",
        f"2026-12-09 10:00:03,004 world.research INFO: Authorization: Bearer {BEARER}",
        "2026-12-09 10:00:04,005 world.research INFO: shelved "
        "https://admin:hunter2-password-x@example.test/page?token=abc123def",
        f"2026-12-09 10:00:05,006 mind.loop INFO: told {USER_NAME}: good morning",
        f"2026-12-09 10:00:06,007 world.boot INFO: vault at {home}/yurios-private/vault",
        "2026-12-09 10:00:07,008 mind.loop INFO: budget 200000 tokens for today",
        f"2026-12-09 10:00:08,009 world.channels INFO: sending to chat {CHAT_ID}",
        f"2026-12-09 10:00:09,010 world.main INFO: connection mine answered with {PROFILE_KEY}",
        f"2026-12-09 10:00:10,011 httpx INFO: POST https://api.telegram.org/bot{OLD_BOT_TOKEN}/x",
    ] + [f"2026-12-09 10:01:{i:02d},000 mind.dreamjobs ERROR: job {i} failed: model not ready"
         for i in range(3)] + [
        "2026-12-09 10:02:00,000 world.turns ERROR: text greeting failed mid-stream",
    ]
    (root / ".yurios" / "yurios.log").write_text("\n".join(log) + "\n")
    (root / ".yurios" / "last-exit.json").write_text(json.dumps({
        "at": "2026-12-09T10:03:00+09:00", "pid": 4242, "code": 1,
        "reason": "exit status 1", "requested": False, "restarting": True,
        "log_tail": [f"owner token={OWNER_TOKEN}", f"key {OPENROUTER_KEY}"]}))
    cfg = Config(_env_file=root / ".env", data_dir=data, vault_dir=root / "vault",
                 tts_backend="fake", stt_backend="fake", vad_backend="fake",
                 tools_backend="off", selfie_backend="off")
    return root, cfg


def _bundle(root: Path, cfg: Config, tmp_path: Path) -> dict[str, str]:
    path = support.write_bundle(root, tmp_path / "out", cfg=cfg)
    assert path.parent == tmp_path / "out" and path.suffix == ".zip"
    with zipfile.ZipFile(path) as archive:
        return {name.split("/", 1)[1]: archive.read(name).decode("utf-8")
                for name in archive.namelist()}


def test_no_secret_and_nothing_private_reaches_the_bundle(install, tmp_path):
    root, cfg = install
    files = _bundle(root, cfg, tmp_path)
    everything = "\n".join(files.values())

    for secret in SECRETS:
        assert secret not in everything, f"a secret reached the bundle: {secret[:12]}…"
    for private in PRIVATE:
        assert private not in everything, f"private text reached the bundle: {private}"
    assert USER_NAME not in everything
    home = str(Path.home())
    if len(home) > 1:
        assert f"{home}/yurios-private" not in everything
        assert "~/yurios-private/vault" in files["log-tail.txt"]


def test_it_carries_what_a_maintainer_needs(install, tmp_path):
    root, cfg = install
    files = _bundle(root, cfg, tmp_path)

    assert set(files) == {"README.txt", "system.json", "daemon.json", "doctor.txt",
                          "config.json", "characters.json", "layout.json",
                          "log-tail.txt", "recent-errors.json"}
    assert "Nothing was sent anywhere" in files["README.txt"]

    config = json.loads(files["config.json"])
    assert config["openrouter_api_key"] == {"set": True}
    assert config["owner_token"] == {"set": True}
    assert config["user_name"]["set"] is True and "value" not in config["user_name"]
    assert config["tts_backend"] == "fake"
    assert config["mind_daily_tokens"] == 200000          # a number, not a secret

    tail = files["log-tail.txt"]
    assert tail.count("<redacted>") >= 6
    assert "told <user>: good morning" in tail
    assert "budget 200000 tokens" in tail                  # not mistaken for a key
    assert "https://<redacted>@example.test/page?token=<redacted>" in tail

    errors = json.loads(files["recent-errors.json"])
    dream = next(e for e in errors if e["logger"] == "mind.dreamjobs")
    assert dream["count"] == 3 and "job 2 failed" in dream["last"]
    assert errors[-1]["logger"] == "world.turns"           # newest last

    daemon = json.loads(files["daemon.json"])
    assert daemon["running"] is False
    assert daemon["last_exit"]["reason"] == "exit status 1"
    assert all("<redacted>" in line for line in daemon["last_exit"]["log_tail"])

    characters = json.loads(files["characters.json"])
    assert characters == [{
        "id": "eve", "models": {"chat": "lmstudio/her-model", "utility": ""},
        "loops": {"mind": True, "utility": True, "dream": False, "hands": True},
        "lifecycle": {"enabled": True, "autostart": True, "review_required": False},
        "voice": {"stt_backend": "fake", "tts_backend": "kokoro"},
        "body": {"backend": "vrm"}, "connection": {"profile": None}}]
    assert json.loads(files["layout.json"])["layout_version"] == "0.2"

    system = json.loads(files["system.json"])
    assert system["python"] and "packages" in system
    assert set(system["disk"]) == {"install", "data"}
    assert "Everything your .env selects" in files["doctor.txt"] \
        or "Missing" in files["doctor.txt"]


def test_the_log_tail_is_bounded(install, tmp_path, monkeypatch):
    root, cfg = install
    monkeypatch.setattr(support, "LOG_LINES", 5)
    files = _bundle(root, cfg, tmp_path)
    assert len(files["log-tail.txt"].splitlines()) == 5


def test_a_secret_across_the_line_limit_is_redacted_before_the_cut(install, tmp_path):
    """Cut first, and the kept prefix of a secret no longer matches its value:
    a token with no recognisable shape would leave in pieces."""
    root, cfg = install
    keep = support.MAX_LINE_CHARS - 10 - len("2026-12-09 10:05:00,000 world.main ERROR: ")
    line = (f"2026-12-09 10:05:00,000 world.main ERROR: {'x' * keep}"
            f"{PROFILE_KEY}{'y' * 40}")
    with (root / ".yurios" / "yurios.log").open("a", encoding="utf-8") as log:
        log.write(line + "\n")

    files = _bundle(root, cfg, tmp_path)
    for name in ("log-tail.txt", "recent-errors.json"):
        assert PROFILE_KEY[:10] not in files[name]
    assert max(map(len, files["log-tail.txt"].splitlines())) <= support.MAX_LINE_CHARS


def test_a_commented_env_value_is_redacted_as_the_server_reads_it(tmp_path):
    env = tmp_path / ".env"
    env.write_text("MY_TOKEN=lmstudio-secret-value   # the local server's key\n"
                   "export OTHER_API_KEY='quoted-secret-value'\n", encoding="utf-8")
    found = support.secret_values(Config(_env_file=None), env)
    assert {"lmstudio-secret-value", "quoted-secret-value"} <= found
    assert not any("#" in value for value in found)


def test_an_install_with_no_log_and_no_data_still_bundles(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    cfg = Config(_env_file=None, data_dir=root / "data", vault_dir=root / "vault",
                 tts_backend="fake", stt_backend="fake", vad_backend="fake")
    files = _bundle(root, cfg, tmp_path)
    assert files["log-tail.txt"] == ""
    assert json.loads(files["characters.json"]) == []
    assert "error" in json.loads(files["layout.json"])


def test_the_cli_writes_the_bundle_where_it_was_asked(tmp_path, monkeypatch, capsys):
    from yurios import cli
    seen = {}

    def fake_write(root, dest):
        seen["dest"] = dest
        return tmp_path / "x.zip"

    monkeypatch.setattr(support, "write_bundle", fake_write)
    monkeypatch.chdir(tmp_path)
    assert cli.main(["doctor", "--bundle", "reports"]) == 0
    assert seen["dest"] == tmp_path / "reports"       # resolved where it was typed
    assert cli.main(["doctor", "--bundle"]) == 0
    assert seen["dest"] is None                       # the default: .yurios/support/
    assert "Nothing was sent anywhere" in capsys.readouterr().out


def test_preview_is_local_and_save_uses_only_the_reviewed_text(install, monkeypatch):
    from yurios import doctor

    root, cfg = install
    monkeypatch.setattr(doctor, "search_lines", lambda *args: pytest.fail("live probe"))
    log = root / ".yurios/yurios.log"
    log.write_text(log.read_text() + "open /auth?code=private-sign-in\n")
    report = support.prepare_report(root, cfg=cfg)
    assert not (root / ".yurios/support").exists()
    for secret in [*SECRETS, *PRIVATE, "private-sign-in", USER_NAME]:
        assert secret not in str(report)
    log.write_text("late change")
    saved = support.write_bundle(root, report=report, exclusive=True)
    with zipfile.ZipFile(saved) as archive:
        assert {Path(n).name: archive.read(n).decode() for n in archive.namelist()} == report.parts


def test_invalid_config_returns_only_safe_system_information(install, monkeypatch):
    root, _ = install
    monkeypatch.setenv("PORT", "secret-bad-port")
    report = support.prepare_report(root)
    assert set(report.parts) == {"README.txt", "system.json"}
    assert "secret-bad-port" not in str(report) and "limited" in report.summary
