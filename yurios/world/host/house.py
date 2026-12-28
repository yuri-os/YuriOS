"""The house itself, from House settings (SPEC §11.3).

Things the `.env` table cannot be, because they are not lines in it:

- **Open data folder.** Only a direct local request may ask the desktop to
  show the installation folder (SPEC §45.2). The caller never supplies a path.
- **Restart.** Everything in `.env` is read at boot, so a save is a promise
  about the next start — and the page that made it used to send you to a
  terminal to keep it. `POST /api/house/restart` ends this server with
  `daemon.RESTART_EXIT`, which the supervisor reads as "start me again" rather
  than as a crash. A server nobody supervises (`--foreground`, a bare
  `python -m yurios.world`, the desktop window) would simply stop, so it refuses
  and says what to do instead.
- **Her other people's hands.** `MCP_SERVERS` names a JSON file; the knob was
  editable and the file was not. The editor reads and writes that file through
  `tools.client.check_servers` — the same rules the loader applies at boot — and
  can spawn one server to list what it offers before you commit to it.
- **The house scene overlay.** `SELFIE_TEMPLATES_EXTRA` is the same story for
  her camera: a YAML of scenes merged over every character's library. Written
  verbatim after it parses, so the comments you put in it survive.
- **A support bundle.** `yurios doctor --bundle` without a terminal (SPEC §36.7):
  the same redacted zip, written to the same `.yurios/support/` folder and handed
  to the browser to save. Nothing is sent anywhere.

Owner-or-loopback, like the `.env` panel these sit beside: each one writes a
file the server will execute or read at boot, or ends the server outright.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import secrets
import zipfile
from pathlib import Path

from dotenv import dotenv_values
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse

from yurios import daemon, envfile, launcher, macsetup, paths, support, winsetup
from yurios.characters import selfiebook
from yurios.private_state import write_settings
from yurios.security import (is_direct_local, json_object, may_change_host_commands,
                             owner_or_loopback, require_json, sent)

from . import storage
from .hosting import CharacterHost, config_for_character

log = logging.getLogger("world.host")

#: How long after answering the restart request the server starts to shut
#: down — long enough for that answer to reach the browser that asked.
RESTART_DELAY_S = 0.4
#: A server that takes longer than this to list its tools is reported as stuck;
#: `uvx`/`npx` fetching a package on first run is the usual slow case.
MCP_TEST_TIMEOUT_S = 90.0
DEFAULT_MCP_FILE = "mcp-servers.json"
#: The bundles the browser writes are kept beside the terminal's, and only the
#: newest few of the page's own are kept: each is a fresh copy of the same facts.
SUPPORT_KEEP = 5
SUPPORT_PREVIEW_SECONDS = 600
_SUPPORT_NAME = re.compile(r"yurios-support-\d{8}-\d{6}\.zip", re.ASCII)
DEFAULT_OVERLAY_FILE = "data/selfie-extra.yaml"
_SECRET_ENV_RE = re.compile(r"(?:KEY|TOKEN|SECRET|PASSWORD|PASS|CREDENTIAL|AUTH)", re.IGNORECASE)
_MASKED_ENV = "__YURIOS_SECRET_MASKED__"


def _require_local(request: Request) -> None:
    if not owner_or_loopback(request):
        raise HTTPException(status_code=403, detail="owner authentication required")


def _require_host_commands(request: Request, cfg) -> None:
    _require_local(request)
    if not may_change_host_commands(request, cfg):
        raise HTTPException(403, envfile.host_command_refusal(cfg, "her MCP servers"))


def _mask_server_env(servers: dict) -> dict:
    masked: dict = {}
    for name, entry in servers.items():
        if not isinstance(entry, dict):
            masked[name] = entry
            continue
        env = entry.get("env")
        if isinstance(env, dict) and env:
            clean_env = {
                k: (_MASKED_ENV if (_SECRET_ENV_RE.search(str(k)) and v) else v)
                for k, v in env.items()
            }
            masked[name] = {**entry, "env": clean_env}
        else:
            masked[name] = dict(entry)
    return masked


#: Long, one word, letters and digits: more likely a key than a package name.
_KEYLIKE_ARG = re.compile(r"(?=[^\s]*\d)(?=[^\s]*[A-Za-z])[A-Za-z0-9_+=-]{20,}")
_HIDDEN = "<hidden>"
#: Where an address keeps a password or a key: before the `@`, and after the `?`.
_URL_SECRETS = re.compile(r"(?<=://)[^/\s]*(?=@)|(?<=\?)\S+")


def _look_only(servers: dict, clean) -> dict:
    """The servers for somebody who may see them and not change them (SPEC §11.3).

    They come over the network and save nothing back, so this hides more than
    the editor does: every `env` value, whatever its name, and any argument
    that is, follows or contains something secret."""
    shown: dict = {}
    for name, entry in servers.items():
        args, after_secret_flag = [], False
        for arg in entry.get("args") or []:
            text = str(arg)
            flag = text.startswith("-")
            if "://" in text:
                text = _URL_SECRETS.sub(_HIDDEN, text)
            hide = (after_secret_flag and not flag) or _KEYLIKE_ARG.fullmatch(text)
            if _SECRET_ENV_RE.search(text) and "=" in text:
                text = f"{text.split('=', 1)[0]}={_HIDDEN}"
            args.append(_HIDDEN if hide else clean(text))
            after_secret_flag = flag and "=" not in text and bool(_SECRET_ENV_RE.search(text))
        shown[name] = {**entry, "args": args, "env": dict.fromkeys(entry.get("env") or {}, _HIDDEN)}
    return shown


def _unmask_server_env(servers: dict, existing: dict) -> dict:
    restored: dict = {}
    for name, entry in servers.items():
        env = entry.get("env")
        if not isinstance(env, dict) or not env:
            restored[name] = entry
            continue
        prev_entry = existing.get(name) if isinstance(existing, dict) else None
        prev_env = prev_entry.get("env") if isinstance(prev_entry, dict) else None
        out_env: dict[str, str] = {}
        for k, v in env.items():
            if v == _MASKED_ENV:
                if isinstance(prev_env, dict) and k in prev_env:
                    out_env[k] = prev_env[k]
                else:
                    raise HTTPException(
                        422,
                        f"server {name!r}: environment variable {k!r} has no saved secret to keep",
                    )
            else:
                out_env[k] = v
        restored[name] = {**entry, "env": out_env}
    return restored


def _env_path() -> Path:
    # read through the settings route so a test pointing it at a scratch file
    # moves every house file with it
    from yurios.desktop.routes import settings as env_panel
    return env_panel.ENV_PATH


def _configured(key: str, running: str) -> str:
    """The path `.env` names for `key` now — what the next boot will read —
    falling back to what this process booted with."""
    try:
        stored = dotenv_values(_env_path()).get(key)
    except OSError:
        stored = None
    return str(stored if stored is not None else running or "").strip()


def _resolve(raw: str) -> Path:
    path = Path(raw).expanduser()
    return path if path.is_absolute() else _env_path().parent / path


def checkpoint_folder(base) -> Path:
    """Storage and the Checkpoints page must measure the same saved location."""
    raw = _configured("SELFIE_CHECKPOINT_DIR", getattr(base, "selfie_checkpoint_dir", ""))
    if raw:
        return _resolve(raw)
    model = _configured("SELFIE_LOCAL_MODEL", getattr(base, "selfie_local_model", ""))
    return _resolve(model).parent if model else _resolve("models/checkpoints")


def _resolve_house_file(raw: str, *, key: str, suffixes: tuple[str, ...]) -> Path:
    try:
        return envfile.validate_house_file_path(
            raw, root=_env_path().parent, key=key, suffixes=suffixes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _point_env_at(key: str, raw: str, base) -> None:
    """Name a file in `.env` the first time the editor creates one."""
    try:
        envfile.apply(base, {key: raw}, path=_env_path())
    except ValueError as exc:                     # pragma: no cover - a path always formats
        raise HTTPException(422, str(exc)) from exc


def register(app: FastAPI, host: CharacterHost, require) -> None:  # noqa: ARG001
    base = host.base
    # A new one every process: the page polls for a *different* answer to know
    # the restart it asked for actually happened, not just that the port is open.
    boot_id = host.boot_id
    root = daemon.install_root()
    folders = {"root": str(root), "data": str(root / base.data_dir)}
    windows = winsetup.install_dir()
    program = macsetup.app_bundle() or launcher.appimage() or windows or paths.PROGRAM_DIR
    installation = {
        "kind": ("Installed app" if paths.packaged() else
                 "Git checkout" if (paths.PROGRAM_DIR / ".git").exists() else "Source installation"),
        "version": launcher.version_text(),
        "program": str(program),
        "uninstall": ("Choose No when the Windows uninstaller asks to delete your data. "
                      "This keeps your settings, conversations and downloads." if windows else
                      "Uninstalling keeps your settings, conversations and downloads. "
                      "Remove unwanted models here first to save space."),
    }

    def restartable() -> bool:
        return (os.environ.get(daemon.SUPERVISED_ENV) == "1"
                and bool(getattr(app.state, "restartable", False)))

    @app.get("/api/house")
    async def house(request: Request):
        _require_local(request)
        managed = restartable()
        return {
            "boot_id": boot_id,
            "folders": folders if is_direct_local(request) else None,
            "installation": installation if is_direct_local(request) else None,
            "restartable": managed,
            "why_not": "" if managed else (
                "Close the YuriOS desktop window or press Ctrl+C in the terminal "
                "where you started YuriOS. Open it again to apply your changes."),
        }

    storage_lock = asyncio.Lock()

    def measure() -> dict:
        return storage.measure(root, base, checkpoint_folder(base))

    @app.get("/api/house/storage")
    async def storage_usage(request: Request):
        _require_local(request)
        if not is_direct_local(request):
            raise HTTPException(403, "Check storage on the computer running YuriOS.")
        if storage_lock.locked():
            raise HTTPException(409, "YuriOS is already checking storage. Try again shortly.")
        async with storage_lock:
            return JSONResponse(await asyncio.to_thread(measure), headers={"Cache-Control": "no-store"})

    def configurations() -> list:
        # Protect both sides of a pending restart and the overrides of offline
        # characters. A live room may still be using its previous choice.
        # No file is no saved choice, as at boot: a source install can run on
        # defaults and environment variables alone. One that can't be read is an
        # error, since it could name a model this page would offer to remove.
        try:
            with _env_path().open(encoding="utf-8") as stream:
                saved = dotenv_values(stream=stream)
        except FileNotFoundError:
            saved = {}
        changes: dict[str, object] = {k.lower(): v for k, v in saved.items() if v is not None and k in
                                      ("CHAT_MODEL", "UTILITY_MODEL", "GGUF_REPO", "GGUF_QUANT")}
        if "GGUF_FALLBACK" in saved:
            changes["gguf_fallback"] = str(saved["GGUF_FALLBACK"]).lower() in ("1", "true", "yes", "on")
        future = base.model_copy(update=changes)
        configs = [("House", base)]
        if any(getattr(base, k) != v for k, v in changes.items()):
            configs.append(("After restart", future))
        for record in host.registry:
            name = record.display.name or record.id
            configs.append((name, config_for_character(base, record, environ={})))
            configs.append((name, config_for_character(future, record, environ={})))
            runtime = host.runtime(record.id)
            if runtime and getattr(runtime, "cfg", None):
                configs.append((name, runtime.cfg))
        return configs

    def require_library(request: Request) -> None:
        _require_local(request)
        if not is_direct_local(request):
            raise HTTPException(403, "Manage downloads on the computer running YuriOS.")
        if request.query_params:
            raise HTTPException(400, "This action takes no query parameters.")

    @app.get("/api/house/models")
    async def model_files(request: Request):
        from yurios.app.providers import gguf_library

        require_library(request)
        try:
            report = await asyncio.to_thread(
                lambda: gguf_library.inventory(root, base, configurations()))
        except (OSError, ValueError, RuntimeError) as exc:
            raise HTTPException(409, "Could not check the model folder or saved settings.") from exc
        return JSONResponse({**report, "boot_id": boot_id}, headers={"Cache-Control": "no-store"})

    async def selection(request: Request, *keys: str) -> dict:
        require_library(request)
        require_json(request)
        body = await json_object(request)
        if (set(body) != {"boot_id", "id", *keys} or body["boot_id"] != boot_id
                or not all(isinstance(v, str) and v for v in body.values())):
            raise HTTPException(409, "Refresh the list and choose a model again.")
        return body

    @app.post("/api/house/models/reuse")
    async def reuse_model(request: Request):
        from yurios.desktop.routes.settings import reuse_choice

        choice = await selection(request, "model")
        await reuse_choice(request, base, choice["model"], choice["id"])
        return {"ok": True}

    @app.post("/api/house/models/remove")
    async def remove_model(request: Request):
        from yurios.app.providers import gguf_library

        choice = await selection(request)
        try:
            return await asyncio.to_thread(gguf_library.remove, root, base, choice["id"], configurations)
        except gguf_library.Changed as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(409, "Could not finish removal. Check folder permissions, "
                                     "wait for downloads to finish and refresh the list.") from exc

    def show_folder() -> bool:
        return root.is_dir() and launcher.open_url(str(root))

    @app.post("/api/house/open-data-folder")
    async def open_data_folder(request: Request):
        _require_local(request)
        if not is_direct_local(request):
            raise HTTPException(403, "Open this folder on the computer running YuriOS.")
        require_json(request)
        if await json_object(request) or request.query_params:
            raise HTTPException(400, "This action takes no arguments.")
        if not await asyncio.to_thread(show_folder):
            raise HTTPException(503, "No file manager could open the folder. Use the path shown.")
        return {"ok": True}

    def check_shutdown() -> None:
        if not restartable():
            raise HTTPException(409, "Close the YuriOS window or stop it in the terminal "
                                     "where you started it.")
        if getattr(app.state, "quit_requested", False) or getattr(app.state, "restart_requested", False):
            raise HTTPException(409, "YuriOS is already stopping.")

    @app.post("/api/house/quit")
    async def quit_house(request: Request):
        _require_local(request)
        if not is_direct_local(request):
            raise HTTPException(403, "Quit on the computer running YuriOS.")
        require_json(request)
        if await json_object(request) != {"boot_id": boot_id} or request.query_params:
            raise HTTPException(409, "Refresh this page before quitting YuriOS.")
        check_shutdown()
        app.state.quit_requested = True
        try:
            await asyncio.to_thread(daemon.request_stop, root, require_lock=True)
        except OSError as exc:
            app.state.quit_requested = False
            raise HTTPException(503, "Could not ask YuriOS to quit. Refresh and try again.") from exc
        return {"stopping": True}

    @app.post("/api/house/restart")
    async def restart(request: Request):
        _require_local(request)
        if request.headers.get("X-YuriOS-Boot-ID", boot_id) != boot_id:
            raise HTTPException(412, "YuriOS has already restarted. Refresh this page.")
        if (getattr(app.state, "restart_requested", False)
                and not getattr(app.state, "quit_requested", False)):
            # Two tabs following one download both ask. It is the same restart,
            # and the second tab waits for the new boot like the first.
            return {"restarting": True, "boot_id": boot_id}
        check_shutdown()
        server = getattr(app.state, "server", None)
        if server is None:
            raise HTTPException(503, "no server to restart")
        app.state.restart_requested = True
        log.info("restart requested from House settings")

        def stop() -> None:
            server.should_exit = True

        asyncio.get_running_loop().call_later(RESTART_DELAY_S, stop)
        return {"restarting": True, "boot_id": boot_id}

    # --- support bundle (SPEC §36.7) ---------------------------------------------

    support_lock = asyncio.Lock()
    # One in-memory snapshot per house. A stale tab must never save or discard
    # a newer preview. Keep the ID out of URLs and access logs.
    previews: dict[str, support.Report] = {}

    def support_dir() -> Path:
        return daemon.runtime_dir(daemon.install_root()) / "support"

    def support_file(folder: Path, name: str) -> Path | None:
        if not _SUPPORT_NAME.fullmatch(name):
            return None
        path = folder / name
        if folder.is_symlink() or path.is_symlink():
            return None
        resolved = path.resolve()
        return resolved if resolved.parent == folder.resolve() and resolved.is_file() else None

    def write_support_bundle(report: support.Report | None) -> tuple[Path, int]:
        folder = support_dir()
        if folder.is_symlink():
            raise OSError("cannot write to a linked support folder")
        root = daemon.install_root()
        path = (support.write_bundle(root, from_house=True, report=report)
                if report else support.write_bundle(root, from_house=True))
        # The CLI uses the same filenames. Unmarked and unreadable archives
        # are never ours to delete. Always keep the one we just promised.
        kept = 1
        for candidate in sorted(folder.glob("yurios-support-*.zip"), reverse=True):
            if candidate == path or support_file(folder, candidate.name) is None:
                continue
            try:
                with zipfile.ZipFile(candidate) as archive:
                    if archive.comment != support.HOUSE_BUNDLE:
                        continue
            except (OSError, zipfile.BadZipFile):
                continue
            kept += 1
            if kept > SUPPORT_KEEP:
                candidate.unlink(missing_ok=True)
        return path, path.stat().st_size

    @app.post("/api/house/support-bundle/preview")
    async def preview_support_bundle(request: Request):
        _require_local(request)
        if support_lock.locked():
            raise HTTPException(409, "A support report is being prepared. Try again shortly.")
        async with support_lock:
            try:
                report = await asyncio.to_thread(support.prepare_report, daemon.install_root())
            except Exception:
                raise HTTPException(500, "Could not collect local diagnostics.") from None
            token = secrets.token_urlsafe()
            previews.clear()
            previews[token] = report
            asyncio.get_running_loop().call_later(SUPPORT_PREVIEW_SECONDS, previews.pop, token, None)
            return JSONResponse({"preview_id": token, "summary": report.summary, "files": report.parts},
                                headers={"Cache-Control": "no-store"})

    @app.delete("/api/house/support-bundle/preview")
    async def cancel_support_preview(request: Request):
        _require_local(request)
        body = await json_object(request)
        previews.pop(str(body.get("preview_id")), None)
        return {"ok": True}

    @app.post("/api/house/support-bundle")
    async def support_bundle(request: Request):
        """Write a redacted bundle and answer where to fetch it. Sends nothing."""
        _require_local(request)
        payload = await json_object(request, optional=True)
        token = str(payload.get("preview_id", ""))
        if support_lock.locked():
            raise HTTPException(409, "a support bundle is already being written")
        async with support_lock:
            report = previews.get(token)
            if payload and report is None:
                raise HTTPException(409, "This preview has expired. Cancel and preview the report again.")
            # The doctor's table and the log scan take seconds: off the loop,
            # or every character's room waits for them.
            try:
                path, size = await asyncio.to_thread(write_support_bundle, report)
            except FileExistsError as exc:
                raise HTTPException(409, "a bundle with this timestamp already exists, "
                                         "retry shortly") from exc
            except OSError as exc:
                log.exception("support bundle failed")
                raise HTTPException(500, f"couldn't write the bundle: {exc}") from exc
            previews.pop(token, None)
        return {"filename": path.name, "size": size,
                "folder": str(path.parent),
                "url": f"/api/house/support-bundle/{path.name}"}

    @app.get("/api/house/support-bundle/{name}")
    async def fetch_support_bundle(name: str, request: Request):
        _require_local(request)
        path = support_file(support_dir(), name)
        if path is None:
            raise HTTPException(404, "no such bundle")
        return FileResponse(path, media_type="application/zip", filename=name,
                            headers={"Cache-Control": "no-store"})

    # --- MCP servers ------------------------------------------------------------

    def mcp_paths() -> tuple[str, Path]:
        raw = _configured("MCP_SERVERS", getattr(base, "mcp_servers", ""))
        return raw, _resolve_house_file(raw or DEFAULT_MCP_FILE,
                                        key="MCP_SERVERS", suffixes=(".json",))

    def _existing_mcp_servers(path: Path) -> dict:
        from yurios.world.tools.client import check_servers

        if not path.is_file():
            return {}
        try:
            return check_servers(json.loads(path.read_text(encoding="utf-8")))
        except (ValueError, OSError):
            return {}

    @app.get("/api/house/mcp-servers")
    async def mcp_servers(request: Request):
        from yurios.world.tools.client import check_servers

        _require_local(request)
        raw, path = mcp_paths()
        may_edit = may_change_host_commands(request, base)
        body = {"configured": bool(raw), "path": str(path), "exists": path.is_file(),
                "servers": {}, "error": "",
                "locked": None if may_edit else envfile.host_command_lock(base)}
        if path.is_file():
            try:
                parsed = check_servers(json.loads(path.read_text(encoding="utf-8")))
                body["servers"] = _mask_server_env(parsed) if may_edit else _look_only(
                    parsed, support.redactor(support.secret_values(
                        base, _env_path(), Path(base.data_dir))))
            except (ValueError, OSError) as exc:
                # shown, not swallowed: the loader refuses this file at boot too
                body["error"] = str(exc)
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    @app.put("/api/house/mcp-servers")
    async def save_mcp_servers(request: Request):
        from yurios.world.tools.client import check_servers

        _require_host_commands(request, base)
        require_json(request)
        payload = await json_object(request)
        try:
            # {} removes them all, so a body without the field is not that.
            servers = check_servers(sent(payload, "servers", dict,
                                         "every server, by name, or {} for none"))
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        raw, path = mcp_paths()
        servers = _unmask_server_env(servers, _existing_mcp_servers(path))
        path.parent.mkdir(parents=True, exist_ok=True)
        write_settings(path, json.dumps({"mcpServers": servers}, indent=2) + "\n")
        if not raw:
            _point_env_at("MCP_SERVERS", f"./{DEFAULT_MCP_FILE}", base)
        return JSONResponse(
            {"servers": _mask_server_env(servers), "path": str(path), "restart_required": True},
            headers={"Cache-Control": "no-store"})

    @app.post("/api/house/mcp-servers/test")
    async def test_mcp_server(request: Request):
        """Spawn one server, ask it for its tools, and close it again.

        Not a dry run of her whole toolset — exactly the one entry in the form,
        so "does this command even start, and what does it give her" is answered
        before it is saved and a restart spent on it."""
        from yurios.world.tools.client import McpToolRunner, check_servers, start_failure

        _require_host_commands(request, base)
        require_json(request)
        payload = await json_object(request)
        name = str(payload.get("name") or "test")
        try:
            checked = check_servers({name: payload.get("server")})
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        _, path = mcp_paths()
        entry = _unmask_server_env(checked, _existing_mcp_servers(path))[name]
        runner = McpToolRunner(command=[entry["command"], *entry["args"]], env=entry["env"])
        try:
            specs = await asyncio.wait_for(runner.start(), MCP_TEST_TIMEOUT_S)
        except asyncio.TimeoutError:
            await runner.close()
            return {"ok": False, "error": f"no answer within {MCP_TEST_TIMEOUT_S:.0f}s"}
        except Exception as exc:                     # noqa: BLE001 - reported, not raised
            return {"ok": False, "error": start_failure(exc) or str(exc)}
        await runner.close()
        return {"ok": True, "tools": [{"name": s.name, "description": s.description}
                                      for s in specs]}

    # --- the house scene overlay ---------------------------------------------------

    def overlay_paths() -> tuple[str, Path]:
        raw = _configured("SELFIE_TEMPLATES_EXTRA",
                          getattr(base, "selfie_templates_extra", ""))
        return raw, _resolve_house_file(raw or DEFAULT_OVERLAY_FILE,
                                        key="SELFIE_TEMPLATES_EXTRA",
                                        suffixes=(".yaml", ".yml"))

    @app.get("/api/house/selfie-overlay")
    async def selfie_overlay(request: Request):
        _require_local(request)
        raw, path = overlay_paths()
        text = path.read_text(encoding="utf-8") if path.is_file() else ""
        return {"configured": bool(raw), "path": str(path), "exists": path.is_file(),
                "text": text,
                "slots": [{"key": n, "label": label, "hint": hint}
                          for n, label, hint in selfiebook.SLOTS]}

    @app.put("/api/house/selfie-overlay")
    async def save_selfie_overlay(request: Request):
        _require_local(request)
        require_json(request)
        payload = await json_object(request)
        text = sent(payload, "text", str, "the whole file, or \"\" to empty it")
        try:
            selfiebook.parse_text(text)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        raw, path = overlay_paths()
        path.parent.mkdir(parents=True, exist_ok=True)
        write_settings(path, text if text.endswith("\n") or not text else text + "\n")
        if not raw:
            _point_env_at("SELFIE_TEMPLATES_EXTRA", f"./{DEFAULT_OVERLAY_FILE}", base)
        return {"path": str(path), "restart_required": True}
