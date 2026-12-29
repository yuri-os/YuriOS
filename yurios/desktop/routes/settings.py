"""The settings API — the `.env` panel and the pairing dialog (SPEC §11, §11.1).

The whole config is read once at boot from `.env` (pydantic-settings, see
desktop/config.py + app/config.py), so this endpoint edits *that file* and the
change takes effect on the next restart — it does not hot-reload a running model
into VRAM. The UI (web/shared/settings.js) says so out loud after a save.

The table it renders is not here: `yurios/envfile.py` owns it, because
`yurios settings` on the command line edits the same file and the two must not
be able to disagree about what a knob is called or what it may hold. This module
is the HTTP surface over that table — who may call it, what a save returns, and
the one knob that is more than a line in a file.

That knob is `OWNER_TOKEN`. It is the only setting whose *value* is a thing you
have to get onto another device, so it has an affordance rather than a text box:
`POST /api/pairing/token` generates one, writes it, and applies it to the running
boundary immediately (`security.OwnerBoundary`), and `GET /api/pairing` draws the
QR codes a phone can scan to come in without it ever being typed. Rotating it
this way logs every other session out, including — unless we re-issue it here —
the one that asked, so the response carries a fresh cookie for the caller.

Secret fields are write-only everywhere else: the API reports whether one is
configured but never returns its value. Blank submissions preserve it and JSON
null removes it. The pairing routes are the deliberate exception, and they are
the exception because their entire job is to hand the secret over — to a caller
that is already either on the loopback interface or holding that same token.
"""
from __future__ import annotations

import asyncio
from pathlib import Path

from dotenv import dotenv_values
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

from yurios import envfile, pairing
from yurios.app.providers.catalog import provider_models
from yurios.security import (PAIRING_CODE_SECONDS, boundary_for, external_request_origin,
                             generate_owner_token, issue_session_cookie,
                             is_direct_local, is_loopback, json_object,
                             may_change_host_commands, owner_or_loopback,
                             request_is_https)

router = APIRouter()

# Re-exported: `.env` sits at the installation root, and the tests point this at
# a temporary file rather than at the developer's own configuration.
ENV_PATH: Path = envfile.ENV_PATH
# The hand-written half of the table, kept under its old name for the callers
# (and tests) that reach for it.
SCHEMA = envfile.CURATED
_groups_for = envfile.groups_for


def _require_local(request: Request) -> None:
    """Allow local management or a request authenticated by the owner boundary."""
    if not owner_or_loopback(request):
        raise HTTPException(status_code=403, detail="owner authentication required")


def _config(request: Request):
    """The Config this app edits.

    A hosted character runtime carries registry-derived paths and overrides.
    Those are useful runtime facts but they are not values in the house `.env`
    this route edits, so the host gives every child its original house Config.
    Standalone builds have no such split and use their runtime Config directly.
    """
    runtime = getattr(request.app.state, "rt", None)
    if runtime is not None:
        return getattr(request.app.state, "house_config", runtime.cfg)
    host = getattr(request.app.state, "host", None)
    if host is not None:
        return host.base
    raise HTTPException(status_code=503, detail="no configuration behind this app")


def _key_config(request: Request, cfg):
    """Config that names character-scoped `.env` keys such as Telegram's."""
    runtime = getattr(request.app.state, "rt", None)
    return runtime.cfg if runtime is not None else cfg


def _stored_values() -> dict[str, str]:
    try:
        return {str(key): str(value) for key, value in dotenv_values(ENV_PATH).items()
                if key is not None and value is not None}
    except OSError:
        return {}


def _display(field: dict, cfg, key_cfg, stored: dict[str, str]) -> object:
    """The value the panel will write, rather than a character's effective one."""
    if field["key"] not in stored:
        source = key_cfg if field.get("key_env") else cfg
        return envfile.display(field, source)
    raw = stored[field["key"]]
    if field["type"] == "bool":
        return raw.strip().lower() in ("true", "1", "yes", "on")
    if field["type"] == "number":
        source = key_cfg if field.get("key_env") else cfg
        current = getattr(source, field["attr"], 0)
        try:
            return float(raw) if isinstance(current, float) else int(raw)
        except ValueError:
            return raw
    return raw


def _pending(field: dict, cfg, key_cfg, stored: dict[str, str]) -> bool:
    """Saved to `.env` but not what this process is running on.

    Everything here is read at boot, so a save is a promise about the next
    start — and the page can only say "restart to apply" truthfully if it can
    tell, after a reload, which saves are still waiting. The running value is
    the boot-time `Config` this route already edits against; the file is
    re-read. `OWNER_TOKEN` is the exception that proves it: pairing applies it
    to the live boundary at once (§11.1), so it is never waiting. `USER_NAME`
    needs no exception here: applying it live moves this same `Config`
    (`_apply_user_name`), so the comparison below already finds nothing waiting.
    """
    key = field["key"]
    if key not in stored or key == "OWNER_TOKEN":
        return False
    source = key_cfg if field.get("key_env") else cfg
    running = getattr(source, field["attr"], None)
    if field["type"] == "password":
        return stored[key] != str(running or "")
    if isinstance(running, Path):
        return Path(stored[key]) != running
    return str(_display(field, cfg, key_cfg, stored)) != str(envfile.display(field, source))


def _pairing(request: Request, cfg) -> dict:
    """The pairing view, built from the token the server will actually accept.

    Not from `cfg`: that is a boot-time snapshot, and the whole point of the
    boundary is that the token can move underneath it. A QR drawn from the stale
    value would be a code that scans cleanly and then refuses you at the door.
    `live` is the other half of the same fact — whether `.env` still says what
    the boundary is honouring, which is what a hand-edited file or a
    `yurios settings` run while she is up would break.
    """
    boundary = boundary_for(request.app)
    token = boundary.token if boundary is not None else str(getattr(cfg, "owner_token", "") or "")
    try:
        stored = str(dotenv_values(ENV_PATH).get("OWNER_TOKEN") or "")
    except OSError:
        stored = token
    request_origin = external_request_origin(
        dict(request.headers), str(getattr(cfg, "host", "") or ""),
        request.url.scheme)
    if is_loopback(str(getattr(cfg, "host", "") or "")) and is_direct_local(request):
        request_origin = ""
    # A fresh code for each answer: it is spent by the first scan (SPEC §11.1).
    code = boundary.sign_in_code(PAIRING_CODE_SECONDS) if boundary is not None else ""
    described = pairing.describe(cfg, token, live=token == stored, code=code,
                                 request_origin=request_origin)
    described["env_path"] = str(ENV_PATH)
    # The token in the clear, for a device with no camera to type it from. This
    # is the one place that does that, and it does it for the caller that is
    # either on the loopback interface or holding this very value.
    described["token"] = token
    return described


@router.get("/api/models")
async def list_models(request: Request, provider: str = ""):
    """The models a provider can actually serve right now, for the settings panel's
    model picker. The listing itself lives in `app/providers/catalog.py` because
    the studio's optimize dialog asks the same question of the same servers."""
    _require_local(request)
    cfg = _config(request)
    # On a host, her room browses through her connection profile as if her
    # model were already on this provider (SPEC §31.2) — otherwise a keyed LM
    # Studio refuses the listing she needs in order to move onto it.
    listing = getattr(request.app.state, "list_models", None)
    if listing is not None:
        return await listing(provider, _as_saved(cfg, cfg))
    return await provider_models(_as_saved(cfg, _key_config(request, cfg)), provider)


@router.get("/api/models/gguf")
async def list_gguf_quants(request: Request, repo: str = ""):
    """The quants a Hugging Face repository serves, for the picker's GGUF row
    (SPEC §2.4): `{"repo": "owner/name", "quants": [...]}`, or `"error"`.

    No server of hers to ask — this is the hub's own file listing, so any
    repository a person types gets its real choices, not a fixed list."""
    _require_local(request)
    from yurios.app.providers import gguf

    name = gguf.repo_id(repo)
    try:
        # a hub round trip: off the loop, which every character's room shares
        quants = await asyncio.to_thread(gguf.list_quants, name)
    except Exception as exc:  # a typo'd repo, no network, a gated repo
        return {"repo": name, "quants": [],
                "error": f"couldn't list {name or 'that repository'}: {exc}"}
    return {"repo": name, "quants": quants,
            **({} if quants else {"error": f"{name} serves no single-file GGUF"})}


# A server's address and its key, as the picker should browse them: the panel's
# job is to save an address and then pick from what is there, so a value saved a
# moment ago beats the one the process booted with. Each pair moves together —
# a freshly saved address never borrows the key a connection profile brought for
# somewhere else (SPEC §31.2); a key the file leaves out is the house's own.
_SERVERS = (
    (("LMSTUDIO_BASE_URL", "lmstudio_base_url"), ("LMSTUDIO_API_KEY", "lmstudio_api_key")),
    (("OPENAI_COMPATIBLE_BASE_URL", "openai_compatible_base_url"),
     ("OPENAI_COMPATIBLE_API_KEY", "openai_compatible_api_key")),
    (("OLLAMA_BASE_URL", "ollama_base_url"),),
    (("OPENROUTER_API_KEY", "openrouter_api_key"),),
)


def _as_saved(house, cfg):
    stored = _stored_values()
    update: dict[str, str] = {}
    for pair in _SERVERS:
        saved = {attr: stored.get(key, str(getattr(house, attr, "") or ""))
                 for key, attr in pair}
        if any(saved[attr] != str(getattr(house, attr, "") or "") for _, attr in pair):
            update.update(saved)
    return cfg.model_copy(update=update) if update else cfg


@router.get("/api/settings")
async def get_settings(request: Request):
    """The table twice over: `groups` for the gear's dialog in every room, and
    `pages` — the same fields, laid out as the board's House settings page
    (`envfile.PAGES`, SPEC §11.2). One wire format for a field either way."""
    _require_local(request)
    cfg = _config(request)
    key_cfg = _key_config(request, cfg)
    stored = _stored_values()
    lock = None if may_change_host_commands(request, cfg) else envfile.host_command_lock(cfg)

    def wire(f: dict) -> dict:
        out = {k: v for k, v in f.items() if k not in ("attr", "key_env")}
        if f["type"] == "password":
            out["configured"] = bool(_display(f, cfg, key_cfg, stored))
        else:
            out["value"] = _display(f, cfg, key_cfg, stored)
            out["default"] = envfile.default_of(f, cfg)
            # `./vault` and `vault` are one folder: said the file's way, so a
            # path written as the example writes it does not read as "changed"
            default_raw = getattr(getattr(type(cfg), "model_fields", {}).get(f["attr"]),
                                  "default", None)
            if (isinstance(default_raw, Path) and isinstance(out["value"], str)
                    and out["value"] and Path(out["value"]) == default_raw):
                out["default"] = out["value"]
        if _pending(f, cfg, key_cfg, stored):
            out["pending"] = True
        if lock and f["key"] in envfile.HOST_COMMAND_KEYS:
            out["locked"] = lock
        return out

    layout = envfile.pages_for(cfg, key_cfg=key_cfg)
    return {
        "env_path": str(ENV_PATH),
        "groups": [
            {"group": g["group"], "advanced": bool(g.get("advanced")),
             "fields": [wire(f) for f in g["fields"]]}
            for g in _groups_for(cfg, key_cfg=key_cfg)
        ],
        "overview": [wire(f) for f in layout["overview"]],
        "pages": [{**page, "sections": [{**section, "fields": [wire(f) for f in section["fields"]]}
                                         for section in page["sections"]]}
                  for page in layout["pages"]],
    }


@router.post("/api/settings")
async def post_settings(request: Request):
    from yurios.security import require_json

    _require_local(request)
    require_json(request)
    payload = await json_object(request)
    cfg = _config(request)
    restricted = [k for k in payload or {} if k in envfile.HOST_COMMAND_KEYS]
    if restricted and not may_change_host_commands(request, cfg):
        raise HTTPException(
            status_code=403, detail=envfile.host_command_refusal(cfg, ", ".join(restricted)))
    key_cfg = _key_config(request, cfg)
    try:
        written, ignored = envfile.apply(
            cfg, payload or {}, path=ENV_PATH, key_cfg=key_cfg)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    applied = _apply_user_name(request, cfg, written)
    body = {"ok": True, "written": written, "ignored": ignored, "applied": applied,
            "restart_required": any(key not in applied for key in written),
            "env_path": str(ENV_PATH)}
    downloads = _start_gguf_downloads(cfg, payload or {}, written)
    if downloads:
        body["downloads"] = downloads
    return _rotated(request, written, payload, body)


def _apply_user_name(request: Request, cfg, written: list[str]) -> list[str]:
    """Call the person by a saved USER_NAME at once (SPEC §11): `["USER_NAME"]`
    when it reached the running house, else `[]` and it waits for a restart.

    The switchboard asks for a name on first run, and "restart YuriOS for her
    to use it" was the answer — for a value every reader takes at call time or
    can be handed. The value is the file's, read back the way a boot would read
    it, so what she is called now is what she will be called after a restart.
    Under the host, the board and every room reach the same `set_user_name`;
    a standalone runtime moves itself."""
    if "USER_NAME" not in written:
        return []
    stored = _stored_values()
    name = (stored["USER_NAME"] if "USER_NAME" in stored
            else type(cfg).model_fields["user_name"].default)
    state = request.app.state
    rename = getattr(state, "set_user_name", None)            # a room under the host
    if rename is None and getattr(state, "host", None) is not None:
        rename = state.host.set_user_name                     # the switchboard
    if rename is None:                                        # a standalone runtime;
        rename = getattr(getattr(state, "rt", None), "set_user_name", None)
    if rename is None:          # the desktop build's runtime has no way to be told
        return []
    rename(name)
    return ["USER_NAME"]


def _start_gguf_downloads(cfg, payload: dict, written: list[str]) -> list[dict]:
    """A GGUF just saved starts downloading now, not at the restart (SPEC §2.4).

    The restart that puts her on it would otherwise begin with gigabytes of
    silence. Download only — nothing is loaded into this process, which may
    still be running a different model until that restart."""
    from yurios.app.providers import gguf

    # Saving it is the request (SPEC §44.6). Marked on a copy, and written down
    # by the fetch, so a restart partway carries on with this file and no other.
    cfg = cfg.model_copy()
    cfg._explicit_transfer = True
    out = []
    for key in ("CHAT_MODEL", "UTILITY_MODEL"):
        model = str(payload.get(key) or "")
        if key not in written or not model.startswith("gguf/"):
            continue
        try:
            fetch = gguf.choose_download(model, cfg)
        except ValueError:
            continue
        if fetch is not None and fetch.snapshot() not in out:
            out.append(fetch.snapshot())
    return out


@router.get("/api/models/gguf/download")
async def gguf_download_status(request: Request, model: str = ""):
    """How far this GGUF's download is (SPEC §2.4) — for the picker's GGUF row.

    `state` is one of the fetch states, or `downloaded` / `missing` when this
    process has not fetched it: read off the disk, no network."""
    _require_local(request)
    from yurios.app.providers import gguf

    cfg = _config(request)
    if not model.startswith("gguf/"):
        return {"model": model, "state": "missing", "detail": "not a gguf/ model"}
    fetch = gguf.fetch_for(model, cfg)
    if fetch is not None:
        return fetch.snapshot()
    on_disk = await asyncio.to_thread(gguf.downloaded, model, cfg)
    return {"model": model, "state": "downloaded" if on_disk else "missing",
            "detail": "downloaded" if on_disk else "not downloaded yet"}


@router.post("/api/models/gguf/download")
async def gguf_download_start(request: Request):
    """Start downloading a GGUF now (`{"model": "gguf/owner/name[:quant]"}`).

    A refused copy is replaced only on a request that names the failed attempt:
    with its `discard_id`, which deletes that copy first, or with `again` where
    the copy isn't YuriOS's to delete (SPEC §2.4)."""
    _require_local(request)
    from yurios.app.providers import gguf

    body = await json_object(request)
    model = str(body.get("model") or "")
    if not model.startswith("gguf/"):
        raise HTTPException(400, "a gguf/<owner/name>[:quant] model is required")
    cfg = _config(request)
    request_id = body.get("attempt_id", "")
    if not isinstance(request_id, str):
        raise HTTPException(400, "Invalid download attempt.")
    failed = None
    again = body.get("again") is True
    if "discard_id" in body:
        from yurios.app.providers import gguf_library
        from yurios.security import require_json

        require_json(request)
        if not is_direct_local(request):
            raise HTTPException(403, "Replace files on the computer running YuriOS.")
        failed = gguf.fetch_for(model, cfg)
        if (failed is None or failed.state != gguf.FAILED or not failed.refused
                or not failed.discard_id or request_id != failed.attempt_id
                or body["discard_id"] != failed.discard_id or failed.model != model):
            raise HTTPException(409, "The download changed. Check the latest message.")
        try:
            await asyncio.to_thread(gguf_library.remove, ENV_PATH.parent, cfg,
                                    failed.discard_id, list, retry=failed)
        except gguf_library.Changed as exc:
            raise HTTPException(409, str(exc)) from exc
        except (ImportError, OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(409, "Could not discard this file. Check the model folder "
                                     "and wait for other downloads to finish.") from exc
    elif again:
        failed = gguf.fetch_for(model, cfg)
        if (failed is None or not failed.ask_again or failed.model != model
                or request_id != failed.attempt_id):
            raise HTTPException(409, "The download changed. Check the latest message.")
    try:
        cfg = cfg.model_copy()
        cfg._explicit_transfer = True
        fetch = gguf.ensure_downloaded(model, cfg, warm=False, recovered=failed,
                                       again=again, request_id=request_id)
    except gguf.StaleDownload as exc:
        raise HTTPException(409, "The download changed. Check the latest message.") from exc
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return fetch.snapshot() if fetch is not None else {
        "model": model, "state": "downloaded", "detail": "downloaded"}


async def reuse_choice(request: Request, cfg, model: str, token: str) -> None:
    from yurios.app.providers import gguf, gguf_library
    from yurios.security import require_json

    if not is_direct_local(request):
        raise HTTPException(403, "Reuse models on the computer running YuriOS.")
    require_json(request)
    if not isinstance(token, str) or not token or not model.startswith("gguf/"):
        raise HTTPException(400, "Choose an available local model.")
    saved = _stored_values().get("GGUF_CACHE_DIR", cfg.gguf_cache_dir)
    if Path(saved) != Path(cfg.gguf_cache_dir):
        raise HTTPException(409, "The model folder has changed. Restart YuriOS before reusing a file.")
    try:
        await asyncio.to_thread(gguf_library.reuse, ENV_PATH.parent, cfg, model, token)
    except gguf_library.Changed as exc:
        raise HTTPException(409, str(exc)) from exc
    except gguf.BadGGUF as exc:
        raise HTTPException(422, f"This file failed its safety check. {exc.reason}") from exc
    except (ImportError, OSError, RuntimeError, ValueError) as exc:
        raise HTTPException(409, "Could not share this file. Check folder permissions and disk "
                                 "support for hard links, or choose a download.") from exc


async def check_yuricore_space(model: str, cfg) -> None:
    from yurios.app.providers import gguf_library

    try:
        await asyncio.to_thread(gguf_library.check_yuricore_space, model, cfg)
    except gguf_library.Changed as exc:
        raise HTTPException(409, str(exc)) from exc


@router.get("/api/models/yuricore")
async def yuricore_offer(request: Request):
    """YuriCore's two quants for this machine (SPEC §11.3.4): which one its card
    should run, whether each is on disk yet, and which one she is on now —
    the Models page's one-click card."""
    _require_local(request)
    from yurios.app.providers import gguf, gguf_fit, gguf_library, llama_build
    from yurios.models import gpu_summary, on_apple_silicon, yuricore_choices

    cfg = _config(request)
    card = await asyncio.to_thread(gguf_fit.gpu)
    trouble = await asyncio.to_thread(llama_build.trouble, card)
    choices = yuricore_choices(card, trouble=trouble)
    local = (await asyncio.to_thread(gguf_library.offers, ENV_PATH.parent, cfg)
             if is_direct_local(request) else [])
    fetching = {f.model: f.snapshot() for f in gguf.fetches() if f.active}
    for choice in choices:
        choice["downloaded"] = await asyncio.to_thread(gguf.downloaded, choice["id"], cfg)
        choice["download"] = fetching.get(choice["id"])
        if not choice["downloaded"] and not choice["download"]:
            choice["reuse"] = next((o for o in local if o["model"] == choice["id"]), None)
    saved = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    chat = saved.get("CHAT_MODEL") or cfg.chat_model
    utility = saved.get("UTILITY_MODEL") or cfg.utility_model
    return {"gpu": gpu_summary(card), "choices": choices,
            "checking": trouble == llama_build.CHECKING,
            "space": await asyncio.to_thread(gguf_library.yuricore_space, cfg),
            "apple_silicon": on_apple_silicon(),
            "chat_model": chat, "utility_model": utility,
            "restart_pending": (chat, utility) != (cfg.chat_model, cfg.utility_model)}


@router.post("/api/models/yuricore")
async def yuricore_choose(request: Request):
    """Put her on YuriCore in one step (`{"quant": "Q8_0"}`): both models, the
    GGUF profile any model choice writes (offload `auto`), saved through the
    same path as the settings form — and the download started now, so the
    restart that switches her over doesn't begin with gigabytes of silence."""
    _require_local(request)
    from yurios.models import YURICORE_QUANTS, gguf_connection_defaults, yuricore_model

    body = await json_object(request)
    quant = str(body.get("quant") or "")
    if quant not in {q.quant for q in YURICORE_QUANTS}:
        raise HTTPException(400, f"YuriCore comes as {', '.join(q.quant for q in YURICORE_QUANTS)}")
    model = yuricore_model(quant)
    payload = {"CHAT_MODEL": model, "UTILITY_MODEL": model, **gguf_connection_defaults()}
    cfg = _config(request)
    if "reuse_id" in body:
        await reuse_choice(request, cfg, model, body["reuse_id"])
    else:
        await check_yuricore_space(model, cfg)
    # Only what differs from the saved file is written: `apply` reports every
    # key it is handed, and a second click must not ask for a restart.
    saved = dotenv_values(ENV_PATH) if ENV_PATH.exists() else {}
    changes = {k: v for k, v in payload.items() if saved.get(k) != v}
    written: list[str] = []
    if changes:
        try:
            written, _ignored = envfile.apply(cfg, changes, path=ENV_PATH,
                                              key_cfg=_key_config(request, cfg))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    # The download is wanted whether or not the .env changed: a click on the
    # quant already chosen is how a failed or interrupted download starts again.
    downloads = ([] if "reuse_id" in body else
                 _start_gguf_downloads(cfg, payload, ["CHAT_MODEL", "UTILITY_MODEL"]))
    return {"ok": True, "model": model, "written": written,
            "restart_required": bool(written), "downloads": downloads}


@router.get("/api/models/gguf/downloads")
async def gguf_downloads(request: Request):
    """In progress or interrupted, so a failed transfer doesn't just disappear."""
    _require_local(request)
    from yurios.app.providers import gguf

    return {"downloads": [s for f in gguf.fetches()
                          if (s := f.snapshot())["state"] != gguf.READY
                          and not s.get("dismissed")]}


@router.post("/api/models/gguf/download/dismiss")
async def gguf_download_dismiss(request: Request):
    """Take a failure off the banner (`{"model": "gguf/owner/name[:quant]"}`).

    The attempt itself stays on record: a file that would not load is still not
    tried again, and a retry is a new attempt with a line of its own."""
    _require_local(request)
    from yurios.app.providers import gguf
    from yurios.security import require_json

    require_json(request)
    body = await json_object(request)
    model = str(body.get("model") or "")
    fetch = gguf.fetch_for(model, _config(request)) if model.startswith("gguf/") else None
    if fetch is None or fetch.state != gguf.FAILED:
        raise HTTPException(404, "no failed download of that model")
    if body.get("attempt_id", fetch.attempt_id) != fetch.attempt_id:
        raise HTTPException(409, "The download changed. Check the latest message.")
    fetch.dismissed = True
    return {"ok": True}


def _rotated(request: Request, written: list[str], payload: dict, body: dict):
    """Apply an OWNER_TOKEN written through the ordinary settings form.

    Typing the token by hand is still allowed — the field is there — and it has
    to behave the same as generating one, or the panel would have two owner
    tokens with two different meanings.
    """
    boundary = boundary_for(request.app)
    if boundary is None or "OWNER_TOKEN" not in written:
        return body
    raw = payload.get("OWNER_TOKEN")                # JSON null = remove it
    try:
        boundary.set("" if raw is None else str(raw))
    except ValueError as exc:                       # envfile.check catches this first
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    body["owner_token_applied"] = True
    body["applied"] = sorted({*body.get("applied", ()), "OWNER_TOKEN"})
    body["restart_required"] = any(k not in body["applied"] for k in written)
    return _keep_caller_signed_in(request, JSONResponse(body), boundary)


@router.get("/api/pairing")
async def get_pairing(request: Request):
    """The owner token as a set of scannable links, one per address that might work."""
    _require_local(request)
    return JSONResponse(_pairing(request, _config(request)),
                        headers={"Cache-Control": "no-store"})


@router.post("/api/pairing/token")
async def rotate_pairing_token(request: Request):
    """Generate an owner token, save it, and start honouring it now.

    The generator is the only sane way to produce this value, so it is a button
    rather than advice in a help string. Rotation revokes every session opened
    under the old token — which is also how you throw a device out.
    """
    _require_local(request)
    cfg = _config(request)
    key_cfg = _key_config(request, cfg)
    token = generate_owner_token()
    try:
        envfile.apply(cfg, {"OWNER_TOKEN": token}, path=ENV_PATH,
                      key_cfg=key_cfg)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    boundary = boundary_for(request.app)
    if boundary is not None:
        boundary.set(token)
    described = _pairing(request, cfg)

    return _keep_caller_signed_in(request, JSONResponse(described), boundary)


def _keep_caller_signed_in(request: Request, response, boundary):
    """Re-issue the session for whoever just rotated the token.

    A direct local caller setting the first token needs a session as well. The
    boundary requires their new credential on the very next request.
    """
    if boundary is not None and boundary.token and owner_or_loopback(request):
        issue_session_cookie(response, boundary,
                             https=request_is_https(request))
    return response
