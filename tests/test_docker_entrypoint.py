"""Exercise container startup on a disposable volume without a Docker daemon."""
import os
from pathlib import Path
import subprocess
import sys

from dotenv import dotenv_values

from yurios.security import MIN_TOKEN_LENGTH

ROOT = Path(__file__).resolve().parents[1]


def _boot(volume, **overrides):
    # The image installs the example at /opt/yurios. Use the checkout's copy.
    script = (ROOT / "scripts/docker-entrypoint.sh").read_text(encoding="utf-8")
    script = script.replace("/opt/yurios/.env.example", '"$EXAMPLE"')
    env = {
        "PATH": os.pathsep.join([str(Path(sys.executable).parent), os.defpath]),
        "EXAMPLE": str(ROOT / ".env.example"),
        "YURIOS_ROOT": str(volume),
        "YURIOS_URL": "https://private.example",
        **overrides,
    }
    result = subprocess.run(["sh", "-ec", script, "entrypoint", "echo", "started"],
                            env=env, capture_output=True, text=True, check=True)
    assert result.stderr == ""
    assert result.stdout.endswith("started\n")
    assert "private.example" not in result.stdout
    assert "/auth?" not in result.stdout
    assert all(line.startswith(("Created ", "Owner token saved.", "  docker compose exec ", "started"))
               for line in result.stdout.splitlines())
    return result.stdout


def test_first_boot_seeds_a_private_token_and_restart_keeps_it(tmp_path):
    output = _boot(tmp_path)
    path = tmp_path / ".env"
    token = dotenv_values(path)["OWNER_TOKEN"]
    assert token and len(token) >= MIN_TOKEN_LENGTH
    assert path.stat().st_mode & 0o077 == 0
    assert token not in output
    assert "docker compose exec" in output
    original = path.read_bytes()
    assert _boot(tmp_path) == "started\n"
    assert path.read_bytes() == original


def test_existing_volume_with_blank_token_gets_one_without_logging_it(tmp_path):
    path = tmp_path / ".env"
    path.write_text('OWNER_TOKEN=""\nPORT=8769\n', encoding="utf-8")
    output = _boot(tmp_path, OWNER_TOKEN="")
    settings = dotenv_values(path)
    assert settings["PORT"] == "8769"
    assert path.stat().st_mode & 0o077 == 0
    token = settings["OWNER_TOKEN"]
    assert token and len(token) >= MIN_TOKEN_LENGTH
    assert token not in output


def test_preconfigured_volume_is_unchanged(tmp_path):
    path = tmp_path / ".env"
    original = 'owner_token = "configured-owner-token-of-sufficient-length"\n'
    path.write_text(original, encoding="utf-8")
    assert _boot(tmp_path) == "started\n"
    assert path.read_text(encoding="utf-8") == original


def test_environment_token_stays_out_of_logs_and_volume(tmp_path):
    token = "external-owner-token-of-sufficient-length"
    output = _boot(tmp_path, OWNER_TOKEN=token)
    assert token not in output
    assert not dotenv_values(tmp_path / ".env")["OWNER_TOKEN"]
