"""The selfie lab (SPEC §7.6) — her camera, realised host-side, start-don't-await.

`take_selfie` is the fourth hand, and it teaches the one tool pattern the other
three couldn't: **a slow tool must not sit inside the turn.** A hosted render
takes 10–30 s; parking the tool loop on it would mean dead air after her lead-in
sentence, against a per-call timeout sized for hands that answer at once. So
this follows the
YuriOS `ExecEffector.spawn` rule — *ACT starts work; it never awaits it*:

    pass 1:   "hold on, let me take one~ [[take_selfie {"scene": "window"}]]"
    server:   validates the args, returns {"status": "started", …}  (§7.2 contract)
    pass 2:   she finishes the turn knowing the shot is coming — no dead air
    (async):  the lab renders off-turn → saves the PNG → posts a `message` with
              `image_url` on the hub (the chat shows the photo) → best-effort
              ambient cue so she says one line about it if she's free (§8.3);
              if she's mid-conversation the cue is dropped — the image is
              already in the chat, and she never talks over you.

The generator behind it is the forge (./forge, → ch. 26): the locked
register + the selfie template library + provenance, with the backend swappable.
Default is `openrouter` on a cheap image model (seedream — the GPU stays free
for her voice; point SELFIE_MODEL at riverflow for the brand-art register);
`mock` renders deterministic placeholder cards, and only when it is what
`SELFIE_BACKEND` names — the tests pin it. A real camera that can't run (no key,
no deps, a checkpoint on a drive that isn't mounted) is never swapped for the
mock: a placeholder delivered as her photo is a picture she didn't take. The
camera keeps the backend it was given, asks it before every shot whether it can
run, and a shot it can't take fails like any other render.

A failed render is a quiet `message` in the chat and an audit-style log line —
never a crash, and never silence about a promise she made.
"""
from __future__ import annotations

from yurios import activity

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from yurios.forge import ImageForge
    from yurios.forge.planning import Draft
    from yurios.forge.prompts import PromptSources

import asyncio
import concurrent.futures
from dataclasses import replace
import logging
from pathlib import Path
from typing import Awaitable, Callable, Optional

from ..app.core.assemble import OWN_VOICE
from ..forge.planning import LOOK_BUDGET, LOOK_WORDS, compact_look, compact_messages, estimate_tokens
from ..kernel.clock import Clock
from ..mind.util import jsonl_reverse
from .gallery import LEDGER
from .shot_progress import ShotProgress, typical_seconds
from .vram import (
    cancel_idle_unload,
    claim_card,
    release_card,
    schedule_idle_unload,
    shared_render_lock,
)

log = logging.getLogger("world.selfies")

FORGE_DIR = Path(__file__).resolve().parent.parent / "forge"
#: The house library, and the fallback for every character with no book of her own.
SHIPPED_BOOK = FORGE_DIR / "templates" / "selfie.yaml"


def book_path(own: str | Path | None) -> Path:
    """Which library the camera composes from — hers, or the house's.

    A character's own `selfie.yaml` *replaces* the shipped book rather than
    merging over it (characters/selfiebook.py). An overlay can add or replace
    rows but can't remove inherited scenes. No file — which is every
    character until somebody edits her library — means the shipped defaults,
    unchanged. Absence is the normal case and is not worth a warning; the
    env-level overlay still layers on top of whichever base wins.
    """
    if own and Path(own).is_file():
        return Path(own)
    return SHIPPED_BOOK

# the announce cue (§8.3): spoken only if she's free, through the ambient seam.
# Two words for two cameras — "the selfie you just took" is a strange thing to
# say about a photo of the rain, and she should sound like she knows which of
# the two she reached for.
ANNOUNCE_CUE = (
    "((The {noun} you just took is ready — it's visible in the chat now "
    f"({{detail}}). Say one short line about it, nothing else. {OWN_VOICE}))")


class CameraUnavailable(RuntimeError):
    """The configured camera can't run this shot (SPEC §7.6) — the message says
    why, in the words the chat line and the log use."""


def why_unavailable(backend) -> str:
    """Why `backend.health()` said no, as specifically as the backend lets us
    tell: the deps, the setting, or the file. A backend with nothing more to say
    gets a plain "it can't run"."""
    if getattr(backend, "name", "") == "openrouter":
        # All three steps: `.env` is read at start, and pictures approved for one
        # account are not approved for another (SPEC §44.6).
        return ("no OpenRouter key. Add OPENROUTER_API_KEY in House settings or .env and "
                "restart YuriOS, then allow her pictures again under Privacy and "
                "background activity")
    deps = getattr(backend, "deps_available", None)
    if callable(deps) and not deps():
        return f"the {backend.name} dependencies aren't installed"
    if hasattr(backend, "model_path"):
        if not backend.model_path:
            return "SELFIE_LOCAL_MODEL is unset"
        if not Path(backend.model_path).is_file():
            return f"its checkpoint isn't there ({backend.model_path})"
    return f"the {getattr(backend, 'name', 'image')} backend can't run"


def _lightweight(exc: Exception) -> Exception:
    """The same failure, without the frames that pin a pipeline's VRAM.

    Re-raising the original would carry its traceback — and on the OOM path that
    traceback is holding the gigabytes the caller is about to try to hand back.
    Same class, same message (the chat line and the ledger both read
    ``type(e).__name__``), no frames. A class with an exotic constructor is not
    worth failing over: it degrades to a RuntimeError that still says the name.
    """
    try:
        return type(exc)(str(exc))
    except Exception:
        return RuntimeError(f"{type(exc).__name__}: {exc}")


def _noun(kind: str) -> str:
    """What to call the thing she just made. `kind` comes off the tool contract;
    a contract from before there were two cameras has none, and a selfie is the
    right thing to assume."""
    return "picture" if kind == "picture" else "selfie"


def _to_vault(contract: dict) -> bool:
    """Does this shot land in the gallery alone, or in the chat too?

    `_deliver: "vault"` is the mind's stamp (SPEC §18, the landing rule): work
    she started for herself has no turn waiting on it, so the product goes to
    the Vault and Gate 2 decides, later, whether to mention it.

    The DREAM selfie is the one grandfathered exception and does NOT carry the
    stamp — a picture she dreamt and left in the chat is shipped behaviour, one
    object, and a gift (mind/dreamjobs/builtins.py). The inconsistency is deliberate:
    a research digest is not a gift.
    """
    return str(contract.get("_deliver") or "") == "vault"


def _unprompted(contract: dict) -> bool:
    """Did she take this one unasked? — the `proactive` marking the photo is
    committed with (§15.5).

    The render outlives the turn that started it, so the lab cannot look at the
    conversation to answer this; whoever built the contract stamps `_proactive`
    while the turn is still in scope (world/brain.py). A contract without it is
    one nobody was talking during — a dream's picture, a host call — and that
    is her speaking first, which is also the old behaviour.
    """
    return bool(contract.get("_proactive", True))


def _identity(cfg):
    """Whose face the camera renders (SPEC §7.6).

    `SELFIE_CHARACTER` unset means the house's own character — the shipped Yuri
    — which is right for a single-character install and is what every existing
    .env expects. A character runtime sets it to her `appearance.yaml`, and if
    that file is missing she gets the neutral stand-in rather than inheriting
    whoever happens to be shipped: a photo of the wrong person is worse than a
    photo of no one, and it is the failure that let Lumina's selfies come back
    with Yuri's cat ears and Yuri's name in the provenance sidecar.
    """
    from yurios.forge import Character

    path = Path(cfg.selfie_character) if cfg.selfie_character else None
    if path is None:
        return Character.load(FORGE_DIR / "characters" / "yuri.yaml")
    if path.is_file():
        return Character.load(path, defaults=Character.register())
    log.warning(
        "selfies: %s has no appearance file at %s — rendering a neutral "
        "stand-in rather than another character's likeness.", getattr(cfg, "companion_name", "this character"), path)
    return Character.neutral(getattr(cfg, "companion_name", "") or "her")


def build_forge(cfg) -> tuple["ImageForge", str]:
    """The forge behind the lab, from config. Returns (forge, status) where
    status is what /api/health reports: "openrouter" | "diffusers" | "krea2" |
    "anima" | "mock" | "<backend> (unavailable — why)".

    A backend that can't run at boot stays the backend (SPEC §7.6): the lab asks
    it again before every shot, so mounting the drive or setting the key brings
    the camera back without a restart, and until then each shot fails loudly
    rather than rendering a placeholder."""
    from yurios.forge import ImageForge, SelfieBook, make_backend

    character = _identity(cfg)
    overlays = []
    if cfg.selfie_templates_extra:             # personal registers (user file)
        extra = Path(cfg.selfie_templates_extra)
        if extra.is_file():
            overlays.append(extra)
        else:
            log.warning("selfies: SELFIE_TEMPLATES_EXTRA points at %s, which "
                        "doesn't exist — using the shipped library alone", extra)
    base = book_path(cfg.selfie_templates)
    if base != SHIPPED_BOOK:
        log.info("selfies: composing from %s's own template library (%s)",
                 getattr(cfg, "companion_name", "this character"), base)
    book = SelfieBook.load(base, overlays=overlays)

    name, status = cfg.selfie_backend, cfg.selfie_backend
    if name == "openrouter":
        backend = make_backend("openrouter", model=cfg.selfie_model,
                               api_key=cfg.openrouter_api_key)
        if getattr(cfg, "_activity", None):
            backend.activity_cfg = cfg
            backend.activity_route = activity.scope(cfg, "images")
        if not backend.health():               # no key anywhere → fail loudly
            log.warning(
                "selfies: no OpenRouter key found — every shot will fail until "
                "one is set; no placeholder is sent in its place. Set "
                "OPENROUTER_API_KEY in .env to give her a real camera.")
            status = "openrouter (unavailable — no key)"
    elif name in ("diffusers", "krea2", "anima"):
        # One knob, three architectures: SELFIE_LOCAL_MODEL may be an SDXL UNet,
        # a Krea 2 transformer or an Anima one, and each needs its own loader.
        # The checkpoint says which it is (its safetensors header, read without
        # torch), so the user doesn't have to — an explicit SELFIE_BACKEND=krea2
        # or =anima still wins, for a file whose header is unhelpful.
        routed = _local_backend(cfg)
        if routed != name:
            log.info("selfies: %s is %s checkpoint — using the %s backend "
                     "(SELFIE_BACKEND=diffusers picks the loader from the "
                     "file).", Path(cfg.selfie_local_model).name,
                     "a Krea 2" if routed == "krea2" else "an Anima", routed)
            name = status = routed

        if name == "krea2":
            # shared=True: one checkpoint, one pipeline, however many
            # characters point at it (forge/backends/__init__.py). Her book
            # and her name are per-character and live above the backend.
            backend = make_backend(
                "krea2", shared=True, model_path=cfg.selfie_local_model,
                device=cfg.selfie_local_device, steps=cfg.selfie_krea2_steps,
                cfg=cfg.selfie_krea2_cfg,
                cpu_offload=cfg.selfie_local_cpu_offload,
                hf_token=cfg.hf_token)
            hint = ("Fix: pip install -e \".[forge-krea2]\" and point "
                    "SELFIE_LOCAL_MODEL in .env at a Krea 2 .safetensors "
                    "checkpoint (see .env.example).")
        elif name == "anima":
            # Anima's sampling numbers are SDXL's own (~30 steps, guidance
            # 4–5), so it shares those two knobs; the hires pass is SDXL's.
            backend = make_backend(
                "anima", shared=True, model_path=cfg.selfie_local_model,
                device=cfg.selfie_local_device, steps=cfg.selfie_local_steps,
                cfg=cfg.selfie_local_cfg,
                cpu_offload=cfg.selfie_local_cpu_offload)
            hint = ("Fix: pip install -e \".[forge-local]\" and point "
                    "SELFIE_LOCAL_MODEL in .env at an Anima .safetensors "
                    "checkpoint (see .env.example).")
        else:
            backend = make_backend(
                "diffusers", shared=True, model_path=cfg.selfie_local_model,
                device=cfg.selfie_local_device, steps=cfg.selfie_local_steps,
                cfg=cfg.selfie_local_cfg, hires=cfg.selfie_local_hires,
                hires_scale=cfg.selfie_local_hires_scale,
                hires_denoise=cfg.selfie_local_hires_denoise,
                cpu_offload=cfg.selfie_local_cpu_offload)
            hint = ("Fix: pip install -e \".[forge-local]\" and point "
                    "SELFIE_LOCAL_MODEL in .env at an SDXL .safetensors "
                    "checkpoint (e.g. a Pie Model from Civitai — see "
                    ".env.example).")

        if not backend.health():               # no deps/checkpoint → fail loudly
            why = why_unavailable(backend)
            log.warning("selfies: the %s backend can't run (%s) — every shot "
                        "will fail until it can; no placeholder is sent in its "
                        "place. %s", name, why, hint)
            status = f"{name} (unavailable — {why})"
    else:
        backend = make_backend(name)

    return (ImageForge(character, book, backend,
                       out_dir=cfg.selfie_dir, provenance_mode="strip",
                       wording=wording_for(cfg)),
            status)


def _local_backend(cfg) -> str:
    """Which local backend SELFIE_BACKEND names for this checkpoint: an
    explicit krea2/anima as written, `diffusers` re-routed by the file's own
    header (forge/backends/sniff.py) — cheap, no torch."""
    name = cfg.selfie_backend
    if name != "diffusers":
        return name
    from yurios.forge.backends.sniff import sniff_local_checkpoint_architecture
    arch = sniff_local_checkpoint_architecture(cfg.selfie_local_model)
    return arch if arch in ("krea2", "anima") else name


def camera_identity(cfg) -> tuple[str, str]:
    """(architecture, model) the camera `build_forge` would build for `cfg`,
    without building it — the keys her per-model wording is matched against
    (forge/prompts.py `camera_of`). ("", "") when her camera is off."""
    name = cfg.selfie_backend
    if name == "openrouter":
        return "openrouter", cfg.selfie_model
    if name in ("diffusers", "krea2", "anima"):
        routed = _local_backend(cfg)
        model = Path(cfg.selfie_local_model).name if cfg.selfie_local_model else ""
        return ("sdxl" if routed == "diffusers" else routed), model
    if name == "mock":
        return "mock", ""
    return "", ""


def local_checkpoints(cfg, *, limit: int = 200) -> list[tuple[str, str]]:
    """(file name, architecture) for the checkpoints beside SELFIE_LOCAL_MODEL —
    the models on this machine her wording can be set for. Headers only."""
    from yurios.forge.backends.sniff import sniff_local_checkpoint_architecture
    if not cfg.selfie_local_model:
        return []
    folder = Path(cfg.selfie_local_model).parent
    try:
        files = sorted(folder.glob("*.safetensors"))[:limit]
    except OSError:
        return []
    out = []
    for f in files:
        arch = sniff_local_checkpoint_architecture(f)
        out.append((f.name, "" if arch == "unknown" else arch))
    return out


def wording_for(cfg) -> "PromptSources":
    """Where this camera's prefix, postfix and negatives come from (SPEC §7.6):
    the shipped register, the house's file under DATA_DIR, her appearance file
    and her own file beside it — read per render, by forge/prompts.py."""
    from yurios.forge.character import REGISTER_PATH
    from yurios.forge.cards import CATALOG_FILE
    from yurios.forge.prompts import CHARACTER_FILE, HOUSE_FILE, PromptSources

    appearance = Path(cfg.selfie_character) if cfg.selfie_character else None
    return PromptSources(
        register=REGISTER_PATH,
        house=Path(cfg.data_dir) / HOUSE_FILE,
        catalog=Path(cfg.data_dir) / CATALOG_FILE,
        # The bare install's house character, as `_identity` loads her.
        appearance=appearance or FORGE_DIR / "characters" / "yuri.yaml",
        character=appearance.parent / CHARACTER_FILE if appearance else None)


class RenderStopped(Exception):
    """A cancelled render ended at a step instead of running to the end."""


class SelfieLab:
    """Owns the render tasks. `start()` is the §7.5 host-side realisation."""

    activity_cfg: object | None = None

    def __init__(self, forge, *, clock: Clock,
                 post: Callable[..., dict],
                 speak: Callable[[str], Awaitable[bool]],
                 notify: Optional[Callable[[str, dict], None]] = None,
                 parker=None,
                 quiet: Optional[Callable[[], Awaitable[None]]] = None,
                 situation: Optional[Callable[[], str]] = None,
                 rate: Callable[[list[dict]], Awaitable[str | None]] | None = None,
                 compact: Callable[[list[dict]], Awaitable[str | None]] | None = None,
                 signal: Optional[Callable[..., object]] = None,
                 after: Optional[Callable[[], None]] = None,
                 show: Optional[Callable[[str, Optional[dict]], None]] = None,
                 unload_after_s: float = -1.0):
        self.forge = forge
        self.clock = clock
        self.post = post                       # Runtime.post_message
        self.speak = speak                     # Runtime.speak_ambient (§8.4)
        self.notify = notify                   # EventHub.publish, when hosted
        self.parker = parker                   # LLMParker | None (world/vram.py)
        self.quiet = quiet                     # Runtime.wait_turns_idle | None
        self.rate = rate
        self.compact = compact
        self.situation = situation             # () -> visual facts about now
        # SignalBus.post — the §16 return path for dispatched work. The hub's
        # `selfie_status` is for a page that is watching the render; this is for
        # the mind, which is not, and whose goal is sitting in `waiting` on it.
        self.signal = signal
        self.after = after                     # every job's end, however it ended
        # (id, where it has got to), and (id, None) when it is over (§7.6b).
        self.show = show
        self._shot = ShotProgress(clock, None)  # the one under the render lock
        # Idle unload of a warm local pipeline (SPEC §7.6a). Default -1 here
        # so tests that construct a lab directly keep today's behaviour
        # (never time out); `build_camera` passes `SELFIE_UNLOAD_AFTER_S`
        # (3600). 0 = drop after every render; negative = keep it loaded.
        self.unload_after_s = unload_after_s
        self._kept_warm = False
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stopping = False                 # the render under way was cancelled
        self._pause: Optional[concurrent.futures.Future] = None
        self._tasks: set[asyncio.Task] = set()
        self._task_ids: dict[asyncio.Task, str] = {}
        self._contracts: dict[asyncio.Task, dict] = {}
        # One camera, one VRAM loan and one boolean ParkGate. Serialisation keeps
        # one job from reopening the gate under another job's active render —
        # and for a camera that holds the GPU the lock is the CARD's, not this
        # character's, because a host runs every character in one process
        # against one card and two resident pipelines fit no better than a
        # pipeline and a brain. A hosted backend (mock, openrouter) keeps its
        # own: nothing of its is resident, and queueing one character's API
        # render behind another's would be a cost with nobody to pay it.
        self._resident = (
            getattr(getattr(forge, "backend", None), "RESIDENT_FREE_GIB",
                    None) is not None)
        self._render_lock = (
            shared_render_lock() if self._resident else asyncio.Lock())

    def _compose(self, kind: str, kw: dict):
        """Which of the two cameras this contract asked for (§7.6).

        Both end in the same backend, the same register and the same provenance
        ledger; the only difference is whether her likeness is in the frame.
        Keeping the choice here — rather than in two parallel jobs — means the
        parking, the gate, the cancellation dance and the announce path are
        written once and cannot drift apart.
        """
        if kind == "picture":
            return self.forge.picture(kw.get("subject", ""),
                                      avoid=kw.get("avoid", ""), save=False)
        return self.forge.selfie(**kw)

    def _render(self, kind: str = "selfie", **kw):
        """One render, borrowing the LLM's VRAM when the card needs it: the
        parker unloads her models (LM Studio's over HTTP, direct-GGUF's in
        process) for the render's duration and brings them back after
        (finally — a failed render never strands her brain). A no-op context
        when no parker is wired (tests, hosted backends).

        When the loan happened, the render pipeline is released BEFORE the
        restore: the cached pipeline and the re-pinning chat model are the two
        things that don't fit on the card at once, so keeping the pipeline
        warm would make the restore fail with the card still full. In a
        `finally`, because a render that *died* strands its weights just as
        surely as one that finished — and OOM, the likeliest way to get here,
        is precisely the case where the card can least afford it.

        It is released after a render that *didn't* park too, whenever the card
        has no room left for her brain to come home beside it. That case is
        why selfies "fail randomly": the render that keeps the pipeline warm is
        never the one that fails. The next turn reloads her brain next to it,
        the card fills, and the render after that parks — which frees her brain
        and nothing else, and cannot reach a floor that assumes an empty card.
        One selfie after a restart works and the rest die of OOM.

        A render that *died* needs one more thing, and it is the difference
        between "this selfie failed" and "every selfie fails until you restart":
        the exception must be dead before the release. An OOM traceback holds a
        frame for every call down into the UNet, and those frames hold `pipe`
        and the hires pass's `i2i` — so a `_release()` running while it is still
        alive drops the backend's handle to a pipeline the traceback is still
        pinning, and hands back nothing. The card then sits at 14.9 of 15.5 GiB
        with nothing rendering, and the next render has no room to fail in
        either. So the failure is caught HERE, inside the loan: the traceback
        dies with the `except` clause, the release actually frees, and only then
        does `parked()` bring her brain home. What reaches the caller is a light
        copy that still answers to the same name."""
        activity.check(self.activity_cfg, "images")
        self._kept_warm = False
        self._claim_card()
        shot = self._shot
        backend = getattr(self.forge, "backend", None)
        if self.parker is None:
            try:
                if backend is not None:
                    backend.progress = shot.say
                shot.say("drawing")
                result = self._compose(kind, kw)
            finally:
                if backend is not None:
                    backend.progress = None
            if self.unload_after_s == 0:
                self._release()
            else:
                self._kept_warm = self._resident
            return result
        result = error = None
        with self.parker.parked() as borrowed:
            try:
                if getattr(backend, "can_pause", False):
                    backend.on_step = lambda: self._between_steps(bool(borrowed))
                if backend is not None:
                    backend.progress = shot.say
                shot.say("drawing")
                result = self._compose(kind, kw)
            except RenderStopped as exc:
                error = exc.with_traceback(None)
            except Exception as exc:           # not BaseException: cancellation
                log.exception("%s render failed on the card", kind)
                error = _lightweight(exc)
            finally:
                if getattr(backend, "can_pause", False):
                    backend.on_step = None
                if backend is not None:
                    backend.progress = None
                # Her model is on its way back, which can be most of a minute.
                shot.say("finishing")
                # A failed render always gives the pipeline back, whatever the
                # card looks like: the likeliest way to get here is OOM, and a
                # half-run pipeline is the last thing worth keeping warm.
                if error is not None or borrowed or not self._can_stay_warm():
                    self._release()
                else:
                    self._kept_warm = True
        if error is not None:
            raise error
        return result

    def can_pause(self) -> bool:
        """Will a render that has her model give it back to answer somebody?
        Only where a render takes minutes; on a card it is over sooner than
        two models could change places (§7.6a)."""
        return bool(getattr(getattr(self.forge, "backend", None), "can_pause", False)
                    and getattr(self.parker, "patience_s", 0.0) > 0)

    def _between_steps(self, borrowed: bool) -> None:
        """On the render's thread, after every step: stop here if it was
        cancelled, and stand still while a person at the door needs her.

        The picture so far is kept and the camera's weights are not, so her
        model comes back to the memory it left. Both go the other way when
        nobody has written for a while, and the render goes on where it was."""
        if self._stopping:
            raise RenderStopped("the render was cancelled")
        gate = self._gate()
        if not (borrowed and gate is not None and gate.wanted
                and self._loop is not None and self.can_pause()):
            return
        backend = self.forge.backend
        log.info("selfie: somebody is waiting for her — pausing the render")
        self._shot.pause()
        backend.set_down()
        self.parker.give_back()
        self._pause = asyncio.run_coroutine_threadsafe(self._lull(gate), self._loop)
        try:
            if self._stopping:                 # cancelled as the pause began
                self._pause.cancel()
            self._pause.result()
        except concurrent.futures.CancelledError:
            raise RenderStopped("the render was cancelled") from None
        finally:
            self._pause = None
        log.info("selfie: going on with the render")
        self.parker.lend()
        backend.pick_up()
        self._shot.resume()

    async def _lull(self, gate) -> None:
        """Until nobody needs her; the door is shut again as this returns."""
        while True:
            await gate.lull()
            gate.close(self.parker, patience_s=self.parker.patience_s)
            if self.quiet is not None:
                await self.quiet()
            if not gate.wanted:
                return
            gate.open(self.parker)             # her model never left: no reload

    def _ready(self) -> None:
        """Refuse the shot when the configured camera can't run (SPEC §7.6).

        Asked per shot rather than once at boot, so a drive mounted after she
        started brings the camera back without a restart — and a camera that
        can't run fails the shot instead of rendering a placeholder.
        """
        backend = getattr(self.forge, "backend", None)
        health = getattr(backend, "health", None)
        if callable(health) and not health():
            raise CameraUnavailable(why_unavailable(backend))
        if getattr(backend, "name", "") in ("diffusers", "krea2", "anima") and getattr(
                backend, "model_path", None):
            from yurios.forge.backends.sniff import verify_local_checkpoint
            verdict = verify_local_checkpoint(backend.model_path)
            expected = "sdxl" if backend.name == "diffusers" else backend.name
            if not verdict.usable or verdict.architecture != expected:
                raise CameraUnavailable(f"{expected} camera: {verdict.note}")

    def _can_stay_warm(self) -> bool:
        """Ask the parker whether a warm pipeline still leaves room for her
        brain. A parker that doesn't answer (a stand-in, a test double) keeps
        the old behaviour — the same duck typing `_release` uses.

        `unload_after_s == 0` is "never keep it": the idle timer would fire
        immediately anyway, so drop it here, inside the park window, where a
        borrowed render already has to.
        """
        if self.unload_after_s == 0:
            return False
        ask = getattr(self.parker, "can_keep_pipeline_warm", None)
        if not callable(ask):
            return True
        try:
            return bool(ask())
        except Exception:
            log.exception("selfie: couldn't measure the card — releasing the "
                          "pipeline, which is the safe way to be wrong")
            return False

    def visual_situation(self) -> str:
        """The visual facts about right now, or "" when nobody wired any.

        Never fatal and never loud: a selfie that lost its context is a slightly
        more generic photo, which is not worth failing a render over.
        """
        if self.situation is None:
            return ""
        try:
            return (self.situation() or "").strip()
        except Exception:
            log.exception("selfie: couldn't read the situation — rendering "
                          "without it")
            return ""

    async def _compact_chat(self, fields: dict, request: str) -> tuple[dict, str]:
        """Only edit long user-turn drafts on a local SDXL camera (SPEC §7.6)."""
        look = fields.get("look") or ""
        best = look
        best_size = estimate_tokens(look)
        if (not request or not self.compact or fields.get("mode", "auto") != "auto"
                or fields.get("rating_origin") != "character"
                or best_size <= LOOK_BUDGET
                or self.forge.backend.name != "diffusers"):
            return fields, "unchanged"
        reason = "unavailable"
        try:
            if await asyncio.to_thread(self.forge.look_format) != "compact":
                return fields, "unchanged"
            # One deadline for both calls, including the wait for the chat turn.
            # Keep the best complete edit even if the second call never returns.
            async with asyncio.timeout(45):
                for retry in (False, True):
                    answer = await self.compact(compact_messages(request, look, retry=retry))
                    if answer is None:
                        reason = "unavailable"
                        break
                    edited, reason = compact_look(answer)
                    if not edited:
                        continue
                    size = estimate_tokens(edited)
                    if size <= LOOK_BUDGET and len(edited.split()) <= LOOK_WORDS:
                        return {**fields, "look": edited}, "local-retry" if retry else "local"
                    if size >= best_size:
                        reason = "not-shorter"
                        continue
                    best, best_size = edited, size
        except TimeoutError:
            reason = "timeout"
        except Exception as exc:
            log.warning("Selfie description edit failed (%s)", type(exc).__name__)
            reason = "model-error"
        if best != look:
            return {**fields, "look": best}, "local-over-target"
        return fields, reason

    async def rated_draft(self, fields: dict, *, chat_request: str = "") -> Draft:
        """Freeze the actual scene and vocabulary before asking for its rating."""
        fields, status = await self._compact_chat(fields, chat_request)
        draft = await asyncio.to_thread(self.forge.draft, **fields)
        draft = replace(draft, compaction=status)
        decision = draft.decision
        if self.rate is None or decision.selected or decision.source == "off":
            return draft
        try:
            async with asyncio.timeout(45):
                messages = decision.messages(draft.visible)
                for attempt in range(2):
                    answer = await self.rate(messages)
                    if answer is None:
                        break
                    decision = decision.answered(answer)
                    if decision.selected:
                        break
                    if attempt == 0:
                        messages[0]["content"] += " Reply with one listed tag only, without explanation."
        except TimeoutError:
            decision = replace(decision, source="timeout")
        except Exception as exc:
            log.warning("Selfie rating call failed (%s)", type(exc).__name__)
            decision = replace(decision, source="model-error")
        if not decision.selected:
            log.warning("Rendering without a selfie rating (%s)", decision.source)
        return replace(draft, decision=decision)

    def _gate(self):
        """The parker's ParkGate, or None when there isn't one — a stand-in
        parker (tests, a hosted camera) parks nothing and gates nothing, the
        same duck-typed tolerance `_release` gives the backend seam."""
        return getattr(self.parker, "gate", None)

    def _claim_card(self) -> None:
        """Take the card's warm-pipeline slot before this render loads.

        Keyed on the backend, so two characters sharing one (the same
        checkpoint, the same settings) claim it once between them and nothing
        is torn down; two on different checkpoints hand the card over rather
        than both being resident, which is the OOM this exists to stop.

        A camera with nothing resident holds no card and claims nothing."""
        backend = getattr(self.forge, "backend", None)
        if getattr(backend, "RESIDENT_FREE_GIB", None) is None:
            return
        claim_card(backend, self._release)

    def _release(self) -> None:
        """Hand back whatever VRAM the backend is holding between renders.

        The local cameras keep their pipeline resident on purpose — a warm
        pipeline is the difference between a 15-second selfie and a 40-second
        one — so this is deliberate, not routine cleanup. Backends with nothing
        resident (mock, hosted) have no `_teardown` and this does nothing."""
        backend = getattr(self.forge, "backend", None)
        teardown = getattr(backend, "_teardown", None)
        if callable(teardown):
            teardown()
        release_card(backend)          # the slot is free; nothing to hand back

    def start(self, contract: dict) -> None:
        """Spawn one render from the tool's validated contract. Never blocks,
        never raises — the turn that asked is already moving on."""
        task = asyncio.create_task(self._job(dict(contract)),
                                   name=f"selfie-{contract.get('id', '?')}")
        self._tasks.add(task)
        self._task_ids[task] = str(contract.get("id", ""))
        self._contracts[task] = contract
        self._status(contract, "started")
        task.add_done_callback(self._finished)

    def _finished(self, task: asyncio.Task) -> None:
        selfie_id = self._task_ids.pop(task, "")
        contract = self._contracts.pop(task, {"id": selfie_id})
        self._tasks.discard(task)
        if task.cancelled():
            self._status(contract, "cancelled")

    def _status(self, contract: dict, state: str) -> None:
        if self.notify is None:
            return
        event = {"id": str(contract.get("id", "")), "state": state}
        if contract.get("_client_id"):
            event["client_id"] = contract["_client_id"]
        self.notify("selfie_status", event)

    def active_ids(self, client_id: str | None = None) -> list[str]:
        """IDs still rendering, optionally restricted to one submitted turn."""
        ids = []
        for task in self._tasks:
            contract = self._contracts.get(task)
            if client_id is None or (contract or {}).get("_client_id") == client_id:
                ids.append(self._task_ids.get(task, ""))
        return [selfie_id for selfie_id in ids if selfie_id]

    async def cancel(self, ids: list[str] | None = None, *,
                     client_id: str | None = None) -> list[str]:
        """Cancel correlated renders; supplied IDs cannot cross request owners."""
        wanted = set(ids or ())
        cancelled = []
        tasks = []
        for task in list(self._tasks):
            selfie_id = self._task_ids.get(task, "")
            contract = self._contracts.get(task) or {}
            if client_id is not None and contract.get("_client_id") != client_id:
                continue
            if wanted and selfie_id not in wanted:
                continue
            cancelled.append(selfie_id)
            tasks.append(task)
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.sleep(0)                  # run cancellation callbacks/status
        return [selfie_id for selfie_id in cancelled if selfie_id]

    async def _job(self, c: dict) -> None:
        # A new shot cancels a pending idle unload *before* taking the lock,
        # so the unloader cannot hold the card while this render waits, and
        # so a hosted camera (own lock, nothing resident) never cancels a
        # neighbour's timer. SPEC §7.6a.
        if self._resident:
            cancel_idle_unload()
        self._kept_warm = False
        shot = self._progress(c)
        try:
            if self._render_lock.locked():
                shot.say("queued")
            async with self._render_lock:
                self._shot = shot
                try:
                    await self._serial_job(c)
                finally:
                    self._arm_idle_unload()
                    if self.after is not None:
                        self.after()
        finally:
            shot.end()

    def _progress(self, c: dict) -> ShotProgress:
        """This shot's line in the room (§7.6b). One bound for the vault has
        none: its picture never lands in the chat, so nothing would end it."""
        shot_id, show = str(c.get("id", "")), self.show
        who = {"id": shot_id, "noun": _noun(str(c.get("kind") or "selfie"))}
        if c.get("_client_id"):
            who["client_id"] = str(c["_client_id"])
        return ShotProgress(
            self.clock, None if show is None or _to_vault(c)
            else lambda event: show(shot_id, event), **who)

    def _typical(self) -> Optional[float]:
        """What this camera usually takes, off the ledger; None if it can't say."""
        try:
            return typical_seconds(
                jsonl_reverse(Path(self.forge.out_dir) / LEDGER),
                getattr(self.forge, "backend", None))
        except Exception:
            log.exception("selfies: couldn't read how long the last ones took")
            return None

    def _arm_idle_unload(self) -> None:
        """If this render left a local pipeline warm, drop it after the idle
        timeout (SPEC §7.6a). Hosted backends hold no weights and do nothing.
        """
        if (not self._resident or not self._kept_warm
                or self.unload_after_s <= 0):
            return
        schedule_idle_unload(self.unload_after_s, self._release,
                             self._render_lock)

    async def _serial_job(self, c: dict) -> None:
        kind = str(c.get("kind") or "selfie")
        noun = _noun(kind)
        if kind == "picture":
            # Nothing to fill in and nothing to roll: she wrote the subject, and
            # a picture of something else is entirely hers to describe. The
            # situation stays out for the same reason it stays out of a selfie
            # she placed herself — "it is night, rain on the window" appended to
            # her sunlit meadow is worse than adding nothing at all.
            kw = {"subject": c.get("subject") or "", "avoid": c.get("avoid") or ""}
        else:
            scene, mood = c.get("scene") or None, c.get("mood") or None
            framing, lighting = c.get("framing") or None, c.get("lighting") or None
            look, avoid = c.get("look") or "", c.get("avoid") or ""
            wardrobe = c.get("wardrobe") or None
            # What she didn't say, the world says (§7.6): the hour, the weather,
            # the room she is actually in this minute. Read at render time rather
            # than at ask time — a few seconds either way changes nothing, and it
            # keeps the tool contract free of host state.
            kw = {"look": look, "scene": scene, "mood": mood, "wardrobe": wardrobe,
                  "framing": framing, "lighting": lighting, "avoid": avoid,
                  "rating": c.get("rating"), "omitted": c.get("_omitted"),
                  "rating_origin": ("owner" if c.get("_by") == "owner" else
                                    "dream" if c.get("_dream") else "character"),
                  "style": c.get("style") or "", "mode": c.get("mode") or "auto",
                  "situation": self.visual_situation()}
        # A parked render unloads her LLM — never while a turn is still
        # streaming from it (killing the model kills that stream mid-reply
        # and the draft vanishes from the chat). start-don't-await means the
        # turn that asked is exactly the turn in flight right now, so wait
        # for a quiet moment first. Only a park needs this: a render that
        # fits alongside her brain starts at once.
        failed = False
        gate = self._gate()
        shot = self._shot
        try:
            # Before the park: a camera that can't run must not unload her
            # brain first. Off the loop, because the answer is a file stat, and
            # on a FUSE drive a stat is not free.
            await asyncio.to_thread(self._ready)
            if kind != "picture" and self.rate is not None:
                kw = {"draft": await self.rated_draft(kw, chat_request=c.pop("_chat_request", ""))}
            shot.typical = await asyncio.to_thread(self._typical)
            # Also off the loop: `applicable` may ask LM Studio what else it
            # has loaded (a neighbour's brain is in the way too — world/vram).
            parker = self.parker
            if (parker is not None and self.quiet is not None
                    and await asyncio.to_thread(
                        lambda: parker.applicable() and parker.needs_park())):
                log.info("selfie: parking needs the GPU — waiting for a quiet "
                         "moment before the render")
                shot.say("waiting")
                # The cleanup scope starts before this close: cancellation while
                # draining the current turn must never strand the gate shut.
                if gate is not None:
                    gate.close(self.parker, patience_s=getattr(
                        self.parker, "patience_s", 0.0))
                await self.quiet()
                shot.begin()
                shot.say("parking")
            else:
                shot.begin()
            self._loop, self._stopping = asyncio.get_running_loop(), False
            worker = asyncio.create_task(asyncio.to_thread(
                self._render, kind, save=False, **kw))
            try:
                result = await asyncio.shield(worker)
            except asyncio.CancelledError:
                # A Python worker thread cannot be killed. Keep the VRAM gate
                # closed until it actually exits, even if Stop is pressed twice:
                # at its next step, or now if it is paused.
                self._stopping = True
                if self._pause is not None:
                    self._pause.cancel()
                while not worker.done():
                    try:
                        await asyncio.shield(worker)
                    except asyncio.CancelledError:
                        continue
                    except Exception:
                        break
                await asyncio.gather(worker, return_exceptions=True)
                raise
            stamp = int(self.clock.now())
            name = f"{stamp}-{c.get('id', 'x')}.png"
            path = Path(self.forge.out_dir) / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(result.data)
            # Carry the turn's identity into the ledger. A render finishes long
            # after the sentence that asked for it, so without these the only
            # way back to "who wanted this photo, and why" is the clock.
            if c.get("_corr_id"):
                result.meta["corr_id"] = c["_corr_id"]
            if c.get("id"):
                result.meta["selfie_id"] = str(c["id"])
            # Which camera, and who pointed it. A picture's template is shaped
            # like a selfie's, so the ledger could not tell the two apart; and
            # her list of pictures not yet sent (§18.2a) must leave out the ones
            # the owner rendered from the gallery.
            result.meta["kind"] = kind
            result.meta["seconds"] = round(shot.seconds, 1)
            if c.get("_by"):
                result.meta["by"] = str(c["_by"])
            self.forge._write_provenance(path, result.meta)   # the ledger (→ ch. 26)
        except Exception as e:                 # render failed: say so, quietly
            failed = True
            log.exception("%s render failed", noun)
            shot.end()
            if not _to_vault(c):
                post_kw = {"proactive": _unprompted(c)}
                if c.get("_channel"):
                    post_kw["channel"] = c["_channel"]
                if c.get("_client_id"):
                    post_kw["client_id"] = c["_client_id"]
                post_kw["selfie_id"] = str(c.get("id", ""))
                why = (f"the camera can't run: {e}"
                       if isinstance(e, CameraUnavailable) else type(e).__name__)
                self.post("assistant", f"(the {noun} didn't come out — {why})",
                          **post_kw)
            self._status(c, "error")
            # A goal waiting on this must not wait forever: the failure is a
            # completion too, and the next tick is what decides what to do
            # about it.
            self._completed(c, {"noun": noun, "error": type(e).__name__})
        finally:
            # `parked()` reopens the gate on every path it runs, but a cancel
            # between the close above and the render never reaches it — and a
            # gate stuck shut is a companion who stops answering.
            if gate is not None:
                gate.open(self.parker)
        if failed:
            # Only now: while the `except` above was running, the live
            # exception's traceback still pinned the dead pipeline's frames,
            # and with them the gigabytes this is trying to hand back. (Same
            # rule the backends' OOM retry follows — see diffusers.py.)
            await asyncio.to_thread(self._release)
            return

        chosen = result.meta.get("template", {})
        # Her own words first — they describe the shot better than two slot
        # names ever did, and it is her line about her own photo.
        detail = chosen.get("look") or ", ".join(
            v for v in (chosen.get("scene"), chosen.get("mood")) if v)
        # A shot she took unasked is filed in her inbox too (world/inbox.py), so
        # the switchboard can mark that there is a picture waiting. An open page
        # clears it on arrival; one rendered into an empty room keeps its badge.
        # Only the successful render — a badge that resolves to "it didn't come
        # out" is a notification about nothing.
        shot.end()                             # before the picture it stood for
        if not _to_vault(c):
            post_kw = {"image_url": f"/selfies/{name}",
                       "proactive": _unprompted(c),
                       "unheard": _unprompted(c)}
            if c.get("_channel"):
                post_kw["channel"] = c["_channel"]
            if c.get("_client_id"):
                post_kw["client_id"] = c["_client_id"]
            post_kw["selfie_id"] = str(c.get("id", ""))
            self.post("assistant", "", **post_kw)
        self._status(c, "done")
        self._completed(c, {"noun": noun, "image_url": f"/selfies/{name}",
                            "detail": detail or ""})
        if _to_vault(c):
            # The gallery has it and `task_completion` says so; showing it to
            # anyone is Gate 2's decision on a later tick (§18, principle 8).
            return
        # one soft line about it, only if she's free — a drop is fine (§8.3):
        # unlike a timer, the photo itself already landed.
        try:
            await self.speak(ANNOUNCE_CUE.format(noun=noun,
                                                 detail=detail or "a new shot"))
        except Exception:
            log.exception("%s announce failed", noun)

    def _completed(self, c: dict, detail: dict) -> None:
        """`task_completion` — the §16 return path, posted for every finished
        render. Never raises: a runtime with no bus is an ordinary one."""
        if self.signal is None:
            return
        try:
            self.signal("task_completion",
                        {"task": f"a {detail.get('noun', 'picture')} she took",
                          "kind": "selfie", "id": str(c.get("id", "")),
                          "goal_id": c.get("_goal_id"),
                          "complete_goal": bool(c.get("_complete_goal")),
                          "deliver": "vault" if _to_vault(c) else "chat",
                          # "mind" for her hands, goal or none — what lets a
                          # picture no goal claims still find its way to them
                          "by": str(c.get("_by") or ""),
                         **detail},
                        source="selfies")
        except Exception:
            log.exception("selfies: couldn't post task_completion")

    async def close(self) -> None:
        for t in list(self._tasks):
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        # A warm local pipeline would otherwise sit until the idle timer
        # (or process exit). Stopping the runtime is the last one out —
        # same as VoiceStack.close. Hosted cameras hold nothing.
        if self._resident:
            async with self._render_lock:
                cancel_idle_unload()
                await asyncio.to_thread(self._release)
