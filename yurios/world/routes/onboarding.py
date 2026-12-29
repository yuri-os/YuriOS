"""First-run language-model selection for an intentionally offline install.

A fresh install selects no model (SPEC §11.3.4), and the first page you open
asks for one. Everything `yurios configure` asks in the terminal can be
answered here: a GGUF to download, or a model on LM Studio, Ollama, OpenRouter
or another OpenAI-compatible server, with that server's address and key. The
`.env` lines a choice writes come from `models.provider_connection`, the same
function the CLI uses. Starting her on the choice is the panel's job, through
the house restart (§11.3.1); this route only saves it and fetches the GGUF.
"""
from __future__ import annotations

import asyncio
import threading
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from yurios import activity
from yurios.app.providers.catalog import PROVIDERS, provider_models
from yurios.app.providers import gguf, gguf_fit, gguf_library, llama_build
from yurios.desktop.routes.settings import (ENV_PATH, _as_saved, _config,
                                            _require_local, check_yuricore_space, reuse_choice)
from yurios.security import is_direct_local, json_object
from yurios.models import (NONE, PROVIDER_PREFIXES, PROVIDER_SETTINGS,
                           download_gguf, gpu_summary, yuricore_choices,
                           gguf_connection_defaults, huggingface_gguf_model,
                           normalize_model, provider_connection, provider_model,
                           save_model_choice, validate_model)

_DEFAULT_DOWNLOAD_GGUF = download_gguf

router = APIRouter()

#: The panel's ways to connect, in the order it offers them. `gguf` is a
#: Hugging Face repository YuriOS downloads and runs itself; `custom` is any
#: LiteLLM id, written verbatim.
_LABELS = {pid: label for pid, label, _ in PROVIDERS}
CHOICES = ("gguf", "lmstudio", "ollama", "openrouter", "openai_compatible", "custom")


def _state(request: Request) -> dict:
    state = getattr(request.app.state, "model_setup", None)
    if state is None:
        state = {}
        request.app.state.model_setup = state
    return state


def _download(request: Request) -> dict:
    """Read the current attempt, including a retry started on another page."""
    state = dict(_state(request).get("download", {"state": "idle", "detail": "", "model": ""}))
    original = state.pop("fetch", None)
    if original is None:
        return state
    fetch = gguf.fetch_for(state["model"], _config(request))
    if fetch is None and original.state == gguf.FAILED:
        # The owner discarded the rejected copy from Downloaded models.
        # The old attempt's replacement button no longer identifies a file.
        return {"state": "idle", "detail": "", "model": ""}
    snap = (fetch or original).snapshot()
    if snap["state"] not in (gguf.READY, gguf.FAILED):
        snap["state"] = "downloading"
    return snap


def _house(request: Request):
    """The house config as `.env` holds it now, not as this process booted."""
    house = _config(request)
    return _as_saved(house, house)


def _providers(cfg) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for pid in CHOICES:
        row: dict[str, Any] = {"id": pid, "label": {
            "gguf": "Download a GGUF (runs inside YuriOS)",
            "custom": "Another LiteLLM model id"}.get(pid, _LABELS.get(pid, pid))}
        if pid in PROVIDER_SETTINGS:
            (url_env, url_attr), (key_env, key_attr) = PROVIDER_SETTINGS[pid]
            row["prefix"] = PROVIDER_PREFIXES[pid]
            if url_env:
                row["base_url"] = str(getattr(cfg, url_attr, "") or "")
            if key_env:
                row["key_saved"] = bool(getattr(cfg, key_attr, ""))
        rows.append(row)
    return rows


def _connect(request: Request, payload: dict) -> tuple[str, dict[str, str], Any]:
    """(model route, `.env` connection lines, config that reads them) for a
    panel submission. Raises 400 for one that names no usable model."""
    provider = str(payload.get("provider") or "").strip()
    model = str(payload.get("model") or "").strip()
    cfg = _house(request)
    if provider and provider not in CHOICES:
        raise HTTPException(400, f"unknown provider: {provider}")
    if provider in PROVIDER_SETTINGS:
        if not model:
            raise HTTPException(400, "a model id is required")
        # A blank key field means "keep the saved one", as in the terminal.
        key = payload.get("api_key")
        try:
            connection, cfg = provider_connection(
                cfg, provider, base_url=str(payload.get("base_url") or ""),
                api_key=str(key) if key else None)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        return provider_model(provider, model), connection, cfg
    if provider == "gguf":
        model = huggingface_gguf_model(model)
        if not model:
            raise HTTPException(400, "a Hugging Face repository id is required")
    return normalize_model(model), {}, cfg


def _card():
    return gguf_fit.gpu()


@router.get("/api/onboarding")
async def onboarding(request: Request):
    _require_local(request)
    configured = request.app.state.rt.model_configured
    # YuriCore, sized to this machine's card — asked only while the panel is
    # going to be shown (every page asks this route as it loads), and off the
    # loop: nvidia-smi is a subprocess.
    # So is trying a packaged GPU build beside it, which is done once.
    card = await asyncio.to_thread(_card) if not configured else None
    trouble = await asyncio.to_thread(llama_build.trouble, card)
    local = []
    space = None
    if not configured and _download(request)["state"] in ("idle", "failed"):
        cfg = _config(request)
        space = await asyncio.to_thread(gguf_library.yuricore_space, cfg)
        if is_direct_local(request):
            local = await asyncio.to_thread(gguf_library.offers, ENV_PATH.parent, cfg)
    host = getattr(request.app.state, "activity_host", None)
    plan = {}
    if host and not configured:
        plan["activity"] = {
            **activity.optional_services(request.app.state.rt.cfg),
            "revision": host.activity.data["revision"],
            "affected": [r.display.name or r.id for r in host.registry if not r.models.chat],
            "overrides": [r.display.name or r.id for r in host.registry if r.models.chat],
        }
    return {
        **plan, "configured": configured,
        "character_id": request.app.state.rt.cfg.character_id,
        "character_created_at": getattr(request.app.state, "character_created_at", None),
        "boot_id": getattr(request.app.state, "house_boot_id", None),
        "model": request.app.state.rt.cfg.chat_model,
        "gpu": gpu_summary(card) if card else None,
        "recommendations": (yuricore_choices(card, trouble=trouble)
                            if not configured else []),
        # the card is still being tried: the panel asks again for the answer
        "checking": trouble == llama_build.CHECKING,
        "local_models": local,
        "space": space,
        "providers": _providers(_house(request)),
        "download": _download(request),
    }


@router.post("/api/onboarding/models")
async def onboarding_models(request: Request):
    """What a server offers, reached with the address and key typed into the
    panel — before anything is saved, so a wrong address costs nothing."""
    from yurios.security import require_json

    _require_local(request)
    require_json(request)
    payload = await json_object(request)
    provider = str(payload.get("provider") or "").strip()
    if provider not in PROVIDER_SETTINGS:
        return {"models": [], "error": "nothing to list for this choice — type the id"}
    key = payload.get("api_key")
    try:
        _, cfg = provider_connection(_house(request), provider,
                                     base_url=str(payload.get("base_url") or ""),
                                     api_key=str(key) if key else None)
    except ValueError as exc:
        return {"models": [], "error": str(exc)}
    return await provider_models(cfg, provider)


@router.post("/api/onboarding")
async def choose_model(request: Request):
    from yurios.security import require_json

    _require_local(request)
    expected = request.headers.get("X-YuriOS-Boot-ID")
    if expected is not None and expected != getattr(request.app.state, "house_boot_id", None):
        raise HTTPException(412, "YuriOS has already restarted. Refresh this page.")
    require_json(request)
    payload = await json_object(request)
    # Two tabs may submit while the connection check is still off-thread.
    setup = _state(request)
    if setup.get("choosing") or _download(request)["state"] == "downloading":
        raise HTTPException(409, "A model is already being set up. Check progress in a moment.")
    setup["choosing"] = True
    try:
        return await _choose(request, payload)
    finally:
        setup["choosing"] = False


def _review_connection(request: Request, house, model: str):
    """Compare the connection on the form with the one the companion will use.

    A profile can replace just the credential, even on the same server. Bind
    confirmation to both choices, without ever returning either credential.
    """
    host = request.app.state.activity_host
    rt = request.app.state.rt
    record = host.registry.get(rt.cfg.character_id)
    if (not record or record.lifecycle.review_required
            or activity.key(record) != rt.cfg._activity.character or rt.model_configured):
        raise HTTPException(409, "This companion changed. Reload setup.")
    requested = house.model_copy(update={"chat_model": model, "utility_model": model})
    selected = host.effective_config(record, requested)
    form = activity.review_token(host.activity_nonce, record, requested)
    token = activity.review_token(form, record, selected)
    return requested, selected, token


async def _choose(request: Request, payload: dict):
    model, connection, cfg = _connect(request, payload)
    host = getattr(request.app.state, "activity_host", None)
    row = None
    if host:
        plan = payload.get("activity")
        if (not isinstance(plan, dict) or plan.get("revision") != host.activity.data["revision"]
                or request.headers.get("X-YuriOS-Boot-ID") != host.boot_id
                or request.app.state.rt.model_configured):
            raise HTTPException(409, "Review the latest setup choices before connecting.")
        # As she will run after the restart: the choice is saved against her own
        # voice, camera and connection, not the house's (SPEC §44.6).
        requested, selected, token = _review_connection(request, cfg, model)
        different_chat = activity.scope(requested, "chat") != activity.scope(selected, "chat")
        different_utility = activity.scope(requested, "utility") != activity.scope(selected, "utility")
        if (different_chat or different_utility or "token" in plan) and plan.get("token") != token:
            raise HTTPException(409, detail={
                "message": "This companion uses a different model, server or account. "
                           "Review the actual connections before saving.",
                "review": {
                    "token": token, "name": selected.companion_name or selected.character_id,
                    "house": activity.label(requested, model),
                    "chat": activity.label(selected, selected.chat_model),
                    "utility": activity.label(selected, selected.utility_model),
                    "remote": not activity.local(selected, selected.chat_model),
                    "utility_remote": not activity.local(selected, selected.utility_model),
                    **activity.optional_services(selected),
                },
            })
        try:
            row = activity.choice(plan.get("mode"), plan.get("allow"), selected)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from exc
        if not activity.local(selected, selected.chat_model) and "replies" not in row["allow"]:
            raise HTTPException(400, "Confirm the connection and requested replies before continuing.")
        revision = plan["revision"]
        identity = request.app.state.rt.cfg._activity.character

        def require_current_review() -> None:
            _, _, current = _connect(request, payload)
            _, _, latest = _review_connection(request, current, model)
            if revision != host.activity.data["revision"] or token != latest:
                raise HTTPException(409, "Activity settings or connection changed. Review setup again.")

    if "reuse_id" in payload:
        await reuse_choice(request, cfg, model, payload["reuse_id"])
    elif model.startswith("gguf/"):
        await check_yuricore_space(model, cfg)
    # A probe is an HTTP round trip with a timeout; off the loop, because every
    # character's room shares it.
    check = await asyncio.to_thread(validate_model, cfg, model)
    if not check.ok:
        raise HTTPException(status_code=400, detail=check.detail)
    if host and different_chat:
        # The owner explicitly confirmed both the house selection and this
        # profile. Check each with its own credentials before saving either.
        require_current_review()
        check = await asyncio.to_thread(validate_model, selected, selected.chat_model)
        if not check.ok:
            raise HTTPException(400, detail=check.detail)
    # A GGUF id says nothing about the card it has to run on, so the same
    # conservative offload/context profile the CLI writes is written here too
    # (`yurios/cli.py`'s configure). Without it the browser's first-run panel
    # saves a model that then runs entirely on the CPU at the fallback window,
    # while the identical choice made from the terminal gets the GPU — the kind
    # of divergence that surfaces only as "why is she so slow".
    if model.startswith("gguf/"):
        connection.update(gguf_connection_defaults())
    try:
        if host and row:
            # A slow model probe must never hold up the owner's Pause.
            async with host.activity_lock:
                require_current_review()
                await asyncio.to_thread(host.activity.change, revision, character=identity, row=row)
                save_model_choice(ENV_PATH, model, connection=connection)
                host.publish_activity()
        else:
            save_model_choice(ENV_PATH, model, connection=connection)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    state: dict = {}
    _state(request)["download"] = state
    if model == NONE:
        state.update(state="idle", detail="No language model selected", model=model)
    elif "reuse_id" in payload:
        state.update(state="ready", detail="Local model checked", model=model)
    elif not model.startswith("gguf/"):
        state.update(state="ready", detail=check.detail, model=model)
    elif download_gguf is _DEFAULT_DOWNLOAD_GGUF:
        cfg._explicit_transfer = bool(host)
        fetch = gguf.choose_download(model, cfg)
        state.update(state="ready", detail=f"Ready: {model}", model=model, fetch=fetch)
    else:
        state.update(state="downloading", detail=f"Downloading {model}…", model=model)

        def download() -> None:
            try:
                path = download_gguf(cfg, model)
            except Exception as exc:  # network/auth/file errors are surfaced to the poller
                state.update(state="failed", detail=str(exc))
            else:
                state.update(state="ready", detail=f"Ready: {path}")

        threading.Thread(target=download, name="yurios-model-download", daemon=True).start()
    result = {"ok": True, **_download(request), "restart_required": True}
    if host:
        # Saving moved it on. A second choice from this page quotes the new one.
        result["activity"] = {"revision": host.activity.data["revision"]}
    return result
