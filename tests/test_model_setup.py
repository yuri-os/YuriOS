"""Fresh installs remain offline until the user chooses a chat model."""
from __future__ import annotations

import threading

import httpx
import pytest

from yurios.app.main import UnconfiguredChatModel, build_chat_model
from yurios.app.providers.gguf_fit import GPU
from yurios.models import (DEFAULT_HUGGINGFACE_MODEL, NONE, ModelCheck,
                            gguf_connection_defaults, yuricore_choices,
                            provider_connection, provider_model,
                            save_model_choice, validate_model)
from yurios.world.config import Config


def test_defaults_have_no_language_model_connection():
    cfg = Config(_env_file=None)

    assert cfg.chat_model == cfg.utility_model == NONE
    assert DEFAULT_HUGGINGFACE_MODEL == "Yuri-OS/YuriCore-9B-GGUF"
    assert cfg.embed_backend == "sentence_tf"
    assert cfg.selfie_backend == "off"
    assert isinstance(build_chat_model(cfg), UnconfiguredChatModel)


def test_saving_none_preserves_other_environment_configuration(tmp_path):
    env = tmp_path / ".env"
    env.write_text("EMBED_BACKEND=sentence_tf\nCHAT_MODEL=old\n", encoding="utf-8")

    save_model_choice(env, NONE)

    text = env.read_text(encoding="utf-8")
    assert "EMBED_BACKEND=sentence_tf" in text
    assert "CHAT_MODEL=NONE" in text
    assert "UTILITY_MODEL=NONE" in text


def test_saving_replaces_the_live_line_not_a_commented_example_above_it(tmp_path):
    """dotenv reads the last value, so writing into `# KEY=` above a live
    `KEY=old` left the old value in force and the choice silently ignored."""
    from dotenv import dotenv_values

    from yurios.models import update_env

    env = tmp_path / ".env"
    env.write_text("# LMSTUDIO_API_KEY=\n# OLLAMA_BASE_URL=\nLMSTUDIO_API_KEY=old\n",
                   encoding="utf-8")

    update_env(env, {"LMSTUDIO_API_KEY": "new", "OLLAMA_BASE_URL": "http://o:11434"})

    lines = env.read_text(encoding="utf-8").splitlines()
    assert lines[:3] == ["# LMSTUDIO_API_KEY=", "OLLAMA_BASE_URL=http://o:11434",
                         "LMSTUDIO_API_KEY=new"]
    assert dotenv_values(env)["LMSTUDIO_API_KEY"] == "new"


def test_gguf_recommendation_is_valid_without_contacting_a_remote_server():
    cfg = Config(_env_file=None)
    model = yuricore_choices(None)[0]["id"]

    check = validate_model(cfg, model)

    assert model.startswith("gguf/")
    assert check.ok and "download" in check.detail.lower()


def test_a_model_choice_leaves_the_offload_to_the_file():
    """The table this replaced (16 GB → 20 layers, written for a 14B) put 13
    of YuriCore's 32 layers on the CPU of a 16 GB card it fits on whole. A
    choice now writes `auto`, sized at load from the file (gguf_fit.py)."""
    assert gguf_connection_defaults() == {
        "GGUF_CONTEXT_LENGTH": "32768",
        "GGUF_N_GPU_LAYERS": "auto",
        "GGUF_FLASH_ATTN": "true",
    }


def _scratch_env(monkeypatch, env):
    """Point every route that reads or writes `.env` at a scratch one. The
    panel reads the house as saved (`settings._as_saved`), so patching only the
    writer would let the developer's own keys and addresses into the test."""
    from yurios.desktop.routes import settings
    from yurios.world.routes import onboarding

    monkeypatch.setattr(onboarding, "ENV_PATH", env)
    monkeypatch.setattr(settings, "ENV_PATH", env)


def _first_run_client(cfg, tmp_path, monkeypatch, env_text="EMBED_BACKEND=sentence_tf\n"):
    from starlette.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app

    env = tmp_path / ".env"
    env.write_text(env_text, encoding="utf-8")
    _scratch_env(monkeypatch, env)
    app = create_app(cfg, brain=FakeBrain())
    app.state.rt.model_configured = False
    client = TestClient(app, base_url="http://127.0.0.1:8768", client=("127.0.0.1", 5555))
    return client, env


def test_provider_connection_keeps_what_it_is_not_given():
    cfg = Config(_env_file=None, lmstudio_api_key="kept")

    connection, used = provider_connection(cfg, "lmstudio")

    assert connection == {"LMSTUDIO_BASE_URL": cfg.lmstudio_base_url,
                          "LMSTUDIO_API_KEY": "kept"}
    assert used.lmstudio_api_key == "kept" and cfg is not used


def test_provider_connection_takes_a_typed_address_and_key():
    cfg = Config(_env_file=None)

    connection, used = provider_connection(cfg, "openai_compatible",
                                           base_url="http://gw:4000/v1", api_key="k")

    assert connection == {"OPENAI_COMPATIBLE_BASE_URL": "http://gw:4000/v1",
                          "OPENAI_COMPATIBLE_API_KEY": "k"}
    assert used.openai_compatible_base_url == "http://gw:4000/v1"
    assert provider_model("openai_compatible", "m") == "openai_compatible/m"


def test_provider_connection_refuses_a_gateway_with_no_address():
    with pytest.raises(ValueError, match="OPENAI_COMPATIBLE_BASE_URL"):
        provider_connection(Config(_env_file=None, openai_compatible_base_url=""),
                            "openai_compatible")


def test_first_run_panel_lists_every_way_to_connect_and_no_secret(cfg, tmp_path, monkeypatch):
    client, _ = _first_run_client(cfg, tmp_path, monkeypatch,
                                  "OPENROUTER_API_KEY=sk-secret\n")
    with client:
        shown = client.get("/api/onboarding").json()

    ids = [row["id"] for row in shown["providers"]]
    assert ids == ["gguf", "lmstudio", "ollama", "openrouter", "openai_compatible", "custom"]
    openrouter = next(row for row in shown["providers"] if row["id"] == "openrouter")
    assert openrouter["key_saved"] is True
    assert "sk-secret" not in str(shown)


def test_first_run_saves_a_hosted_model_with_the_key_typed_beside_it(
        cfg, tmp_path, monkeypatch):
    """OpenRouter refuses its check without a key, so a panel that could not
    take one could never connect her to it — the terminal was the only way."""
    from yurios.world.routes import onboarding

    seen = {}

    def check(cfg, model):
        seen["key"], seen["model"] = cfg.openrouter_api_key, model
        return ModelCheck(True, "reachable; API key authenticated")

    monkeypatch.setattr(onboarding, "validate_model", check)
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    with client:
        saved = client.post("/api/onboarding", json={
            "provider": "openrouter", "model": "vendor/model", "api_key": "sk-new"}).json()

    assert seen == {"key": "sk-new", "model": "openrouter/vendor/model"}
    assert saved["ok"] and saved["state"] == "ready"
    assert saved["model"] == "openrouter/vendor/model"
    text = env.read_text(encoding="utf-8")
    assert "CHAT_MODEL=openrouter/vendor/model" in text
    assert "OPENROUTER_API_KEY=sk-new" in text


def test_first_run_keeps_a_saved_key_when_the_field_is_left_blank(
        cfg, tmp_path, monkeypatch):
    from yurios.world.routes import onboarding

    seen = {}
    monkeypatch.setattr(onboarding, "validate_model", lambda cfg, model: (
        seen.setdefault("key", cfg.lmstudio_api_key), ModelCheck(True, "listed"))[1])
    client, env = _first_run_client(
        cfg, tmp_path, monkeypatch,
        "LMSTUDIO_BASE_URL=http://lms:1234/v1\nLMSTUDIO_API_KEY=saved-earlier\n")
    with client:
        client.post("/api/onboarding", json={
            "provider": "lmstudio", "model": "qwen3", "base_url": "http://lms:1234/v1",
            "api_key": ""})

    assert seen["key"] == "saved-earlier"
    text = env.read_text(encoding="utf-8")
    assert "CHAT_MODEL=lm_studio/qwen3" in text
    assert "LMSTUDIO_BASE_URL=http://lms:1234/v1" in text


def test_first_run_drops_saved_key_when_base_url_origin_changes_and_validates_url(
        cfg, tmp_path, monkeypatch):
    """HIGH-09: changing base_url without supplying api_key must never send a
    saved key to the new origin, and malformed/credentialed URLs are refused."""
    from yurios.world.routes import onboarding

    seen = {}
    monkeypatch.setattr(onboarding, "validate_model", lambda cfg, model: (
        seen.setdefault("key", cfg.lmstudio_api_key), ModelCheck(True, "listed"))[1])
    client, _env = _first_run_client(
        cfg, tmp_path, monkeypatch,
        "LMSTUDIO_BASE_URL=http://lms:1234/v1\nLMSTUDIO_API_KEY=saved-earlier\n")
    with client:
        # Different origin -> saved key is cleared before probing.
        ok = client.post("/api/onboarding", json={
            "provider": "lmstudio", "model": "qwen3",
            "base_url": "http://attacker.example:1234/v1", "api_key": ""})
        assert ok.status_code == 200
        assert seen["key"] == ""

        # Non-HTTP(S) / credentialed / whitespace URLs are rejected.
        for bad_url in (
            "file:///etc/passwd",
            "http://user:pass@lms:1234/v1",
            "http://lms:1234/v1?x=1",
            "http://lms:1234/v1 bad",
        ):
            bad = client.post("/api/onboarding/models", json={
                "provider": "lmstudio", "base_url": bad_url})
            assert bad.status_code == 200
            assert bad.json()["models"] == [] and bad.json()["error"]


def test_first_run_refuses_what_the_server_does_not_serve(cfg, tmp_path, monkeypatch):
    from yurios.world.routes import onboarding

    monkeypatch.setattr(onboarding, "validate_model", lambda cfg, model: ModelCheck(
        False, "reachable, but selected model qwen9 is absent"))
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    with client:
        answer = client.post("/api/onboarding", json={"provider": "ollama", "model": "qwen9"})

    assert answer.status_code == 400 and "absent" in answer.json()["detail"]
    assert "CHAT_MODEL" not in env.read_text(encoding="utf-8")


def test_first_run_turns_a_hugging_face_repo_into_a_gguf_route(cfg, tmp_path, monkeypatch):
    from yurios.world.routes import onboarding

    monkeypatch.setattr(onboarding, "gguf_connection_defaults", lambda: {})
    monkeypatch.setattr(onboarding, "download_gguf", lambda cfg, model: tmp_path / "m.gguf")
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    with client:
        saved = client.post("/api/onboarding", json={
            "provider": "gguf", "model": "someone/Some-GGUF"}).json()

    assert saved["model"] == "gguf/someone/Some-GGUF"
    assert "CHAT_MODEL=gguf/someone/Some-GGUF" in env.read_text(encoding="utf-8")


def test_first_run_lists_a_server_with_the_address_typed_and_saves_nothing(
        cfg, tmp_path, monkeypatch):
    from yurios.world.routes import onboarding

    asked = {}

    async def listing(cfg, provider):
        asked["url"], asked["provider"] = cfg.ollama_base_url, provider
        return {"models": ["qwen3:latest"]}

    monkeypatch.setattr(onboarding, "provider_models", listing)
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    with client:
        listed = client.post("/api/onboarding/models", json={
            "provider": "ollama", "base_url": "http://box:11434"}).json()

    assert listed == {"models": ["qwen3:latest"]}
    assert asked == {"url": "http://box:11434", "provider": "ollama"}
    assert env.read_text(encoding="utf-8") == "EMBED_BACKEND=sentence_tf\n"


def test_first_run_endpoint_exposes_recommendation_and_saves_none(cfg, tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app

    from yurios.world.routes import onboarding

    env = tmp_path / ".env"
    env.write_text("EMBED_BACKEND=sentence_tf\n", encoding="utf-8")
    _scratch_env(monkeypatch, env)
    card = GPU("RTX 5070 Ti", 16303 << 20, 15000 << 20)
    monkeypatch.setattr(onboarding, "_card", lambda: card)
    app = create_app(cfg, brain=FakeBrain())
    # The injected test brain is operational, but this endpoint test represents
    # the normal fresh server, which has no configured model.
    app.state.rt.model_configured = False

    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5555)) as client:
        shown = client.get("/api/onboarding").json()
        with monkeypatch.context() as slow:
            slow.setattr(onboarding.llama_build, "trouble",
                         lambda card: onboarding.llama_build.CHECKING)
            waiting = client.get("/api/onboarding").json()
        saved = client.post("/api/onboarding", json={"model": "NONE"}).json()

    assert not shown["configured"]
    # YuriCore, sized to the card: both quants, Q8_0 first on a 16 GB card
    assert shown["recommendations"] == yuricore_choices(card)
    # still trying the card: nothing promised yet, and the panel is told to ask again
    assert shown["checking"] is False and waiting["checking"] is True
    assert waiting["recommendations"][0]["quant"] == "Q4_K_M"
    assert [r["quant"] for r in shown["recommendations"]] == ["Q8_0", "Q4_K_M"]
    assert shown["gpu"] == {"name": "RTX 5070 Ti", "total_gb": 15.9}
    assert saved["ok"] and saved["restart_required"]
    assert "CHAT_MODEL=NONE" in env.read_text(encoding="utf-8")


def test_first_run_endpoint_saves_the_same_gguf_profile_the_cli_does(
        cfg, tmp_path, monkeypatch):
    """A GGUF id says nothing about the card it runs on, so the browser panel
    has to write the offload profile too. Without it the same model chosen in
    the browser ran on the CPU at the fallback window while the terminal's
    choice got the GPU — a divergence whose only symptom is "she is slow"."""
    from starlette.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app
    from yurios.world.routes import onboarding

    env = tmp_path / ".env"
    env.write_text("EMBED_BACKEND=sentence_tf\n", encoding="utf-8")
    _scratch_env(monkeypatch, env)
    monkeypatch.setattr(onboarding, "gguf_connection_defaults", lambda: {
        "GGUF_CONTEXT_LENGTH": "32768", "GGUF_N_GPU_LAYERS": "20",
        "GGUF_FLASH_ATTN": "true"})
    monkeypatch.setattr(onboarding, "download_gguf",
                        lambda cfg, model: tmp_path / "model.gguf")
    app = create_app(cfg, brain=FakeBrain())
    app.state.rt.model_configured = False

    model = f"gguf/{DEFAULT_HUGGINGFACE_MODEL}"
    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5555)) as client:
        assert client.post("/api/onboarding", json={"model": model}).json()["ok"]

    saved = env.read_text(encoding="utf-8")
    assert f"CHAT_MODEL={model}" in saved
    assert "GGUF_CONTEXT_LENGTH=32768" in saved
    assert "GGUF_N_GPU_LAYERS=20" in saved
    assert "GGUF_FLASH_ATTN=true" in saved


def test_first_run_endpoint_writes_no_gguf_profile_for_a_hosted_model(
        cfg, tmp_path, monkeypatch):
    from starlette.testclient import TestClient

    from yurios.desktop.voice.backends.fakes import FakeBrain
    from yurios.world.main import create_app
    from yurios.world.routes import onboarding

    env = tmp_path / ".env"
    env.write_text("EMBED_BACKEND=sentence_tf\n", encoding="utf-8")
    _scratch_env(monkeypatch, env)
    monkeypatch.setattr(onboarding, "validate_model",
                        lambda cfg, model: ModelCheck(True, "connection verified"))
    app = create_app(cfg, brain=FakeBrain())
    app.state.rt.model_configured = False

    with TestClient(app, base_url="http://127.0.0.1:8768",
                    client=("127.0.0.1", 5555)) as client:
        client.post("/api/onboarding", json={"model": "ollama/qwen3"})

    assert "GGUF_N_GPU_LAYERS" not in env.read_text(encoding="utf-8")


def test_installer_exposes_the_cli_without_activating_the_venv():
    from pathlib import Path

    installer = (Path(__file__).resolve().parent.parent / "install.sh").read_text()

    assert "install_launcher() {" in installer
    assert '"$HOME/.local/bin/yurios" start </dev/null' in installer
    assert ("cat <<'EOF'\n\nYuriOS is running as a background daemon. "
            "Open the dashboard from the tray.") in installer
    assert "yurios pair --url http://localhost:8768" in installer
    assert "source ${VENV_DIR#$ROOT_DIR}/bin/activate" not in installer


def _run_install_launcher(tmp_path, launch_path):
    """Run install.sh's own install_launcher in bash against a sandbox HOME."""
    import os
    import subprocess
    from pathlib import Path

    installer = (Path(__file__).resolve().parent.parent / "install.sh").read_text()
    start = installer.index("install_launcher() {")
    body = installer[start:installer.index("\n}\n", start) + 3]
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    venv = tmp_path / ".venv"
    (venv / "bin").mkdir(parents=True)
    (venv / "bin" / "yurios").write_text("#!/bin/sh\n", encoding="utf-8")
    script = ("set -Eeuo pipefail\nlog() { echo \"$*\"; }\n"
              "fail() { echo \"$*\" >&2; exit 1; }\n" + body + "install_launcher\n")
    env = {**os.environ, "HOME": str(home), "SHELL": "/bin/zsh",
           "VENV_DIR": str(venv), "LAUNCH_PATH": launch_path.format(home=home)}
    run = subprocess.run(["bash", "-c", script], env=env,
                         capture_output=True, text=True, check=True)
    return home, venv, run.stdout


def test_the_launcher_works_in_the_terminal_that_ran_the_installer(tmp_path):
    """That terminal's PATH was fixed before ~/.local/bin existed, and the
    installer can't change it — so the launcher also goes into a directory it
    already searches, and `yurios` works the moment the installer returns."""
    home, venv, out = _run_install_launcher(tmp_path, "{home}/bin:/usr/bin:/bin")

    target = venv / "bin" / "yurios"
    assert (home / ".local" / "bin" / "yurios").resolve() == target
    assert (home / "bin" / "yurios").resolve() == target
    assert 'export PATH="$HOME/.local/bin:$PATH"' in (home / ".zshrc").read_text()
    assert "this terminal can run it now" in out


def test_the_launcher_touches_nothing_else_when_the_path_already_has_it(tmp_path):
    home, _, _ = _run_install_launcher(tmp_path, "{home}/.local/bin:{home}/bin:/usr/bin")

    assert (home / ".local" / "bin" / "yurios").is_symlink()
    assert not (home / "bin" / "yurios").exists()
    assert not (home / ".zshrc").exists()


def test_doctor_runs_through_the_yurios_command(monkeypatch):
    from yurios import cli, doctor

    monkeypatch.setattr(doctor, "main", lambda: 1)

    assert cli.main(["doctor"]) == 1


def test_configure_ollama_saves_model_and_endpoint(tmp_path, monkeypatch):
    from argparse import Namespace

    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "validate_model", lambda cfg, model: (
        ModelCheck(cfg.ollama_base_url == "http://ollama:11434" and model == "ollama/qwen3",
                   "connection verified")))
    args = Namespace(model="qwen3", provider="ollama", base_url="http://ollama:11434",
                     api_key=None)

    assert cli.command_configure(args) == 0
    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CHAT_MODEL=ollama/qwen3" in saved
    assert "UTILITY_MODEL=ollama/qwen3" in saved
    assert "OLLAMA_BASE_URL=http://ollama:11434" in saved


def test_configure_openrouter_saves_the_prompted_key(tmp_path, monkeypatch):
    from argparse import Namespace

    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "validate_model", lambda cfg, model: (
        ModelCheck(cfg.openrouter_api_key == "secret" and model == "openrouter/vendor/model",
                   "connection verified")))
    args = Namespace(model="vendor/model", provider="openrouter", base_url=None,
                     api_key="secret")

    assert cli.command_configure(args) == 0
    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CHAT_MODEL=openrouter/vendor/model" in saved
    assert "OPENROUTER_API_KEY=secret" in saved


def test_configure_lmstudio_checks_and_saves_its_key(tmp_path, monkeypatch):
    """A server with Require API key on refuses the check without it, so the key
    has to be in hand before the model is validated — and is saved beside the url."""
    from argparse import Namespace

    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "validate_model", lambda cfg, model: (
        ModelCheck(cfg.lmstudio_api_key == "lms-key", "connection verified")))
    args = Namespace(model="qwen3.8-27b", provider="lmstudio",
                     base_url="http://lms:1234/v1", api_key="lms-key")

    assert cli.command_configure(args) == 0
    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CHAT_MODEL=lm_studio/qwen3.8-27b" in saved
    assert "LMSTUDIO_BASE_URL=http://lms:1234/v1" in saved
    assert "LMSTUDIO_API_KEY=lms-key" in saved
    assert "OPENROUTER_API_KEY=lms-key" not in saved


def test_configure_a_gateway_saves_its_own_url_and_key(tmp_path, monkeypatch):
    from argparse import Namespace

    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "validate_model", lambda cfg, model: (
        ModelCheck(cfg.openai_compatible_api_key == "gw-key", "connection verified")))
    args = Namespace(model="venice-uncensored", provider="openai_compatible",
                     base_url="https://gw.example/v1", api_key="gw-key")

    assert cli.command_configure(args) == 0
    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CHAT_MODEL=openai_compatible/venice-uncensored" in saved
    assert "OPENAI_COMPATIBLE_BASE_URL=https://gw.example/v1" in saved
    assert "OPENAI_COMPATIBLE_API_KEY=gw-key" in saved
    assert "LMSTUDIO" not in saved and "OPENROUTER_API_KEY=gw-key" not in saved


def test_configure_openrouter_selfies_prompts_for_and_saves_its_key(tmp_path, monkeypatch):
    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    prompts = []
    monkeypatch.setattr(cli.getpass, "getpass",
                        lambda prompt: prompts.append(prompt) or "secret")

    assert cli.main(["configure", "--selfie-backend", "openrouter", "--selfie-model",
                     "bytedance-seed/seedream-4.5"]) == 0

    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert prompts == ["OpenRouter API key (Enter to keep configured key): "]
    assert "SELFIE_BACKEND=openrouter" in saved
    assert "SELFIE_MODEL=bytedance-seed/seedream-4.5" in saved
    assert "OPENROUTER_API_KEY=secret" in saved


def test_configure_diffusers_selfies_saves_an_existing_checkpoint(tmp_path, monkeypatch):
    from yurios import cli

    checkpoint = tmp_path / "oneObsession3D_v10Illustrious.safetensors"
    checkpoint.write_bytes(b"checkpoint header")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)

    assert cli.main(["configure", "--selfie-backend", "diffusers", "--selfie-local-model",
                     str(checkpoint)]) == 0

    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "SELFIE_BACKEND=diffusers" in saved
    assert f"SELFIE_LOCAL_MODEL={checkpoint}" in saved


def test_interactive_configure_selects_the_chat_model_then_selfie_route(tmp_path, monkeypatch):
    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    answers = iter(("n", "2", "bytedance-seed/seedream-4.5"))
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(cli.getpass, "getpass", lambda prompt: "secret")

    assert cli.main(["configure"]) == 0

    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CHAT_MODEL=NONE" in saved
    assert "UTILITY_MODEL=NONE" in saved
    assert "SELFIE_BACKEND=openrouter" in saved
    assert "SELFIE_MODEL=bytedance-seed/seedream-4.5" in saved


def test_configure_waits_for_the_card_since_it_asks_only_once(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli
    from yurios.app.providers import gguf_fit, llama_build

    waits = []

    def trouble(card, *, wait=llama_build.TROUBLE_WAIT_S):
        waits.append(wait)
        return llama_build.CHECKING if len(waits) == 1 else ""

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "")
    monkeypatch.setattr(gguf_fit, "gpu", lambda: GPU("RTX 4090", 24 << 30, 0))
    monkeypatch.setattr(llama_build, "trouble", trouble)
    monkeypatch.setattr(cli, "download_gguf", lambda cfg, model: tmp_path / "model.gguf")
    assert cli.command_configure(Namespace(model=None, provider=None, base_url=None,
                                           api_key=None)) == 0
    said = capsys.readouterr().out
    assert waits == [llama_build.TROUBLE_WAIT_S, llama_build.PROBE_TIMEOUT_S]
    assert "Checking whether YuriOS can use your RTX 4090" in said
    assert "1. YuriCore 9B · Q8_0" in said and "still checking" not in said


def test_configure_default_is_the_recommended_yuricore(tmp_path, monkeypatch, capsys):
    """Enter at the menu takes YuriCore, in the quant the card should run."""
    from argparse import Namespace

    from yurios import cli
    from yurios.app.providers import gguf_fit

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    monkeypatch.setattr("builtins.input", lambda prompt: "" if "Selection" in prompt else "")
    monkeypatch.setattr(gguf_fit, "gpu", lambda: GPU("RTX 4060", 8188 << 20, 0))
    monkeypatch.setattr(cli, "gguf_connection_defaults", lambda: {
        "GGUF_CONTEXT_LENGTH": "32768", "GGUF_N_GPU_LAYERS": "20",
        "GGUF_FLASH_ATTN": "true"})
    downloaded = []
    monkeypatch.setattr(cli, "download_gguf", lambda cfg, model: downloaded.append(model) or tmp_path / "model.gguf")
    args = Namespace(model=None, provider=None, base_url=None, api_key=None)

    assert cli.command_configure(args) == 0

    model = "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"      # an 8 GB card: Q4_K_M fits, Q8_0 not
    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert f"CHAT_MODEL={model}" in saved and f"UTILITY_MODEL={model}" in saved
    assert "GGUF_CONTEXT_LENGTH=32768" in saved
    assert "GGUF_N_GPU_LAYERS=20" in saved
    assert "GGUF_FLASH_ATTN=true" in saved
    assert "SELFIE_BACKEND=off" in saved
    assert downloaded == [model]
    menu = capsys.readouterr().out
    assert "1. YuriCore 9B · Q4_K_M" in menu and "← recommended" in menu
    assert "2. YuriCore 9B · Q8_0" in menu and "h. Another Hugging Face GGUF model" in menu


def test_configure_huggingface_custom_id_uses_direct_gguf_route(tmp_path, monkeypatch):
    from argparse import Namespace

    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True)
    answers = iter(("h", "owner/custom-model", ""))
    monkeypatch.setattr("builtins.input", lambda prompt: next(answers))
    monkeypatch.setattr(cli, "gguf_connection_defaults", lambda: {
        "GGUF_CONTEXT_LENGTH": "32768", "GGUF_N_GPU_LAYERS": "20",
        "GGUF_FLASH_ATTN": "true"})
    monkeypatch.setattr(cli, "download_gguf", lambda cfg, model: tmp_path / "model.gguf")
    args = Namespace(model=None, provider=None, base_url=None, api_key=None)

    assert cli.command_configure(args) == 0

    saved = (tmp_path / ".env").read_text(encoding="utf-8")
    assert "CHAT_MODEL=gguf/owner/custom-model" in saved
    assert "SELFIE_BACKEND=off" in saved


def test_restart_stops_then_starts(monkeypatch):
    from argparse import Namespace

    from yurios import cli

    calls = []
    monkeypatch.setattr(cli, "command_stop", lambda args: calls.append("stop") or 0)
    monkeypatch.setattr(cli, "command_start", lambda args: calls.append("start") or 0)

    assert cli.command_restart(Namespace(foreground=False)) == 0
    assert calls == ["stop", "start"]


def test_start_waits_for_health_before_reporting_success(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    class Process:
        pid = 1234
        returncode = None

        def poll(self):
            return self.returncode

    proc = Process()
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: proc)
    seen = []
    monkeypatch.setattr(cli, "_wait_for_ready",
                        lambda cfg, *, proc=None: seen.append(proc) or None)

    assert cli.command_start(Namespace(foreground=False)) == 0

    assert seen == [proc]
    assert "started and is ready" in capsys.readouterr().out


def test_start_terminates_daemon_when_health_check_times_out(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    class Process:
        pid = 1234
        returncode = None
        terminated = False

        def poll(self):
            return self.returncode

        def wait(self, timeout):
            raise cli.subprocess.TimeoutExpired("fake supervisor", timeout)

        def terminate(self):
            self.terminated = True

    proc = Process()
    # The fake PID may belong to a real process on the test machine.
    stops = []
    monkeypatch.setattr(cli.processes, "request_stop", stops.append)
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *args, **kwargs: proc)
    monkeypatch.setattr(cli, "_wait_for_ready", lambda cfg, *, proc=None: "timed out after 120 seconds")

    assert cli.command_start(Namespace(foreground=False)) == 1

    assert stops == [proc.pid]
    assert proc.terminated
    assert not (tmp_path / ".yurios" / "yurios.pid").exists()
    assert "failed to start: timed out after 120 seconds" in capsys.readouterr().err


def _nobody_home(url, **kwargs):
    """Nothing listening on the port — the only honest way to test the waiting,
    since the machine running the tests may well have a real YuriOS up."""
    raise httpx.ConnectError("connection refused")


def test_health_wait_gives_up_on_a_log_that_has_gone_silent(tmp_path, monkeypatch):
    """Silence is the failure, not elapsed time: a daemon writing nothing is one
    that isn't coming up."""
    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_START_QUIET_SECONDS", 0)
    monkeypatch.setattr(cli.httpx, "get", _nobody_home)

    failure = cli._wait_for_ready(Config(_env_file=None))

    assert "nothing written to the log" in failure


def test_health_wait_keeps_waiting_while_the_log_still_moves(tmp_path, monkeypatch,
                                                             capsys):
    """The bug this exists for: a start that gave up at a fixed 180s killed a boot
    that was three minutes in and still loading a 27B model. As long as she is
    saying something, the clock resets."""
    from yurios import cli

    log = tmp_path / ".yurios" / "yurios.log"
    log.parent.mkdir(parents=True)
    log.write_text("")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_START_QUIET_SECONDS", 0)   # every quiet poll is fatal
    monkeypatch.setattr(cli, "_POLL_INTERVAL_SECONDS", 0)

    attempts = []

    def health(url, **kwargs):
        attempts.append(url)
        if len(attempts) < 4:
            with log.open("a") as fh:
                fh.write(f"2026-01-01 world.boot INFO: boot: mind · language "
                         f"models… (pass {len(attempts)})\n")
            raise httpx.ConnectError("not up yet")
        return httpx.Response(200, json={"ok": True},
                              request=httpx.Request("GET", url))

    monkeypatch.setattr(cli.httpx, "get", health)

    assert cli._wait_for_ready(Config(_env_file=None)) is None
    assert len(attempts) == 4
    # and the wait says what she is doing rather than standing there mute
    assert "mind · language models" in capsys.readouterr().out


def test_patience_covers_the_slowest_thing_she_can_do_in_silence():
    """A cold LM Studio load is one POST that blocks for as long as it blocks —
    giving up sooner than its own timeout fails starts that were fine."""
    from yurios import cli

    quiet = Config(_env_file=None, chat_model="lm_studio/qwen/qwen3.8-27b",
                   lmstudio_load_timeout_s=600.0)
    assert cli._quiet_allowance(quiet) == 600.0
    # nothing local to wait on: the plain allowance, not a model loader's
    assert cli._quiet_allowance(Config(_env_file=None)) == cli._START_QUIET_SECONDS


def test_health_wait_stops_at_the_ceiling_even_while_the_log_moves(tmp_path,
                                                                   monkeypatch):
    """A supervisor restarting her in a loop writes forever without ever serving."""
    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_START_CEILING_SECONDS", 0)
    monkeypatch.setattr(cli.httpx, "get", _nobody_home)

    assert cli._wait_for_ready(Config(_env_file=None)) == "gave up after 0 minutes"


def test_a_server_that_answers_a_refusal_is_a_verdict_not_a_stage(tmp_path,
                                                                  monkeypatch):
    """The port opens only once every character has started or failed, so a 503
    means the boot is over and the news is bad — waiting out the silence after it
    would just report the same thing ten minutes later."""
    from yurios import cli

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.httpx, "get", lambda url, **kw: httpx.Response(
        503, json={"detail": "no active character"},
        request=httpx.Request("GET", url)))

    assert cli._wait_for_ready(Config(_env_file=None)) == \
        "she answered 503: no active character"


def test_log_prints_the_daemon_log(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    log = tmp_path / ".yurios" / "yurios.log"
    log.parent.mkdir()
    log.write_text("server started\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)

    assert cli.command_log(Namespace()) == 0
    assert capsys.readouterr().out == "server started\n"


def test_status_distinguishes_saved_model_from_active_daemon(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    (tmp_path / ".env").write_text("CHAT_MODEL=ollama/qwen3\n", encoding="utf-8")

    class Response:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "character": "Yuri", "model": "NONE", "model_configured": False,
                "utility_model": "ollama/qwen3", "voice": {
                    "ready": False, "loaded": False, "listeners": 0, "loads": 0,
                    "stt": "unloaded", "tts": "unloaded", "vad": "unloaded"},
                "tools": "mcp", "tool_count": 15, "web": "searxng",
                "selfies": "mock", "mind": "running", "activity": "idle",
                "channels": "telegram · @yuri_bot", "viewers": 2,
                "context": {"used": 1200, "limit": 8192, "limit_source": "env",
                            "reserve": 800, "exact": True, "pct": 14.6}}

    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli, "_read_pid", lambda path: 1234)
    monkeypatch.setattr(cli.httpx, "get", lambda *args, **kwargs: Response())

    assert cli.command_status(Namespace()) == 0

    output = capsys.readouterr().out
    assert "YuriOS status" in output
    assert "Model      NONE" in output
    assert "Configured ollama/qwen3 (restart required)" in output
    assert "Context    1,200 / 8,192 tokens (exact; 14.6%; env; 800 reserved)" in output
    assert "Voice      unloaded (0 listeners; 0 loads; STT unloaded; TTS unloaded; VAD unloaded)" in output
    assert "Tools      mcp (15 discovered)" in output
    assert "Mind       running (idle)" in output
    assert "Channels   telegram · @yuri_bot" in output
    assert "Viewers    2" in output


def test_status_reports_the_configured_runtime_when_the_daemon_is_stopped(
        tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    (tmp_path / ".env").write_text("CHAT_MODEL=ollama/qwen3\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)

    def unavailable(*args, **kwargs):
        raise cli.httpx.ConnectError("connection refused")

    monkeypatch.setattr(cli.httpx, "get", unavailable)

    assert cli.command_status(Namespace()) == 1

    output = capsys.readouterr().out
    assert "Daemon     stopped" in output
    assert "Address    http://127.0.0.1:8768" in output
    assert "Model      configured: ollama/qwen3" in output


def test_status_lists_all_characters_from_a_host(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    (tmp_path / ".env").write_text("CHAT_MODEL=ollama/qwen3\n", encoding="utf-8")

    class Response:
        def __init__(self, payload):
            self.payload = payload

        def raise_for_status(self):
            pass

        def json(self):
            return self.payload

    health = {"character": "Virelle", "model": "ollama/qwen3",
              "model_configured": True, "context": {"used": 10, "limit": 100,
                                                       "reserve": 20, "exact": True,
                                                       "pct": 10.0}}
    characters = {"primary": "virelle", "characters": [
        {"id": "virelle", "name": "Virelle", "runtime_state": "ready",
         "state": "dormant"},
        {"id": "yuri", "name": "Yuri", "runtime_state": "ready", "state": "idle"},
    ]}
    yuri_health = {"character": "Yuri", "model": "ollama/qwen3",
                   "model_configured": True, "mind": "running", "activity": "ENGAGED",
                   "context": {"used": 60, "limit": 100, "reserve": 20,
                               "exact": True, "pct": 60.0}}
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)

    def get(url, **kwargs):
        if url.endswith("/api/health"):
            return Response(health)
        if url.endswith("/api/characters"):
            return Response(characters)
        return Response(yuri_health)

    monkeypatch.setattr(cli.httpx, "get", get)

    assert cli.command_status(Namespace()) == 0

    output = capsys.readouterr().out
    assert "  Characters" in output
    assert "* Virelle [virelle]" in output
    assert "  Yuri [yuri]" in output
    assert "Context    10 / 100 tokens (exact; 10%; 20 reserved)" in output
    assert "Context    60 / 100 tokens (exact; 60%; 20 reserved)" in output
    assert "Mind       running (ENGAGED)" in output
    assert "Viewers    unknown\n\n      Yuri" in output


@pytest.mark.parametrize("broken", [False, True])
def test_uninstall_removes_only_the_global_launcher_and_venv(tmp_path, monkeypatch, capsys, broken):
    from argparse import Namespace

    from yurios import cli, storage

    venv = tmp_path / ".venv"
    target = venv / "bin" / "yurios"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher = tmp_path / "home" / ".local" / "bin" / "yurios"
    launcher.parent.mkdir(parents=True)
    launcher.symlink_to(target)
    preserved = tmp_path / ".env"
    preserved.write_text("CHAT_MODEL=NONE\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys, "prefix", str(venv))
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    monkeypatch.setattr(cli, "_wait_for_shutdown", lambda cfg: True)
    exec_calls = []
    monkeypatch.setattr(cli.os, "execv", lambda path, args: exec_calls.append((path, args)))
    if broken:
        def missing_dependency(root):
            raise ImportError("damaged optional package")
        monkeypatch.setattr(storage, "retained", missing_dependency)

    assert cli.command_uninstall(Namespace(yes=True)) == 0

    assert not launcher.exists()
    assert venv.exists()
    assert exec_calls == [("/bin/rm", ["rm", "-rf", str(venv)])]
    assert preserved.read_text(encoding="utf-8") == "CHAT_MODEL=NONE\n"
    output = capsys.readouterr().out
    assert "were preserved" in output and str(tmp_path) in output
    assert ("Storage estimate unavailable" in output) == broken


def test_uninstall_also_removes_the_link_that_made_yurios_work_at_once(
        tmp_path, monkeypatch):
    """install.sh links the launcher into a dir the installing shell already
    searched (Homebrew's bin, say); uninstall takes that link too — and only a
    link to this venv, never another checkout's."""
    from argparse import Namespace

    from yurios import cli

    venv = tmp_path / ".venv"
    target = venv / "bin" / "yurios"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    brew_bin, other_bin = tmp_path / "brew-bin", tmp_path / "other-bin"
    brew_bin.mkdir()
    other_bin.mkdir()
    ours = brew_bin / "yurios"
    ours.symlink_to(target)
    theirs = other_bin / "yurios"
    theirs.symlink_to(tmp_path / "elsewhere" / "yurios")
    monkeypatch.setattr(cli, "_EXTRA_LAUNCHER_DIRS", (str(brew_bin), str(other_bin)))
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys, "prefix", str(venv))
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    monkeypatch.setattr(cli, "_wait_for_shutdown", lambda cfg: True)
    monkeypatch.setattr(cli.os, "execv", lambda path, args: None)

    assert cli.command_uninstall(Namespace(yes=True)) == 0

    assert not ours.is_symlink()
    assert theirs.is_symlink()


def test_uninstall_refuses_to_remove_files_until_the_server_is_down(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    venv = tmp_path / ".venv"
    target = venv / "bin" / "yurios"
    target.parent.mkdir(parents=True)
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    launcher = tmp_path / "home" / ".local" / "bin" / "yurios"
    launcher.parent.mkdir(parents=True)
    launcher.symlink_to(target)
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys, "prefix", str(venv))
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path / "home")
    monkeypatch.setattr(cli, "command_stop", lambda args: 0)
    monkeypatch.setattr(cli, "_wait_for_shutdown", lambda cfg: False)

    assert cli.command_uninstall(Namespace(yes=True)) == 1

    assert launcher.exists()
    assert venv.exists()
    assert "still serving requests" in capsys.readouterr().err


def test_uninstall_refuses_to_remove_another_global_command(tmp_path, monkeypatch, capsys):
    from argparse import Namespace

    from yurios import cli

    venv = tmp_path / ".venv"
    (venv / "bin").mkdir(parents=True)
    launcher = tmp_path / "home" / ".local" / "bin" / "yurios"
    launcher.parent.mkdir(parents=True)
    launcher.write_text("another program\n", encoding="utf-8")
    monkeypatch.setattr(cli, "_root", lambda: tmp_path)
    monkeypatch.setattr(cli.sys, "prefix", str(venv))
    monkeypatch.setattr(cli.Path, "home", lambda: tmp_path / "home")

    assert cli.command_uninstall(Namespace(yes=True)) == 1

    assert launcher.exists()
    assert venv.exists()
    assert "Refusing to remove" in capsys.readouterr().err


# ---- the connection probe (SPEC §2.4): doctor --probe-model and configure ----

def test_model_probe_uses_selected_local_endpoint_and_key(cfg, monkeypatch):
    from yurios.models import probe_model

    seen = []

    def answer(request):
        seen.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "gemma-4"}]})
        return httpx.Response(200, json={"models": [{"name": "qwen3"}]})

    client = httpx.Client
    timeouts = []
    monkeypatch.setattr(httpx, "Client", lambda **kw: (
        timeouts.append(kw["timeout"]) or
        client(transport=httpx.MockTransport(answer), **kw)))
    # each local server with its own key: LM Studio's pairs with its url
    # alone (SPEC §2.4), Ollama's arrives with a connection profile
    local = cfg.model_copy(update={"lmstudio_base_url": "http://gpu:1234/v1",
                                   "lmstudio_api_key": "lms-key",
                                   "ollama_base_url": "http://ollama:11434",
                                   "connection_api_key": "private-key"})

    assert probe_model(local, "lm_studio/gemma-4").ok is True
    assert probe_model(local, "ollama/qwen3").ok is True
    assert [str(request.url) for request in seen] == [
        "http://gpu:1234/v1/models", "http://ollama:11434/api/tags"]
    assert [request.headers["Authorization"] for request in seen] == [
        "Bearer lms-key", "Bearer private-key"]
    assert timeouts == [3.0, 3.0]


def test_a_gateway_probe_lists_models_on_its_own_url_with_its_own_key(cfg, monkeypatch):
    from yurios.models import probe_model

    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "venice-uncensored"}]})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(answer), **kw))
    gateway = cfg.model_copy(update={"openai_compatible_base_url": "https://gw.example/v1/",
                                     "openai_compatible_api_key": "gw-key",
                                     "lmstudio_api_key": "lms-key"})

    assert probe_model(gateway, "openai_compatible/venice-uncensored").ok is True
    assert probe_model(gateway, "openai_compatible/absent").ok is False
    assert [str(request.url) for request in seen] == ["https://gw.example/v1/models"] * 2
    assert {request.headers["Authorization"] for request in seen} == {"Bearer gw-key"}

    unset = cfg.model_copy(update={"openai_compatible_base_url": ""})
    probe = probe_model(unset, "openai_compatible/venice-uncensored")
    assert probe.ok is False and "OPENAI_COMPATIBLE_BASE_URL" in probe.detail


def test_model_probe_reports_missing_model_and_auth_rejection(cfg, monkeypatch):
    from yurios.models import probe_model

    requests = []

    def answer(request):
        requests.append(request)
        if request.url.path == "/v1/models":
            return httpx.Response(200, json={"data": []})
        return httpx.Response(401, text="secret-token should not appear")

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(answer), **kw))
    local = cfg.model_copy(update={"chat_model": "lm_studio/gemma-4",
                                   "openrouter_api_key": "secret-token"})

    assert "selected model gemma-4 is absent" in probe_model(
        local, local.chat_model).detail
    denied = probe_model(local, "bare/model")
    assert denied.ok is False
    assert "authentication rejected" in denied.detail
    assert "secret-token" not in denied.detail
    assert str(requests[-1].url) == "https://openrouter.ai/api/v1/auth/key"
    assert requests[-1].headers["Authorization"] == "Bearer secret-token"


def test_unreachable_lm_studio_on_wsl_names_the_installer_bridge(cfg, monkeypatch):
    """A fresh WSL install has no model chosen, so the installer builds no bridge.
    `yurios configure` then refuses LM Studio at localhost. Without the hint,
    nothing tells the user how to get out of that."""
    from yurios.models import probe_model

    def refuse(request):
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(refuse), **kw))
    default = cfg.model_copy(update={"lmstudio_base_url": "http://localhost:1234/v1"})
    stale = cfg.model_copy(update={"lmstudio_base_url": "http://172.20.0.1:1235/v1"})
    elsewhere = cfg.model_copy(update={"lmstudio_base_url": "http://gpu-box:1234/v1"})

    monkeypatch.delenv("WSL_DISTRO_NAME", raising=False)
    assert "install.sh" not in probe_model(default, "lm_studio/gemma-4").detail

    monkeypatch.setenv("WSL_DISTRO_NAME", "Ubuntu")
    hinted = probe_model(default, "lm_studio/gemma-4")
    assert hinted.ok is False
    assert "./install.sh --lmstudio-bridge" in hinted.detail
    # A bridge whose gateway moved when Windows restarted is rebuilt the same way.
    assert "--lmstudio-bridge" in probe_model(stale, "lm_studio/gemma-4").detail
    # A server the user pointed at on purpose, or another route, gets no hint.
    assert "install.sh" not in probe_model(elsewhere, "lm_studio/gemma-4").detail
    assert "install.sh" not in probe_model(
        cfg.model_copy(update={"ollama_base_url": "http://localhost:11434"}),
        "ollama/qwen3").detail


def test_model_probe_handles_timeout_and_unprobeable_models(cfg, monkeypatch):
    from yurios.models import probe_model

    def time_out(request):
        raise httpx.ReadTimeout("secret-url")

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(time_out), **kw))
    timed_out = probe_model(cfg, "ollama/qwen3")
    assert timed_out.ok is False and timed_out.detail == "timed out after 3s"
    assert probe_model(cfg, "gguf/example/model").ok is None
    assert probe_model(cfg, "NONE").ok is None
    assert probe_model(cfg, "openai/gpt-5.2").ok is None


def test_ollama_probe_treats_an_untagged_name_as_latest(cfg, monkeypatch):
    """`/api/tags` always spells the tag; chat takes `ollama/qwen3` as `qwen3:latest`.
    Comparing the raw strings failed doctor for a model that answers fine."""
    from yurios.models import probe_model

    listed = {"models": [{"name": "qwen3:latest"}, {"name": "gemma4:12b"},
                         {"name": "registry.local:5000/team/tiny"}]}
    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, json=listed)),
        **kw))

    assert probe_model(cfg, "ollama/qwen3").ok is True
    assert probe_model(cfg, "ollama/qwen3:latest").ok is True
    assert probe_model(cfg, "ollama/gemma4:12b").ok is True
    assert probe_model(cfg, "ollama/registry.local:5000/team/tiny").ok is True
    missing = probe_model(cfg, "ollama/gemma4")
    assert missing.ok is False and "gemma4:latest is absent" in missing.detail


def test_configure_validates_with_the_same_probe_as_doctor(cfg, monkeypatch):
    """One probe, two callers: configure sends LM Studio's key the way chat
    and doctor do, accepts a route it cannot probe, and refuses an OpenRouter
    id with no key to check."""
    seen = []

    def answer(request):
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "gemma-4"}]})

    client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kw: client(
        transport=httpx.MockTransport(answer), **kw))
    keyed = cfg.model_copy(update={"lmstudio_api_key": "private-key",
                                   "openrouter_api_key": ""})

    check = validate_model(keyed, "lm_studio/gemma-4")
    assert check.ok
    assert seen[-1].headers["Authorization"] == "Bearer private-key"
    assert not validate_model(keyed, "lm_studio/absent").ok
    assert validate_model(keyed, "openai/gpt-5.2").ok
    no_key = validate_model(keyed, "vendor/model")
    assert not no_key.ok and "OPENROUTER_API_KEY" in no_key.detail


@pytest.mark.parametrize("typed, model", [
    ("owner/Some-GGUF", "gguf/owner/Some-GGUF"),
    ("gguf/owner/Some-GGUF:Q8_0", "gguf/owner/Some-GGUF:Q8_0"),
    ("https://huggingface.co/owner/Some-GGUF", "gguf/owner/Some-GGUF"),
    ("", ""),
])
def test_a_gguf_choice_is_the_repository_id_whatever_was_pasted(typed, model):
    from yurios.models import huggingface_gguf_model

    assert huggingface_gguf_model(typed) == model


def test_first_run_gguf_uses_shared_ensure_downloaded_with_progress(
        cfg, tmp_path, monkeypatch):
    from yurios.app.providers import gguf

    seen = {}

    def fake_ensure(model, _cfg, *, listener=None, warm=True):
        seen.update(model=model, warm=warm)
        fetch = gguf.Fetch(model, "Yuri-OS/YuriCore-9B-GGUF", "Q4_K_M")
        fetch.filename = "YuriCore-9B-Q4_K_M.gguf"
        fetch.total_bytes = 1000
        fetch.move(gguf.DOWNLOADING)
        fetch.progress(500)
        if listener is not None:
            fetch.listen(listener)
        return fetch

    monkeypatch.setattr(gguf, "ensure_downloaded", fake_ensure)
    client, _ = _first_run_client(cfg, tmp_path, monkeypatch)
    with client:
        saved = client.post("/api/onboarding", json={
            "provider": "gguf", "model": "Yuri-OS/YuriCore-9B-GGUF:Q4_K_M"}).json()

    assert saved["ok"] and saved["state"] == "downloading"
    assert "50%" in saved["detail"]
    assert seen == {"model": "gguf/Yuri-OS/YuriCore-9B-GGUF:Q4_K_M", "warm": False}


def test_first_run_follows_a_retry_without_resaving_the_connection(cfg, tmp_path, monkeypatch):
    from yurios.app.providers import gguf
    from yurios.world.routes import onboarding

    model = "gguf/owner/Model-GGUF:Q4_K_M"
    monkeypatch.setattr(gguf, "_fetches", {})
    monkeypatch.setattr(gguf, "downloaded", lambda *a: False)
    monkeypatch.setattr(onboarding, "gguf_connection_defaults", lambda: {})
    monkeypatch.setattr(onboarding, "_card", lambda: None)
    monkeypatch.setattr(onboarding, "validate_model", lambda *a: ModelCheck(True, "OK"))
    attempts = []
    finished = threading.Event()

    def worker(fetch, model, cfg):
        attempts.append(model)
        fetch.progress(500)
        if len(attempts) == 1:
            fetch.move(gguf.FAILED, error="Lost connection")
        else:
            fetch.move(gguf.READY)
        finished.set()

    monkeypatch.setattr(gguf, "_run_fetch", worker)
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    with client:
        assert client.post("/api/onboarding", json={"model": model}).json()["ok"]
        assert finished.wait(5)
        finished.clear()
        saved = env.read_bytes()
        failed = client.get("/api/onboarding").json()["download"]
        assert failed["state"] == "failed" and failed["done_bytes"] == 500
        assert failed["retryable"] and failed["retry_after"] > 0
        banner = client.get("/api/models/gguf/downloads").json()["downloads"]
        assert banner[0]["model"] == model and banner[0]["error"] == "Lost connection"
        url = "/api/models/gguf/download"
        assert client.post(url, json={"model": model}).json()["state"] == "failed"
        # Dismissing clears the banner and nothing else: the attempt stands.
        assert client.post(f"{url}/dismiss", json={"model": "gguf/not/failed"}).status_code == 404
        stale = client.post(f"{url}/dismiss", json={"model": model, "attempt_id": "previous"})
        assert stale.status_code == 409
        assert client.get("/api/models/gguf/downloads").json()["downloads"]
        notice = {"model": model, "attempt_id": failed["attempt_id"]}
        assert client.post(f"{url}/dismiss", json=notice).json() == {"ok": True}
        assert client.get("/api/models/gguf/downloads").json()["downloads"] == []
        assert client.get("/api/onboarding").json()["download"]["state"] == "failed"
        gguf.fetches()[0].finished -= gguf._RETRY_SECONDS
        assert client.post(url, json={"model": model}).status_code == 409
        assert client.post(url, json={"model": model, "attempt_id": "previous"}).status_code == 409
        assert client.post(url, json=notice).status_code == 200
        assert finished.wait(5)
        assert client.get("/api/onboarding").json()["download"]["state"] == "ready"
        assert client.get("/api/models/gguf/downloads").json()["downloads"] == []
        assert env.read_bytes() == saved and attempts == [model, model]


def test_first_run_stale_page_cannot_change_the_new_boot(cfg, tmp_path, monkeypatch):
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    client.app.state.house_boot_id = "current"
    before = env.read_bytes()
    with client:
        assert client.get("/api/onboarding").json()["boot_id"] == "current"
        refused = client.post("/api/onboarding", json={"model": "NONE"},
                              headers={"X-YuriOS-Boot-ID": "old"})
        assert refused.status_code == 412
        assert env.read_bytes() == before


def test_another_room_follows_the_same_setup_instead_of_overwriting_it(cfg, tmp_path, monkeypatch):
    from yurios.app.providers import gguf

    model = yuricore_choices(None)[0]["id"]
    fetch = gguf.Fetch(model, "Yuri-OS/YuriCore-9B-GGUF", "Q4_K_M")
    monkeypatch.setattr(gguf, "ensure_downloaded", lambda *a, **kw: fetch)
    first, env = _first_run_client(cfg, tmp_path, monkeypatch)
    second, _ = _first_run_client(cfg, tmp_path, monkeypatch)
    first.app.state.model_setup = second.app.state.model_setup = {}
    with first, second:
        assert first.post("/api/onboarding", json={"model": model}).status_code == 200
        saved = env.read_bytes()
        download = second.get("/api/onboarding").json()["download"]
        assert download["state"] == "downloading" and download["model"] == model
        assert second.post("/api/onboarding", json={"model": "NONE"}).status_code == 409
        assert env.read_bytes() == saved


def test_picker_and_history_identify_the_same_character_generation(cfg, tmp_path, monkeypatch):
    client, _ = _first_run_client(cfg.model_copy(update={"character_id": "first"}), tmp_path, monkeypatch)
    client.app.state.character_created_at = "2026-01-01T00:00:00+00:00"
    with client:
        state = client.get("/api/onboarding").json()
        assert state["character_id"] == "first"
        assert state["character_created_at"] == client.app.state.character_created_at
        assert client.get("/api/history").json()["character_created_at"] == state["character_created_at"]


def test_model_forms_recheck_free_space_before_saving(cfg, tmp_path, monkeypatch):
    from yurios.app.providers import gguf_room

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(gguf_room, "free_space", lambda path: (123, "private path"))
    cfg.gguf_cache_dir = str(tmp_path / "models")
    client, env = _first_run_client(cfg, tmp_path, monkeypatch)
    before = env.read_bytes()
    with client:
        for route, body in [("/api/onboarding", {"model": yuricore_choices(None)[0]["id"]}),
                            ("/api/models/yuricore", {"quant": "Q4_K_M"})]:
            space = client.get(route).json()["space"]
            assert space["free_bytes"] == 123 and "private path" not in str(space)
            refused = client.post(route, json=body)
            assert refused.status_code == 409 and "Free up" in refused.json()["detail"]
            assert env.read_bytes() == before
